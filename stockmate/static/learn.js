// 學習：一次一張卡片，接著 3 題小測驗，最後去練習
import { api, h, memo, messageLine, phrases, run } from "./ui.js";
import { LESSON_ICON, icon, lessonArt, lessonCover } from "./icons.js";
import * as scam from "./scam.js";

const progress = (id) => memo.get(`lesson:${id}`) || { at: 0, right: [] };

export async function open(id) {
  if (id === "scam-group") return scam.open();
  const [{ lessons }, { script }] = await Promise.all([api("/api/lessons"), api("/api/scam")]);
  const lesson = lessons.find((l) => l.id === id);
  return lesson ? lessonPage(lesson, lessons) : { node: listPage(lessons, script.stat) };
}

// ------------------------------------------------------------ 課程列表

function listPage(lessons, stat) {
  const done = lessons.filter((l) => l.score != null).length;
  const next = lessons.find((l) => l.score == null), started = next && progress(next.id).at > 0;
  return h("div", { class: "page learn" },
    next ? h("section", { class: "hero" }, h("div", { class: "say-it" }, h("p", { class: "date" }, `第 ${lessons.indexOf(next) + 1} 課，${next.minutes} 分鐘`),
      h("h1", { tabindex: "-1", "data-short": "學習" }, next.title), h("p", {}, next.goal), h("a", { class: "button", href: `#learn/${next.id}` }, started ? "接著上次的地方" : "開始上課")), h("div", { class: "frame" }, lessonCover(next.id)))
      : h("section", { class: "hero" }, h("div", { class: "say-it" }, h("h1", { tabindex: "-1", "data-short": "學習" }, "8 課都學完了"), h("p", {}, "想複習，點任何一課再上一次。"))),
    scam.invite(stat),
    h("div", { class: "heading" }, h("h2", {}, "全部 8 課"), h("p", { class: "quiet" }, `學完 ${done} 課`)),
    h("div", { class: "bar", "aria-hidden": "true" }, lessons.map((l) => h("i", { class: l.score != null ? "past" : l === next ? "now" : "" }))),
    h("ol", { class: "lessons" }, lessons.map((l, i) => h("li", {}, h("a", { href: `#learn/${l.id}`, class: l.score != null ? "done" : l === next ? "now" : "" },
      h("span", { class: "cover" }, lessonCover(l.id)), h("span", { class: "tile" }, icon(LESSON_ICON[l.id] || "learn")), h("span", { class: "what" }, h("b", {}, `${i + 1}. ${l.title}`), h("small", {}, l.goal)),
      h("span", { class: "state" }, l.score != null ? [icon("good"), `答對 ${l.score} 題`] : progress(l.id).at ? "上到一半" : `${l.minutes} 分鐘`))))));
}

// ------------------------------------------------------------ 一課

function lessonPage(lesson, lessons) {
  const number = lessons.indexOf(lesson) + 1, cards = lesson.cards.length, total = cards + lesson.quiz.length;
  let { at, right } = progress(lesson.id);
  at = Math.min(at, total);
  const stage = h("div", { class: "stage" }), bar = h("div", { class: "bar", "aria-hidden": "true" }), place = h("p", { class: "quiet" });

  function go(next, focus = true) {
    stage.dataset.way = next < at ? "back" : "on";
    at = next;
    memo.set(`lesson:${lesson.id}`, { at, right });
    bar.replaceChildren(...Array.from({ length: total }, (_, i) => h("i", { class: `${i >= cards ? "quiz " : ""}${i < at ? "past" : i === at ? "now" : ""}` })));
    place.textContent = at < cards ? `第 ${at + 1} 張，共 ${cards} 張` : at < total ? `小測驗第 ${at - cards + 1} 題，共 ${lesson.quiz.length} 題` : "上完了";
    stage.replaceChildren(at < cards ? card() : at < total ? question() : finish());
    if (focus) { scrollTo(0, 0); stage.querySelector("h2").focus({ preventScroll: true }); }
  }

  const back = () => at > 0 && h("button", { type: "button", class: "quiet", onclick: () => go(at - 1) }, "上一張");

  function card() {
    const c = lesson.cards[at], last = at === cards - 1;
    const node = h("article", { class: "card" }, lessonArt(lesson.id, at),
      h("h2", { tabindex: "-1" }, c.title), h("p", {}, c.text), c.example && h("p", { class: "example" }, h("b", {}, "舉例"), c.example),
      h("div", { class: "buttons dock" }, h("button", { type: "button", onclick: () => go(at + 1) }, last ? "開始小測驗" : "下一張"), back()));
    let from = null;
    node.addEventListener("touchstart", (event) => { from = event.changedTouches[0]; }, { passive: true });
    node.addEventListener("touchend", (event) => {
      const to = event.changedTouches[0], dx = to.clientX - from.clientX;
      if (Math.abs(dx) > 60 && Math.abs(to.clientY - from.clientY) < 50) turn(dx < 0 ? 1 : -1);
    }, { passive: true });
    return node;
  }
  // 滑動和左右鍵只翻卡片，不會跳進小測驗或跳過題目
  const turn = (way) => { if (at < cards && at + way >= 0 && at + way < cards) go(at + way); };
  const keys = (event) => { if (!event.target.closest("input,textarea") && !event.altKey && (event.key === "ArrowRight" || event.key === "ArrowLeft")) turn(event.key === "ArrowRight" ? 1 : -1); };

  function question() {
    const i = at - cards, q = lesson.quiz[i];
    const result = h("div", { class: "result", role: "status" }), after = h("div", { class: "buttons dock" });
    const options = q.options.map((text, k) => h("button", { type: "button", class: "option", onclick: () => answer(k) }, h("span", { class: "mark", "aria-hidden": "true" }, "ABC"[k]), h("span", {}, text)));
    function answer(k) {
      if (options[0].disabled) return;
      const good = k === q.answer;
      right[i] ??= good; // 重新整理後再答一次，還是算第一次的結果
      memo.set(`lesson:${lesson.id}`, { at, right });
      options.forEach((option, n) => {
        option.disabled = true;
        if (n === q.answer || n === k) { option.classList.add(n === q.answer ? "right" : "wrong"); option.firstChild.replaceChildren(icon(n === q.answer ? "good" : "wrong")); }
      });
      result.className = `result ${good ? "right" : "wrong"}`;
      result.replaceChildren(h("p", { class: "lead" }, good ? "答對了" : `答案是「${q.options[q.answer]}」`), h("p", {}, q.why));
      const next = h("button", { type: "button", onclick: () => go(at + 1) }, at + 1 < total ? "下一題" : "看結果");
      after.replaceChildren(next);
      next.focus({ preventScroll: true });
      result.scrollIntoView({ block: "nearest" });
    }
    return h("article", { class: "card" }, h("h2", { tabindex: "-1" }, phrases(q.q)), h("div", { class: "options" }, options), result, after);
  }

  function finish() {
    const score = lesson.quiz.reduce((n, _, i) => n + (right[i] ? 1 : 0), 0);
    const message = messageLine(), retry = h("button", { type: "button", class: "quiet", onclick: () => save() }, "再存一次");
    const save = () => run(retry, message, async () => { await api("/api/lesson", { id: lesson.id, score }); memo.set(`lesson:${lesson.id}`, null); lesson.score = score; retry.remove(); return "進度存好了"; }, "正在存進度…");
    const following = lessons.slice(number).find((l) => l.score == null) || lessons.find((l) => l.score == null && l !== lesson);
    const node = h("article", { class: "card finish" },
      h("div", { class: "scores", "aria-hidden": "true" }, lesson.quiz.map((_, i) => icon(right[i] ? "good" : "wrong"))),
      h("h2", { tabindex: "-1" }, phrases(`第 ${number} 課學完了，答對 ${score} 題`)),
      h("p", {}, "動手做一次，會記得更牢。"),
      h("div", { class: "buttons" }, h("a", { class: "button", href: lesson.practice.href }, lesson.practice.label), following && h("a", { class: "button quiet", href: `#learn/${following.id}` }, `上第 ${lessons.indexOf(following) + 1} 課`)),
      h("div", { class: "action" }, retry, message));
    save();
    return node;
  }

  go(at, false);
  document.addEventListener("keydown", keys);
  return {
    leave: () => document.removeEventListener("keydown", keys),
    node: h("div", { class: "page lesson" },
      h("div", { class: "heading" }, h("h1", { tabindex: "-1" }, `${number}. ${lesson.title}`), h("a", { href: "#learn" }, "全部課程")), bar, place, stage,
      h("details", { class: "why" }, h("summary", {}, "資料來源"), h("ul", { class: "sources" }, lesson.sources.map((s) => h("li", {}, h("a", { href: s.url, target: "_blank", rel: "noopener noreferrer" }, s.title)))))),
  };
}
