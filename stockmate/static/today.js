// 今天：先一句「今天要做什麼」，再來是整個股市、我的股票、估計漲跌
import { HORIZONS, api, code, dayName, h, memo, move, num, part, phrases, share, taipeiDay, when } from "./ui.js";
import { arrows, estimateText, howToRead, range, widest } from "./charts.js";

export async function open(_, getLive) {
  let data = await api("/api/today"), days = String(memo.get("horizon") || 20);
  const root = h("div", { class: "page today" });

  const parts = { leaf: part(leafView), market: part(marketView), computed: part(computedView), stocks: part(stocksView), more: part(moreView) };
  const picker = horizonPicker(days, (next) => { days = next; memo.set("horizon", days); draw(); });

  function draw() {
    const live = getLive();
    const nodes = {
      leaf: parts.leaf(taipeiDay(), live?.session?.label, data.task),
      market: parts.market(newer(live?.breadth, data.breadth), index(live, data)),
      computed: parts.computed(data.day, data.stage, data.analysed, live?.work),
      stocks: parts.stocks(withQuotes(data.mine, live), data.top, data.bottom, days, data.trusted?.[days], data.accuracy?.[days], data.analysed, dayName(newer(live?.breadth, data.breadth)?.day), Boolean(live?.watchlist?.length)),
      more: parts.more(data.events, data.digest, data.digest_error, data.demo),
    };
    if (!root.childNodes.length) root.append(nodes.leaf, nodes.market,
      h("section", { class: "sheet stocks", "aria-labelledby": "stocks" },
        h("div", { class: "heading" }, h("h2", { id: "stocks" }, "我的股票，之後可能漲跌多少"), nodes.computed, picker), nodes.stocks), nodes.more);
  }
  draw();

  return {
    node: root,
    async update(live, changed) {
      if (changed) data = await api("/api/today").catch(() => data);
      if (root.isConnected) draw();
    },
  };
}

const newer = (live, saved) => (live && (!saved || live.day >= saved.day) ? live : saved);
const index = (live, data) => { const q = live?.quotes?.["^TWII"]; return q?.price != null ? { close: q.price, pct: q.pct } : data.index; };
const withQuotes = (rows, live) => (rows || []).map((r) => { const q = live?.quotes?.[r.symbol]; return q?.price != null ? { ...r, price: q.price, pct: q.pct } : r; });

// ------------------------------------------------------------ 日曆：今天要做什麼

function leafView(day, session, task) {
  const [, m, d] = day.split("-").map(Number), week = "日一二三四五六"[new Date(`${day}T12:00:00+08:00`).getUTCDay()];
  return h("section", { class: "leaf" },
    h("p", { class: "date" }, h("span", { class: "month" }, `${m} 月`), h("b", {}, d), h("span", { class: "week" }, `星期${week}`), session && h("span", { class: "open" }, `股市${session}`)),
    h("div", { class: "todo" },
      h("h1", { tabindex: "-1", "data-short": "今天" }, phrases(task?.title || "今天沒有要做的事")),
      task?.why && h("p", {}, task.why),
      task?.href && h("a", { class: "button", href: task.href }, task.label)));
}

// ------------------------------------------------------------ 整個股市

function marketView(b, idx) {
  const day = dayName(b?.day), head = h("h2", {}, `${day}整個股市`);
  if (!b || !(b.up + b.down + b.flat)) return h("section", { class: "market" }, h("div", {}, head, h("p", {}, "還沒有今天漲跌家數的資料。開盤後會自動出現。")));
  const { node, n } = arrows(b, 20, 5);
  const more = b.up === b.down ? "漲的和跌的公司一樣多" : b.up > b.down
    ? `漲的公司比較多${b.down ? `，是跌的 ${num(b.up / b.down, 1)} 倍` : ""}` : `跌的公司比較多${b.up ? `，是漲的 ${num(b.down / b.up, 1)} 倍` : ""}`;
  return h("section", { class: "market" },
    h("div", { class: "head" }, head, h("p", { class: "lead" }, more)),
    h("div", { class: "detail" },
      h("p", {}, `如果把所有公司縮成 100 家，有 ${n.up} 家漲、${n.down} 家跌、${n.flat} 家沒變。`),
      idx?.close != null && h("p", {}, "加權指數（整個股市的總分數）", h("b", {}, num(idx.close, 0)), " 點，", move(idx.pct, 2)),
      h("p", { class: "quiet" }, b.live ? `${String(b.at || "").slice(11, 16)} 的數字，開盤中會一直更新` : "收盤的結果")),
    h("div", { class: "picture" }, node,
      h("ul", { class: "counts" },
        h("li", { class: "up" }, h("b", {}, num(b.up, 0)), " 家漲", b.limit_up ? h("small", {}, `漲到上限 ${num(b.limit_up, 0)} 家`) : null),
        h("li", { class: "down" }, h("b", {}, num(b.down, 0)), " 家跌", b.limit_down ? h("small", {}, `跌到下限 ${num(b.limit_down, 0)} 家`) : null),
        h("li", { class: "flat" }, h("b", {}, num(b.flat, 0)), " 家沒變"))));
}

// ------------------------------------------------------------ 個股

function computedView(day, stage, analysed, work) {
  const text = !day ? "還沒有算過。股伴開著就會自己算，不用按任何按鈕。" : stage === "night"
    ? `${when(day)}晚上自動算好的。每個交易日收盤後，股伴會自己重算。`
    : `${when(day)}收盤後自動算好的。晚上大型投資機構的買賣資料公布後，會自己再算一次。`;
  return h("div", { class: "computed" }, h("p", { class: "quiet" }, text), work && h("p", { class: "work" }, work));
}

export function horizonPicker(days, change) {
  return h("fieldset", { class: "choices" }, h("legend", {}, "看多久以後"), Object.entries(HORIZONS).map(([value, text]) =>
    h("label", {}, h("input", { type: "radio", name: "horizon", value, checked: value === days, onchange: () => change(value) }), h("span", {}, text))));
}

// 「僅供參考」和測出來的準確度一定跟在數字旁邊
export function trustLine(days, trusted, a) {
  const checked = a?.direction_pct != null;
  return h("p", { class: "trust" }, trusted ? null : h("strong", { class: "tag" }, "僅供參考"),
    h("span", {}, !checked ? "這個估計準不準，還在測試。" : [
      `拿過去的股價來測，猜${HORIZONS[days]}後是漲還是跌，100 次對 ${num(a.direction_pct, 0)} 次`,
      a.always_up_pct == null ? "。" : `；如果每次都猜漲，會對 ${num(a.always_up_pct, 0)} 次。`,
      a.mae_pct == null ? "" : `漲跌幅平均差 ${share(a.mae_pct)}。`,
      trusted ? "比簡單猜法準一點，但還是常常猜錯。" : "不要因為這個數字就買或賣。"].join("")));
}

function stocksView(mine, top, bottom, days, trusted, accuracy, analysed, dayText, waiting) {
  const text = HORIZONS[days], of = (rows) => (rows || []).map((r) => r.est?.[days]);
  const max = widest([...of(mine), ...of(top), ...of(bottom)]);
  return h("div", {},
    of(mine).some(Boolean) || top?.length ? [trustLine(days, trusted, accuracy), h("p", { class: "quiet" }, howToRead)] : null,
    mine.length ? h("ul", { class: "rows" }, h("li", { class: "names", "aria-hidden": "true" }, h("span", {}, ""), h("span", {}, dayText), h("span", {}, "過去一個月"), h("span", {}, `${text}後可能的範圍`), h("span", {}, "")), mine.map((r) => stockRow(r, days, max, dayText)))
      : waiting ? h("p", { class: "empty" }, "你的自選股還沒算好，算好會自動出現在這裡。")
      : h("p", { class: "empty" }, "你還沒有加入股票。", h("a", { href: "#look" }, "找一檔股票來看"), "，再按「加入自選」。"),
    top?.length || bottom?.length ? h("div", { class: "extremes" },
      h("h3", {}, "估計一個月後漲跌最大的股票"),
      h("p", { class: "trust" }, trusted ? null : h("strong", { class: "tag" }, "僅供參考"), h("span", {}, `從成交最多的 ${num(analysed, 0)} 檔裡，照一個月後的估計排名，這不是買進清單。${days == 20 ? "" : `每一檔旁邊寫的是${text}後的估計。`}`,
        accuracy?.direction_pct == null ? "" : `過去猜${HORIZONS[days]}後的漲跌，100 次對 ${num(accuracy.direction_pct, 0)} 次，`, "估計漲最多的也可能跌。")),
      h("div", { class: "pair" },
        h("div", {}, h("h4", {}, "漲最多的 5 檔"), h("ul", { class: "rows" }, (top || []).map((r) => stockRow(r, days, max)))),
        h("div", {}, h("h4", {}, "跌最多的 5 檔"), h("ul", { class: "rows" }, (bottom || []).map((r) => stockRow(r, days, max))))))
      : h("p", { class: "empty" }, "漲跌最大的股票名單還沒算好。下一次收盤後會自動出現。"));
}

function stockRow(r, days, max, dayText) {
  const e = r.est?.[days];
  return h("li", { class: dayText ? "stock full" : "stock" },
    h("a", { class: "name", href: `#look/${r.symbol}` }, h("b", {}, r.name), h("small", {}, code(r.symbol)), r.warning && h("span", { class: "tag warn" }, WARNING[r.warning.kind || r.warning] || "注意股票")),
    dayText && h("span", { class: "cell" }, h("small", {}, dayText), move(r.pct)),
    dayText && h("span", { class: "cell" }, h("small", {}, "過去一個月"), move(r.past20)),
    e ? [range(e, max), estimateText(e)] : h("p", { class: "none" }, "資料還不夠，先不估計。"));
}

export const WARNING = { notice: "注意股票", punish: "處置股票" };

// ------------------------------------------------------------ 收盤重點、提醒、示範帳戶

function moreView(events, digest, digestError, demo) {
  return h("div", { class: "pair more" },
    h("section", {}, h("h2", {}, "收盤重點"),
      digest ? [h("p", { class: "quiet" }, `${when(digest.day)}，由你電腦裡的 AI 寫的`), h("p", { class: "prose" }, digest.text), unknownLine(digest.unknown)]
        : digestError ? h("p", {}, `AI 這次沒有寫成：${digestError} 上面的分析不受影響。`) : h("p", {}, "晚上資料到齊後，AI 會自動寫好放在這裡。"),
      events?.length ? [h("h3", {}, "你的股票有這些事"), h("ul", { class: "plain" }, events.map((e) => h("li", {}, e)))] : null),
    h("section", {}, h("h2", {}, "AI 示範帳戶做了什麼"),
      h("p", { class: "quiet" }, "它用 10 萬元假錢，照規則自己買賣給你看。"),
      demo?.actions?.length ? h("ul", { class: "plain" }, demo.actions.map((a) => h("li", {}, h("b", {}, a.text), h("br"), a.reason))) : h("p", {}, demo ? "這一天沒有買賣。" : "還沒開始。第一次收盤分析完，它就會自己決定要不要買賣。"),
      demo?.next && h("p", {}, demo.next),
      h("a", { href: "#practice" }, "和我的練習成績比一比")));
}

export const unknownLine = (unknown) => (unknown?.length ? h("p", { class: "warnline" }, `AI 提到的這些數字在資料裡找不到，先不要相信：${unknown.join("、")}`) : null);
