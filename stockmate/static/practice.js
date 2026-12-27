// 練習：10 萬元假錢，用真的股價下單
import { action, api, choices, code, counter, digitsOf, finder, h, isEtf, messageLine, move, num, part, run, say, when, why, yuan } from "./ui.js";
import { art, icon } from "./icons.js";
import { lines } from "./charts.js";
import * as game from "./game.js";

const START = 100000;

export async function open(arg, getLive) {
  const [symbol, side] = arg.split("/");
  if (symbol === "game") return game.open(side);
  const [first, stock] = await Promise.all([api("/api/practice"), symbol ? lookup(symbol, getLive()) : null]);
  let data = first;
  const parts = { account: part(accountView), waiting: part((orders) => waitingView(orders, reload)), holding: part(holdingView), compare: part(compareView), history: part(historyView) };
  const form = stock ? orderForm(stock, side === "sell" ? "sell" : "buy", () => data, getLive, reload) : chooser(first);
  const draw = () => [parts.account(data.accounts.me), parts.waiting(data.orders), parts.holding(data.positions), parts.compare(data.accounts, data.curve), parts.history(data.trades)];

  async function reload() {
    data = await api("/api/practice");
    draw();
    form.refresh?.();
  }

  const [account, waiting, holding, compare, history] = draw();
  const root = h("div", { class: "page practice" },
    h("p", { class: "fakebar" }, h("span", { class: "tag fake" }, icon("practice"), "假錢"), "錢是假的，股價是真的，放心按"),
    !symbol && game.invite(),
    h("div", { class: "purse" }, h("h1", { tabindex: "-1", "data-short": "練習" }, symbol ? "練習買賣" : "用今天的股價練習"), account),
    h("div", { class: "row" }, h("div", { class: "side" }, form, history), h("div", { class: "side" }, waiting, holding, compare)));
  return {
    node: root,
    async update(live, changed) {
      if (changed || (live.session?.state === "open" && data.orders.some((o) => o.status === "waiting"))) await reload().catch(() => {});
      form.refresh?.();
    },
  };
}

async function lookup(symbol, live) {
  const quote = live?.quotes?.[symbol];
  if (quote?.price != null && quote.name) return { symbol, name: quote.name, price: quote.price };
  const stock = await api(`/api/stock?symbol=${encodeURIComponent(symbol)}`, undefined, 90000);
  return { symbol, name: stock.name, price: stock.bars?.at(-1)?.[4] ?? null, kind: stock.kind };
}

// ------------------------------------------------------------ 我的帳戶

function accountView(me) {
  const gain = me.total - START;
  return h("dl", { class: "account", "aria-label": "你的假錢帳戶" },
    h("div", { class: "total" }, h("dt", {}, "假錢總共"), h("dd", {}, yuan(me.total))),
    h("div", {}, h("dt", {}, "賺賠"), h("dd", {}, gain ? [`${gain > 0 ? "+" : "−"}${yuan(Math.abs(gain))} `, move(me.profit_pct, 2)] : "還沒有")),
    h("div", {}, h("dt", {}, "現金"), h("dd", {}, yuan(me.cash))), h("div", {}, h("dt", {}, "股票"), h("dd", {}, yuan(me.total - me.cash))));
}

function waitingView(orders, reload) {
  const waiting = orders.filter((o) => o.status === "waiting"), missed = orders.filter((o) => o.status === "expired").slice(0, 3);
  return h("section", { class: "waiting" }, h("h2", {}, "等著成交"),
    waiting.length ? h("ul", { class: "slips" }, waiting.map((o) => h("li", {}, h("p", {}, h("b", {}, sentence(o))), h("p", { class: "quiet" }, icon("clock"), `單子排好了${o.side === "buy" ? "，還沒扣錢" : ""}。${when(o.day)}開盤後自動試著${o.side === "buy" ? "買" : "賣"}，沒成交就取消`),
      action("取消這張單", async () => { const r = await api("/api/order/cancel", { id: o.id }); await reload(); return r.text || "取消了"; }, { kind: "quiet small", busy: "取消中…" }))))
      : h("p", { class: "empty" }, "目前沒有。"),
    missed.length ? why(`沒有成交的 ${missed.length} 張單`, h("ul", { class: "slips" }, missed.map((o) => h("li", {}, h("p", {}, h("b", {}, sentence(o))), h("p", {}, `${when(o.day)}：${o.reason || "當天的價格沒有到你定的價錢，所以自動取消，假錢沒有少。"}`))))) : null);
}

const sentence = (o) => `${o.side === "buy" ? "買" : "賣"} ${num(o.shares, 0)} 股${o.name}，${o.limit == null ? "用開盤的價錢" : `一股${o.side === "buy" ? "最多" : "最少"} ${yuan(o.limit, 2)}`}`;

function holdingView(positions) {
  return h("section", { class: "holding", hidden: !positions.length }, h("h2", {}, "用假錢買的股票"),
    positions.length ? h("ul", { class: "slips" }, positions.map((p) => h("li", {},
      h("p", { class: "two" }, h("a", { href: `#look/${p.symbol}` }, p.name), h("b", {}, yuan(p.value))),
      h("p", { class: "two quiet" }, h("span", {}, `${num(p.shares, 0)} 股，一股 ${num(p.avg, 2)} 買`), move(p.profit_pct)),
      p.stop ? h("p", { class: "quiet" }, icon("bell"), `跌到 ${yuan(p.stop, 2)}就賣（停損價）`) : null,
      h("p", { class: "links" }, h("a", { href: `#practice/${p.symbol}` }, "再買"), h("a", { href: `#practice/${p.symbol}/sell` }, "賣掉")))))
      : h("p", { class: "empty" }, "成交以後會出現在這裡。"));
}

// ------------------------------------------------------------ 下單

function chooser(data) {
  const picks = [["0050.TW", "元大台灣50"], ...data.positions.filter((p) => p.symbol !== "0050.TW").map((p) => [p.symbol, p.name])];
  const fresh = !data.trades.some((t) => t.account === "me");
  return h("section", { class: "card order" }, fresh && art("bill"), h("h2", {}, fresh ? "第一次練習，買 1 股 0050 就好" : "要買賣哪一檔？"),
    fresh && h("p", {}, "0050 一次買進台灣最大的 50 家公司。"),
    fresh ? h("a", { class: "button", href: "#practice/0050.TW" }, "買 0050 練習看看") : h("div", { class: "picks" }, picks.slice(0, 4).map(([symbol, name]) => h("a", { class: "pick", href: `#practice/${symbol}` }, h("b", {}, name), h("small", {}, code(symbol))))),
    finder("或是找別檔股票", (s) => { location.hash = `#practice/${s.symbol}`; }));
}

// 股價規定一格一格跳，＋和 − 一次動一格
function tick(symbol, price) {
  if (isEtf(symbol)) return price < 50 ? 0.01 : 0.05;
  return price < 10 ? 0.01 : price < 50 ? 0.05 : price < 100 ? 0.1 : price < 500 ? 0.5 : price < 1000 ? 1 : 5;
}
const nextPrice = (symbol, price, way) => { const step = tick(symbol, way < 0 ? price - 1e-6 : price); return Math.max(step, Number((Math.round(price / step + way) * step).toFixed(2))); };

function orderForm(stock, startSide, getData, getLive, reload) {
  const { symbol, name } = stock;
  let price = stock.price, touched = false;
  const message = messageLine(), hint = h("small", { id: "limit-hint" }), sums = h("div", { class: "sums", "aria-live": "polite" }), next = h("ol", { class: "next", "aria-label": "按下去之後" }), quick = h("div", { class: "chips" });
  const shares = h("input", { id: "shares", type: "text", inputmode: "numeric", autocomplete: "off", value: "1", "aria-describedby": "shares-hint", oninput: refresh });
  const limit = h("input", { id: "limit", type: "text", inputmode: "decimal", autocomplete: "off", value: price ?? "", "aria-describedby": "limit-hint", oninput: () => { touched = true; refresh(); } });
  const limitLabel = h("label", { for: "limit" }), sharesHint = h("small", { id: "shares-hint" }), submit = h("button", { type: "submit" });
  const set = (n) => { shares.value = n; refresh(); };
  const side = () => form.elements.side.value;
  const held = () => getData().positions.find((p) => p.symbol === symbol)?.shares || 0;

  function problem() {
    const n = digitsOf(shares.value), p = digitsOf(limit.value), have = held();
    if (side() === "sell" && !have) return `你的假錢帳戶裡沒有${name}，要先買進才能賣。`;
    if (!Number.isInteger(n) || n < 1) return "股數要填 1 以上的整數。";
    if (!(p > 0)) return "價錢要填大於 0 的數字。";
    if (side() === "sell" && n > have) return `你只有 ${num(have, 0)} 股，不能賣 ${num(n, 0)} 股。`;
    return "";
  }

  function refresh() {
    const buying = side() === "buy", now = getLive()?.quotes?.[symbol]?.price, data = getData();
    if (now != null && now !== price) {
      price = now;
      if (!touched && document.activeElement !== limit) limit.value = limit.defaultValue = now;
    }
    const n = digitsOf(shares.value), p = digitsOf(limit.value), wrong = problem();
    submit.textContent = submit.disabled ? submit.textContent : buying ? "送出假錢買單" : "送出假錢賣單";
    limitLabel.textContent = buying ? "一股最多願意付多少元" : "一股最少要拿到多少元";
    hint.textContent = `${price == null ? "現在查不到價錢" : `最近 ${yuan(price, 2)}`}。${buying ? "填低一點較便宜，但可能買不到" : "填高一點拿較多，但可能賣不掉"}`;
    sharesHint.textContent = buying ? "1 股就能買，1,000 股叫一張" : `你有 ${num(held(), 0)} 股`;
    const have = held(), at = p > 0 ? p : price;
    const options = buying ? [[1, "1 股"], [10, "10 股"], ...[1000, 5000].map((money) => [at ? Math.floor(money / at) : 0, `花 ${num(money, 0)} 元`])] : [[1, "1 股"], [Math.floor(have / 2), "一半"], [have, "全部"]];
    const usable = options.filter(([k]) => k >= 1 && (buying || k <= have)), names = usable.map(String).join("|");
    if (quick.dataset.names !== names) { quick.dataset.names = names; quick.replaceChildren(...usable.map(([k, text]) => h("button", { type: "button", class: "chip", onclick: () => set(k) }, text))); }
    if (wrong) sums.replaceChildren(h("p", { class: "warnline" }, wrong));
    else {
      const amount = Math.floor(n * p + 1e-6), fee = Math.max(1, Math.floor(amount * 0.001425 + 1e-6));
      const tax = Math.floor(amount * (isEtf(symbol) ? (code(symbol).endsWith("B") ? 0 : 0.001) : 0.003) + 1e-6);
      const total = buying ? amount + fee : amount - fee - tax, cash = data.accounts.me.cash;
      const rows = buying ? [["股票", amount], ["手續費", fee]] : [["股票", amount], ["手續費", -fee], ["稅（賣的時候才有）", -tax]];
      sums.replaceChildren(h("dl", {}, rows.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, yuan(v).replace("-", "−")))),
        h("div", { class: "sum" }, h("dt", {}, buying ? "最多用掉假錢" : "最少拿回假錢"), h("dd", {}, yuan(total)))),
      buying && total > cash ? h("p", { class: "warnline" }, `假錢不夠，你還有 ${yuan(cash)}，大約最多買 ${num(Math.floor(cash / (p * 1.001425)), 0)} 股。`) : buying ? h("p", {}, `買完還剩 ${yuan(cash - total)}`) : "");
    }
    const state = getLive()?.session?.state;
    const words = [state === "open" ? "現在開盤中，馬上排隊" : "等下一個交易日上午 9 點", `價錢合適就${buying ? "買到" : "賣掉"}`, "下午 1 點半還沒成交，自動取消"];
    if (next.textContent !== words.join("")) next.replaceChildren(...words.map((w) => h("li", {}, w)));
  }

  const form = h("form", { class: "card order", novalidate: true, onsubmit: (event) => {
    event.preventDefault();
    const wrong = problem();
    if (wrong) { say(message, wrong, true); (wrong.includes("價錢") ? limit : shares).focus(); return; }
    const order = { symbol, side: side(), shares: digitsOf(shares.value), limit: digitsOf(limit.value) };
    run(submit, message, async () => { const r = await api("/api/order", order); shares.defaultValue = shares.value; limit.defaultValue = limit.value; await reload().catch(() => {}); return r.text || "收到了，等成交"; }, "送出中…").then(refresh);
  } },
    h("div", { class: "heading" }, h("h2", {}, `${name}（${code(symbol)}）`), h("a", { href: "#practice" }, "換一檔")),
    choices("要買還是賣", "side", [["buy", "買進"], ["sell", "賣出"]], startSide, () => refresh(), "bare full"),
    h("div", { class: "field-row" },
      h("div", { class: "field" }, h("label", { for: "shares" }, "幾股"), counter(shares, "股數", (n, way) => Math.max(1, Math.floor(n) + way)), quick, sharesHint),
      h("div", { class: "field" }, limitLabel, counter(limit, "價錢", (p, way) => nextPrice(symbol, p || price || 1, way)), hint)),
    sums, h("div", { class: "action wide" }, submit, message), next);
  form.refresh = refresh;
  refresh();
  return form;
}

// ------------------------------------------------------------ 比較與紀錄

const SERIES = [{ key: "me", name: "我", short: "我", index: 1 }, { key: "demo", name: "AI 示範帳戶", short: "AI 示範", index: 2 }, { key: "etf", name: "只買 0050", short: "只買 0050", index: 3 }];

function compareView(accounts, curve) {
  return h("section", { class: "compare" }, h("h2", {}, "誰賺得多？"),
    h("ul", { class: "accounts" }, SERIES.map((s) => { const a = accounts[s.key]; return a && h("li", {}, h("i", { class: `key ${s.key}` }), h("span", {}, s.name), h("b", {}, yuan(a.total)), move(a.profit_pct, 2)); })),
    curve?.length > 1 ? lines("三個帳戶賺賠幾 %", curve, SERIES, false) : h("p", { class: "empty" }, "再過一個交易日，這裡會畫出三條線。"), h("p", { class: "quiet" }, "都從 10 萬元假錢開始，費用和稅都算"));
}

function historyView(trades) {
  const newest = [...trades].sort((a, b) => b.day.localeCompare(a.day)), mine = newest.filter((t) => t.account === "me"), demo = newest.filter((t) => t.account === "demo");
  const review = (r) => h("ul", { class: "review" }, (r.good || []).map((x) => h("li", { class: "good" }, icon("good"), h("span", {}, h("b", {}, "做得好 "), x))), (r.risk || []).map((x) => h("li", { class: "risk" }, icon("care"), h("span", {}, h("b", {}, "要小心 "), x))));
  // 最新一筆直接看講評，舊的收起來
  const folded = (t) => h("details", { class: "why", "data-key": `review ${t.id ?? `${t.day}${t.symbol}${t.side}`}` }, h("summary", {}, [["做得好", t.review.good], ["要小心", t.review.risk]].filter(([, x]) => x?.length).map(([k, x]) => `${k} ${x.length}`).join("，") || "講評"), review(t.review));
  const list = (rows, open = -1) => h("ul", { class: "ledger" }, rows.map((t, i) => h("li", {},
    h("p", { class: "two" }, h("b", {}, `${t.side === "buy" ? "買" : "賣"} ${num(t.shares, 0)} 股${t.name}`), h("span", {}, `一股 ${num(t.price, 2)}`)),
    h("p", { class: "quiet" }, `${when(t.day)}，手續費 ${yuan(t.fee)}${t.tax ? `，稅 ${yuan(t.tax)}` : ""}${t.reason ? `。${t.reason}` : ""}`),
    t.review && (i === open ? review(t.review) : folded(t)))));
  const long = (rows, label) => [list(rows.slice(0, 3), 0), rows.length > 3 ? why(`${label}更早的 ${rows.length - 3} 筆`, list(rows.slice(3))) : null];
  return h("section", { class: "history", hidden: !newest.length }, h("h2", {}, "買賣講評"),
    mine.length ? long(mine, "我") : h("p", { class: "empty" }, "成交以後，股伴會說這一筆哪裡做得好、哪裡要小心。"),
    demo.length ? why(`AI 示範帳戶的 ${demo.length} 筆買賣和原因`, list(demo)) : null);
}
