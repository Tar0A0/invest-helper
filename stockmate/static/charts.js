// 圖：漲跌家數、估計範圍、折線、K 線。紅漲綠跌，而且一定另外有箭頭、正負號或文字。
import { choices, h, memo, num, pct, svg, when } from "./ui.js";

// ------------------------------------------------------------ 100 個箭頭：所有公司縮成 100 家

const ARROW = { up: "M6 1 11 7H8v5H4V7H1z", down: "M6 12 1 6h3V1h4v5h3z", flat: "M1 5h10v3H1z" };

export function arrows(counts, columns, rows) {
  const total = columns * rows, sum = counts.up + counts.down + counts.flat || 1;
  const exact = ["up", "down", "flat"].map((k) => [k, (counts[k] / sum) * total]);
  const n = Object.fromEntries(exact.map(([k, v]) => [k, Math.floor(v)]));
  let left = total - n.up - n.down - n.flat;
  for (const [k] of exact.sort((a, b) => (b[1] % 1) - (a[1] % 1))) if (left-- > 0) n[k] += 1;
  const kinds = [...Array(n.up).fill("up"), ...Array(n.flat).fill("flat"), ...Array(n.down).fill("down")];
  const node = svg("svg", { class: "arrows", viewBox: `0 0 ${columns * 17 - 4} ${rows * 18 - 5}`, "aria-hidden": "true" },
    kinds.map((kind, i) => svg("path", { class: kind, d: ARROW[kind], transform: `translate(${Math.floor(i / rows) * 17} ${(i % rows) * 18})` })));
  return { node, n };
}

// ------------------------------------------------------------ 估計範圍：股伴的招牌圖
// 中間的直線是「現在」，左邊跌、右邊漲。同一份清單用同一把尺，所以長度可以直接比。

// 估計的價錢不寫到小數點後面，免得看起來很準
export const rough = (v) => num(v, v >= 100 ? 0 : 1);
export const widest = (estimates) => Math.max(5, ...estimates.filter(Boolean).flatMap((e) => [Math.abs(e.low_pct), Math.abs(e.high_pct)]));

export function range(e, max, big = false) {
  const at = (v) => 50 + (Math.max(-max, Math.min(max, v)) / max) * 34; // 兩邊各留 16% 寫數字
  const bar = (kind, from, to) => {
    const node = h("i", { class: kind });
    node.style.left = `${at(from)}%`;
    node.style.width = `${at(to) - at(from)}%`;
    return node;
  };
  const put = (tag, cls, v, ...kids) => { const node = h(tag, { class: cls }, ...kids); node.style.left = `${at(v)}%`; return node; };
  return h("div", { class: big ? "range big" : "range", role: "img", "aria-label": `可能的範圍是 ${pct(e.low_pct, 0)} 到 ${pct(e.high_pct, 0)}，估計值是 ${pct(e.est_pct)}` },
    e.low_pct < 0 && bar("down", e.low_pct, Math.min(0, e.high_pct)),
    e.high_pct > 0 && bar("up", Math.max(0, e.low_pct), e.high_pct),
    h("i", { class: "zero" }), put("i", "pin", e.est_pct),
    put("b", "low", e.low_pct, pct(e.low_pct, 0), big && e.low != null && h("small", {}, `${rough(e.low)} 元`)),
    put("b", "high", e.high_pct, pct(e.high_pct, 0), big && e.high != null && h("small", {}, `${rough(e.high)} 元`)));
}

export const chance = (e) => h("span", { class: "chance" }, h("b", {}, `${num(e.up_pct, 0)}%`), h("small", {}, "上漲機會"));

// 真的落在長條裡的次數，一律用測出來的數字，不寫死
export const hitTimes = (a) => (a?.hit_pct == null ? null : num(a.hit_pct / 10, 0));

// 第一次看到時打開，之後收起來，隨時可以再看
export function rangeGuide(accuracy) {
  const hits = hitTimes(accuracy);
  const first = !memo.get("range-seen");
  memo.set("range-seen", true);
  return h("details", { class: "why guide", "data-key": "guide", open: first }, h("summary", {}, "這條怎麼看？"),
    h("div", { class: "guidebody" }, range({ low_pct: -9, high_pct: 13, est_pct: 2 }, 13, true),
      h("ul", {}, h("li", {}, h("i", { class: "key-zero" }), h("b", {}, "細線"), "現在的價錢"), h("li", {}, h("i", { class: "key-bar" }), h("b", {}, "長條"), hits == null ? "可能漲跌到哪裡。越長越難猜" : `可能漲跌到哪裡。過去 10 次有 ${hits} 次落在裡面`), h("li", {}, h("i", { class: "key-pin" }), h("b", {}, "粗針"), "股伴的估計"))));
}

// 一點是一檔股票之後的漲跌，直線是同一天其他股票的平均。同一份清單用同一把尺
export function strip(rows, other, max) {
  const at = (v) => 50 + (Math.max(-max, Math.min(max, v)) / max) * 47, stacked = {};
  const put = (props, left, top) => { const node = h("i", props); node.style.left = `${left}%`; if (top != null) node.style.top = `${top}px`; return node; };
  return h("div", { class: "strip", role: "img", "aria-label": `${rows.length} 檔，漲最多的 ${pct(rows[0].pct)}，跌最多或漲最少的 ${pct(rows.at(-1).pct)}；其他股票平均 ${pct(other)}` },
    h("i", { class: "zero" }), put({ class: "others" }, at(other)),
    rows.map((r) => {
      const slot = Math.round(at(r.pct) / 2.5), n = (stacked[slot] = (stacked[slot] || 0) + 1);
      return put({ class: `dot ${r.pct > 0 ? "up" : r.pct < 0 ? "down" : ""}`, title: `${r.name} ${pct(r.pct)}` }, at(r.pct), 23 + (n % 2 ? -1 : 1) * Math.min(18, Math.floor(n / 2) * 6));
    }));
}

// 最近的股價畫成一條小線
export function spark(closes, width = 92, height = 32, label = "") {
  if (!(closes?.length > 1)) return h("span", { class: "spark" });
  const low = Math.min(...closes), high = Math.max(...closes), last = closes.length - 1;
  const x = (i) => 3 + (i / last) * (width - 9), y = (v) => height - 4 - ((v - low) / (high - low || 1)) * (height - 8);
  return svg("svg", { class: `spark ${closes[last] >= closes[0] ? "up" : "down"}`, viewBox: `0 0 ${width} ${height}`, ...(label ? { role: "img", "aria-label": label } : { "aria-hidden": "true" }) },
    svg("path", { d: closes.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("") }), svg("circle", { cx: x(last), cy: y(closes[last]), r: height > 60 ? 4.5 : 3 }));
}

// ------------------------------------------------------------ 座標圖共用：滑鼠、手指、左右鍵都能看每一天

function niceTicks(low, high, count = 5) {
  const rough = (high - low) / count || 1, power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough);
  const ticks = [];
  for (let v = Math.ceil(low / step) * step; v <= high + step / 1e6; v += step) ticks.push(Math.abs(v) < step / 1e6 ? 0 : v);
  return ticks;
}

function plot({ label, count, height, left = 58, right, draw, describe }) {
  const box = h("div", { class: "plot", tabindex: "0", role: "group", "aria-label": `${label}。用左右方向鍵可以看每一天的數字。` });
  const tip = h("div", { class: "tip", hidden: true }), spoken = h("p", { class: "sr", "aria-live": "polite" });
  let width = 0, chosen = null, line, x;
  function choose(i, speak) {
    chosen = i == null ? null : Math.max(0, Math.min(count - 1, i));
    line.style.display = chosen == null ? "none" : "";
    tip.hidden = chosen == null;
    if (chosen == null) return;
    line.setAttribute("x1", x(chosen));
    line.setAttribute("x2", x(chosen));
    const rows = describe(chosen);
    tip.replaceChildren(...rows.map((r, k) => h("p", {}, k ? h("span", { class: r.key ? `key ${r.key}` : "key" }) : null, h("b", {}, r.value), r.name && ` ${r.name}`)));
    const at = x(chosen);
    tip.style.left = `${at > width / 2 ? Math.max(0, at - tip.offsetWidth - 12) : Math.min(width - tip.offsetWidth, at + 12)}px`;
    if (speak) spoken.textContent = rows.map((r) => `${r.name || ""} ${r.value}`).join("，");
  }
  function paint() {
    if (!width) return;
    const inner = { left, right: right(width), top: 12, bottom: height - 30 };
    inner.width = width - inner.left - inner.right;
    x = (i) => inner.left + (count > 1 ? (i / (count - 1)) * inner.width : inner.width / 2);
    line = svg("line", { class: "cross", y1: inner.top, y2: inner.bottom });
    const picture = svg("svg", { width, height, "aria-hidden": "true" }, draw({ x, width, height, ...inner, plotWidth: inner.width }), line);
    box.querySelector("svg")?.remove();
    box.prepend(picture);
    choose(chosen);
  }
  const near = (event) => {
    const area = box.getBoundingClientRect(), from = x(0), to = x(count - 1);
    choose(Math.round(((event.clientX - area.left - from) / (to - from || 1)) * (count - 1)));
  };
  box.addEventListener("pointermove", near);
  box.addEventListener("pointerdown", near);
  box.addEventListener("pointerleave", () => choose(null));
  box.addEventListener("blur", () => choose(null));
  box.addEventListener("keydown", (event) => {
    const steps = { ArrowLeft: -1, ArrowRight: 1, PageUp: -20, PageDown: 20 };
    if (event.key in steps) { event.preventDefault(); choose((chosen ?? count) + steps[event.key], true); }
    if (event.key === "Escape") choose(null);
  });
  box.append(tip, spoken);
  new ResizeObserver(([entry]) => { const next = Math.floor(entry.contentRect.width); if (next && next !== width) { width = next; paint(); } }).observe(box);
  return box;
}

const xLabels = (days, x, y, room) => {
  const n = Math.max(2, Math.min(5, Math.floor(room / 110)));
  const starts = days.map((d, i) => [d.slice(0, 4), i]).filter(([year], i) => i && year !== days[i - 1].slice(0, 4));
  if (starts.length > 2) return starts.filter((_, k) => k % Math.ceil(starts.length / n) === 0).map(([year, i]) => svg("text", { class: "axis", x: x(i), y, "text-anchor": "middle" }, `${year} 年`));
  const long = new Date(days.at(-1)) - new Date(days[0]) > 330 * 864e5; // 快一年以上，只寫月和日會分不出是哪一年
  return Array.from({ length: n }, (_, k) => {
    const i = Math.round((k / (n - 1)) * (days.length - 1)), [year, month, day] = days[i].split("-");
    return svg("text", { class: "axis", x: x(i), y, "text-anchor": k === 0 ? "start" : k === n - 1 ? "end" : "middle" }, long ? `${year}/${Number(month)}` : `${Number(month)}/${Number(day)}`);
  });
};

// 畫好的線尾名字，太近就往下推開，再用細線接回去
function endNames(series, x, y, limit, digits, named) {
  const names = series.map((s) => ({ ...s, y: y(s.last), at: y(s.last) })).sort((a, b) => a.y - b.y);
  names.forEach((n, i) => { if (i) n.at = Math.max(n.at, names[i - 1].at + 22); });
  const over = names.at(-1).at - limit;
  if (over > 0) for (let i = names.length - 1; i >= 0; i--) names[i].at = Math.min(names[i].at, i === names.length - 1 ? limit : names[i + 1].at - 22);
  return names.flatMap((n) => [
    svg("circle", { class: `dot ${n.key}`, cx: x, cy: n.y, r: 4.5 }),
    Math.abs(n.at - n.y) > 3 ? svg("path", { class: "leader", d: `M${x + 7} ${n.y}L${x + 14} ${n.at}` }) : null,
    svg("text", { class: "end", x: x + 16, y: n.at + 5 }, `${named ? `${n.short} ` : ""}${pct(n.last, digits)}`)]);
}

// curve：[[日期, 數字, 數字…]]；series：[{key, name, short, index}]
export function lines(label, curve, series, legend = true) {
  const values = curve.flatMap((row) => series.map((s) => row[s.index])).filter((v) => v != null);
  const low = Math.min(0, ...values), high = Math.max(0, ...values), pad = (high - low || 2) * 0.06;
  const ends = series.map((s) => ({ ...s, last: curve.at(-1)[s.index] ?? 0 }));
  const digits = high - low < 20 ? 1 : 0;
  const chart = plot({
    label, count: curve.length, height: 300, left: 58, right: (width) => (width < 560 ? 74 : 160),
    describe: (i) => [{ value: when(curve[i][0]) }, ...series.map((s) => ({ key: s.key, value: pct(curve[i][s.index]), name: s.name }))],
    draw({ x, width, left, top, bottom, plotWidth }) {
      const y = (v) => bottom - ((v - (low - pad)) / (high - low + 2 * pad || 1)) * (bottom - top);
      return [
        ...niceTicks(low - pad, high + pad).flatMap((v) => [
          svg("line", { class: v === 0 ? "base" : "grid", x1: left, x2: left + plotWidth, y1: y(v), y2: y(v) }),
          svg("text", { class: "axis", x: left - 8, y: y(v) + 5, "text-anchor": "end" }, pct(v, 0))]),
        ...xLabels(curve.map((r) => r[0]), x, bottom + 22, plotWidth),
        ...series.map((s) => svg("path", { class: `line ${s.key}`, d: curve.map((r, i) => (r[s.index] == null ? "" : `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(r[s.index]).toFixed(1)}`)).join("") })),
        ...endNames(ends, x(curve.length - 1), y, bottom, digits, width >= 560)];
    },
  });
  const step = Math.max(1, Math.ceil((curve.length - 1) / 10));
  const sample = curve.filter((_, i) => (curve.length - 1 - i) % step === 0);
  return h("figure", { class: "chart" },
    legend && h("figcaption", { class: "legend" }, series.map((s) => h("span", {}, h("i", { class: `key ${s.key}` }), s.name))),
    chart,
    h("details", { class: "why" }, h("summary", {}, "用表格看數字"), h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": `${label}的表格` },
      h("table", {}, h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "日期"), series.map((s) => h("th", { scope: "col" }, s.name)))),
        h("tbody", {}, sample.map((r) => h("tr", {}, h("th", { scope: "row" }, when(r[0])), series.map((s) => h("td", {}, pct(r[s.index]))))))))));
}

// ------------------------------------------------------------ K 線與之後的範圍

export function candles(name, bars, forecast) {
  const ahead = forecast.filter((e) => e.low != null && e.high != null);
  const holder = h("div", {});
  const spans = [[60, "3 個月"], [120, "半年"], [250, "1 年"]].filter(([n], i) => i === 0 || bars.length > n / 2);
  function build(n) {
    const seen = bars.slice(-n), future = ahead.length ? Math.max(...ahead.map((e) => e.days)) : 0;
    // 未來的 60 天只占圖的四分之一左右，過去才看得清楚
    const slots = seen.length + (future ? Math.max(12, Math.round(seen.length * 0.3)) : 0);
    const place = (days) => seen.length - 1 + (days / future) * (slots - seen.length);
    const averages = seen.flatMap((b) => [b[6], b[7]]).filter((v) => v != null);
    const lows = [...seen.map((b) => b[3]), ...averages, ...ahead.map((e) => e.low)], highs = [...seen.map((b) => b[2]), ...averages, ...ahead.map((e) => e.high)];
    const low = Math.min(...lows), high = Math.max(...highs), pad = (high - low || 1) * 0.05;
    return plot({
      label: `${name}的 K 線圖`, count: slots, height: 320, left: 62, right: () => 14,
      describe(i) {
        if (i < seen.length) {
          const [day, o, hi, lo, c, v] = seen[i], before = seen[i - 1]?.[4];
          return [{ value: when(day) }, { value: num(c), name: `收盤${before ? `（${pct((c / before - 1) * 100)}）` : ""}` }, { value: num(o), name: "開盤" },
            { value: `${num(lo)} 到 ${num(hi)}`, name: "當天範圍" }, { value: num(v / 1000, 0), name: "張成交" }];
        }
        const e = ahead.reduce((a, b) => (Math.abs(place(b.days) - i) < Math.abs(place(a.days) - i) ? b : a));
        return [{ value: `${{ 5: "一週", 20: "一個月", 60: "三個月" }[e.days]}後（估計）` }, { value: `${rough(e.low)} 到 ${rough(e.high)} 元`, name: "可能的範圍" }];
      },
      draw({ x, left, top, bottom, plotWidth }) {
        const y = (v) => bottom - ((v - (low - pad)) / (high - low + 2 * pad)) * (bottom - top);
        const wide = Math.max(1.5, Math.min(11, (plotWidth / slots) * 0.62)), last = seen.at(-1)[4];
        const average = (index) => { let pen = "M"; return seen.map((b, i) => { if (b[index] == null) return ""; const step = `${pen}${x(i).toFixed(1)} ${y(b[index]).toFixed(1)}`; pen = "L"; return step; }).join(""); };
        const cone = [[x(seen.length - 1), y(last), y(last)], ...ahead.map((e) => [x(place(e.days)), y(e.low), y(e.high)])];
        return [
          ...niceTicks(low - pad, high + pad).flatMap((v) => [
            svg("line", { class: "grid", x1: left, x2: left + plotWidth, y1: y(v), y2: y(v) }),
            svg("text", { class: "axis", x: left - 8, y: y(v) + 5, "text-anchor": "end" }, num(v))]),
          ahead.length ? svg("path", { class: "cone", d: `M${cone.map((p) => `${p[0]} ${p[2]}`).join("L")}L${cone.toReversed().map((p) => `${p[0]} ${p[1]}`).join("L")}Z` }) : null,
          ahead.length ? svg("text", { class: "axis", x: x(slots - 1), y: bottom + 22, "text-anchor": "end" }, "三個月後") : null,
          ...xLabels(seen.map((b) => b[0]), x, bottom + 22, x(seen.length - 1) - left).slice(0, ahead.length && x(slots - 1) - x(seen.length - 1) < 110 ? -1 : undefined),
          ...seen.map(([, o, hi, lo, c], i) => {
            const up = c >= o, a = y(Math.max(o, c)), b = y(Math.min(o, c));
            return svg("g", { class: up ? "candle up" : "candle down" }, svg("path", { d: `M${x(i)} ${y(hi)}V${a}M${x(i)} ${b}V${y(lo)}` }),
              svg("rect", { x: x(i) - wide / 2, y: a, width: wide, height: Math.max(1, b - a) }));
          }),
          svg("path", { class: "line ma20", d: average(6) }), svg("path", { class: "line ma60", d: average(7) })];
      },
    });
  }
  const group = choices("K 線圖要看多長", "span", spans, 60, (n) => holder.replaceChildren(build(n)), "bare");
  holder.append(build(60));
  return h("figure", { class: "chart" }, group,
    h("figcaption", { class: "legend" },
      h("span", {}, h("i", { class: "box up" }), "空心紅：收盤比開盤高"), h("span", {}, h("i", { class: "box down" }), "實心綠：收盤比開盤低"),
      h("span", {}, h("i", { class: "key ma20" }), "20 天平均價"), h("span", {}, h("i", { class: "key ma60" }), "60 天平均價"),
      ahead.length ? h("span", {}, h("i", { class: "box cone" }), "之後可能的範圍") : null),
    holder);
}
