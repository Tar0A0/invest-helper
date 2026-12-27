// 換頁與自動更新
import { api, h, isSending, memo, when } from "./ui.js";
import * as today from "./today.js";
import * as learn from "./learn.js";
import * as practice from "./practice.js";
import * as look from "./look.js";
import * as plan from "./plan.js";
import { asking, setStock } from "./ask.js";
import { icon } from "./icons.js";

const PAGES = { today, learn, practice, look, plan };
const NAMES = { today: "今天", learn: "學習", practice: "練習", look: "看股票", plan: "我的計畫" };
document.querySelector("nav").append(...Object.entries(NAMES).map(([key, name]) => h("a", { href: `#${key}` }, icon(key), h("span", {}, name))));
const main = document.getElementById("main");
let turn = 0, page = null, live = null, version = null, timer = null, polling = false;

export const getLive = () => live;

async function open(first = false) {
  const [name, ...rest] = decodeURIComponent(location.hash.slice(1)).split("/");
  const key = PAGES[name] ? name : "today", arg = rest.join("/"), mine = ++turn;
  page?.leave?.();
  document.getElementById("toast").classList.remove("on");
  page = null;
  document.body.dataset.page = key;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${key}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  const loading = h("p", { class: "loading", role: "status" });
  const early = setTimeout(() => { loading.textContent = "正在打開…"; main.replaceChildren(h("div", { class: "page skeleton" }, loading, h("i", {}), h("i", {}), h("i", {}))); }, first ? 0 : 200);
  const late = setTimeout(() => { loading.textContent = key === "look" && arg ? "還在抓資料。第一次看一檔股票，要先下載 10 年的股價，會久一點。" : "還在等股伴回答…"; }, 3000);
  try {
    const next = await PAGES[key].open(arg, getLive);
    if (mine !== turn) { next.leave?.(); return; }
    page = next;
    setStock(page.stock || null);
    main.replaceChildren(page.node);
    enter(page.node);
    page.ready?.();
  } catch (error) {
    if (mine !== turn) return;
    const again = h("button", { type: "button", onclick: () => open() }, "再試一次");
    main.replaceChildren(h("section", { class: "stop", role: "alert" }, icon("care"), h("h1", { tabindex: "-1" }, "這一頁打不開"), h("p", {}, error.message), again));
  } finally {
    clearTimeout(early);
    clearTimeout(late);
  }
  const title = main.querySelector("h1");
  document.title = title ? `${title.dataset.short || title.textContent}｜股伴` : "股伴";
  if (first) return;
  scrollTo(0, 0);
  title?.focus({ preventScroll: true });
}

// 範圍條第一次出現時從「現在」往兩邊長出來；之後自動更新不再動
function enter(node) {
  node.classList.add("enter");
  setTimeout(() => node.classList.remove("enter"), 1400);
}

// 正在打字、送出或問 AI 時不重新整理
function occupied() {
  const typed = [...main.querySelectorAll("input[type=text],textarea")].some((box) => box.value !== box.defaultValue);
  return typed || isSending() || asking() || document.getElementById("question").value || page?.busy?.() || main.querySelector("input:focus,textarea:focus");
}

function show(next, stampChanged) {
  document.getElementById("session").textContent = next.session?.label || "";
  const errors = next.errors || [], box = document.getElementById("errors");
  const text = errors.join("\n");
  if (box.dataset.text !== text) {
    box.dataset.text = text;
    box.replaceChildren(...errors.slice(0, 2).map((e) => h("p", {}, e)),
      ...(errors.length > 2 ? [h("details", {}, h("summary", {}, `還有 ${errors.length - 2} 則`), ...errors.slice(2).map((e) => h("p", {}, e)))] : []));
  }
  box.hidden = !errors.length;
  page?.update?.(next, stampChanged);
}

async function poll() {
  if (polling) return;
  polling = true;
  clearTimeout(timer);
  let wait = 10000;
  const offline = document.getElementById("offline");
  try {
    const next = await api("/api/live", undefined, 15000), before = live;
    live = next;
    version ??= next.version;
    if (next.version !== version && !occupied()) { location.reload(); return; }
    if (!offline.hidden) { offline.hidden = true; if (!page) open(); }
    show(next, before != null && before.stamp !== next.stamp);
    wait = next.work ? 5000 : next.session?.state === "open" ? 10000 : 30000;
  } catch (error) {
    const text = `${error.message}股伴每 10 秒也會自動再試。`;
    if (offline.textContent !== text) offline.textContent = text;
    offline.hidden = false;
  } finally {
    polling = false;
    timer = setTimeout(poll, wait);
  }
}

document.querySelector(".skip").addEventListener("click", (event) => { event.preventDefault(); main.focus(); });
addEventListener("hashchange", () => open());
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

// 第一次打開（還沒有計畫）先帶去回答 5 題
if (!location.hash && !memo.get("planned")) {
  try {
    const mine = await api("/api/plan");
    if (mine.plan) memo.set("planned", true);
    else history.replaceState(null, "", "#plan");
  } catch { /* 連不到時照樣打開今天頁，由那一頁說明 */ }
}
await open(true);
poll();
