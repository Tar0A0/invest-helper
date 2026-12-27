// 問電腦裡的 AI：右上角的按鈕打開，每一頁都能用。換頁時回答不會中斷。
import { code, h, say } from "./ui.js";
import { icon } from "./icons.js";
import { unknownLine } from "./today.js";

const panel = document.getElementById("ask"), opener = document.getElementById("ask-open");
const IDEAS = { stock: ["用一句話說這是什麼、靠什麼賺錢", "現在買，最大的風險是什麼？", "新手看這檔要先注意什麼？"], other: ["ETF 和股票差在哪裡？", "什麼是停損？", "股票跌了，我該怎麼辦？"] };
let stopper = null, stock = null, back = null;

export const asking = () => stopper != null;

const message = h("p", { class: "say", role: "status" }), answer = h("div", { class: "answer prose" }), about = h("p", { class: "about" });
const input = h("textarea", { id: "question", rows: "2", maxlength: "500", placeholder: "寫下你看不懂的地方" });
const send = h("button", { type: "submit" }, "問"), stop = h("button", { type: "button", class: "quiet", hidden: true, onclick: () => stopper?.abort() }, "停止");
const ideas = h("div", { class: "ideas" });
panel.append(
  h("div", { class: "askhead" }, h("h2", {}, icon("bot"), "問 AI"), h("button", { type: "button", class: "iconbutton", "aria-label": "關閉", onclick: close }, icon("close"))),
  h("div", { class: "askbody" }, about, answer, message, ideas),
  h("form", { onsubmit: (event) => { event.preventDefault(); ask(); } }, h("label", { for: "question", class: "sr" }, "你的問題"), input, h("div", { class: "buttons" }, send, stop)),
  h("p", { class: "quiet" }, "AI 在你的電腦裡，問題不會上網。它可能說錯。"));

export function setStock(next) {
  stock = next;
  about.textContent = stock ? `正在看：${stock.name}（${code(stock.symbol)}）` : "";
  ideas.replaceChildren(...IDEAS[stock ? "stock" : "other"].map((q) => h("button", { type: "button", class: "idea", disabled: asking(), onclick: () => { input.value = q; ask(); } }, q)));
}
setStock(null);

export function openAsk() {
  back = document.activeElement;
  panel.hidden = false;
  opener.setAttribute("aria-expanded", "true");
  input.focus({ preventScroll: true });
}
function close() {
  panel.hidden = true;
  opener.setAttribute("aria-expanded", "false");
  (back?.isConnected ? back : opener).focus({ preventScroll: true });
}
opener.prepend(icon("bot"));
opener.addEventListener("click", () => (panel.hidden ? openAsk() : close()));
panel.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
input.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); ask(); } });

async function ask() {
  const question = input.value.trim();
  if (!question) { say(message, "先寫下你想問的事。", true); input.focus(); return; }
  if (stopper) return;
  stopper = new AbortController();
  const from = Date.now(), seconds = () => Math.round((Date.now() - from) / 1000);
  const lock = (on) => [send, ...ideas.children].forEach((b) => { b.disabled = on; });
  lock(true);
  stop.hidden = false;
  const clock = h("span", { "aria-hidden": "true" });
  message.classList.remove("bad");
  message.replaceChildren("AI 正在想。", clock);
  const timer = setInterval(() => { clock.textContent = ` 已經 ${seconds()} 秒`; }, 1000);
  const text = h("p", {});
  answer.replaceChildren(h("p", { class: "asked" }, question), text);
  let done = null;
  try {
    const reply = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(stock ? { question, symbol: stock.symbol } : { question }), signal: stopper.signal });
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
    say(message, `回答好了，花了 ${seconds()} 秒`);
    if (input.value.trim() === question) input.value = "";
  } catch (error) {
    if (error.name === "AbortError") say(message, "停下來了。");
    else say(message, error instanceof TypeError ? "連不到股伴。請看看啟動股伴的黑色視窗是不是還開著，再試一次。" : error instanceof SyntaxError ? "回答看不懂，請再問一次。" : error.message, true);
  } finally {
    clearInterval(timer);
    stopper = null;
    stop.hidden = true;
    lock(false);
  }
}
