// 練習：10 萬元假錢，用真的股價下單
import { action, api, code, digitsOf, finder, h, isEtf, messageLine, move, num, part, run, say, when, yuan } from "./ui.js";
import { lines } from "./charts.js";

const START = 100000;

export async function open(arg, getLive) {
  const [symbol, side] = arg.split("/");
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
    h("div", { class: "fake" }, h("div", {}, h("h1", { tabindex: "-1", "data-short": "練習" }, "假錢練習"), h("p", {}, "錢是假的，股價是真的。按錯也不會花到你的錢，放心試。")), account),
    h("div", { class: "desk" }, ...(stock ? [h("div", {}, form), h("div", {}, waiting, holding)] : [h("div", {}, form, holding), h("div", {}, waiting)])), compare, history);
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
  return h("section", { class: "account", "aria-label": "你的假錢帳戶" },
    h("p", { class: "total" }, "假錢總共", h("b", {}, yuan(me.total)), h("span", {}, gain ? [`比一開始的 10 萬元${gain > 0 ? "多" : "少"} ${yuan(Math.abs(gain))}（`, move(me.profit_pct, 2), "）"] : "和一開始的 10 萬元一樣。")),
    me.cash !== me.total && h("p", {}, `還沒用的現金有 ${yuan(me.cash)}，股票現在值 ${yuan(me.total - me.cash)}。`));
}

function waitingView(orders, reload) {
  const waiting = orders.filter((o) => o.status === "waiting"), missed = orders.filter((o) => o.status === "expired").slice(-3);
  const node = h("section", { class: "waiting" }, h("h2", {}, "等著成交的單"),
    waiting.length ? h("ul", { class: "slips" }, waiting.map((o) => h("li", {}, h("p", {}, h("b", {}, sentence(o)), h("br"), `${when(o.day)}會試著成交，當天沒成交就自動取消。`),
      action("取消這張單", async () => { const r = await api("/api/order/cancel", { id: o.id }); await reload(); return r.text || "取消了。"; }, { kind: "quiet", busy: "取消中…" }))))
      : h("p", {}, "目前沒有。"),
    missed.length ? [h("h3", {}, "沒有成交的單"), h("ul", { class: "slips" }, missed.map((o) => h("li", {}, h("p", {}, h("b", {}, sentence(o)), h("br"), `${when(o.day)}：${o.reason || "當天的價格沒有到你定的價錢，所以自動取消，假錢沒有少。"}`))))] : null);
  return node;
}

const sentence = (o) => `${o.side === "buy" ? "買" : "賣"} ${num(o.shares, 0)} 股${o.name}，${o.limit == null ? "用開盤的價錢" : `一股${o.side === "buy" ? "最多" : "最少"} ${yuan(o.limit, 2)}`}`;

function holdingView(positions) {
  return h("section", {}, h("h2", {}, "你用假錢買的股票"),
    positions.length ? h("ul", { class: "slips" }, positions.map((p) => h("li", {},
      h("p", {}, h("a", { href: `#look/${p.symbol}` }, h("b", {}, p.name)), `，${num(p.shares, 0)} 股，現在值 ${yuan(p.value)}，`, move(p.profit_pct), h("br"),
        `平均一股 ${yuan(p.avg, 2)}買的，現在 ${yuan(p.price, 2)}。`, p.stop ? `跌到 ${yuan(p.stop, 2)}（停損價）就該賣。` : null),
      h("p", { class: "links" }, h("a", { href: `#practice/${p.symbol}` }, "再買一些"), h("a", { href: `#practice/${p.symbol}/sell` }, "賣掉")))))
      : h("p", {}, "還沒有。成交以後會出現在這裡。"));
}

// ------------------------------------------------------------ 下單

function chooser(data) {
  const picks = [["0050.TW", "元大台灣50"], ...data.positions.filter((p) => p.symbol !== "0050.TW").map((p) => [p.symbol, p.name])];
  return h("section", { class: "sheet order" }, h("h2", {}, data.trades.some((t) => t.account === "me") ? "要買賣哪一檔？" : "第一次練習，買 1 股 0050 就好"),
    h("p", {}, "0050 一次買進台灣最大的 50 家公司，適合拿來練第一次。"),
    h("p", { class: "buttons" }, picks.slice(0, 4).map(([symbol, name], i) => h("a", { class: i ? "button quiet" : "button", href: `#practice/${symbol}` }, `${name}（${code(symbol)}）`))),
    finder("或是找別檔股票", (s) => { location.hash = `#practice/${s.symbol}`; }));
}

function orderForm(stock, startSide, getData, getLive, reload) {
  const { symbol, name } = stock;
  let price = stock.price, touched = false;
  const message = messageLine(), hint = h("small", { id: "limit-hint" }), sums = h("div", { class: "sums", "aria-live": "polite" }), next = h("p", { class: "next" });
  const shares = h("input", { id: "shares", type: "text", inputmode: "numeric", autocomplete: "off", value: "1", "aria-describedby": "shares-hint", oninput: refresh });
  const limit = h("input", { id: "limit", type: "text", inputmode: "decimal", autocomplete: "off", value: price ?? "", "aria-describedby": "limit-hint", oninput: () => { touched = true; refresh(); } });
  const limitLabel = h("label", { for: "limit" }), sharesHint = h("small", { id: "shares-hint" }), submit = h("button", { type: "submit" });
  const sides = [["buy", "買進"], ["sell", "賣出"]].map(([value, text]) => h("label", {}, h("input", { type: "radio", name: "side", value, checked: value === startSide, onchange: refresh }), h("span", {}, text)));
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
    hint.textContent = `${price == null ? "現在查不到價錢。" : `最近的價錢是 ${yuan(price, 2)}。`}${buying ? "填低一點比較便宜，但可能買不到。" : "填高一點拿得比較多，但可能賣不掉。"}`;
    sharesHint.textContent = buying ? "1 股就能買。1,000 股叫一張。" : `你有 ${num(held(), 0)} 股。`;
    if (wrong) sums.replaceChildren(h("p", {}, wrong));
    else {
      const amount = Math.floor(n * p + 1e-6), fee = Math.max(1, Math.floor(amount * 0.001425 + 1e-6));
      const tax = Math.floor(amount * (isEtf(symbol) ? (code(symbol).endsWith("B") ? 0 : 0.001) : 0.003) + 1e-6);
      const total = buying ? amount + fee : amount - fee - tax, cash = data.accounts.me.cash;
      const rows = buying ? [["股票", amount], ["手續費（付給券商）", fee]] : [["股票", amount], ["手續費（付給券商）", -fee], ["稅（賣的時候才有）", -tax]];
      sums.replaceChildren(h("dl", {}, rows.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, yuan(v).replace("-", "−")))),
        h("div", { class: "sum" }, h("dt", {}, buying ? "最多會用掉假錢" : "最少會拿回假錢"), h("dd", {}, yuan(total)))),
      buying && total > cash ? h("p", { class: "warnline" }, `假錢不夠，你還有 ${yuan(cash)}，大約最多買 ${num(Math.floor(cash / (p * 1.001425)), 0)} 股。`) : buying ? h("p", {}, `買完還剩 ${yuan(cash - total)}。`) : "");
    }
    const state = getLive()?.session?.state;
    next.textContent = state === "open" ? `現在開盤中。價錢合適的話，幾分鐘內就會${buying ? "買到" : "賣掉"}。到下午 1 點半還沒成交，這張單會自動取消。`
      : `現在股市沒開。這張單會等到下一個交易日上午 9 點，價錢合適才會${buying ? "買到" : "賣掉"}。那天沒成交就自動取消。`;
  }

  const form = h("form", { class: "sheet order", novalidate: true, onsubmit: (event) => {
    event.preventDefault();
    const wrong = problem();
    if (wrong) { say(message, wrong, true); (wrong.includes("價錢") ? limit : shares).focus(); return; }
    const order = { symbol, side: side(), shares: digitsOf(shares.value), limit: digitsOf(limit.value) };
    run(submit, message, async () => { const r = await api("/api/order", order); shares.defaultValue = shares.value; limit.defaultValue = limit.value; await reload().catch(() => {}); return r.text || "收到了，等成交。"; }, "送出中…").then(refresh);
  } },
    h("div", { class: "heading" }, h("h2", {}, `${name}（${code(symbol)}）`), h("a", { href: "#practice" }, "換一檔")),
    h("fieldset", { class: "choices" }, h("legend", {}, "要買還是賣"), sides),
    h("div", { class: "field-row" },
      h("div", { class: "field" }, h("label", { for: "shares" }, "幾股"), shares, sharesHint),
      h("div", { class: "field" }, limitLabel, limit, hint)),
    sums, h("div", { class: "action" }, submit, message), h("h3", {}, "按下去之後"), next);
  form.refresh = refresh;
  refresh();
  return form;
}

// ------------------------------------------------------------ 比較與紀錄

const SERIES = [{ key: "me", name: "我", short: "我", index: 1 }, { key: "demo", name: "AI 示範帳戶", short: "AI 示範", index: 2 }, { key: "etf", name: "只買 0050", short: "只買 0050", index: 3 }];

function compareView(accounts, curve) {
  return h("section", { class: "sheet" }, h("h2", {}, ["和 AI、和只買 0050 比，", "誰賺得多"].map((t) => h("span", { class: "phrase" }, t))),
    h("p", {}, "三個帳戶都從 10 萬元假錢開始，手續費和稅都算進去。"),
    h("ul", { class: "accounts" }, SERIES.map((s) => { const a = accounts[s.key]; return a && h("li", {}, h("i", { class: `key ${s.key}` }), h("span", {}, s.name), h("b", {}, yuan(a.total)), move(a.profit_pct, 2)); })),
    curve?.length > 1 ? lines("三個帳戶賺賠幾 %", curve, SERIES, false) : h("p", { class: "empty" }, "再過一個交易日，這裡會畫出三條線讓你比較。"));
}

function historyView(trades) {
  const newest = [...trades].sort((a, b) => b.day.localeCompare(a.day)), mine = newest.filter((t) => t.account === "me"), demo = newest.filter((t) => t.account === "demo");
  const list = (rows) => h("ul", { class: "ledger" }, rows.map((t) => h("li", {},
    h("p", { class: "day" }, when(t.day)),
    h("div", {}, h("p", {}, h("b", {}, `${t.side === "buy" ? "買進" : "賣出"} ${num(t.shares, 0)} 股${t.name}，一股 ${yuan(t.price, 2)}`)),
      h("p", { class: "quiet" }, `股票 ${yuan(t.price * t.shares)}，手續費 ${yuan(t.fee)}${t.tax ? `，稅 ${yuan(t.tax)}` : ""}${t.reason ? `。${t.reason}` : ""}`),
      t.review && h("ul", { class: "review" }, (t.review.good || []).map((x) => h("li", { class: "good" }, h("b", {}, "做得好"), x)), (t.review.risk || []).map((x) => h("li", { class: "risk" }, h("b", {}, "要小心"), x)))))));
  const long = (rows, label) => [list(rows.slice(0, 5)), rows.length > 5 ? h("details", {}, h("summary", {}, `${label}更早的 ${rows.length - 5} 筆`), list(rows.slice(5))) : null];
  return h("section", { class: "sheet" }, h("h2", {}, "每一筆買賣的講評"),
    mine.length ? long(mine, "我") : h("p", { class: "empty" }, "你還沒有成交過。成交以後，股伴會說這一筆哪裡做得好、哪裡要小心。"),
    demo.length ? h("details", {}, h("summary", {}, `看 AI 示範帳戶的 ${demo.length} 筆買賣和原因`), list(demo)) : null);
}
