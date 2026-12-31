// 看股票：找一檔，再分 5 步看
import { HORIZONS, action, api, choices, code, dayName, digitsOf, finder, fill, h, memo, messageLine, move, num, part, pct, run, say, share, taipeiDay, when, why, yuan } from "./ui.js";
import { icon } from "./icons.js";
import { openAsk } from "./ask.js";
import { arrows, candles, chance, hitTimes, range, rangeGuide, spark, widest } from "./charts.js";
import { WARNING, trustLine } from "./today.js";

const goTo = (s) => { location.hash = `#look/${s.symbol}`; };

export async function open(symbol, getLive) {
  return symbol ? stockPage(await api(`/api/stock?symbol=${encodeURIComponent(symbol)}`, undefined, 90000), getLive) : startPage(getLive() || await api("/api/live"));
}

// ------------------------------------------------------------ 找股票、自選股、各行業

function startPage(live) {
  const watch = part((list) => h("section", {}, h("h2", {}, "我的自選股"),
    list.length ? h("ul", { class: "watch" }, list.map((s) => h("li", {}, h("a", { href: `#look/${s.symbol}` },
      h("span", { class: "name" }, h("b", {}, s.name), h("small", {}, code(s.symbol), s.warning && h("span", { class: "tag warn" }, WARNING[s.warning.kind || s.warning] || "注意股票"))),
      spark(s.spark, 300, 84), h("span", { class: "quote" }, h("b", {}, s.price == null ? "等報價" : num(s.price)), s.pct == null ? null : move(s.pct))))))
      : h("p", { class: "empty" }, "還沒有。打開一檔股票，按「加入自選」就會出現在這裡。")));
  const rows = (l) => (l.watchlist || []).map((w) => ({ ...w, price: l.quotes?.[w.symbol]?.price, pct: l.quotes?.[w.symbol]?.pct }));
  return {
    node: h("div", { class: "page look" }, h("h1", { tabindex: "-1", "data-short": "看股票" }, "想看哪一檔？"),
      h("div", { class: "panel" }, finder("公司名稱或代號", goTo)), watch(rows(live)), sectorBrowser()),
    update: (next) => { watch(rows(next)); },
  };
}

function sectorBrowser() {
  const body = h("div", {}), message = messageLine();
  let loaded = false;
  const more = h("button", { type: "button", class: "quiet", onclick: () => run(more, message, load, "正在讀取…") }, "看各行業的漲跌");
  async function load() {
    const { day, sectors } = await api("/api/sectors");
    if (!sectors.length) return "還沒有今天各行業的資料，收盤後會自動出現。";
    loaded = true;
    let market = sectors.some((s) => s.market === "TW") ? "TW" : sectors[0].market;
    const list = h("div", {}), stocks = h("div", { class: "companies" });
    const names = { TW: "上市（大公司多）", TWO: "上櫃（小公司多）" };
    const show = () => {
      stocks.replaceChildren();
      const shown = sectors.filter((s) => s.market === market).sort((a, b) => b.pct - a.pct), top = Math.max(1, ...shown.map((s) => Math.abs(s.pct)));
      list.replaceChildren(h("ul", { class: "sectors" }, shown.map((s) => {
        const bar = h("i", { class: s.pct >= 0 ? "up" : "down" });
        bar.style.width = `${(Math.abs(s.pct) / top) * 50}%`;
        const line = messageLine();
        const button = h("button", { type: "button", class: "row", onclick: () => run(button, line, () => companies(s), "讀取中…") },
          h("b", {}, s.name), h("span", { class: "tug" }, bar), move(s.pct, 2));
        return h("li", {}, button, line);
      })));
    };
    async function companies(s) {
      const found = await api(`/api/sector?name=${encodeURIComponent(s.name)}&market=${encodeURIComponent(s.market)}`);
      const rows = (items) => h("ul", { class: "watch" }, items.map((c) => h("li", {}, h("a", { href: `#look/${c.symbol}` }, h("span", { class: "name" }, h("b", {}, c.name), h("small", {}, code(c.symbol))), h("span", { class: "quote" }, h("b", {}, num(c.close)), move(c.pct))))));
      const title = h("h3", { tabindex: "-1" }, `${s.name}裡成交最多的公司`);
      stocks.replaceChildren(title, rows(found.slice(0, 12)), ...(found.length > 12 ? [why(`看其他 ${found.length - 12} 家`, rows(found.slice(12)))] : []));
      title.focus({ preventScroll: true });
      stocks.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
    const markets = [...new Set(sectors.map((s) => s.market))];
    body.replaceChildren(h("p", { class: "quiet" }, `${when(day)}收盤，漲最多的排前面。點一個看裡面的公司。`),
      markets.length > 1 ? choices("哪個市場", "market", markets.map((m) => [m, names[m] || m]), market, (m) => { market = m; show(); }, "bare") : "",
      stocks, list);
    show();
    more.hidden = true;
    return "";
  }
  return h("section", {}, h("h2", {}, "從行業找"), h("div", { class: "action" }, more, message), body);
}

// ------------------------------------------------------------ 一檔股票的 5 步

const SHORT = { what: "公司", earn: "獲利", price: "貴不貴", move: "漲跌", decide: "買不買" };
const ICON = { what: "company", earn: "earn", price: "price", move: "move", decide: "decide" };
const GRADE = { good: "好", plain: "普通", care: "要小心" };

// 每一步的小結論。漲跌那一步不給「好」：過去漲得多，不代表以後會漲
export function grade(step, s) {
  if (step.key === "what" && s.warning) return "care";
  if (step.key === "move") { const e = (s.forecast || []).find((x) => x.days === 20); return !e || e.low_pct <= -15 ? "care" : "plain"; }
  const count = (tone) => (step.facts || []).filter((f) => f.tone === tone).length, more = count("good") - count("bad");
  return more > 0 ? "good" : more < 0 ? "care" : "plain";
}
const gradeTag = (g) => h("span", { class: `grade ${g}` }, icon(g), GRADE[g]);

function stockPage(s, getLive) {
  const { symbol } = s, steps = s.steps, key = `step:${symbol}`, closes = (s.bars || []).slice(-60).map((b) => b[4]);
  let now = Math.min(Number(sessionStorage.getItem(key)) || 0, steps.length - 1), far = now, all = Boolean(memo.get("all-steps"));
  const last = s.bars?.at(-1), before = s.bars?.at(-2);
  const price = part((q) => { const at = q?.price ?? last?.[4], change = q?.price != null ? q.pct : last && before ? (last[4] / before[4] - 1) * 100 : null;
    return h("p", { class: "price" }, h("b", {}, at == null ? "查不到價錢" : yuan(at, 2)), change == null ? null : move(change, 2),
      h("small", {}, q?.price != null ? `${dayName(q.day)}${q.time ? ` ${String(q.time).slice(0, 5)}` : ""}` : last ? `${dayName(last[0])}收盤` : "")); });
  const stage = h("div", { class: "steps stage" });
  const bodies = { move: moveStep, decide: (x, step) => decideStep(x, step, symbol, go) };

  const view = steps.map((step, i) => h("section", { class: "step", "aria-labelledby": `step-${step.key}` },
    h("div", { class: "steptop" }, h("h2", { id: `step-${step.key}`, tabindex: "-1" }, `${i + 1}. ${step.title}`), step.key === "decide" ? null : gradeTag(grade(step, s))),
    h("p", { class: "lead" }, step.verdict_text),
    (bodies[step.key] || factStep)(s, step),
    i + 1 < steps.length && h("div", { class: "buttons onlystep dock" }, h("button", { type: "button", onclick: () => go(i + 1) }, `下一步：${SHORT[steps[i + 1].key]}`), i > 0 && h("button", { type: "button", class: "quiet", onclick: () => go(i - 1) }, "上一步"))));
  stage.append(...view);

  const tabs = steps.map((step, i) => h("button", { type: "button", onclick: () => go(i) }, icon(ICON[step.key] || "plain"), h("b", {}, SHORT[step.key] || step.title), h("span", { class: "verdict" })));
  const toggle = h("button", { type: "button", class: "link", onclick: () => { all = !all; memo.set("all-steps", all || null); show(); } });
  function show() {
    far = Math.max(far, now);
    stage.classList.toggle("all", all);
    view.forEach((v, i) => { v.hidden = !all && i !== now; });
    tabs.forEach((t, i) => {
      if (!all && i === now) t.setAttribute("aria-current", "step"); else t.removeAttribute("aria-current");
      const seen = (all || i < far) && steps[i].key !== "decide";
      t.classList.toggle("seen", seen);
      t.lastChild.replaceChildren(seen ? gradeTag(grade(steps[i], s)) : "");
    });
    toggle.textContent = all ? "一步一步看" : "一次看完 5 步";
  }
  function go(i) {
    stage.dataset.way = i < now ? "back" : "on";
    now = i;
    sessionStorage.setItem(key, i);
    show();
    view[i].querySelector("h2").focus({ preventScroll: true });
    view[i].scrollIntoView({ block: "start" });
  }
  show();

  return {
    stock: { symbol, name: s.name },
    node: h("div", { class: "page stockpage" },
      h("header", { class: "who" },
        h("div", {}, h("h1", { tabindex: "-1" }, s.name, h("small", {}, ` ${code(symbol)}`)), price(getLive()?.quotes?.[symbol]),
          h("div", { class: "whoside" }, watchButton(s), h("button", { type: "button", class: "quiet small", onclick: openAsk }, icon("ask"), "問股伴"), h("a", { href: "#look" }, "看別檔"))),
        closes.length > 1 && h("figure", {}, spark(closes, 420, 130, `最近 ${closes.length} 個交易日的收盤價`), h("figcaption", {}, `最近 ${closes.length} 個交易日 `, move((closes.at(-1) / closes[0] - 1) * 100)))),
      s.warning && h("div", { class: "alertbox" }, icon("care"), h("div", {}, h("b", {}, s.warning.kind === "punish" ? "處置股票：買賣受到限制" : "注意股票：最近的買賣不太正常"), h("p", {}, s.warning.text), h("p", {}, "證交所或櫃買中心公布的警告。新手先不要買。"))),
      s.exdate && h("div", { class: "infobox" }, icon("clock"), h("div", {}, h("b", {}, `${when(s.exdate.day)}除權息${exdateGets(s.exdate)}`), why("這是什麼意思？", h("p", {}, "那天股價會先扣掉發出來的金額，看起來像下跌，不是賠錢。那天或之後才買的人領不到。")))),
      h("div", { class: "study" }, h("div", { class: "rail" }, h("nav", { class: "stepper", "aria-label": "5 個步驟" }, tabs), h("p", { class: "toggle" }, toggle)), stage)),
    update: (live) => { price(live.quotes?.[symbol]); },
  };
}

const exdateGets = (x) => { const gets = [x.cash != null && `每股發 ${num(x.cash)} 元`, x.stock_rate && `每 1,000 股多給 ${num(x.stock_rate * 1000, 0)} 股`].filter(Boolean).join("，"); return gets && `，${gets}`; };

function watchButton(s) {
  const message = messageLine(), button = h("button", { type: "button", class: "quiet small" });
  const show = () => { button.replaceChildren(icon("star"), s.watched ? "從自選移除" : "加入自選"); button.classList.toggle("on", s.watched); };
  button.addEventListener("click", () => run(button, message, async () => {
    await api(s.watched ? "/api/unwatch" : "/api/watch", { symbol: s.symbol });
    s.watched = !s.watched;
    return s.watched ? "加入了，股伴會每天自動分析它" : "從自選移除了";
  }, "處理中…").then(show));
  show();
  return h("div", { class: "action" }, button, message);
}

const TONE = { good: "good", bad: "care" };
const facts = (step) => (step.facts?.length ? h("dl", { class: "facts" }, step.facts.map((f) => h("div", { class: f.tone },
  h("dt", {}, TONE[f.tone] && icon(TONE[f.tone]), f.label, TONE[f.tone] && h("span", { class: "sr" }, f.tone === "good" ? "（好的一面）" : "（要注意）")), h("dd", {}, h("b", {}, f.value), f.note && h("small", {}, f.note))))) : null);
const more = (step) => (step.text ? why("多說一點", h("p", {}, step.text)) : null);
const factStep = (_, step) => h("div", {}, facts(step), more(step));

// ------------------------------------------------------------ 第 4 步：漲跌

function moveStep(s, step) {
  const past = s.past || {}, estimates = s.forecast || [], max = widest(estimates);
  const days20 = (past.up_days20 || 0) + (past.down_days20 || 0);
  const first = estimates.find((e) => e.days === 20) || estimates[0];
  const hits = estimates.filter((e) => hitTimes(s.accuracy?.[e.days]) != null).map((e) => `${HORIZONS[e.days]} ${hitTimes(s.accuracy[e.days])} 次`);
  const record = Object.entries(s.record || {}).filter(([, r]) => r?.checked);
  const sure = s.confidence?.length ? s.confidence : null;  // 只有 0050 有
  const reasons = first?.reasons || [], top = Math.max(0.1, ...reasons.map((r) => Math.abs(r.pct)));
  return h("div", {},
    sure && confidenceView(sure),
    s.against?.length ? [h("h3", {}, "反過來想：為什麼可能不漲"), h("ul", { class: "notes" }, s.against.map((text) => h("li", {}, text)))] : null,
    s.drops && dropsView(s.drops),
    h("h3", {}, "之後可能漲跌多少"),
    estimates.length ? [trustLine(first.days, first.trusted, s.accuracy?.[first.days]), rangeGuide(s.accuracy?.[first.days]),
      h("ul", { class: "ahead" }, estimates.map((e) => h("li", {}, h("b", {}, `${HORIZONS[e.days]}後`), range(e, max, true), sure && !sure.find((c) => c.days === e.days)?.guess ? h("span", { class: "chance" }, h("small", {}, "不猜漲跌")) : chance(e)))),
      hits.length ? h("p", { class: "quiet" }, `過去 10 次，落在長條裡的次數：${hits.join("、")}`) : null,
      reasons.length ? why("為什麼這樣估？", h("ul", { class: "reasons" }, reasons.map((r) => {
        const bar = h("i", { class: r.pct >= 0 ? "up" : "down" });
        bar.style.width = `${(Math.abs(r.pct) / top) * 50}%`;
        return h("li", {}, h("span", {}, r.label), h("span", { class: "tug" }, bar), h("span", {}, `往${r.pct >= 0 ? "上" : "下"} ${num(Math.abs(r.pct), 1)}%`));
      }))) : null,
      why("三種估計各準不準", accuracyTable(s.accuracy),
        h("p", {}, record.length ? record.map(([d, r]) => `這檔股票${HORIZONS[d]}的估計，股伴對過 ${r.checked} 次答案，方向對 ${num(r.direction_pct, 0)}%，落在範圍裡 ${num(r.hit_pct, 0)}%。`).join("") : "這檔股票的估計還沒有到期的，到期那天會自動對答案。"))]
      : h("p", { class: "empty" }, "股價紀錄太短，連平常怎麼震盪都看不出來，所以先不估計。"),
    h("h3", {}, "過去漲跌多少"),
    h("ul", { class: "past" }, [["5", "一週"], ["20", "一個月"], ["60", "三個月"], ["250", "一年"]].map(([k, text]) => h("li", {}, h("small", {}, text), move(past[k])))),
    days20 ? h("div", { class: "twenty" }, arrows({ up: past.up_days20, down: past.down_days20, flat: Math.max(0, 20 - days20) }, 20, 1).node,
      h("p", {}, `最近 20 天，漲 ${past.up_days20} 天、跌 ${past.down_days20} 天`)) : null,
    h("ul", { class: "notes" }, past.vs_market20 == null ? null : h("li", {}, `最近一個月${Math.abs(past.vs_market20) < 0.05 ? "和整個股市差不多" : `比整個股市${past.vs_market20 > 0 ? "高" : "低"} ${num(Math.abs(past.vs_market20), 1)}%`}`),
      past.worst_drop_pct == null ? null : h("li", {}, `最慘從最高點跌過 ${num(past.worst_drop_pct, 0)}%`)),
    s.bars?.length > 1 ? [h("h3", {}, "K 線圖"), h("p", { class: "quiet" }, "一根是一天。長方形是開盤（第一筆）到收盤（最後一筆）的價錢，細線是最高和最低。20 天平均價在 60 天平均價下面，代表最近走勢偏弱。"), candles(s.name, s.bars, estimates)] : null,
    more(step));
}

// 把握程度：猜對幾次一定和「每次都猜漲」、最差的一年放在一起，才不會誤以為股伴看得出漲跌
function confidenceView(sure) {
  const tested = (c) => `過去測試，100 次對 ${num(c.right_pct, 0)} 次；每次都猜漲，對 ${num(c.always_up_pct, 0)} 次。`;
  const worst = (c) => (c.worst ? `最差的 ${c.worst.year} 年，猜漲只對 ${num(c.worst.pct, 0)} 次。` : "");
  return [h("h3", {}, "把握程度"),
    h("dl", { class: "facts" }, sure.map((c) => h("div", {}, h("dt", {}, `${HORIZONS[c.days]}後`),
      h("dd", {}, h("b", {}, c.guess ? "有一點把握：漲" : "沒有把握，不猜"), h("small", {}, tested(c), c.guess && worst(c)))))),
    why("這個把握是怎麼來的？", h("p", {}, "測試時 100 次至少對 60 次、不輸給每次都猜漲，而且這次的估計也是漲，才會猜漲。其他時候一律不猜。"),
      h("p", {}, "把握來自 0050 過去長期上漲，不是股伴看得出什麼時候會漲。遇到大跌的年份，一樣會常常猜錯。"))];
}

// 0050 和大盤一定並排：0050 只有近 10 年，單獨看會以為跌很多以後買一定賺
function dropsView({ etf, index }) {
  const sides = [etf, index];
  const after = (d) => (d.times ? [h("b", {}, `${d.times} 次漲 ${d.up} 次`), h("div", {}, `中間值 ${pct(d.median_pct, 0)}`), h("div", {}, `最差 ${pct(d.worst_pct, 0)}`)] : "還沒有紀錄");
  const usual = (d) => (d.up_pct == null ? "還沒有紀錄" : [h("b", {}, `漲 ${d.up_pct}%`), h("div", {}, `中間值 ${pct(d.median_pct, 0)}`)]);
  const table = (days, text) => h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": `大跌以後買，放${text}的結果表格` }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, `放${text}`), h("th", { scope: "col" }, "0050", h("div", {}, `${etf.from} 年起`)), h("th", { scope: "col" }, "大盤", h("div", {}, `${index.from} 年起`)))),
    h("tbody", {}, ["10", "20"].map((drop) => h("tr", {}, h("th", { scope: "row" }, `跌 ${drop}% 後買`), sides.map((x) => h("td", {}, after(x.drops[drop][days]))))),
      h("tr", {}, h("th", { scope: "row" }, "任何一天買"), sides.map((x) => h("td", {}, usual(x.any[days])))))));
  return [h("h3", {}, "大跌以後買，後來怎麼了"),
    etf.now_pct == null ? null : h("p", {}, etf.now_pct > -0.05 ? "現在就在最近一年的最高點。" : `現在比最近一年的最高點低 ${share(-etf.now_pct)}。`),
    table("250", "一年"),
    h("p", {}, h("b", {}, "次數太少，兩邊的結果也不一樣，看不出跌很多以後買比較好。"), "不能只因為跌多了就買。"),
    why("放三個月呢？怎麼算的？", table("60", "三個月"),
      h("p", {}, "「跌 20%」是比最近一年的最高點低 20%。同一次大跌只算一次，隔天收盤買進。中間值是把每次的結果從小排到大，最中間的那一個。「任何一天買」的漲幾 %，是 100 天裡有幾天買了會漲。"),
      h("p", {}, `買進以後還可能先跌一段：跌 20% 後買、放一年，大盤最多曾經再跌 ${share(-index.drops[20][250].deeper_pct)}。`),
      h("p", {}, "0050 有把股利算進去。大盤沒有算股利，資料到 2026 年 12 月為止。買賣費用都還沒扣。"))];
}

export function accuracyTable(accuracy) {
  const rows = Object.entries(HORIZONS).filter(([d]) => accuracy?.[d]?.direction_pct != null);
  if (!rows.length) return h("p", {}, "還沒有測試結果。");
  return h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": "準確度表格" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "看多久以後"), rows.map(([, text]) => h("th", { scope: "col" }, text)))),
    h("tbody", {}, [["direction_pct", "股伴猜對漲跌"], ["always_up_pct", "每次都猜漲，會對"], ["mae_pct", "股伴平均差多少"], ["zero_mae_pct", "每次都猜 0%，會差"], ["hit_pct", "真的落在長條裡"]].map(([key, text]) =>
      h("tr", {}, h("th", { scope: "row" }, text), rows.map(([d]) => h("td", {}, share(accuracy[d][key]))))))));
}

// ------------------------------------------------------------ 第 5 步：把前四步加起來

function decideStep(s, step, symbol, go) {
  const checks = s.checks || [], met = checks.filter((c) => c.ok).length;
  return h("div", {},
    h("ul", { class: "sum4", "aria-label": "前四步的結論" }, s.steps.slice(0, -1).map((x, i) => h("li", {}, h("button", { type: "button", class: "quiet", onclick: () => go(i) }, h("span", {}, SHORT[x.key] || x.title), gradeTag(grade(x, s)))))),
    s.learning_only && h("div", { class: "infobox" }, icon("practice"), h("div", {}, h("b", {}, "先用假錢練習"), h("p", {}, "這套挑股票的方法，過去 10 年沒有贏過只買 0050。"))),
    s.stop || s.suggest || s.max_position_pct ? h("dl", { class: "facts" },
      s.suggest && h("div", {}, h("dt", {}, "買多少"), h("dd", {}, h("b", {}, `${num(s.suggest.shares, 0)} 股`), h("small", {}, `大約 ${yuan(s.suggest.cost)}。${s.suggest.text}`))),
      s.max_position_pct && h("div", {}, h("dt", {}, "最多放多少錢"), h("dd", {}, h("b", {}, `總金額的 ${share(s.max_position_pct)}`), h("small", {}, "總金額是你準備放在股市的錢。跌到停損價賣掉，只賠總金額 1% 左右"))),
      s.stop && h("div", {}, h("dt", {}, "什麼時候賣"), h("dd", {}, h("b", {}, `跌到 ${yuan(s.stop, 2)}`), h("small", {}, `停損價，比現在低 ${share(Math.abs(s.stop_pct))}。讓小賠不要變大賠`)))) : null,
    facts(step),
    checks.length ? [h("h3", {}, `${checks.length} 個條件，達到 ${met} 個`), h("ul", { class: "checks" }, checks.map((c) => h("li", { class: c.ok ? "ok" : "no" },
      h("details", {}, h("summary", {}, icon(c.ok ? "good" : "wrong"), h("b", {}, c.title), h("span", { class: "sr" }, c.ok ? "，達到" : "，還沒達到"), icon("chevron")), h("p", {}, c.detail), h("p", { class: "quiet" }, `${c.why}標準：${c.need}。`)))))] : null,
    more(step),
    s.kind === "index" ? null : [h("div", { class: "buttons" }, h("a", { class: "button", href: `#practice/${symbol}` }, icon("practice"), "用假錢買買看")), realBuy(s, symbol)]);
}

function realBuy(s, symbol) {
  const box = h("section", { class: "real" });
  let opened = false;
  function show() {
    const held = s.held;
    if (held) {
      fill(box, h("h3", {}, icon("bell"), "你用真錢買的這一檔"),
        h("p", {}, `${when(held.day)}用一股 ${yuan(held.price, 2)} 買的。${held.stop ? `跌到 ${yuan(held.stop, 2)}（停損價），股伴會跳出通知提醒你。` : ""}`),
        held.rights && h("p", {}, typeof held.rights === "string" ? held.rights : "買進後有過除權息，算賺賠時要把領到的一起算進去。"),
        action("我已經賣掉了", async () => { const r = await api("/api/sold", { symbol }); s.held = null; show(); return r.text; }, { kind: "quiet", busy: "處理中…" }));
      return;
    }
    const message = messageLine(), button = h("button", { type: "submit", class: "quiet" }, "開始提醒我");
    const input = h("input", { id: "paid", type: "text", inputmode: "decimal", autocomplete: "off" });
    box.replaceChildren(h("details", { class: "why", open: opened, ontoggle: (event) => { opened = event.currentTarget.open; } }, h("summary", {}, "已經在券商用真錢買了？"),
      h("p", {}, "填一股多少錢買的，跌到停損價就通知你。這裡只記錄，不會下單。"), h("form", { class: "inline", novalidate: true, onsubmit: (event) => {
        event.preventDefault();
        const price = digitsOf(input.value);
        if (!(price > 0)) { say(message, "請填你買進的價錢，例如 52.5。", true); input.focus(); return; }
        run(button, message, async () => {
          const r = await api("/api/buy", { symbol, price });
          s.held = r.held || { day: taipeiDay(), price, stop: s.stop };
          show();
          return "記好了";
        }, "記錄中…");
      } }, h("label", { for: "paid" }, "一股多少元買的"), h("div", { class: "field" }, input, button), message)));
  }
  show();
  return box;
}
