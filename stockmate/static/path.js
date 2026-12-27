// 新手三步：定計畫 → 上第一課 → 用假錢買第一筆。做到哪裡看伺服器的紀錄，全部做完才收起來。
import { api, h, memo } from "./ui.js";
import { icon } from "./icons.js";

export async function loadPath() {
  if (memo.get("path-done")) return null;
  const all = await Promise.all([api("/api/plan"), api("/api/lessons"), api("/api/practice")]).catch(() => null);
  if (!all) return null;
  const [plan, { lessons }, practice] = all;
  const steps = [
    { title: "定計畫", done: Boolean(plan.plan), href: "#plan", label: "回答 5 題" },
    { title: "上第一課", done: lessons.some((l) => l.score != null), href: `#learn/${lessons[0].id}`, label: "開始上課" },
    { title: "用假錢買第一筆", done: practice.trades.some((t) => t.account === "me") || practice.orders.some((o) => o.status === "waiting"), href: "#practice/0050.TW", label: "去練習" }];
  const finished = steps.every((s) => s.done);
  if (finished && !memo.get("path-open")) { memo.set("path-done", true); return null; }
  memo.set("path-open", true);
  return { steps, finished };
}

export function track(steps, withButton) {
  const now = steps.findIndex((s) => !s.done);
  return h("ol", { class: "track", "aria-label": "新手三步" }, steps.map((s, i) => h("li", { class: s.done ? "done" : i === now ? "now" : "", "aria-current": i === now ? "step" : null },
    h("i", { "aria-hidden": "true" }, s.done ? icon("good") : i + 1), h("span", {}, s.title, h("span", { class: "sr" }, s.done ? "，完成了" : i === now ? "，現在做這個" : "")),
    withButton && i === now && h("a", { class: "button", href: s.href }, s.label))));
}

export const closePath = () => { memo.set("path-done", true); memo.set("path-open", null); };
