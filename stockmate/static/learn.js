// 學習：一次一張卡片，接著 3 題小測驗，最後去練習
import { api, h, memo, messageLine, phrases, run } from "./ui.js";

const progress = (id) => memo.get(`lesson:${id}`) || { at: 0, right: [] };

export async function open(id) {
  const { lessons } = await api("/api/lessons");
  const lesson = lessons.find((l) => l.id === id);
  return { node: lesson ? lessonPage(lesson, lessons) : listPage(lessons) };
}

// ------------------------------------------------------------ 課程列表

function listPage(lessons) {
  const done = lessons.filter((l) => l.score != null).length;
  const next = lessons.find((l) => l.score == null);
  const started = next && progress(next.id).at > 0;
  return h("div", { class: "page learn" },
    h("h1", { tabindex: "-1", "data-short": "學習" }, !done ? "從第 1 課開始" : next ? `學完 ${done} 課，還有 ${lessons.length - done} 課` : "8 課都學完了"),
    next ? h("section", { class: "leaf pad" }, h("div", { class: "todo" },
      h("h2", {}, `第 ${lessons.indexOf(next) + 1} 課　${next.title}`), h("p", {}, next.goal), h("p", { class: "quiet" }, `大約 ${next.minutes} 分鐘，最後有 3 題小測驗，答錯沒關係。`),
      h("a", { class: "button", href: `#learn/${next.id}` }, started ? "接著上次的地方上課" : "開始上課")))
      : h("p", {}, "想複習的話，點任何一課都可以再上一次。"),
    h("ol", { class: "lessons" }, lessons.map((l, i) => h("li", {}, h("a", { href: `#learn/${l.id}`, class: l.score != null ? "done" : "" },
      h("span", { class: "n" }, i + 1), h("span", {}, h("b", {}, l.title), h("small", {}, l.goal)),
      h("span", { class: "state" }, l.score != null ? `學完，答對 ${l.score} 題` : progress(l.id).at ? "上到一半" : `${l.minutes} 分鐘`))))));
}

// ------------------------------------------------------------ 一課

function lessonPage(lesson, lessons) {
  const number = lessons.indexOf(lesson) + 1, total = lesson.cards.length + lesson.quiz.length;
  let { at, right } = progress(lesson.id);
  at = Math.min(at, total);
  const stage = h("div", { class: "stage" });
  const bar = h("div", { class: "bar", "aria-hidden": "true" });
  const place = h("p", { class: "quiet" });

  function go(next, focus = true) {
    at = next;
    memo.set(`lesson:${lesson.id}`, { at, right });
    bar.replaceChildren(...Array.from({ length: total }, (_, i) => h("i", { class: `${i >= lesson.cards.length ? "quiz " : ""}${i < at ? "past" : i === at ? "now" : ""}` })));
    place.textContent = at < lesson.cards.length ? `第 ${at + 1} 張卡片，共 ${lesson.cards.length} 張` : at < total ? `小測驗第 ${at - lesson.cards.length + 1} 題，共 ${lesson.quiz.length} 題` : "上完了";
    stage.replaceChildren(at < lesson.cards.length ? card() : at < total ? question() : finish());
    if (focus) stage.querySelector("h2").focus();
  }

  const back = () => (at > 0 ? h("button", { type: "button", class: "quiet", onclick: () => go(at - 1) }, "上一張") : null);

  function card() {
    const c = lesson.cards[at], last = at === lesson.cards.length - 1;
    const node = h("article", { class: "leaf pad card under" }, h("div", { class: "todo" },
      h("h2", { tabindex: "-1" }, c.title), h("p", {}, c.text), c.example && h("p", { class: "example" }, h("b", {}, "舉個例子"), c.example)),
      h("div", { class: "buttons" }, h("button", { type: "button", onclick: () => go(at + 1) }, last ? "開始小測驗" : "下一張"), back()));
    return node;
  }

  function question() {
    const i = at - lesson.cards.length, q = lesson.quiz[i];
    const result = h("div", { class: "result", role: "status" }), after = h("div", { class: "buttons" });
    const options = q.options.map((text, k) => h("button", { type: "button", class: "option", onclick: () => answer(k) }, h("span", { class: "mark", "aria-hidden": "true" }), text));
    function answer(k) {
      if (options[0].disabled) return;
      const good = k === q.answer;
      right[i] ??= good; // 重新整理後再答一次，還是算第一次的結果
      memo.set(`lesson:${lesson.id}`, { at, right });
      options.forEach((option, n) => {
        option.disabled = true;
        if (n === q.answer) { option.classList.add("right"); option.firstChild.textContent = "○"; }
        else if (n === k) { option.classList.add("wrong"); option.firstChild.textContent = "✕"; }
      });
      result.replaceChildren(h("p", { class: "lead" }, good ? "答對了。" : `答案是「${q.options[q.answer]}」。`), h("p", {}, q.why));
      const next = h("button", { type: "button", onclick: () => go(at + 1) }, at + 1 < total ? "下一題" : "看結果");
      after.replaceChildren(next);
      next.focus({ preventScroll: true });
      next.scrollIntoView({ block: "nearest" });
    }
    return h("article", { class: "leaf pad card under" }, h("div", { class: "todo" }, h("h2", { tabindex: "-1" }, phrases(q.q)), h("div", { class: "options" }, options), result), after);
  }

  function finish() {
    const score = lesson.quiz.reduce((n, _, i) => n + (right[i] ? 1 : 0), 0);
    const message = messageLine(), retry = h("button", { type: "button", class: "quiet", onclick: () => save() }, "再存一次");
    const save = () => run(retry, message, async () => { await api("/api/lesson", { id: lesson.id, score }); memo.set(`lesson:${lesson.id}`, null); lesson.score = score; retry.remove(); return "進度存好了。"; }, "正在存進度…");
    const following = lessons.slice(number).find((l) => l.score == null) || lessons.find((l) => l.score == null && l !== lesson);
    const node = h("article", { class: "leaf pad card under" },
      h("div", { class: "todo" }, h("h2", { tabindex: "-1" }, phrases(`第 ${number} 課學完了，答對 ${score} 題`)),
        h("p", {}, score === lesson.quiz.length ? "三題都對。接著動手做一次，會記得更牢。" : "答錯的題目剛才都看過說明了。接著動手做一次，會更清楚。"),
        h("a", { class: "button", href: lesson.practice.href }, lesson.practice.label),
        following && h("p", {}, h("a", { href: `#learn/${following.id}` }, `先不練習，上第 ${lessons.indexOf(following) + 1} 課：${following.title}`))),
      h("div", { class: "action" }, retry, message));
    save();
    return node;
  }

  go(at, false);
  return h("div", { class: "page narrow learn" },
    h("p", {}, h("a", { href: "#learn" }, "回課程列表")),
    h("h1", { tabindex: "-1" }, `第 ${number} 課　${lesson.title}`), place, bar, stage,
    h("details", { class: "sources" }, h("summary", {}, "這一課的資料來源"), h("ul", {}, lesson.sources.map((s) => h("li", {}, h("a", { href: s.url, target: "_blank", rel: "noopener noreferrer" }, s.title))))));
}
