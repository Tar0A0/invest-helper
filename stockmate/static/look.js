// 看股票：找一檔，再分 5 步看
import { HORIZONS, action, api, code, dayName, digitsOf, finder, fill, h, memo, messageLine, move, num, part, pct, run, say, share, taipeiDay, when, yuan } from "./ui.js";
import { arrows, candles, estimateText, howToRead, range, rough, widest } from "./charts.js";
import { WARNING, trustLine, unknownLine } from "./today.js";

const goTo = (s) => { location.hash = `#look/${s.symbol}`; };

export async function open(symbol, getLive) {
  return symbol ? stockPage(await api(`/api/stock?symbol=${encodeURIComponent(symbol)}`, undefined, 90000), getLive) : startPage(getLive() || await api("/api/live"));
}

// ------------------------------------------------------------ 找股票、自選股、各行業

function startPage(live) {
  const watch = part((list) => h("section", {}, h("h2", {}, "我的自選股"),
    list.length ? h("ul", { class: "tiles" }, list.map((s) => h("li", {}, h("a", { class: "tile", href: `#look/${s.symbol}` },
      h("b", {}, s.name), h("small", {}, code(s.symbol)), h("span", {}, s.price == null ? "等報價" : yuan(s.price, 2), "，", s.pct == null ? null : move(s.pct)),
      s.warning && h("span", { class: "tag warn" }, WARNING[s.warning.kind || s.warning] || "注意股票")))))
      : h("p", {}, "還沒有。打開一檔股票，按「加入自選」就會出現在這裡，股伴也會每天自動分析它。")));
  const rows = (l) => (l.watchlist || []).map((w) => ({ ...w, price: l.quotes?.[w.symbol]?.price, pct: l.quotes?.[w.symbol]?.pct }));
  return {
    node: h("div", { class: "page look" }, h("h1", { tabindex: "-1", "data-short": "看股票" }, "想看哪一檔股票？"),
      finder("公司名稱或代號", goTo), watch(rows(live)), sectorBrowser()),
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
          h("b", {}, s.name), h("span", { class: "tug" }, bar), move(s.pct, 2), h("small", {}, `${s.up} 家漲，${s.down} 家跌`));
        return h("li", {}, button, line);
      })));
    };
    async function companies(s) {
      const found = await api(`/api/sector?name=${encodeURIComponent(s.name)}&market=${encodeURIComponent(s.market)}`);
      const rows = (items) => h("ul", { class: "tiles" }, items.map((c) => h("li", {}, h("a", { class: "tile", href: `#look/${c.symbol}` }, h("b", {}, c.name), h("small", {}, code(c.symbol)), h("span", {}, yuan(c.close, 2), "，", move(c.pct))))));
      const title = h("h3", { tabindex: "-1" }, `${s.name}裡成交最多的公司`);
      stocks.replaceChildren(title, rows(found.slice(0, 12)), ...(found.length > 12 ? [h("details", {}, h("summary", {}, `看其他 ${found.length - 12} 家`), rows(found.slice(12)))] : []));
      title.focus({ preventScroll: true });
      stocks.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
    const markets = [...new Set(sectors.map((s) => s.market))];
    body.replaceChildren(h("p", { class: "quiet" }, `${when(day)}收盤，漲最多的行業排在最前面。點一個行業，看裡面有哪些公司。`),
      markets.length > 1 ? h("fieldset", { class: "choices" }, h("legend", {}, "哪個市場"), markets.map((m) => h("label", {}, h("input", { type: "radio", name: "market", value: m, checked: m === market, onchange: () => { market = m; show(); } }), h("span", {}, names[m] || m)))) : "",
      stocks, list);
    show();
    more.hidden = true;
    return "";
  }
  return h("section", {}, h("h2", {}, "不知道看哪一檔？從行業找"), h("p", {}, "例如半導體、金融、食品。看看哪些行業在漲、哪些在跌。"), h("div", { class: "action" }, more, message), body);
}

// ------------------------------------------------------------ 一檔股票的 5 步

const SHORT = { what: "公司", earn: "獲利", price: "貴不貴", move: "漲跌", decide: "買不買" };

function stockPage(s, getLive) {
  const { symbol } = s, steps = s.steps, key = `step:${symbol}`;
  let now = Math.min(Number(sessionStorage.getItem(key)) || 0, steps.length - 1), all = Boolean(memo.get("all-steps"));
  const last = s.bars?.at(-1), before = s.bars?.at(-2);
  const price = part((q) => h("p", { class: "price" }, h("b", {}, (q?.price ?? last?.[4]) == null ? "查不到價錢" : yuan(q?.price ?? last[4], 2)), " ",
    h("span", {}, q?.price != null ? [`${dayName(q.day)} `, move(q.pct, 2), q.time ? `（${String(q.time).slice(0, 5)} 的價錢）` : null] : last && before ? [`${dayName(last[0])} `, move((last[4] / before[4] - 1) * 100, 2), "（收盤價）"] : null)));
  const watch = watchButton(s);
  const stage = h("div", { class: "steps" });
  const bodies = { move: moveStep, decide: (x, step) => decideStep(x, step, symbol) };

  const view = steps.map((step, i) => h("section", { class: "sheet step", "aria-labelledby": `step-${step.key}` },
    h("h2", { id: `step-${step.key}`, tabindex: "-1" }, `${i + 1}. ${step.title}`),
    h("p", { class: "lead" }, step.verdict_text),
    (bodies[step.key] || factStep)(s, step),
    i + 1 < steps.length && h("div", { class: "buttons onlystep" }, h("button", { type: "button", onclick: () => go(i + 1) }, `下一步：${steps[i + 1].title}`), i > 0 && h("button", { type: "button", class: "quiet", onclick: () => go(i - 1) }, "上一步"))));
  stage.append(...view);

  const tabs = steps.map((step, i) => h("button", { type: "button", onclick: () => go(i) }, h("b", {}, i + 1), h("span", {}, SHORT[step.key] || step.title)));
  const toggle = h("button", { type: "button", class: "link", onclick: () => { all = !all; memo.set("all-steps", all || null); show(); } });
  function show() {
    stage.classList.toggle("all", all);
    view.forEach((v, i) => { v.hidden = !all && i !== now; });
    tabs.forEach((t, i) => (!all && i === now ? t.setAttribute("aria-current", "step") : t.removeAttribute("aria-current")));
    toggle.textContent = all ? "改成一步一步看" : "一次看完 5 步";
  }
  function go(i) {
    now = i;
    sessionStorage.setItem(key, i);
    show();
    const title = view[i].querySelector("h2");
    title.focus({ preventScroll: true });
    (all ? view[i] : tabs[0].parentNode).scrollIntoView({ block: "start" });
  }
  show();

  const ask = askBox(s);
  return {
    node: h("div", { class: "page stockpage" },
      h("div", {},
        h("div", { class: "who" },
          h("div", {}, h("h1", { tabindex: "-1" }, s.name, h("small", {}, ` ${code(symbol)}`)), price(getLive()?.quotes?.[symbol])),
          h("div", { class: "whoside" }, watch, h("a", { href: "#look" }, "看別檔股票"))),
        s.warning && h("div", { class: "alertbox" }, h("b", {}, s.warning.kind === "punish" ? "處置股票：買賣受到限制" : "注意股票：最近的買賣不太正常"), h("p", {}, s.warning.text), h("p", {}, "證交所或櫃買中心公布的警告。新手先不要買。")),
        s.exdate && h("p", { class: "infobox" }, exdateText(s.exdate)),
        h("nav", { class: "stepper", "aria-label": "5 個步驟" }, tabs), h("p", { class: "toggle" }, toggle), stage),
      ask.node),
    update: (live) => { price(live.quotes?.[symbol]); },
    busy: ask.busy,
    leave: ask.stop,
  };
}

const exdateText = (x) => {
  const gets = [x.cash != null && `每股發 ${num(x.cash)} 元現金`, x.stock_rate && `每 1,000 股多給 ${num(x.stock_rate * 1000, 0)} 股`].filter(Boolean).join("，");
  return `${when(x.day)}是除權息日${gets ? `（${gets}）` : ""}。那天股價會先扣掉發出來的金額，看起來像下跌，不是賠錢。那天或之後才買的人領不到。`;
};

function watchButton(s) {
  const message = messageLine();
  const button = h("button", { type: "button", class: "quiet" });
  const show = () => { button.textContent = s.watched ? "從自選移除" : "加入自選"; };
  button.addEventListener("click", () => run(button, message, async () => {
    await api(s.watched ? "/api/unwatch" : "/api/watch", { symbol: s.symbol });
    s.watched = !s.watched;
    return s.watched ? "加入了，股伴會每天自動分析它。" : "移除了。";
  }, "處理中…").then(show));
  show();
  return h("div", { class: "action" }, button, message);
}

const TONE = { good: ["○", "好的一面"], bad: ["", "要注意"] };
const facts = (step) => (step.facts?.length ? h("dl", { class: "facts" }, step.facts.map((f) => h("div", { class: f.tone },
  h("dt", {}, f.label), h("dd", {}, h("b", {}, f.value), TONE[f.tone] && h("span", { class: `tone ${f.tone}` }, h("i", { "aria-hidden": "true" }, TONE[f.tone][0]), TONE[f.tone][1]), f.note && h("small", {}, f.note))))) : null);
const factStep = (_, step) => h("div", {}, facts(step), step.text && h("p", { class: "prose" }, step.text));

// ------------------------------------------------------------ 第 4 步：漲跌

function moveStep(s, step) {
  const past = s.past || {}, estimates = s.forecast || [], max = widest(estimates);
  const days20 = (past.up_days20 || 0) + (past.down_days20 || 0);
  const periods = [["5", "一週"], ["20", "一個月"], ["60", "三個月"], ["250", "一年"]];
  const first = estimates.find((e) => e.days === 20) || estimates[0];
  const record = Object.entries(s.record || {}).filter(([, r]) => r?.checked);
  const reasons = first?.reasons || [], top = Math.max(0.1, ...reasons.map((r) => Math.abs(r.pct)));
  return h("div", {},
    h("h3", {}, "過去"),
    h("ul", { class: "past" }, periods.map(([k, text]) => h("li", {}, h("span", {}, `最近${text}`), move(past[k])))),
    days20 ? h("div", { class: "twenty" }, arrows({ up: past.up_days20, down: past.down_days20, flat: Math.max(0, 20 - days20) }, 20, 1).node,
      h("p", {}, `最近 20 個交易日，漲 ${past.up_days20} 天，跌 ${past.down_days20} 天。`,
        past.vs_market20 == null ? null : Math.abs(past.vs_market20) < 0.05 ? "和整個股市差不多。" : `最近一個月的漲跌比整個股市${past.vs_market20 > 0 ? "高" : "低"} ${num(Math.abs(past.vs_market20), 1)}%。`,
        past.worst_drop_pct == null ? null : `這些年裡，從最高點往下最多跌過 ${num(past.worst_drop_pct, 0)}%。`)) : null,
    h("h3", {}, "之後可能漲跌多少"),
    estimates.length ? [
      trustLine(first.days, first.trusted, s.accuracy?.[first.days]),
      h("ul", { class: "rows" }, estimates.map((e) => h("li", { class: "stock ahead" }, h("span", { class: "name" }, h("b", {}, `${HORIZONS[e.days]}後`), h("small", {}, e.low == null ? "" : `${rough(e.low)} 到 ${rough(e.high)} 元`)), range(e, max), estimateText(e)))),
      h("p", { class: "quiet" }, howToRead),
      reasons.length ? [h("h3", {}, `${HORIZONS[first.days]}的估計，是哪些原因拉高或拉低的`), h("ul", { class: "reasons" }, reasons.map((r) => {
        const bar = h("i", { class: r.pct >= 0 ? "up" : "down" });
        bar.style.width = `${(Math.abs(r.pct) / top) * 50}%`;
        return h("li", {}, h("span", {}, r.label), h("span", { class: "tug" }, bar), h("span", {}, `往${r.pct >= 0 ? "上" : "下"} ${num(Math.abs(r.pct), 1)}%`));
      }))] : null,
      h("details", {}, h("summary", {}, "三種估計各準不準"), accuracyTable(s.accuracy),
        h("p", {}, record.length ? record.map(([d, r]) => `這檔股票${HORIZONS[d]}的估計，股伴對過 ${r.checked} 次答案，方向對 ${num(r.direction_pct, 0)}%，落在範圍裡 ${num(r.hit_pct, 0)}%。`).join("") : "這檔股票的估計還沒有到期的，到期那天會自動對答案。"))]
      : h("p", { class: "empty" }, "這檔股票的股價紀錄太短，連平常怎麼震盪都還看不出來，所以先不估計。"),
    s.bars?.length > 1 ? [h("h3", {}, "K 線圖"), h("p", {}, "一根是一天。長方形是開盤到收盤的價錢，上下細線是當天最高和最低。"), candles(s.name, s.bars, estimates)] : null,
    step.text && h("p", { class: "prose" }, step.text));
}

export function accuracyTable(accuracy) {
  const rows = Object.entries(HORIZONS).filter(([d]) => accuracy?.[d]?.direction_pct != null);
  if (!rows.length) return h("p", {}, "還沒有測試結果。");
  return h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": "準確度表格" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "看多久以後"), rows.map(([, text]) => h("th", { scope: "col" }, text)))),
    h("tbody", {}, [["direction_pct", "股伴猜對漲跌"], ["always_up_pct", "每次都猜漲，會對"], ["mae_pct", "股伴平均差多少"], ["zero_mae_pct", "每次都猜 0%，會差"], ["hit_pct", "真的落在 8 成範圍裡"]].map(([key, text]) =>
      h("tr", {}, h("th", { scope: "row" }, text), rows.map(([d]) => h("td", {}, share(accuracy[d][key]))))))));
}

// ------------------------------------------------------------ 第 5 步：買不買

function decideStep(s, step, symbol) {
  const checks = s.checks || [], met = checks.filter((c) => c.ok).length;
  return h("div", {}, facts(step),
    s.learning_only && h("p", { class: "infobox" }, h("b", {}, "先用假錢練習。"), "用過去的資料檢驗，這套挑股票的方法沒有贏過只買 0050，所以股伴不建議用真錢照著買。"),
    s.stop || s.suggest || s.max_position_pct ? h("dl", { class: "facts" },
      s.suggest && h("div", {}, h("dt", {}, "買多少"), h("dd", {}, h("b", {}, `${num(s.suggest.shares, 0)} 股，大約 ${yuan(s.suggest.cost)}`), h("small", {}, s.suggest.text))),
      s.max_position_pct && h("div", {}, h("dt", {}, "最多放多少錢"), h("dd", {}, h("b", {}, `買股票總金額的 ${share(s.max_position_pct)}`), h("small", {}, "這樣就算跌到停損價賣掉，也只賠總金額的 1% 左右。"))),
      s.stop && h("div", {}, h("dt", {}, "什麼時候賣"), h("dd", {}, h("b", {}, `跌到 ${yuan(s.stop, 2)}`), h("small", {}, `這叫停損價，比現在低 ${share(Math.abs(s.stop_pct))}。先寫好，跌到就賣，讓小賠不要變大賠。`)))) : null,
    checks.length ? h("details", { class: "checks", open: true }, h("summary", {}, `股伴檢查的 ${checks.length} 件事，達到 ${met} 件`), h("ul", {}, checks.map((c) => h("li", { class: c.ok ? "ok" : "no" },
      h("i", { "aria-hidden": "true" }, c.ok ? "○" : "✕"), h("div", {}, h("b", {}, c.title, h("span", {}, c.ok ? "達到" : "還沒達到")), h("p", {}, c.detail), h("details", {}, h("summary", {}, `「${c.title}」為什麼重要`), h("p", {}, `${c.why}標準：${c.need}。`))))))) : null,
    step.text && h("p", { class: "prose" }, step.text),
    s.kind === "index" ? null : h("div", { class: "buttons" }, h("a", { class: "button", href: `#practice/${symbol}` }, "用假錢買買看")),
    s.kind === "index" ? null : realBuy(s, symbol));
}

function realBuy(s, symbol) {
  const box = h("section", { class: "real" });
  function show() {
    const held = s.held;
    if (held) {
      fill(box, h("h3", {}, "你用真錢買的這一檔"),
        h("p", {}, `${when(held.day)}用一股 ${yuan(held.price, 2)} 買的。${held.stop ? `跌到 ${yuan(held.stop, 2)}（停損價），股伴會跳出通知提醒你。` : ""}`),
        held.rights && h("p", {}, typeof held.rights === "string" ? held.rights : "買進後有過除權息，算賺賠時要把領到的一起算進去。"),
        action("我已經賣掉了", async () => { const r = await api("/api/sold", { symbol }); s.held = null; show(); return r.text; }, { kind: "quiet", busy: "處理中…" }));
      return;
    }
    const message = messageLine(), button = h("button", { type: "submit", class: "quiet" }, "開始提醒我");
    const input = h("input", { id: "paid", type: "text", inputmode: "decimal", autocomplete: "off" });
    box.replaceChildren(h("h3", {}, "已經在券商用真錢買了？"), h("p", {}, "填一股多少錢買的。跌到停損價時，股伴會跳出通知。這裡只記錄，不會真的下單。"),
      h("form", { class: "inline", novalidate: true, onsubmit: (event) => {
        event.preventDefault();
        const price = digitsOf(input.value);
        if (!(price > 0)) { say(message, "請填你買進的價錢，例如 52.5。", true); input.focus(); return; }
        run(button, message, async () => {
          const r = await api("/api/buy", { symbol, price });
          s.held = r.held || { day: taipeiDay(), price, stop: s.stop };
          show();
        }, "記錄中…");
      } }, h("label", { for: "paid" }, "一股多少元買的"), h("div", { class: "field" }, input, button), message));
  }
  show();
  return box;
}

// ------------------------------------------------------------ 問電腦裡的 AI

function askBox(s) {
  let stopper = null, timer = null;
  const message = h("p", { class: "say", role: "status" }), answer = h("div", { class: "prose answer" });
  const input = h("textarea", { id: "question", rows: "2", maxlength: "500", placeholder: "例如：這家公司最大的風險是什麼？" });
  const send = h("button", { type: "submit" }, "問"), stop = h("button", { type: "button", class: "quiet", hidden: true, onclick: () => stopper?.abort() }, "停止");
  const ideas = ["用一句話說這家公司靠什麼賺錢", "現在買，最大的風險是什麼？", "新手看這檔要先注意什麼？"].map((q) => h("button", { type: "button", class: "idea", onclick: () => { input.value = q; ask(); } }, q));

  async function ask() {
    const question = input.value.trim();
    if (!question) { say(message, "先寫下你想問的事。", true); input.focus(); return; }
    if (stopper) return;
    stopper = new AbortController();
    const from = Date.now(), seconds = () => Math.round((Date.now() - from) / 1000);
    const controls = [send, ...ideas];
    controls.forEach((b) => { b.disabled = true; });
    stop.hidden = false;
    const clock = h("span", { "aria-hidden": "true" });
    message.classList.remove("bad");
    message.replaceChildren("AI 正在想。", clock);
    timer = setInterval(() => { clock.textContent = ` 已經 ${seconds()} 秒`; }, 1000);
    const text = h("p", {});
    answer.replaceChildren(h("p", { class: "asked" }, question), text);
    let done = null;
    try {
      const reply = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, symbol: s.symbol }), signal: stopper.signal });
      if (!reply.ok) throw new Error((await reply.json().catch(() => null))?.error || "AI 沒有回答，請再試一次。");
      const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
      let rest = "";
      const take = (line) => {
        if (!line.trim()) return;
        const piece = JSON.parse(line);
        if (piece.error) throw new Error(piece.error);
        if (piece.t) text.append(piece.t);
        if (piece.done) done = piece;
      };
      for (;;) {
        const { value, done: ended } = await reader.read();
        if (ended) break;
        const parts = (rest + value).split("\n");
        rest = parts.pop();
        parts.forEach(take);
      }
      take(rest);
      if (!done) throw new Error("回答到一半斷掉了，請再問一次。");
      const line = unknownLine(done.unknown);
      if (line) answer.append(line);
      say(message, `回答好了，花了 ${seconds()} 秒。AI 可能說錯，重要的事請看上面的數字。`);
      if (input.value.trim() === question) input.value = "";
    } catch (error) {
      if (error.name === "AbortError") say(message, "停下來了。");
      else say(message, error instanceof TypeError ? "連不到股伴。請看看啟動股伴的黑色視窗是不是還開著，再試一次。" : error instanceof SyntaxError ? "回答看不懂，請再問一次。" : error.message, true);
    } finally {
      clearInterval(timer);
      stopper = null;
      stop.hidden = true;
      controls.forEach((b) => { b.disabled = false; });
    }
  }

  input.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); ask(); } });
  const panel = h("div", { class: "askpanel", id: "askpanel" },
    h("p", {}, "回答由你電腦裡的 AI 寫，問題不會傳到網路上。"),
    h("form", { onsubmit: (event) => { event.preventDefault(); ask(); } }, h("label", { for: "question", class: "sr" }, `關於${s.name}的問題`), input, h("div", { class: "buttons" }, send, stop)), message, answer, h("div", { class: "ideas" }, h("p", {}, "不知道問什麼？點一題："), ideas));
  // 電腦上一直開著；手機上收在選單上方，點了才打開
  const node = h("aside", { class: "ask", "aria-label": "問 AI" }, h("h2", {}, "哪裡看不懂？問 AI"),
    h("button", { type: "button", class: "askhead", "aria-expanded": "false", "aria-controls": "askpanel", onclick: (event) => {
      const open = node.classList.toggle("open");
      event.currentTarget.setAttribute("aria-expanded", open);
      if (open) input.focus();
    } }, "哪裡看不懂？問 AI"), panel);
  return { node, busy: () => stopper != null, stop: () => stopper?.abort() };
}
