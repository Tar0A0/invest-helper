// 共用工具：建立畫面元素、數字格式、送出請求、原地更新。伺服器給的文字一律當純文字，不當 HTML。
import { icon } from "./icons.js";

export function h(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...kids.flat(3).filter((kid) => kid != null && kid !== false));
  return node;
}

// replaceChildren(null) 會把 null 印成字，所以換內容一律先濾掉。
export const fill = (node, ...kids) => node.replaceChildren(...kids.filter((kid) => kid != null && kid !== false && kid !== ""));

export function svg(tag, attrs, ...kids) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs || {})) if (value != null) node.setAttribute(key, value);
  node.append(...kids.flat().filter((kid) => kid != null));
  return node;
}

// ------------------------------------------------------------ 數字與日期

const isNumber = (v) => typeof v === "number" && Number.isFinite(v);
export const num = (v, digits = 2) => (isNumber(v) ? v.toLocaleString("zh-TW", { maximumFractionDigits: digits }) : "沒有資料");
export const yuan = (v, digits = 0) => (isNumber(v) ? `${num(v, digits)} 元` : "沒有資料");
export const share = (v) => (isNumber(v) ? `${num(v, 1)}%` : "沒有資料");

export function pct(v, digits = 1) {
  if (!isNumber(v)) return "沒有資料";
  const text = Math.abs(v).toLocaleString("zh-TW", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return Number(text.replace(/,/g, "")) === 0 ? `${text}%` : `${v > 0 ? "+" : "−"}${text}%`;
}

export const move = (v, digits = 1) => {
  const text = pct(v, digits);
  return h("span", { class: `move ${text[0] === "+" ? "up" : text[0] === "−" ? "down" : "flat"}` }, text);
};

export function when(day, weekday = false) {
  const [y, m, d] = String(day || "").slice(0, 10).split("-").map(Number);
  if (!d) return "";
  const date = new Date(y, m - 1, d);
  const year = y === new Date().getFullYear() ? "" : `${y} 年 `;
  return `${year}${m} 月 ${d} 日${weekday ? `（星期${"日一二三四五六"[date.getDay()]}）` : ""}`;
}

// 標題只在標點後面換行，不把一個詞拆成兩行
export const phrases = (text) => String(text).split(/(?<=[，。？！：])/).map((t) => h("span", { class: "phrase" }, t));

export const taipeiDay = () => new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Taipei" });
export const dayName = (day) => (day && day !== taipeiDay() ? when(day) : "今天");

export const HORIZONS = { 5: "一週", 20: "一個月", 60: "三個月" };
export const code = (symbol) => symbol.split(".")[0];
export const isEtf = (symbol) => symbol.startsWith("00");
export const digitsOf = (text) => Number(String(text).replace(/[,，\s元]/g, "") || NaN);

// ------------------------------------------------------------ 瀏覽器裡的小筆記（草稿、上到第幾張），壞掉時當作沒有

export const memo = {
  get(key) { try { return JSON.parse(localStorage.getItem(key)); } catch { return null; } },
  set(key, value) { try { value == null ? localStorage.removeItem(key) : localStorage.setItem(key, JSON.stringify(value)); } catch { /* 無痕模式存不了，不影響使用 */ } },
};

// ------------------------------------------------------------ 請求

export async function api(path, body, timeout = 20000) {
  let reply, data;
  try {
    reply = await fetch(path, {
      signal: AbortSignal.timeout(timeout),
      ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
    data = await reply.json();
  } catch (error) {
    if (error.name === "TimeoutError" || error.name === "AbortError") throw new Error("等太久沒有回答，先停下來了。請再試一次。");
    if (reply) throw new Error("股伴的回答看不懂。請再試一次。");
    throw new Error("連不到股伴。請看看啟動股伴的黑色視窗是不是還開著，再試一次。");
  }
  if (!reply.ok || data?.error) throw new Error(data?.error || "股伴出錯了。請再試一次。");
  return data;
}

let sending = 0;
export const isSending = () => sending > 0;

// 所有會送出請求的按鈕都走這裡：送出時鎖住，成功、失敗、逾時都一定會打開。成功跳出提示，失敗寫在按鈕旁邊
export async function run(button, message, work, busyText = "請稍等…") {
  if (button.disabled) return;
  const label = [...button.childNodes];
  const focused = document.activeElement === button;
  sending += 1;
  button.disabled = true;
  button.replaceChildren(busyText);
  say(message, "");
  try {
    const text = await work();
    if (text) toast(text);
  } catch (error) {
    say(message, error.message, true);
  } finally {
    sending -= 1;
    button.disabled = false;
    button.replaceChildren(...label);
    if (focused && button.isConnected && document.activeElement === document.body) button.focus({ preventScroll: true });
  }
}

export function say(message, text, bad = false) {
  message.textContent = text;
  message.classList.toggle("bad", bad);
}

let hiding;
export function toast(text) {
  const box = document.getElementById("toast");
  box.textContent = text;
  box.classList.add("on");
  clearTimeout(hiding);
  hiding = setTimeout(() => box.classList.remove("on"), 3000 + text.length * 120);
}

export const messageLine = () => h("p", { class: "say", role: "status" });

export function action(label, work, { kind = "", busy } = {}) {
  const message = messageLine();
  const button = h("button", { type: "button", class: kind, onclick: () => run(button, message, work, busy) }, label);
  return h("div", { class: "action" }, button, message);
}

// ------------------------------------------------------------ 原地更新：不關掉打開的說明、不搶走游標

const FOCUSABLE = "a[href],button,input,summary,[tabindex]";

function swap(old, fresh) {
  const name = (s) => s.parentNode.dataset.key || s.textContent; // 標題裡有報價的，用 data-key 認
  const open = new Set([...old.querySelectorAll("details[open] > summary")].map(name));
  fresh.querySelectorAll("details > summary").forEach((s) => { if (open.has(name(s))) s.parentNode.open = true; });
  const at = [...old.querySelectorAll(FOCUSABLE)].indexOf(document.activeElement);
  old.replaceWith(fresh);
  if (at >= 0) fresh.querySelectorAll(FOCUSABLE)[at]?.focus({ preventScroll: true });
}

// build(資料) 回傳一個元素；資料沒變就不動畫面
export function part(build) {
  let node, seen;
  return (...data) => {
    const next = JSON.stringify(data);
    if (node && next === seen) return node;
    const fresh = build(...data);
    if (node?.isConnected) swap(node, fresh);
    seen = next;
    return (node = fresh);
  };
}

// ------------------------------------------------------------ 共用的小零件

// 一排單選按鈕（看多久、買或賣、哪個市場）
export const choices = (legend, name, options, value, change, extra = "") => h("fieldset", { class: `choices ${extra}` }, h("legend", { class: extra.includes("bare") ? "sr" : null }, legend),
  options.map(([v, text]) => h("label", {}, h("input", { type: "radio", name, value: v, checked: String(v) === String(value), onchange: () => change(v) }), h("span", {}, text))));

// 數字框加上 − 和 ＋。next(現在的數字, 方向) 回傳下一個數字
export function counter(input, what, next) {
  const press = (way) => { const v = next(digitsOf(input.value) || 0, way); input.value = v; input.dispatchEvent(new Event("input")); };
  return h("div", { class: "counter" }, h("button", { type: "button", class: "quiet", "aria-label": `${what}少一點`, onclick: () => press(-1) }, icon("minus")), input,
    h("button", { type: "button", class: "quiet", "aria-label": `${what}多一點`, onclick: () => press(1) }, icon("plus")));
}

export const why = (title, ...body) => h("details", { class: "why" }, h("summary", {}, title), ...body);

// ------------------------------------------------------------ 找股票的輸入框（看股票與練習共用）

export function finder(label, pick) {
  let turn = 0, timer, found = [];
  const list = h("ul", { class: "found" });
  const message = messageLine();
  const input = h("input", { id: "find", type: "text", autocomplete: "off", spellcheck: "false", placeholder: "例如 2330、台積電、0050" });
  const button = h("button", { type: "submit" }, "找");

  async function search() {
    clearTimeout(timer);
    const q = input.value.trim(), mine = ++turn;
    if (!q) { found = []; list.replaceChildren(); say(message, ""); return; }
    const result = await api(`/api/search?q=${encodeURIComponent(q)}`);
    if (mine !== turn) return;
    found = result;
    list.replaceChildren(...found.map((s) => h("li", {}, h("button", { type: "button", class: "row", onclick: () => pick(s) },
      h("b", {}, s.name), h("span", {}, code(s.symbol)), h("small", {}, s.industry)))));
    say(message, found.length ? `找到 ${found.length} 檔` : `找不到「${q}」。換公司名稱裡的兩個字，或四位數代號試試看。`);
  }
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => search().catch((error) => say(message, error.message, true)), 300);
  });
  const form = h("form", { class: "finder", role: "search", onsubmit: (event) => {
    event.preventDefault();
    run(button, message, async () => { await search(); if (found.length === 1) pick(found[0]); }, "找…");
  } }, h("label", { for: "find" }, label), h("div", { class: "field" }, input, button), message, list);
  return form;
}
