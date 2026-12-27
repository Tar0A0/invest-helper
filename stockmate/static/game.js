// 時光機：用真實的歷史股價，幾分鐘玩兩年。抽哪一檔、哪一段由伺服器決定（game.py），買賣在這裡算，和練習帳戶完全分開。
import { api, code, fill, h, memo, messageLine, move, phrases, run, svg, why, yuan } from "./ui.js";
import { art, icon } from "./icons.js";
import { lines } from "./charts.js";

const START = 100000, ONCE = 10000, FIXED_TURNS = 10, BIG_FALL = 15, SMALL_LOSS = 10000, SPREAD = 5;
const KINDS = { etf: "0050", mystery: "神秘公司" }, NAMES = { etf: " 0050", mystery: "神秘公司" }, TAX = { etf: 0.001, mystery: 0.003 };
const roundKey = (kind) => `game-${kind}`, scoreKey = (kind) => `game-score-${kind}`;
const month = (day) => { const [y, m] = day.split("-").map(Number); return `${y} 年 ${m} 月`; };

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

// ------------------------------------------------------------ 年代卡：還不知道的數字蓋著斜線，揭曉時才翻開

const flaps = (text) => [...text].map((ch) => (/[\d?]/.test(ch) ? h("i", { class: ch === "?" ? "flap hidden-digit" : "flap" }, ch) : h("span", {}, ch)));
const stamp = (day) => { const [y, m] = day.split("-"); return `${y}年${m}月`; };
const plate = (top, dates, label) => h("div", { class: "plate" }, top, h("div", { class: "dates", role: "img", "aria-label": label }, dates.map((d, i) => h("p", {}, i ? h("span", {}, "到") : null, flaps(d)))));

// ------------------------------------------------------------ 股價圖：斜線的部分是還沒發生的

function picture(round, s) {
  const phone = matchMedia("(max-width: 760px)").matches, [width, height] = phone ? [334, Math.max(160, Math.min(236, innerHeight - 480))] : [768, 310], { prices, before, step, weeks } = round, end = prices.length - 1;
  const seen = prices.slice(0, s.at + 1), low = Math.min(...seen, 100), high = Math.max(...seen, 100), pad = Math.max(3, (high - low) * 0.1);
  const left = 36, right = width - (s.over ? 14 : 62), floor = height - 34;
  const x = (i) => left + (i / end) * (right - left), y = (v) => floor - 6 - ((v - low + pad) / (high - low + 2 * pad)) * (floor - 12), base = y(100);
  const path = (from, to) => prices.slice(from, to + 1).map((v, i) => `${i ? "L" : "M"}${x(from + i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
  const fresh = Math.max(before, s.at - step), nowX = x(s.at), nowY = y(s.price), peak = seen.indexOf(Math.max(...seen)), top = y(prices[peak]);
  const area = `${path(before, s.at)}L${nowX} ${base}L${x(before)} ${base}Z`;
  const words = (cls, tx, ty, text, anchor = "middle") => svg("text", { class: cls, x: tx, y: ty, "text-anchor": anchor }, text);
  const clip = (id, from, to) => svg("clipPath", { id }, svg("rect", { x: 0, y: from, width, height: Math.max(0, to - from) }));
  return svg("svg", { class: "ride", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `股價走勢。開始玩的時候是 100，${s.over ? "最後" : "現在"}是 ${Math.round(s.price)}。` },
    svg("defs", {}, clip("ride-above", 0, base), clip("ride-below", base, height),
      svg("pattern", { id: "ride-unknown", width: 9, height: 9, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, svg("line", { x1: 0, x2: 0, y1: 0, y2: 9 }))),
    s.over ? null : svg("rect", { class: "unknown", x: nowX, y: 0, width: width - nowX, height: floor, fill: "url(#ride-unknown)" }),
    svg("path", { class: "above", d: area, "clip-path": "url(#ride-above)" }), svg("path", { class: "below", d: area, "clip-path": "url(#ride-below)" }),
    svg("line", { class: "level", x1: left, x2: s.over ? right : width, y1: base, y2: base }), words("axis", left - 7, base + 5, "100", "end"),
    svg("line", { class: "floor", x1: x(before), x2: x(end), y1: floor, y2: floor }),
    Array.from({ length: s.turns + 1 }, (_, i) => svg("line", { class: i <= s.t ? "tick done" : "tick", x1: x(before + i * step), x2: x(before + i * step), y1: floor - 3, y2: floor + 3 })),
    s.over ? [words("axis", x(before), height - 8, month(weeks[before]), "start"), words("axis", right, height - 8, month(weeks.at(-1)), "end")]
      : [svg("rect", { class: "pin", x: nowX - 3.5, y: floor - 9, width: 7, height: 18, rx: 3.5 }), s.t === 1 ? null : words("axis", x(before), height - 8, "開始"), s.t > 22 ? null : words("axis", x(end), height - 8, "結束")],
    svg("path", { class: "history", d: path(0, before) }), svg("path", { class: "price", d: path(before, fresh) }), s.at > fresh ? svg("path", { class: "price new", pathLength: 1, d: path(fresh, s.at) }) : null,
    s.marks.map(([i, sold]) => { const tip = y(prices[i]) + (sold ? -11 : 11), way = sold ? -1 : 1; return svg("path", { class: sold ? "sold" : "bought", d: `M${x(i)} ${tip}l-6.5 ${way * 11}h13z` }); }),
    !s.over && s.fall > BIG_FALL ? [svg("path", { class: "drop", d: `M${x(peak)} ${top}H${nowX + 12}M${nowX + 12} ${top}V${nowY - 14}` }), words("fall", nowX + 19, Math.min((top + nowY) / 2 + 2, nowY - 20), `−${Math.round(s.fall)}%`, "start")] : null,
    svg("circle", { cx: nowX, cy: nowY, r: 6 }),
    s.over ? null : [svg("rect", { class: "badge", x: nowX + 11, y: nowY - 12, width: 42, height: 24, rx: 7 }), words("badgetext", nowX + 32, nowY + 5.5, Math.round(s.price))]);
}

const marker = (cls, d, text) => h("span", {}, svg("svg", { class: "ride marker", viewBox: "0 0 16 14", "aria-hidden": "true" }, svg("path", { class: cls, d })), text);
const KEY = () => [marker("bought", "M8 1.5l6.5 11h-13z", "買進"), marker("sold", "M8 12.5l6.5 -11h-13z", "賣光")];

// ------------------------------------------------------------ 一局

const deal = async (kind) => { const saved = { round: await api(`/api/game?kind=${kind}`), picks: [] }; memo.set(roundKey(kind), saved); return saved; };

export async function open(kind) {
  if (!KINDS[kind]) kind = "etf";
  const other = kind === "etf" ? "mystery" : "etf", old = memo.get(roundKey(kind));
  let { round, picks } = old?.round?.prices ? old : await deal(kind);
  let last = 0;
  const title = h("h1", { tabindex: "-1", "data-short": "時光機" }), stage = h("div", { class: "ridepage" });
  const message = messageLine(), now = h("div", { class: "ridenow", role: "status" }), graph = h("div", {}), card = h("div", { class: "platebox" }), sums = h("dl", { class: "ridesums" });
  const LABEL = { buy: "買 1 萬元", all: "全部買進", hold: "放著", sell: "賣光" };
  const buttons = Object.fromEntries(Object.entries(LABEL).map(([pick, text]) => [pick, h("button", { type: "button", class: "quiet", onclick: () => choose(pick) }, h("b", {}, text), " ", h("small", {}))]));
  const table = [h("section", { class: "panel sheet" }, h("div", { class: "console" }, card, now, sums), graph, h("p", { class: "quiet key-line" }, KEY(), h("span", {}, h("i", { class: "swatch" }), "還沒發生")), h("div", { class: "picksrow" }, Object.values(buttons))),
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
    if (s.over) { finish(s, moved); if (moved) { scrollTo(0, 0); title.focus({ preventScroll: true }); } return; }
    title.textContent = `第 ${s.t + 1} 回合，共 ${s.turns} 回合`;
    title.className = "";
    fill(card, plate(title, ["20??年??月"], "年份和月份還沒揭曉"));
    const prev = s.t ? s.at - round.step : 0, big = s.fall > BIG_FALL;
    fill(now, h("p", {}, s.t ? "這 4 週 " : "之前半年 ", move((s.price / round.prices[prev] - 1) * 100)),
      h("p", { class: big ? "alarm" : "quiet" }, big && icon("care"), phrases(big ? `從最高點跌了 ${Math.round(s.fall)}%，你要怎麼做？` : "接下來 4 週，你要怎麼做？")));
    fill(graph, picture(round, s));
    fill(sums, h("div", {}, h("dt", {}, "總共"), h("dd", {}, yuan(s.mine), " ", move((s.mine / START - 1) * 100))), h("div", {}, h("dt", {}, "現金"), h("dd", {}, yuan(s.me.cash))), h("div", {}, h("dt", {}, "股票"), h("dd", {}, yuan(s.mine - s.me.cash))));
    const note = { buy: "分批買", all: yuan(s.me.cash), hold: "等 4 週", sell: yuan(s.mine - s.me.cash) };
    for (const [pick, button] of Object.entries(buttons)) button.lastChild.textContent = note[pick];
    const can = usable(s.me), focused = document.activeElement;
    for (const [pick, button] of Object.entries(buttons)) button.disabled = !can[pick];
    if (focused?.disabled) buttons.hold.focus({ preventScroll: true });
    if (table[0].parentNode !== stage) stage.replaceChildren(...table);
  }

  const again = (label, next, cls = "") => { const button = h("button", { type: "button", class: cls, onclick: () => run(button, message, async () => { ({ round, picks } = await deal(next)); show(true); scrollTo(0, 0); title.focus({ preventScroll: true }); }, "正在抽…") }, label); return button; };

  function finish(s, moved) {
    const { stats, weeks, before } = round, from = weeks[before], to = weeks.at(-1), total = memo.get(scoreKey(kind)) || { n: 1, stars: 0, wins: 0 }, gain = s.mine - START;
    title.className = "result-line";
    title.replaceChildren(h("span", {}, gain < 0 ? "你賠了" : "你賺了"), " ", h("b", { class: gain < 0 ? "down" : "up" }, yuan(Math.abs(gain))));
    const second = !s.held ? "整局都沒有買" : kind === "etf" ? (!s.stars[1] ? "大跌時賣光了" : s.fell ? "大跌時沒有賣光" : "手上有股票時沒有遇到大跌")
      : gain >= 0 ? "最後沒有賠錢" : s.stars[1] ? "賠的沒有超過 1 萬元" : "賠超過 1 萬元";
    const star = (on, text) => h("li", { class: on ? "on" : "" }, icon("star"), h("span", {}, text, h("span", { class: "sr" }, on ? "，得到 1 顆星" : "，沒有得到星星")));
    const figure = (value, text) => h("li", {}, h("b", {}, value), h("span", {}, text));
    stage.replaceChildren(
      h("section", { class: `panel sheet reveal ${moved ? "opening" : ""}` },
        h("div", { class: "answer-row" }, plate(h("p", { class: "platetop" }, kind === "etf" ? "這是 0050" : `神秘公司是${round.name} ${code(round.symbol)}`), [stamp(from), stamp(to)], `${month(from)}到 ${month(to)}`),
          h("div", { class: "verdict-side" }, title, h("p", {}, `固定買 0050 的話，會${s.plan < START ? "賠" : "賺"} ${yuan(Math.abs(s.plan - START))}。${s.won ? "這一局你贏了它。" : "這一局你沒有贏過它。"}`))),
        h("ul", { class: "stars" }, star(true, "玩完一局"), star(s.stars[1], second), star(s.stars[2], kind === "etf" ? (s.stars[2] ? `分 ${SPREAD} 次以上買進` : `沒有分 ${SPREAD} 次以上買進`) : s.won ? "贏過固定買 0050" : "沒有贏過固定買 0050")),
        h("div", { class: "buttons" }, again("再玩一局", kind), h("a", { class: "button quiet", href: `#practice/game/${other}` }, `玩${NAMES[other]}`), h("a", { href: "#practice" }, "回練習頁")), message,
        h("h2", { class: "sub" }, "你在哪裡買賣"), picture(round, s), h("p", { class: "quiet key-line" }, KEY())),
      h("section", { class: "panel sheet" }, h("h2", {}, "和固定買 0050 比"), h("p", {}, `固定買：前 ${FIXED_TURNS} 回合每次買 1 萬元 0050，之後都不賣。`),
        lines("你和固定買 0050 賺賠幾 %", s.curve, [{ key: "me", name: "你", short: "你", index: 1 }, { key: "etf", name: "固定買 0050", short: "固定買", index: 2 }])),
      h("section", { class: "panel sheet" }, h("h2", {}, "玩一局看運氣，玩很多局才看得出來"),
        h("p", {}, `${kind === "etf" ? "0050 " : "神秘公司"}這一關，你玩了 ${total.n} 局，拿到 ${total.stars} 顆星，${total.wins} 次贏過固定買。`),
        h("p", {}, "我們把每一段都算過。從頭放到尾的話："),
        h("ul", { class: "odds" }, kind === "etf" ? [figure(`${stats.etf_rise}%`, "最後是賺的"), figure(`${stats.etf_fall}%`, "中間從最高點跌超過 15%")] : [figure(`${stats.beat}%`, "贏過同時間的 0050"), figure(`${stats.lose}%`, "最後賠錢")]),
        h("p", {}, kind === "etf" ? "這 10 年台股漲很多，以後不一定一樣。" : "抽到哪一家是運氣，贏一次不代表會挑股票。"),
        h("p", { class: "quiet" }, `時段${kind === "etf" ? "" : "和公司都"}是隨機抽的${kind === "etf" ? "" : "，公司來自當年成交最多的 60 檔，也包含後來下市（不能再買賣）的"}。股價已經把股利算進去。你的成績扣了手續費和稅，整體的 % 沒有扣。`)));
  }

  show(false);
  return {
    leave: () => { if (replay(round, picks).over) memo.set(roundKey(kind), null); }, // 玩完離開，下次就是新的一局
    node: h("div", { class: "page practice game narrow" }, h("div", { class: "heading" }, h("p", { class: "where" }, h("span", { class: "tag fake" }, icon("practice"), "假錢"), h("b", {}, `時光機：${KINDS[kind]}`)), h("a", { href: "#practice" }, "回練習頁")),
      stage),
  };
}

// 練習頁最上面的入口
export function invite() {
  const card = (kind, picture, text) => { const s = memo.get(scoreKey(kind)); return h("li", {}, art(picture), h("h3", {}, KINDS[kind]), h("p", {}, text), h("p", { class: "quiet" }, s ? phrases(`${s.n} 局，${s.stars} 顆星，${s.wins} 次贏過固定買`) : "還沒玩過"),
    h("a", { class: "button", href: `#practice/game/${kind}` }, memo.get(roundKey(kind))?.picks?.length ? "接著玩" : `玩${NAMES[kind]}`)); };
  return h("section", { class: "gamecard" }, h("div", { class: "pitch" }, plate(h("p", { class: "platetop" }, "時光機"), ["20??年??月"], "年份先不告訴你"), h("h2", {}, "回到過去，玩兩年股市"), h("p", {}, "股價是真的，但先不告訴你是哪幾年。每 4 週決定一次：買、放著，還是賣光。")),
    h("ul", {}, card("etf", "basket", "一次買台灣最大的 50 家公司。遇到大跌，你撐得住嗎？"), card("mystery", "mystery", "只押一家公司，名字玩完才揭曉。贏得過 0050 嗎？")));
}
