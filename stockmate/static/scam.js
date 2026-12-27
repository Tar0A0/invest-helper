// 演練：走進一個假投資群組。劇本固定寫在 scam.json，不讓 AI 演，才不會講錯；老師報的股票來自交易所真的注意股名單。
import { api, code, fill, h, memo, messageLine, num, phrases, run, when, why, yuan } from "./ui.js";
import { icon } from "./icons.js";

const KEY = "scam-group"; // 存每一步選了第幾個，去看股票再回來可以接著玩

export async function open() {
  const { script, stock } = await api("/api/scam");
  const { scenes, who, cash } = script;
  let picks = memo.get(KEY) || [];
  const name = stock ? `${stock.name}（${code(stock.symbol)}）` : "我私訊你的那一檔";
  const words = (text) => text.replace("{stock}", name);
  const chat = h("div", { class: "chat", role: "log", "aria-label": "群組對話" }), purse = h("dl", { class: "twosums" }), below = h("div", { class: "below" });
  const title = h("h1", { tabindex: "-1", "data-short": "假群組演練" }), intro = h("p", {});

  // 從頭照著選過的走一遍，算出現在在哪裡、錢剩多少
  function walk() {
    const s = { at: script.start, hand: cash, paid: 0, back: 0, app: null, said: [], seen: new Set(), end: null };
    const enter = (id) => {
      const scene = scenes[id];
      s.at = id; s.seen.add(id); s.app = scene.app ?? s.app; s.hand += scene.back || 0; s.back += scene.back || 0; s.fresh = s.said.length;
      if (s.day !== scene.day) s.said.push({ day: s.day = scene.day });
      s.said.push(...scene.lines);
    };
    enter(script.start);
    for (const i of picks) {
      const c = scenes[s.at].choices[i];
      if (!c || s.end) { picks = []; memo.set(KEY, null); return walk(); } // 劇本改版後，舊的進度對不上
      s.said.push({ mine: c.say || c.text });
      s.hand -= c.pay || 0; s.paid += c.pay || 0;
      if (c.end) s.end = c.end; else enter(c.go);
    }
    return s;
  }

  const line = (l, fresh, traps) => {
    if (l.day) return h("p", { class: "day" }, `第 ${l.day} 天`);
    if (l.mine) return h("p", { class: "msg mine" }, h("span", { class: "sr" }, "你："), l.mine);
    return h("div", { class: `line ${l.who ? "" : "told"} ${fresh ? "fresh" : ""}` }, l.who && h("b", { class: "from" }, who[l.who]), h("p", { class: "msg" }, words(l.text)),
      stock && l.text.includes("{stock}") && h("p", { class: "quiet" }, `演練說明：${stock.name}是從${stock.market}的注意股票名單挑來練習的，公司本身和詐騙無關。`),
      traps && l.trap && h("p", { class: "trap" }, icon("care"), h("span", {}, l.trap)));
  };

  const sums = (s) => fill(purse, h("div", {}, h("dt", {}, "你手上的錢"), h("dd", {}, yuan(s.hand))),
    s.app != null && h("div", { class: "fakesum" }, h("dt", {}, "App 上寫的錢"), h("dd", {}, yuan(s.app))));

  function lookup() {
    const card = h("div", { class: "lookup", role: "status" });
    const button = h("button", { type: "button", class: "option", onclick: () => {
      button.disabled = true;
      fill(card, h("b", {}, stock.name, " ", code(stock.symbol)), h("p", {}, `${when(stock.day)}以前的 6 個交易日，已經漲了 ${num(stock.up_pct, 0)}%。${stock.market}當天把它列為注意股票，表示最近的買賣不太正常。`),
        h("p", {}, "已經漲很多才叫你買，很可能是有人想把手上的賣給你。"),
        h("p", { class: "quiet" }, "這是真的公告，不是劇本。"), h("a", { href: `#look/${stock.symbol}` }, "分 5 步看這一檔"));
      card.scrollIntoView({ block: "nearest" });
    } }, icon("look"), h("span", {}, "用股伴查這一檔"));
    return [button, card];
  }

  function show(moved) {
    const s = walk();
    sums(s);
    if (s.end) finish(s);
    else {
      const scene = scenes[s.at];
      title.replaceChildren(...phrases("假投資群組，你會在哪一步離開？"));
      intro.textContent = "你有 10 萬元假錢。對話是編的，手法是真的。照你平常會做的選。";
      fill(chat, ...s.said.map((l, i) => line(l, moved && i >= s.fresh)));
      fill(below, h("h2", { tabindex: "-1" }, "你要怎麼做？"), h("div", { class: "options" }, scene.stock && stock && lookup(),
        scene.choices.map((c, i) => h("button", { type: "button", class: "option", onclick: () => go([...picks, i]) }, h("span", {}, c.text)))));
    }
    if (!moved) return;
    if (s.end || !picks.length) { scrollTo(0, 0); title.focus({ preventScroll: true }); }
    else { below.querySelector("h2").focus({ preventScroll: true }); chat.querySelector(".fresh")?.scrollIntoView({ block: "start" }); }
  }
  function go(next) { picks = next; memo.set(KEY, picks); show(true); }

  function finish(s) {
    const lost = s.paid - s.back, traps = s.said.filter((l) => l.trap).length;
    const all = Object.values(scenes).flatMap((x) => x.lines).filter((l) => l.trap).length;
    title.replaceChildren(...phrases(s.end === "kicked" ? "你被踢出群組，App 也打不開了" : lost ? `你停下來了，少了 ${yuan(lost)}` : "你一毛錢都沒少"));
    intro.textContent = s.end === "kicked" ? `App 上寫 ${yuan(s.app)}，你手上只剩 ${yuan(s.hand)}。那 ${yuan(s.app)}從來就不存在。`
      : lost ? "停下來就不會再賠下去。真的遇到時，馬上打 165，越快打，越有機會把錢攔下來。" : `你在第 ${s.day} 天離開。離開不會讓你少賺什麼。`;
    fill(chat, h("h2", {}, `剛才的對話裡有 ${traps} 個陷阱`), ...s.said.map((l) => line(l, false, true)));
    const message = messageLine();
    const share = h("button", { type: "button", class: "quiet", onclick: () => run(share, message, async () => {
      try { await navigator.clipboard.writeText(WARN); } catch { throw new Error("瀏覽器不讓股伴複製。請打開下面的「看提醒的內容」，自己選起來複製。"); }
      return "複製好了，貼到 LINE 就能傳給家人";
    }) }, "複製提醒，傳給家人");
    fill(below, h("h2", {}, "真的遇到時"), h("p", {}, "不匯錢，不給密碼，離開群組。已經匯了，馬上打 165 或 110，對話和匯款紀錄都留著。"),
      traps < all && h("p", { class: "quiet" }, `整個劇本有 ${all} 個陷阱。用的是假錢，可以再玩一次，看看一路跟下去會怎樣。`),
      h("div", { class: "buttons" }, h("button", { type: "button", onclick: () => go([]) }, "再玩一次"), share, h("a", { class: "button quiet", href: "#learn/scams" }, "看防詐騙那一課")), message,
      why("看提醒的內容", h("p", {}, WARN)),
      why("資料來源", h("p", {}, "手法整理自第 8 課列出的證交所和警政署資料。人物、群組和 App 都是編的。"), h("p", {}, h("a", { href: script.stat.url, target: "_blank", rel: "noopener noreferrer" }, script.stat.title))));
  }

  show(false);
  return { node: h("div", { class: "page scam narrow" }, h("header", {}, h("div", { class: "heading" }, h("span", { class: "tag fake" }, "演練，用的是假錢"), h("a", { href: "#learn" }, "全部課程")), title, intro), purse, chat, below) };
}

const WARN = "提醒你小心假投資：1. 說保證賺、有內部消息的，是詐騙。2. 群組裡的人給你 App，還叫你匯錢到個人戶頭的，是詐騙。3. 要先付保證金或稅金才能領錢的，是詐騙。4. 先讓你領到一點錢，是為了騙更多。覺得怪怪的，或已經匯錢了，馬上打 165。";

// 學習頁上的入口
export const invite = (stat) => h("section", { class: "panel invite" }, h("div", {}, h("h2", {}, icon("shield"), "演練：走進一個假投資群組"), h("p", {}, stat.text, "用 10 萬元假錢走一遍，看你會在哪一步離開。")),
  h("a", { class: "button", href: "#learn/scam-group" }, memo.get(KEY)?.length ? "接著演練" : "開始演練"));
