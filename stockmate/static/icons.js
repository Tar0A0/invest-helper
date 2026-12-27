// 圖示與說明圖：全部是自己畫的 SVG。圖示 24 格、線寬一致；說明圖只用在能幫忙講清楚的地方。
import { svg } from "./ui.js";

const CIRCLE = "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z";
const ICON = {
  today: "M6 5h12a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zM4 10h16M8 3v4M16 3v4M9 15l2 2 4-4",
  learn: "M12 7C10 5.3 7 5 4 5.5v12c3-.5 6-.2 8 1.5 2-1.7 5-2 8-1.5v-12C17 5 14 5.3 12 7zM12 7v12",
  practice: "M4 6.5h16a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1zM12 14.7a2.7 2.7 0 1 0 0-5.4 2.7 2.7 0 0 0 0 5.4zM6.4 12h.01M17.6 12h.01",
  look: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM16.2 16.2 21 21M7.8 12.4l2.3-2.3 1.9 1.5 2.2-3",
  plan: "M6 21V4M6 4.5h11.5L15 8.7l2.5 4.3H6",
  company: "M5 21V5.5L13 3v18M13 9h6v12M3 21h18M8 9h2M8 13h2M8 17h2M16 13h.01M16 17h.01",
  earn: "M5 7c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3zM5 7v5c0 1.7 3.1 3 7 3s7-1.3 7-3V7M5 12v5c0 1.7 3.1 3 7 3s7-1.3 7-3v-5",
  price: "M3.5 12V4.5a1 1 0 0 1 1-1H12L20.5 12 12 20.5zM8 8h.01",
  move: "M12 3v18M6.5 8.5h11a3.5 3.5 0 0 1 0 7h-11a3.5 3.5 0 0 1 0-7z",
  decide: `${CIRCLE}M8 12.4l2.8 2.8L16 9.6`,
  good: `${CIRCLE}M8 12.4l2.8 2.8L16 9.6`,
  plain: `${CIRCLE}M8 12h8`,
  care: "M12 4 3 19.5h18zM12 10v4.4M12 17h.01",
  wrong: `${CIRCLE}M9 9l6 6M15 9l-6 6`,
  star: "m12 3.8 2.5 5.2 5.7.8-4.1 4 1 5.7L12 16.8l-5.1 2.7 1-5.7-4.1-4 5.7-.8z",
  ask: "M5 4.5h14a1.5 1.5 0 0 1 1.5 1.5v9a1.5 1.5 0 0 1-1.5 1.5h-7L7.5 20v-3.5H5A1.5 1.5 0 0 1 3.5 15V6A1.5 1.5 0 0 1 5 4.5zM8.5 10.5h.01M12 10.5h.01M15.5 10.5h.01",
  bot: "M6.5 8h11A1.5 1.5 0 0 1 19 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 17.5v-8A1.5 1.5 0 0 1 6.5 8zM12 4.5V8M9.5 12.5h.01M14.5 12.5h.01M9.5 15.8h5M2.5 12v3M21.5 12v3",
  chevron: "m6 9.5 6 6 6-6",
  close: "M6 6l12 12M18 6 6 18",
  plus: "M12 5v14M5 12h14",
  minus: "M5 12h14",
  clock: `${CIRCLE}M12 7.5V12l3 2`,
  bank: "M3.5 9.5 12 4.5l8.5 5zM6 10v7M10 10v7M14 10v7M18 10v7M3.5 20h17",
  bell: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15zM10 20.5h4",
  basket: "M4 10.5h16l-1.8 9H5.8zM8 10.5 11 4M16 10.5 13 4M9 14v2.5M12 14v2.5M15 14v2.5",
  ladder: "M7 3v18M17 3v18M7 7h10M7 12h10M7 17h10",
  percent: "M18 6 6 18M8 9.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zM16 17.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z",
  dip: "M3 6l5 5 3 7 4-6 6-3",
  spread: "M12 8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM5.5 21a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM12 21a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM18.5 21a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM12 8v8M10.5 7.5l-4 8.6M13.5 7.5l4 8.6",
  shield: "M12 3.5 19.5 6v6c0 4.5-3 7.3-7.5 8.5C7.5 19.3 4.5 16.5 4.5 12V6zM12 8v4.5M12 15.5h.01",
};

export const icon = (name) => svg("svg", { class: `icon ${name}`, viewBox: "0 0 24 24", "aria-hidden": "true" }, svg("path", { d: ICON[name] }));

// 8 課各用一個圖示
export const LESSON_ICON = { "what-is-stock": "basket", "place-order": "ladder", costs: "percent", "why-lose": "dip", "spread-out": "spread", "read-a-stock": "look", "when-to-sell": "bell", scams: "shield" };

// ------------------------------------------------------------ 說明圖

const block = (x, y, s, cls) => `<rect class="${cls} o" x="${x}" y="${y}" width="${s}" height="${s}" rx="4"/>`;
const crack = (x, y, s) => `<path class="o n" d="M${x + s * 0.55} ${y}l${-s * 0.2} ${s * 0.35} ${s * 0.25} ${s * 0.2} ${-s * 0.2} ${s * 0.45}"/>`;
const text = (x, y, words, cls = "", anchor = "middle") => `<text class="${cls}" x="${x}" y="${y}" text-anchor="${anchor}">${words}</text>`;

const ART = {
  share: () => [`<rect class="l o" x="44" y="34" width="120" height="112" rx="8"/><path class="o n" d="M74 34v112M104 34v112M134 34v112M44 62h120M44 90h120M44 118h120"/><rect class="w" x="136" y="64" width="26" height="24"/>
    <path class="o n dash" d="M168 76h40"/><rect class="a o" x="214" y="56" width="42" height="42" rx="6"/>`, text(104, 168, "一家公司"), text(235, 122, "1 股"), text(235, 143, "你買的一小塊", "small")],
  basket: () => [`<path class="o n thick" d="M92 98C92 18 228 18 228 98"/><circle class="a o" cx="140" cy="78" r="30"/><circle class="b o" cx="186" cy="72" r="19"/><circle class="l o" cx="104" cy="88" r="14"/><circle class="b o" cx="215" cy="88" r="13"/><circle class="l o" cx="166" cy="48" r="10"/><circle class="b o" cx="112" cy="58" r="9"/>
    <path class="w o" d="M62 98h196l-20 62H82z"/><path class="o n" d="M100 112l6 36M130 112l3 36M190 112l-3 36M220 112l-6 36"/>`, text(160, 137, "0050", "big"), text(140, 83, "台積電", "on small")],
  ladder: () => ["", ...[101, 100, 99, 98, 97].map((p, i) => `<path class="o ${p === 98 ? "blue" : "faint"}" d="M96 ${28 + i * 31}h92"/>${text(84, 33 + i * 31, p, p === 98 ? "blue" : "", "end")}`), `<path class="o n" d="M96 14v152M188 14v152"/><circle class="a o" cx="142" cy="90" r="9"/><path class="o n dash" d="M142 101v14"/>`,
    text(200, 95, "今天最低 99", "", "start"), text(200, 126, "你的限價 98", "blue", "start"), text(200, 147, "沒碰到，就沒買到", "small", "start")],
  fee: () => [`<rect class="l o" x="24" y="44" width="150" height="66" rx="6"/><circle class="w o" cx="99" cy="77" r="19"/>`, text(99, 83, "元"), `<rect class="b o" x="188" y="44" width="24" height="66" rx="4" transform="rotate(4 200 77)"/><rect class="b o" x="226" y="44" width="24" height="66" rx="4" transform="rotate(9 238 77)"/><rect class="b o" x="264" y="42" width="34" height="70" rx="4" transform="rotate(14 281 77)"/>`,
    text(99, 138, "10,000 元買進再賣出"), text(243, 138, "少掉約 58 元"), text(243, 159, "兩次手續費，加上稅", "small")],
  fall: () => [`<path class="o faint dash" d="M36 44h250"/><path class="o down thick" d="M40 44 138 138"/><path class="o up thick" d="M138 138 282 44"/><circle class="w o" cx="40" cy="44" r="6"/><circle class="w o" cx="138" cy="138" r="6"/><circle class="w o" cx="282" cy="44" r="6"/>`,
    text(40, 28, "100 元"), text(138, 166, "50 元"), text(282, 28, "100 元"), text(66, 110, "跌 50%", "down"), text(238, 110, "要漲 100%", "up")],
  spread: () => [block(40, 42, 84, "a"), crack(40, 42, 84), ...Array.from({ length: 20 }, (_, i) => { const x = 172 + (i % 5) * 24, y = 42 + Math.floor(i / 5) * 22; return block(x, y, 17, i === 7 ? "a" : "b") + (i === 7 ? crack(x, y, 17) : ""); }), text(82, 154, "全買一家"), text(229, 154, "分給很多家"), text(82, 173, "它出事，傷很重", "small"), text(229, 173, "一家出事，傷一點", "small")],
  steps: () => [`<path class="o faint" d="M36 80h248"/>`, ...["公司", "獲利", "貴不貴", "漲跌", "買不買"].map((t, i) => `<circle class="${i === 4 ? "a" : "w"} o" cx="${36 + i * 62}" cy="80" r="21"/>${text(36 + i * 62, 87, i + 1, i === 4 ? "on big" : "big")}${text(36 + i * 62, 126, t, "small")}`)],
  stop: () => [`<path class="o blue dash" d="M30 104h262"/><path class="o n thick" d="M34 62l30-22 28 26 26-18 24 34 26 22"/><path class="o faint dash" d="M168 104l26 22 24-10 26 32"/><circle class="a o" cx="168" cy="104" r="9"/>`,
    text(34, 86, "100 元買", "small", "start"), text(292, 95, "停損價 92", "blue", "end"), text(176, 82, "跌到就賣", "small", "start"), text(150, 156, "後面再跌，跟你沒關係了", "small")],
  chat: () => [`<rect class="w o" x="40" y="10" width="132" height="160" rx="14"/><path class="o n" d="M92 22h28"/><rect class="l" x="52" y="36" width="92" height="26" rx="8"/><rect class="l" x="52" y="70" width="80" height="26" rx="8"/><rect class="b o" x="52" y="104" width="108" height="42" rx="8"/>`,
    text(98, 54, "老師報明牌", "small"), text(92, 88, "保證獲利", "small"), text(106, 122, "先付保證金", "small"), text(106, 139, "才能領錢", "small"), `<circle class="w o thick" cx="236" cy="70" r="34"/><path class="o n thick" d="M212 94l48-48"/>`, text(236, 134, "不付錢，離開"), text(236, 156, "打 165 問", "blue")],
  rest: () => [`<rect class="w o" x="40" y="34" width="112" height="108" rx="10"/><path class="a" d="M42 60V44a8 8 0 0 1 8-8h92a8 8 0 0 1 8 8v16z"/><path class="o n" d="M40 60h112M68 26v18M124 26v18"/><path class="o blue thick" d="M74 100l16 16 30-32"/><path class="w o" d="M192 90h72v28a26 26 0 0 1-26 26h-20a26 26 0 0 1-26-26z"/><path class="o n" d="M264 98h8a12 12 0 0 1 0 24h-9M182 152h92"/><path class="o faint" d="M212 76c-6-8 6-12 0-20M236 76c-6-8 6-12 0-20"/>`],
  plan: () => [`<path class="o blue thick dash" d="M44 122C100 122 86 78 148 78s60-24 106-24"/><path class="o n thick" d="M262 58V14"/><path class="a o" d="M262 14h42l-10 13 10 13h-42z"/><circle class="a o" cx="44" cy="122" r="17"/><circle class="w o" cx="148" cy="78" r="17"/><circle class="w o" cx="254" cy="60" r="17"/>`,
    text(44, 128, 1, "on"), text(148, 84, 2), text(254, 66, 3), text(44, 162, "定計畫"), text(148, 118, "上第一課"), text(254, 100, "用假錢"), text(254, 119, "買第一筆")],
  mystery: () => [`<path class="o n" d="M46 156h228"/><rect class="b o" x="62" y="92" width="50" height="64" rx="4"/><rect class="b o" x="208" y="78" width="50" height="78" rx="4"/><path class="o n" d="M78 110h18M78 128h18M224 98h18M224 116h18M224 134h18"/><rect class="w o" x="112" y="26" width="96" height="130" rx="8"/>
    <path class="o faint" d="M114 58l30-30M114 92l64-64M114 126l92-92M118 154l88-88M152 154l54-54M186 154l20-20"/><circle class="a o" cx="160" cy="88" r="30"/>`, text(160, 98, "？", "on big")],
  bill: () => [`<rect class="w o" x="62" y="34" width="190" height="96" rx="10" transform="rotate(-5 157 82)"/><rect class="s o" x="56" y="46" width="190" height="96" rx="10"/><circle class="w o" cx="151" cy="94" r="28"/><path class="o n" d="M74 64h18M74 124h18M210 64h18M210 124h18"/>`, text(151, 104, "假", "big")],
  lens: () => [`<path class="o faint" d="M36 150h170"/><rect class="l o" x="48" y="104" width="22" height="46" rx="3"/><rect class="l o" x="84" y="78" width="22" height="72" rx="3"/><rect class="a o" x="120" y="92" width="22" height="58" rx="3"/><rect class="l o" x="156" y="52" width="22" height="98" rx="3"/><circle class="o n thick" cx="190" cy="78" r="46"/><path class="o n fat" d="M224 112l40 40"/>`],
};
const LESSON_ART = { "what-is-stock": { 0: "share", 2: "basket", 3: "basket" }, "place-order": { 2: "ladder" }, costs: { 0: "fee", 2: "fee", 3: "fee" }, "why-lose": { 2: "fall" }, "spread-out": { 0: "spread", 1: "spread" }, "read-a-stock": { 0: "steps" }, "when-to-sell": { 1: "stop" }, scams: { 1: "chat", 2: "chat" } };

// 內容全是上面的固定文字，沒有伺服器的資料，所以可以用 innerHTML
export function art(name) {
  if (!ART[name]) return null;
  const node = svg("svg", { class: "art", viewBox: "0 0 320 180", "aria-hidden": "true" });
  node.innerHTML = ART[name]().join("");
  return node;
}
export const lessonArt = (id, card) => art(LESSON_ART[id]?.[card]);
export const lessonCover = (id) => art(Object.values(LESSON_ART[id] || {})[0]);
