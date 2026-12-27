// 時光機：用真實的歷史股價，幾分鐘玩兩年。抽哪一檔、哪一段由伺服器決定（game.py），買賣在這裡算，和練習帳戶完全分開。
import { api, code, fill, h, memo, messageLine, move, phrases, run, svg, why, yuan } from "./ui.js";
import { icon } from "./icons.js";
import { lines } from "./charts.js";

const START = 100000, ONCE = 10000, FIXED_TURNS = 10, BIG_FALL = 15, SMALL_LOSS = 10000, SPREAD = 5;
const KINDS = { etf: "0050", mystery: "神秘公司" }, NAMES = { etf: " 0050", mystery: "神秘公司" }, TAX = { etf: 0.001, mystery: 0.003 };
const roundKey = (kind) => `game-${kind}`, scoreKey = (kind) => `game-score-${kind}`;
const month = (day) => { const [y, m] = day.split("-").map(Number); return `${y} 年 ${m} 月`; };
const gained = (v) => `${v < 0 ? "賠" : "賺"}了 ${yuan(Math.abs(v))}`;

const RULES = { etf: ["玩完一局", `從最高點跌超過 ${BIG_FALL}% 時，沒有賣光`, `分 ${SPREAD} 次以上買進，不一次押完`], mystery: ["玩完一局", "有買，而且最後賠的沒超過 1 萬元", "贏過固定買 0050：前 10 回合每次買 1 萬元，之後都不賣"] };

// ------------------------------------------------------------ 算錢

const cost = (amount, rate) => Math.floor(amount * rate + 1e-6);
const fee = (amount) => Math.max(1, cost(amount, 0.001425));
const worth = (a, price) => a.cash + Math.floor(a.units * price + 1e-6);

// 花掉的錢已經包含手續費；股數可以有小數，因為價格是換算過的
function trade(a, pick, price, tax) {
  if (pick === "sell") { const got = Math.floor(a.units * price + 1e-6); a.cash += got - fee(got) - cost(got, tax); a.units = 0; }
  if (pick === "buy" || pick === "all") { const spend = pick === "all" ? a.cash : ONCE; a.units += (spend - fee(spend)) / price; a.cash -= spend; }
}
const usable = (a) => ({ buy: a.cash >= ONCE, all: a.cash >= 100, hold: true, sell: a.units > 0 });

// 從頭照著選過的走一遍。at 是現在在第幾週
export function replay(round, picks) {
  const { prices, etf, before, step, kind } = round, turns = (prices.length - 1 - before) / step;
  const me = { cash: START, units: 0 }, fixed = { cash: START, units: 0 }, curve = [], marks = [];
  let held = false, panic = false, fell = false, buys = 0;
  for (let t = 0; ; t++) {
    const at = before + t * step, price = prices[at], fall = (1 - price / Math.max(...prices.slice(0, at + 1))) * 100;
    const mine = worth(me, price), plan = worth(fixed, etf[at]);
    curve.push([round.weeks[at], (mine / START - 1) * 100, (plan / START - 1) * 100]);
    if (t === turns || t === picks.length) {
      const good = held && (kind === "etf" ? !panic : mine >= START - SMALL_LOSS);
      // 0050 不拿輸贏給星：第一回合就全部買進最容易贏，那是最不該養成的習慣
      return { t, turns, at, price, fall, me, mine, plan, curve, marks, fell, held, won: mine > plan, over: t === turns, stars: [true, good, kind === "etf" ? buys >= SPREAD : mine > plan] };
    }
    const pick = picks[t];
    if (fall > BIG_FALL && me.units) { fell = true; if (pick === "sell") panic = true; }
    if (pick !== "hold") marks.push([at, pick === "sell"]);
    if (pick === "buy" || pick === "all") buys += 1;
    trade(me, pick, price, TAX[kind]);
    if (t < FIXED_TURNS) trade(fixed, "buy", etf[at], TAX.etf);
    held ||= me.units > 0;
  }
}

// ------------------------------------------------------------ 股價圖：只畫到現在，右邊留白給還沒發生的

function picture(round, s) {
  const [width, height] = matchMedia("(max-width: 760px)").matches ? [360, 210] : [760, 270], end = round.prices.length - 1;
  const seen = round.prices.slice(0, s.at + 1), low = Math.min(...seen), high = Math.max(...seen), pad = Math.max(4, (high - low) * 0.12);
  const x = (i) => 6 + (i / end) * (width - 20), y = (v) => height - 8 - ((v - low + pad) / (high - low + 2 * pad)) * (height - 16);
  const path = (from, to) => round.prices.slice(from, to + 1).map((v, i) => `${i ? "L" : "M"}${x(from + i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
  const fresh = Math.max(round.before, s.at - round.step);
  return svg("svg", { class: "ride", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `股價走勢。開始玩的時候是 100，現在是 ${Math.round(s.price)}。` },
    svg("path", { class: "past", d: path(0, round.before) }), svg("line", { class: "startline", x1: x(round.before), x2: x(round.before), y1: 4, y2: height - 4 }),
    svg("path", { d: path(round.before, fresh) }), s.at > fresh && svg("path", { class: "new", pathLength: 1, d: path(fresh, s.at) }) || null,
    s.marks.map(([i, sold]) => { const top = y(round.prices[i]) + (sold ? -9 : 9), way = sold ? -1 : 1; return svg("path", { class: sold ? "sold" : "bought", d: `M${x(i)} ${top}l-6 ${way * 11}h12z` }); }),
    svg("circle", { cx: x(s.at), cy: y(s.price), r: 5 }));
}

// ------------------------------------------------------------ 一局

const deal = async (kind) => { const saved = { round: await api(`/api/game?kind=${kind}`), picks: [] }; memo.set(roundKey(kind), saved); return saved; };

export async function open(kind) {
  if (!KINDS[kind]) kind = "etf";
  const other = kind === "etf" ? "mystery" : "etf", old = memo.get(roundKey(kind));
  let { round, picks } = old?.round?.prices ? old : await deal(kind);
  let last = 0;
  const title = h("h1", { tabindex: "-1", "data-short": "時光機" }), bar = h("div", { class: "bar", "aria-hidden": "true" }), stage = h("div", { class: "ridepage" });
  const message = messageLine(), now = h("div", { class: "ridenow", role: "status" }), graph = h("div", {}), level = h("p", { class: "quiet" }), sums = h("dl", { class: "ridesums" });
  const LABEL = { buy: "買 1 萬元", all: "全部買進", hold: "放著", sell: "賣光" };
  const buttons = Object.fromEntries(Object.entries(LABEL).map(([pick, text]) => [pick, h("button", { type: "button", class: "quiet", onclick: () => choose(pick) }, text)]));
  const table = [h("section", { class: "panel" }, now, graph, level), h("section", { class: "panel" }, sums, h("div", { class: "picksrow" }, Object.values(buttons))),
    why("怎麼拿 3 顆星？", h("ul", { class: "rules" }, RULES[kind].map((x) => h("li", {}, icon("star"), x))))];

  function choose(pick) {
    if (Date.now() - last < 150) return; // 連點兩下不要跳過一回合
    last = Date.now();
    picks = [...picks, pick];
    memo.set(roundKey(kind), { round, picks });
    const s = replay(round, picks);
    if (s.over) {
      const score = memo.get(scoreKey(kind)) || { n: 0, stars: 0, wins: 0 };
      memo.set(scoreKey(kind), { n: score.n + 1, stars: score.stars + s.stars.filter(Boolean).length, wins: score.wins + (s.won ? 1 : 0) });
    }
    show(true);
  }

  function show(moved) {
    const s = replay(round, picks);
    bar.replaceChildren(...Array.from({ length: s.turns }, (_, i) => h("i", { class: i < s.t ? "past" : i === s.t ? "now" : "" })));
    if (s.over) { finish(s); if (moved) { scrollTo(0, 0); title.focus({ preventScroll: true }); } return; }
    title.textContent = `第 ${s.t + 1} 回合，共 ${s.turns} 回合`;
    const prev = s.t ? s.at - round.step : 0;
    fill(now, h("p", {}, s.t ? "這 4 週 " : "開始玩之前的半年 ", move((s.price / round.prices[prev] - 1) * 100)),
      s.fall > BIG_FALL && h("p", { class: "warnline" }, icon("care"), h("b", {}, `從最高點跌了 ${Math.round(s.fall)}%，你要怎麼做？`)));
    fill(graph, picture(round, s));
    level.textContent = `價錢從 100 開始，現在 ${Math.round(s.price)}。▲ 買 ▼ 賣`;
    fill(sums, h("div", {}, h("dt", {}, "總共"), h("dd", {}, yuan(s.mine), " ", move((s.mine / START - 1) * 100))), h("div", {}, h("dt", {}, "現金"), h("dd", {}, yuan(s.me.cash))), h("div", {}, h("dt", {}, "股票"), h("dd", {}, yuan(s.mine - s.me.cash))));
    const can = usable(s.me), focused = document.activeElement;
    for (const [pick, button] of Object.entries(buttons)) button.disabled = !can[pick];
    if (focused?.disabled) buttons.hold.focus({ preventScroll: true });
    if (table[0].parentNode !== stage) stage.replaceChildren(...table);
  }

  const again = (label, next, cls = "") => { const button = h("button", { type: "button", class: cls, onclick: () => run(button, message, async () => { ({ round, picks } = await deal(next)); show(true); }, "正在抽…") }, label); return button; };

  function finish(s) {
    const { stats, weeks, before } = round, from = month(weeks[before]), to = month(weeks.at(-1)), total = memo.get(scoreKey(kind)) || { n: 1, stars: 0, wins: 0 };
    title.replaceChildren(...phrases(`你${gained(s.mine - START)}`));
    const second = !s.held ? "整局都沒有買" : kind === "etf" ? (!s.stars[1] ? "大跌時賣光了" : s.fell ? "大跌時沒有賣光" : "手上有股票時沒有遇到大跌")
      : s.stars[1] ? "賠的沒有超過 1 萬元" : "賠超過 1 萬元";
    const star = (on, text) => h("li", { class: on ? "on" : "" }, icon("star"), h("span", {}, text, h("span", { class: "sr" }, on ? "，得到 1 顆星" : "，沒有得到星星")));
    stage.replaceChildren(
      h("section", { class: "panel reveal" }, h("h2", {}, kind === "etf" ? `這是 0050，${from}到 ${to}` : `神秘公司是${round.name}（${code(round.symbol)}），${from}到 ${to}`),
        h("p", {}, `如果前 ${FIXED_TURNS} 回合每次買 1 萬元 0050，之後都不賣，會${gained(s.plan - START).replace("了", "")}。這種買法下面叫「固定買」，這一局你${s.won ? "贏了它" : "沒有贏過它"}。`),
        h("ul", { class: "stars" }, star(true, "玩完一局"), star(s.stars[1], second), star(s.stars[2], kind === "etf" ? (s.stars[2] ? `分 ${SPREAD} 次以上買進` : `沒有分 ${SPREAD} 次以上買進`) : s.won ? "贏過固定買 0050" : "沒有贏過固定買 0050")),
        h("div", { class: "buttons" }, again("再玩一局", kind), h("a", { class: "button quiet", href: `#practice/game/${other}` }, `玩${NAMES[other]}`), h("a", { href: "#practice" }, "回練習頁")), message),
      h("section", { class: "panel" }, h("h2", {}, "你在哪裡買賣"), picture(round, s), h("p", { class: "quiet" }, "▲ 買　▼ 賣　虛線左邊是開始玩之前")),
      h("section", { class: "panel" }, h("h2", {}, "和固定買 0050 比"), lines("你和固定買 0050 賺賠幾 %", s.curve, [{ key: "me", name: "你", short: "你", index: 1 }, { key: "etf", name: "固定買 0050", short: "固定買", index: 2 }])),
      h("section", { class: "panel" }, h("h2", {}, "玩一局看運氣，玩很多局才看得出來"),
        h("p", {}, `${kind === "etf" ? "0050 " : "神秘公司"}這一關，你玩了 ${total.n} 局，拿到 ${total.stars} 顆星，${total.wins} 次贏過固定買。`),
        h("p", {}, kind === "etf" ? `把每一段都算過：從頭放到尾的話，0050 有 ${stats.etf_rise}% 的時段最後是賺的，但有 ${stats.etf_fall}% 中間從最高點跌超過 15%。這 10 年台股漲很多，以後不一定一樣。`
          : `把每一段都算過：從頭放到尾的話，只有 ${stats.beat}% 贏過同時間的 0050，${stats.lose}% 最後賠錢。抽到哪一家是運氣，贏一次不代表會挑股票。`),
        h("p", { class: "quiet" }, `時段${kind === "etf" ? "" : "和公司都"}是隨機抽的${kind === "etf" ? "" : "，公司來自當年成交最多的 60 檔，也包含後來下市（不能再買賣）的"}。股價已經把股利算進去。你的成績扣了手續費和稅，整體的 % 沒有扣。`)));
  }

  show(false);
  return {
    leave: () => { if (replay(round, picks).over) memo.set(roundKey(kind), null); }, // 玩完離開，下次就是新的一局
    node: h("div", { class: "page practice game narrow" }, h("div", { class: "heading" }, h("p", { class: "fakebar" }, h("span", { class: "tag fake" }, icon("practice"), "假錢"), `時光機：${KINDS[kind]}`), h("a", { href: "#practice" }, "回練習頁")),
      title, bar, stage),
  };
}

// 練習頁最上面的入口
export function invite() {
  const card = (kind, text) => { const s = memo.get(scoreKey(kind)); return h("div", {}, h("h3", {}, KINDS[kind]), h("p", {}, text), s && h("p", { class: "quiet" }, icon("star"), `${s.n} 局，${s.stars} 顆星，${s.wins} 次贏過固定買`),
    h("a", { class: "button", href: `#practice/game/${kind}` }, memo.get(roundKey(kind))?.picks?.length ? "接著玩" : `玩${NAMES[kind]}`)); };
  return h("section", { class: "panel gamecard" }, h("div", {}, h("h2", {}, icon("clock"), "時光機：幾分鐘玩兩年股市"), h("p", {}, "股價是真的，但先不告訴你是哪幾年。每 4 週決定一次：買、放著，還是賣光。")),
    card("etf", "一次買台灣最大的 50 家公司。遇到大跌，你撐得住嗎？"), card("mystery", "只押一家公司，名字玩完才揭曉。贏得過 0050 嗎？"));
}
