// 問股伴：點一題，股伴用自己的資料馬上回答；看不懂的問題才交給電腦裡的 AI。每一頁都能用。
import { api, code, h, say } from "./ui.js";
import { icon } from "./icons.js";
import { unknownLine } from "./today.js";

const panel = document.getElementById("ask"), opener = document.getElementById("ask-open");
// 沒有打開股票時，問題裡的股票固定是 0050
const FIFTY = "0050.TW", COMPARE = { id: "compare", symbol: FIFTY, other: "0056.TW" };
const ABOUT_STOCK = [
  ["先看懂它", [["price", "現在多少錢？"], ["signals", "技術指標怎麼看？"], ["risk", "最大的風險是什麼？"]]],
  ["想買的話", [["can_buy", "現在可以買嗎？"], ["buy_price", "什麼價位買比較好？"]]],
];
const GENERAL = [
  ["看現在", [{ id: "can_buy", symbol: FIFTY, text: "0050 現在可以買嗎？" }, { id: "hot", text: "今天哪些產業最強？" }, { ...COMPARE, text: "比較 0050 和 0056" }]],
  ["先學會", [{ id: "etf_what", text: "ETF 和股票差在哪裡？" }, { id: "stop_loss", text: "什麼是停損？" }, { id: "dropped", text: "股票跌了怎麼辦？" }]],
];
const LOST = "連不到股伴。請看看啟動股伴的黑色視窗是不是還開著，再試一次。";

let stock = null, back = null, turn = 0;
let quick = null;   // 正在查的那一題 { entry, symbol }
let stopper = null; // 正在回答的 AI

const busy = () => Boolean(quick || stopper);
// 正在回答，或打開著看答案時，程式改版也先不要重新整理
export const asking = () => busy() || (!panel.hidden && log.childElementCount > 0);

const heard = h("p", { class: "sr", role: "status" }), message = h("p", { class: "say", role: "status" });
const title = h("h2", { tabindex: "-1" }, icon("ask"), "問股伴"), about = h("p", { class: "about" });
const log = h("div", { class: "log-ask" }), groups = h("div", { class: "groups" });
const starters = h("details", { class: "starters", open: true }, h("summary", {}, "問別的問題", icon("chevron")), groups);
const body = h("div", { class: "askbody" }, about, log, starters);
const clear = h("button", { type: "button", class: "link", hidden: true, onclick: forget }, "清除對話");
const input = h("textarea", { id: "question", rows: "1", maxlength: "500", placeholder: "也可以自己寫問題" });
const send = h("button", { type: "submit" }, "問"), stop = h("button", { type: "button", class: "quiet", hidden: true, onclick: halt }, "停止");
panel.append(
  h("div", { class: "askhead" }, title, clear, h("button", { type: "button", class: "iconbutton", "aria-label": "關閉", onclick: close }, icon("close")),
    h("p", {}, "答案來自這台電腦裡的股伴資料，不是投資建議。")),
  body, heard,
  h("form", { onsubmit: (event) => { event.preventDefault(); typed(); } }, message, h("label", { for: "question", class: "sr" }, "你的問題"), h("div", { class: "askline" }, input, send, stop)));

// ------------------------------------------------------------ 打開、關閉、換股票

export function setStock(next) {
  const changed = stock?.symbol !== next?.symbol;
  if (changed && quick?.symbol && quick.symbol === stock?.symbol) {
    drop();
    say(message, "你換了一頁，剛剛那一題先不回答。");
  }
  stock = next;
  about.textContent = stock ? `正在看：${stock.name}（${code(stock.symbol)}）` : "";
  if (changed || !groups.childElementCount) { draw(); starters.open = true; }
}

function draw() {
  const list = !stock ? GENERAL : ABOUT_STOCK.map(([name, items], i) => [name, [
    ...items.map(([id, text]) => ({ id, text, symbol: stock.symbol })),
    ...(i === 1 && stock.symbol === FIFTY ? [{ ...COMPARE, text: "和 0056 差在哪裡？" }] : []),
  ]]);
  groups.replaceChildren(...list.map(([name, items]) => h("section", {}, h("h3", {}, name), choicesOf(items))));
  refresh();
}
const choicesOf = (items) => h("div", { class: "ideas" }, items.map((item) => h("button", { type: "button", class: "idea", onclick: () => answer(item, item.text) }, item.text)));

// 回答時鎖住所有會再送一題的按鈕
function refresh() {
  panel.querySelectorAll(".idea, .again, [type=submit]").forEach((button) => { button.disabled = busy(); });
  stop.hidden = !busy();
  send.hidden = busy();
  clear.hidden = !log.childElementCount;
  starters.classList.toggle("first", !log.childElementCount);
}

export function openAsk() {
  back = document.activeElement;
  panel.hidden = false;
  opener.setAttribute("aria-expanded", "true");
  title.focus({ preventScroll: true });
}
function close() {
  panel.hidden = true;
  opener.setAttribute("aria-expanded", "false");
  (back?.isConnected ? back : opener).focus({ preventScroll: true });
}
opener.prepend(icon("ask"));
opener.addEventListener("click", () => (panel.hidden ? openAsk() : close()));
panel.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
input.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); typed(); } });
input.addEventListener("input", () => say(message, ""));

// 不等這一題了：晚到的答案會因為 turn 不同而丟掉
function drop() {
  turn += 1;
  quick?.entry.remove();
  quick = null;
  if (!log.childElementCount) starters.open = true;
  refresh();
}
function halt() {
  if (stopper) { stopper.abort(); return; }
  drop();
  say(message, "停下來了。");
  title.focus({ preventScroll: true });
}
function forget() {
  stopper?.abort();
  log.replaceChildren();
  drop();
  say(message, "");
  heard.textContent = "對話清除了";
  body.scrollTop = 0;
  title.focus({ preventScroll: true });
}

// ------------------------------------------------------------ 股伴自己的答案

function typed() {
  const question = input.value.trim();
  if (busy()) return;
  if (!question) { say(message, "先寫下你想問的事。", true); input.focus(); return; }
  answer({ question, symbol: stock?.symbol }, question);
}

// 問題底下標出是哪一檔；問題裡已經寫了代號就不重複
const tagOf = (symbol, text) => (symbol && !text.includes(code(symbol)) ? h("small", {}, symbol === stock?.symbol ? `${stock.name} ${code(symbol)}` : code(symbol)) : "");
const toStart = (node) => body.scrollTo({ top: body.scrollTop + node.getBoundingClientRect().top - body.getBoundingClientRect().top, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });

async function answer({ id, question, symbol, other }, text) {
  if (busy()) return;
  const mine = ++turn, tag = h("span", {}, tagOf(symbol, text));
  const asked = h("h3", { class: "asked", tabindex: "-1" }, h("span", {}, text), tag), result = h("div", { class: "reply" }, h("p", { class: "about" }, "正在查資料…"));
  const entry = h("article", {}, asked, result);
  quick = { entry, symbol };
  say(message, "");
  heard.textContent = "正在查資料";
  log.append(entry);
  starters.open = false;
  refresh();
  toStart(entry);
  asked.focus({ preventScroll: true });
  const slow = setTimeout(() => { result.firstChild.textContent = "還在查。第一次看一檔股票要先下載股價，會久一點。"; }, 4000);
  try {
    const data = await api("/api/quick", { id, question, symbol, other }, 90000);
    if (mine !== turn) return;
    if (data.symbol) tag.replaceChildren(tagOf(data.symbol, text));
    result.replaceChildren(...view(data, question, symbol));
    log.querySelectorAll(".followups").forEach((old) => { if (!entry.contains(old)) old.remove(); });
    if (question && input.value.trim() === question) input.value = "";
    heard.textContent = `回答好了。${data.lead}`;
  } catch (error) {
    if (mine !== turn) return;
    result.replaceChildren(h("p", { class: "say bad" }, error.message),
      h("button", { type: "button", class: "quiet small again", onclick: () => { entry.remove(); answer({ id, question, symbol, other }, text); } }, "再試一次"));
    heard.textContent = error.message;
  } finally {
    clearTimeout(slow);
    if (mine === turn) { quick = null; refresh(); toStart(entry); }
  }
}

// 先給結論和兩個重點，其他收起來，新手才不用捲很久
function view(data, question, symbol) {
  return [
    question && data.id && data.title && data.title !== question && h("p", { class: "about" }, data.title),
    h("p", { class: "lead" }, data.lead),
    data.facts?.length > 0 && factsOf(data.facts.slice(0, 2)),
    (data.table || data.facts?.length > 2) && h("details", { class: "why" }, h("summary", {}, "看更多數字和原因"), data.table && table(data.table), data.facts.length > 2 && factsOf(data.facts.slice(2))),
    data.warn && h("p", { class: "warnline" }, icon("care"), h("span", {}, data.warn)),
    data.source && h("p", { class: "source" }, data.source),
    data.id == null && question && handOver(question, data.symbol ?? symbol),
    data.next?.length > 0 && h("div", { class: "followups" }, h("h4", {}, data.id == null ? "這些我可以馬上回答" : "接著問"), choicesOf(data.next)),
  ].filter(Boolean);
}

const factsOf = (facts) => h("dl", { class: "facts" }, facts.map((f) => h("div", { class: f.tone },
  h("dt", {}, f.tone === "good" || f.tone === "bad" ? icon(f.tone === "good" ? "good" : "care") : null, f.label), h("dd", {}, h("b", {}, f.value), f.note && h("small", {}, f.note)))));

// 三欄以內用表格（字會換行，不會跑出畫面）；更多欄就一列變一塊
function table({ head, rows }) {
  if (head.length <= 3) return h("table", {}, h("thead", {}, h("tr", {}, head.map((t) => h("th", { scope: "col" }, t)))),
    h("tbody", {}, rows.map(([first, ...rest]) => h("tr", {}, h("th", { scope: "row" }, first), rest.map((t) => h("td", {}, t))))));
  return h("ul", { class: "blocks" }, rows.map(([first, ...rest]) => h("li", {}, h("b", {}, first), h("dl", {}, rest.map((t, i) => h("div", {}, h("dt", {}, head[i + 1]), h("dd", {}, t)))))));
}

// ------------------------------------------------------------ 電腦裡的 AI

function handOver(question, symbol) {
  const box = h("div", { class: "byai" });
  const button = h("button", { type: "button", class: "quiet again", onclick: () => askAi(question, symbol, box, button) }, icon("bot"), "交給電腦裡的 AI");
  box.append(button, h("p", { class: "source" }, "AI 會多想一下，可能說錯。問題不會上網。"));
  return box;
}

async function askAi(question, symbol, box, button) {
  if (busy()) return;
  const mine = (stopper = new AbortController()), from = Date.now(), seconds = () => Math.round((Date.now() - from) / 1000);
  const clock = h("span", { "aria-hidden": "true" }), state = h("p", { class: "say about" }, "AI 正在想。", clock), text = h("p", { class: "prose" });
  const timer = setInterval(() => { clock.textContent = ` 已經 ${seconds()} 秒`; }, 1000);
  box.replaceChildren(h("h4", { tabindex: "-1" }, icon("bot"), "電腦裡的 AI 說（可能說錯）"), text, state);
  say(message, "");
  heard.textContent = "AI 正在想";
  refresh();
  toStart(box);
  box.firstChild.focus({ preventScroll: true });
  const finish = (words, bad = false) => { say(state, words, bad); heard.textContent = words; };
  const retry = () => { button.lastChild.textContent = "再問一次 AI"; box.append(button); };
  let done = null;
  try {
    const reply = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(symbol ? { question, symbol } : { question }), signal: mine.signal });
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
    if (line) state.before(line);
    finish(`回答好了，花了 ${seconds()} 秒`);
  } catch (error) {
    if (error.name === "AbortError") { finish("停下來了。"); if (box.contains(document.activeElement) || document.activeElement === stop) box.firstChild.focus({ preventScroll: true }); }
    else finish(error instanceof TypeError ? LOST : error instanceof SyntaxError ? "回答看不懂，請再問一次。" : error.message, true);
    retry();
  } finally {
    clearInterval(timer);
    if (stopper === mine) stopper = null;
    refresh();
  }
}

setStock(null);
