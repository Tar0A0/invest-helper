// 今天：先一件要做的事，再看整個股市和我的股票
import { HORIZONS, api, choices, code, dayName, h, memo, move, num, part, pct, phrases, share, taipeiDay, when, why } from "./ui.js";
import { art, icon, lessonCover } from "./icons.js";
import { chance, hitTimes, range, rangeGuide, spark, strip, widest } from "./charts.js";
import { closePath, loadPath, track } from "./path.js";

export async function open(_, getLive) {
  let [data, path] = await Promise.all([api("/api/today"), loadPath()]);
  let days = String(memo.get("horizon") || 20), side = "top", all = false, after = "5";
  const root = h("div", { class: "page today" });
  const parts = { hero: part((...x) => heroView(...x, () => { closePath(); path = null; draw(); })), market: part(marketView), scan: part(scanView), follow: part(followView), mine: part(mineView), extremes: part(extremesView), events: part(eventsView), digest: part(digestView), demo: part(demoView) };
  const picker = choices("看多久以後", "horizon", Object.entries(HORIZONS), days, (next) => {
    days = next;
    memo.set("horizon", days);
    draw();
    root.classList.add("enter");
    setTimeout(() => root.classList.remove("enter"), 1400);
  }, "bare");
  const sides = choices("看哪一邊", "side", [["top", "漲最多"], ["bottom", "跌最多"]], side, (next) => { side = next; draw(); }, "bare full");
  const later = choices("看多久以後的結果", "after", [["5", HORIZONS[5]], ["20", HORIZONS[20]]].map(([v, t]) => [v, `${t}後`]), after, (next) => { after = next; draw(); }, "bare");
  const more = h("button", { type: "button", class: "link", onclick: () => { all = !all; draw(); } });

  function draw() {
    const live = getLive(), saved = newer(live?.breadth, data.breadth);
    const trust = [days, data.trusted?.[days], data.accuracy?.[days]];
    const rows = data[side] || [], scale = (list) => widest((list || []).map((r) => r.est?.[days]));
    more.textContent = all ? "只看 3 檔" : `看全部 ${rows.length} 檔`;
    more.hidden = rows.length <= 3;
    sides.hidden = !(data.top?.length || data.bottom?.length);
    const nodes = {
      hero: parts.hero(taipeiDay(), data.task, path),
      market: parts.market(saved, index(live, data)),
      scan: parts.scan(data.day, data.scan || [], data.finds || [], data.log || [], (data.mine || []).map((r) => r.symbol), live?.work),
      follow: parts.follow(data.follow?.[after], after),
      mine: parts.mine(withQuotes(data.mine, live), scale(data.mine), trust, dayName(saved?.day), Boolean(live?.watchlist?.length)),
      extremes: parts.extremes(rows.slice(0, all ? 5 : 3), scale([...(data.top || []), ...(data.bottom || [])]), trust, data.analysed),
      events: parts.events(data.events),
      digest: parts.digest(data.digest, data.digest_error),
      demo: parts.demo(data.demo),
    };
    if (!root.childNodes.length) root.append(
      nodes.hero, nodes.market, nodes.scan,
      h("section", { class: "panel follow", "aria-labelledby": "follow" }, h("div", { class: "heading" }, h("h2", { id: "follow" }, "以前找到的，後來怎麼了"), later), nodes.follow),
      h("div", { class: "row" },
        h("div", { class: "side" }, h("section", { class: "mine", "aria-labelledby": "mine" }, h("div", { class: "heading" }, h("h2", { id: "mine" }, "我的股票"), picker), nodes.mine)),
        h("div", { class: "side" }, nodes.events,
          nodes.digest, nodes.demo, h("section", { class: "panel" }, why("估計一個月後，誰漲最多、跌最多？", sides, nodes.extremes, more)))));
  }
  draw();

  return {
    node: root,
    async update(live, changed) {
      if (changed) [data, path] = await Promise.all([api("/api/today").catch(() => data), loadPath()]);
      if (root.isConnected) draw();
    },
  };
}

const newer = (live, saved) => (live && (!saved || live.day >= saved.day) ? live : saved);
const index = (live, data) => { const q = live?.quotes?.["^TWII"]; return q?.price != null ? { close: q.price, pct: q.pct } : data.index; };
const withQuotes = (rows, live) => (rows || []).map((r) => { const q = live?.quotes?.[r.symbol]; return q?.price != null ? { ...r, price: q.price, pct: q.pct } : r; });

// ------------------------------------------------------------ 今天要做的一件事

function picture(href, path) {
  const [, page, id] = /^#(\w+)\/?([^/]*)/.exec(href || "") || [];
  return (page === "learn" && lessonCover(id)) || art({ plan: path?.steps[0].done === false ? "plan" : "basket", practice: "bill", look: "lens", learn: "steps" }[page] || "rest");
}

// 撕日曆：今天是哪一天，一眼就看到
function calendar(day) {
  const [, month, date] = day.split("-").map(Number);
  return h("div", { class: "tear" }, h("p", { class: "sr" }, when(day, true)), h("div", { "aria-hidden": "true" }, h("span", {}, `${month} 月`), h("b", {}, date), h("span", {}, `星期${"日一二三四五六"[new Date(`${day}T00:00`).getDay()]}`)));
}

function heroView(day, task, path, close) {
  if (path?.finished) return h("section", { class: "hero dated" }, calendar(day), h("div", { class: "say-it" }, h("h1", { tabindex: "-1", "data-short": "今天" }, phrases("三步都完成了，做得好")),
    h("p", {}, "以後每天打開，看這裡的一件事就好。"), track(path.steps), h("button", { type: "button", onclick: close }, "知道了，看今天")), h("div", { class: "frame" }, art("rest")));
  return h("section", { class: "hero dated" }, calendar(day),
    h("div", { class: "say-it" }, h("p", { class: "date" }, "今天只要做這件事"),
      h("h1", { tabindex: "-1", "data-short": "今天" }, phrases(task?.title || "今天沒有要做的事")),
      task?.why && h("p", {}, task.why),
      task?.href && h("a", { class: "button", href: task.href }, task.label),
      path && track(path.steps)),
    h("div", { class: "frame" }, picture(task?.href, path)));
}

// ------------------------------------------------------------ 整個股市

function marketView(b, idx) {
  const head = h("h2", {}, "整個股市");
  if (!b || !(b.up + b.down + b.flat)) return h("section", { class: "panel market" }, head, h("p", {}, "開盤後，這裡會出現有幾家漲、幾家跌。"));
  const more = b.up >= b.down, times = Math.min(b.up, b.down) ? Math.max(b.up, b.down) / Math.min(b.up, b.down) : null;
  const cut = (kind) => { const node = h("i", { class: kind }); node.style.flexGrow = b[kind]; return node; };
  return h("section", { class: "panel market" },
    h("div", {}, h("div", { class: "heading" }, head, h("p", { class: "quiet" }, `${dayName(b.day)}${b.live ? ` ${String(b.at || "").slice(11, 16)}` : " 收盤"}`)),
    b.up === b.down ? h("p", { class: "ratio" }, "漲跌一樣多")
      : h("p", { class: "ratio" }, times && h("b", { class: more ? "up" : "down" }, `${num(times, 1)} 倍`), h("span", {}, times ? (more ? "漲的比跌的多" : "跌的比漲的多") : more ? "全部都在漲" : "全部都在跌"))),
    h("div", {}, h("div", { class: "tug3", "aria-hidden": "true" }, cut("up"), cut("flat"), cut("down")),
    h("ul", { class: "counts" }, [["up", "漲"], ["flat", "沒變"], ["down", "跌"]].map(([k, text]) => h("li", { class: k }, h("b", {}, num(b[k], 0)), ` 家${text}`)))),
    h("div", {}, idx?.close != null && h("p", { class: "index" }, h("span", {}, "加權指數 "), h("b", {}, num(idx.close, 0)), " ", move(idx.pct, 2)),
    why("加權指數是什麼？", h("p", {}, "整個股市的總分數。所有上市公司合起來漲，它就漲。"),
      b.limit_up != null && h("p", {}, `一天最多漲跌 10%。這天有 ${num(b.limit_up, 0)} 家漲到上限，${num(b.limit_down, 0)} 家跌到下限。`))));
}

// ------------------------------------------------------------ 個股

// 自動分析：一點是一檔看過的股票，打開哪一種，就亮起是哪幾檔
function scanView(day, scan, finds, log, own, work) {
  const working = work && h("p", { class: "work" }, h("i", { "aria-hidden": "true" }), work);
  if (!scan.length) return h("section", { class: "panel scan empty-scan" }, h("h2", {}, "股伴自動找到的事"), working || h("p", { class: "empty" }, "等下午整個股市的收盤行情公布，股伴會自己看完成交最多的 200 檔股票，把特別的事列在這裡。開著就好，不用按按鈕。"));
  const special = new Set(finds.flatMap((f) => f.symbols)), dots = Object.fromEntries(scan.map(([s, pct]) => [s, h("i", { class: pct > 0 ? "up" : pct < 0 ? "down" : "" })]));
  const field = h("div", { class: "dots", "aria-hidden": "true" }, Object.values(dots));
  const light = (symbols) => { field.classList.toggle("lit", Boolean(symbols)); for (const [s, dot] of Object.entries(dots)) dot.classList.toggle("on", Boolean(symbols?.includes(s))); };
  const time = (at) => (at.slice(0, 10) === day ? at.slice(11, 16) : `${Number(at.slice(5, 7))}/${Number(at.slice(8, 10))} ${at.slice(11, 16)}`);
  const list = h("div", { class: "finds" });
  list.append(...finds.map((f) => {
    const mine = f.rows.length && f.symbols.filter((s) => own.includes(s)).length;
    if (!f.count) return h("p", { class: "none" }, h("span", {}, f.title), h("span", {}, f.count == null ? "晚上才算得出來" : "這一天沒有"));
    return h("details", { name: "finds", "data-key": `find ${f.key}`, ontoggle: () => light(finds.find((x) => list.querySelector(`[data-key="find ${x.key}"]`)?.open)?.symbols) },
      h("summary", {}, h("b", {}, f.title), mine ? h("span", { class: "tag" }, `你的有 ${mine} 檔`) : null, h("span", { class: "many" }, h("b", {}, num(f.count, 0)), " 檔"), icon("chevron")),
      h("div", { class: "inside" }, h("p", {}, f.meaning), h("p", { class: "careful" }, icon("care"), f.care), pastLine(f.past),
        h("ul", {}, f.rows.map((r) => h("li", {}, h("a", { href: `#look/${r.symbol}` }, r.name, " ", h("small", {}, code(r.symbol))), h("span", {}, r.text), move(r.pct)))),
        f.count > f.rows.length && h("p", { class: "quiet" }, `先列 ${f.rows.length} 檔，另外還有 ${num(f.count - f.rows.length, 0)} 檔。`)));
  }));
  return h("section", { class: "panel scan" },
    h("div", { class: "seen" }, h("h2", {}, "股伴自動找到的事"),
      h("p", {}, `看完 ${when(day)}成交最多的股票和你的股票，一共 `, h("b", {}, num(scan.length, 0)), " 檔。其中 ", h("b", {}, num(special.size, 0)), " 檔有特別的事。"),
      field, h("p", { class: "quiet" }, "一點是一檔股票，紅的漲、綠的跌、灰的沒變。"),
      working, log.length ? why(`它自己做完 ${log.length} 步，看每一步的時間`, h("ol", { class: "log" }, log.map((x) => h("li", {}, h("time", {}, time(x.at)), h("span", {}, x.text), h("span", {}, x.note.replace(/\d+/, (n) => num(Number(n), 0)))))),
        h("p", { class: "quiet" }, "沒有人按按鈕。電腦沒開的日子，下次打開股伴時會補做，所以時間可能比較晚。股價和買賣資料來自證交所、櫃買中心和 Yahoo。")) : null),
    h("div", {}, list, h("p", { class: "quiet" }, "只列已經發生的事，不是猜漲跌，也不是買進清單。"), testView(finds)));
}

// 這些事過去發生以後怎麼了：結果不好也照寫
const went = (v) => (Math.abs(v) < 0.05 ? "沒漲沒跌" : `${v > 0 ? "漲" : "跌"} ${num(Math.abs(v), 1)}%`);
function pastLine(p) {
  if (!p) return h("p", { class: "tested" }, "這一種沒有 10 年的紀錄，還沒檢驗過。");
  return h("p", { class: "tested" }, h("b", {}, `過去 10 年發生過 ${num(p.times, 0)} 次。`), `隔天買進、放一個月，平均${went(p.mean_pct)}；同一天的其他股票平均${went(p.other_pct)}。`,
    p.real ? "這個差別不像是運氣，但每一次的結果差很多，買賣費用也還沒扣。" : "這個差別可能只是運氣，不能拿來決定買賣。");
}

function testView(finds) {
  const tested = finds.filter((f) => f.past), real = tested.filter((f) => f.past.real);
  if (!tested.length) return null;
  return h("div", { class: "verdict10" }, h("p", {}, h("b", {}, real.length ? `用 10 年資料檢驗過 ${tested.length} 種，只有「${real.map((f) => f.title).join("」「")}」之後真的和別的股票不一樣。` : `用 10 年資料檢驗過 ${tested.length} 種，沒有一種能可靠地幫你決定買賣。`)),
    why("怎麼檢驗的？看每一種的成績", h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": "自動找到的事的 10 年成績表格" }, h("table", {},
      h("thead", {}, h("tr", {}, ["多漲幾 %", "前 5 年", "後 5 年", "通過"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, tested.map((f) => h("tr", {}, h("th", { scope: "row" }, f.title), h("td", {}, pct(f.past.first)), h("td", {}, pct(f.past.second)), h("td", {}, f.past.real ? "有" : "沒有")))))),
      h("p", {}, "「多漲」是發生這件事的股票，隔天開盤買進、放 20 個交易日（大約一個月），比同一天的其他股票平均多漲幾 %。負的就是比較差。前 5 年是 2017 到 2021 年，後 5 年是 2022 年以後。"),
      h("p", {}, "兩段時間都要同方向，而且不像是運氣，才算通過。就算兩段平均都多漲，如果有時大漲、有時大跌，差別可能只是碰巧，也不算通過。這個標準在看到結果以前就寫好了，沒有為了成績改門檻。表裡的數字還沒扣手續費和稅。"),
      h("p", {}, "檢驗用的是每年成交最多的 60 檔，包含後來下市的。畫面上看的是 200 檔，規模較小的公司結果可能不一樣。同一檔如果連續幾天都發生，每一天各算一次。")));
}

// 自動追蹤：以前找到的事，時間到了自己回頭看結果。好的壞的全部列出來
function followView(f, days) {
  const long = HORIZONS[days], waiting = f?.waiting && h("p", { class: "quiet" }, `${f.day ? "另外" : "已經記下"} ${num(f.waiting, 0)} 檔次正在等結果，${f.day ? "下一批" : "第一批"}最快 ${when(f.next)}收盤後知道。`);
  if (!f?.day) return h("div", { class: "followed" }, h("p", {}, `股伴找到特別的事以後會先記下來，${long}後自己回頭看漲了還是跌了，不用按按鈕。`), waiting || h("p", { class: "empty" }, "下一次看完整個股市後開始記。"));
  const seen = f.kinds.filter((k) => k.rows.length), max = Math.max(5, ...seen.flatMap((k) => [k.other_pct, ...k.rows.map((r) => r.pct)]).map(Math.abs));
  return h("div", { class: "followed" }, h("p", {}, h("b", {}, `${when(f.day)}找到的，到 ${when(f.due)}剛好${long}。`), "一點是一檔股票，直線是同一天其他股票的平均。點開看是哪幾檔。"),
    h("div", { class: "scale", "aria-hidden": "true" }, h("p", {}, h("span", {}, `跌 ${num(max, 0)}%`), h("span", {}, "沒變"), h("span", {}, `漲 ${num(max, 0)}%`))),
    h("div", { class: "finds" }, f.kinds.map((k) => (!k.rows.length ? h("p", { class: "none" }, h("span", {}, k.title), h("span", {}, "這一天沒有"))
      : h("details", { "data-key": `follow ${k.key}` }, h("summary", {}, h("b", {}, k.title), strip(k.rows, k.other_pct, max), h("span", { class: "won" }, `${num(k.rows.length, 0)} 檔有 `, h("b", {}, num(k.better, 0)), " 檔比平均好"), icon("chevron")),
        h("div", { class: "inside" }, h("p", {}, `同一天的其他股票，${long}後平均${went(k.other_pct)}。`),
          h("ul", {}, k.rows.map((r) => h("li", {}, h("a", { href: `#look/${r.symbol}` }, r.name, " ", h("small", {}, code(r.symbol))), move(r.pct))))))))),
    waiting, f.halted > 0 && h("p", { class: "quiet" }, `還有 ${num(f.halted, 0)} 檔次因為股票暫停交易，等不到結果，沒有算進來。`), why(`到目前為止的成績（看了 ${num(f.days, 0)} 天）`, h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": "追蹤到目前為止的成績表格" }, h("table", {},
      h("thead", {}, h("tr", {}, [`${long}後`, "幾次", "平均漲跌", "其他股票"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, f.kinds.map((k) => h("tr", {}, h("th", { scope: "row" }, k.title), h("td", {}, num(k.total.times, 0)), ...["mean_pct", "other_pct"].map((x) => h("td", {}, k.total.times ? pct(k.total[x]) : "還沒有"))))))),
      h("p", {}, "平均的算法：先算每一天的平均，再把每一天平均起來，才不會被某一天很多檔一起漲跌影響。其他股票只算同一天的，所以每一列不一樣。"),
      h("p", {}, "從找到那天的收盤價算起，股利也算進去。真的要買最快是隔天，價錢會不一樣，手續費和稅也還沒扣。"),
      h("p", {}, "只算電腦有打開、股伴當天就記下的，不會事後補。注意和處置股票會連續掛好幾天，所以不追蹤；剛上市、資料太少的股票也不追蹤。")),
    h("p", { class: "careful" }, icon("care"), "天數還少的時候，好壞很可能只是碰巧，不要照著買賣。"));
}

// 「僅供參考」和測出來的準確度一定跟在數字旁邊
export function trustLine(days, trusted, a) {
  const checked = a?.direction_pct != null;
  return h("div", { class: "trust" }, trusted ? null : h("strong", { class: "tag" }, "僅供參考"),
    !checked ? h("p", {}, "這個估計準不準，還在測試。") : [
      h("p", {}, "猜漲跌，100 次對 ", h("b", {}, num(a.direction_pct, 0)), " 次"),
      why("怎麼算的？", h("p", {}, `拿過去的股價測試，猜${HORIZONS[days]}後是漲還是跌。${a.always_up_pct == null ? "" : `如果每次都猜漲，會對 ${num(a.always_up_pct, 0)} 次。`}${a.mae_pct == null ? "" : `漲跌幅平均差 ${share(a.mae_pct)}。`}${hitTimes(a) == null ? "" : `10 次有 ${hitTimes(a)} 次落在長條裡。`}`),
        h("p", {}, trusted ? "比簡單猜法準一點，但還是常常猜錯。" : "不要因為這個數字就買或賣。"))]);
}

function mineView(mine, max, [days, trusted, accuracy], dayText, waiting) {
  if (!mine.length) return h("div", { class: "empty" }, h("p", {}, waiting ? "你的自選股還沒算好，算好會自動出現在這裡。" : "還沒有股票。加入自選後，股伴會每天自動分析它。"), !waiting && h("a", { class: "button", href: "#look" }, "找一檔股票"));
  const some = mine.some((r) => r.est?.[days]);
  return h("div", {}, some && trustLine(days, trusted, accuracy), some && rangeGuide(accuracy),
    h("div", { class: "axis", "aria-hidden": "true" }, h("span", { class: "of" }, h("b", { class: "down" }, "跌"), h("b", { class: "mid" }, "現在"), h("b", { class: "up" }, "漲"))),
    h("ul", { class: "stocks" }, mine.map((r) => stockRow(r, days, max, dayText))));
}

function extremesView(rows, max, [days, trusted, accuracy], analysed) {
  if (!rows.length) return h("p", { class: "empty" }, "下一次收盤後會自動出現。");
  return h("div", {},
    h("p", { class: "trust" }, trusted ? null : h("strong", { class: "tag" }, "僅供參考"), h("span", {}, accuracy?.direction_pct == null ? "準不準還在測試" : `猜漲跌，100 次對 ${num(accuracy.direction_pct, 0)} 次`)),
    h("ul", { class: "stocks slim" }, rows.map((r) => stockRow(r, days, max))),
    h("p", { class: "quiet" }, `從成交最多的 ${num(analysed, 0)} 檔裡挑，不是買進清單。${days == 20 ? "" : `長條是${HORIZONS[days]}後的估計。`}`));
}

// 一列看完：名字、最近走勢、範圍、機會。點開在原地看原因
function stockRow(r, days, max, dayText) {
  const e = r.est?.[days];
  return h("li", {}, h("details", { class: "stock", "data-key": `${dayText ? "mine" : "list"} ${r.symbol}` },
    h("summary", {},
      h("span", { class: "name" }, h("b", {}, r.name), h("small", {}, code(r.symbol), r.warning && h("span", { class: "tag warn" }, WARNING[r.warning.kind || r.warning] || "注意股票"))),
      dayText && h("span", { class: "recent" }, spark(r.spark), h("span", { class: "sr" }, dayText), move(r.pct)),
      e ? [range(e, max), chance(e)] : h("span", { class: "none" }, "資料太少，先不估計"), icon("chevron")),
    h("div", { class: "inside" },
      h("dl", {}, [r.price != null && ["價錢", `${num(r.price)} 元`], [dayText || "這一天", move(r.pct)], ["過去一個月", move(r.past20)], e && [`估計${HORIZONS[days]}後`, move(e.est_pct)]].filter(Boolean).map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
      e?.reasons?.length ? h("ul", { class: "because" }, e.reasons.map((x) => h("li", { class: x.pct >= 0 ? "up" : "down" }, h("span", { class: "sr" }, x.pct >= 0 ? "往上拉：" : "往下拉："), x.label))) : null,
      h("a", { class: "button quiet", href: `#look/${r.symbol}` }, "分 5 步看這一檔"))));
}

export const WARNING = { notice: "注意股票", punish: "處置股票" };

// ------------------------------------------------------------ 提醒、收盤重點、示範帳戶

const eventsView = (events) => h("section", { class: "panel events", hidden: !events?.length }, h("h2", {}, icon("bell"), "你的股票有這些事"), h("ul", {}, (events || []).map((e) => h("li", {}, e))));

function digestView(digest, digestError) {
  const [first, ...rest] = String(digest?.text || "").split(/\n+/).filter((t) => t.trim());
  return h("section", { class: "panel" }, h("h2", {}, icon("bot"), "收盤重點"),
      digest ? [h("p", {}, first), ...rest.map((t) => h("p", {}, t)), unknownLine(digest.unknown), h("p", { class: "quiet" }, `${when(digest.day)}，你電腦裡的 AI 寫的`)]
        : h("p", {}, digestError ? `AI 這次沒有寫成：${digestError} 分析不受影響。` : "晚上資料到齊後，AI 會自動寫好。"));
}

function demoView(demo) {
  const [next, ...rest] = String(demo?.next || "").match(/[^。]+。?/g) || [];
  return h("section", { class: "panel" }, h("h2", {}, icon("practice"), "AI 示範帳戶", h("span", { class: "tag fake" }, "假錢")),
      demo?.actions?.length ? h("ul", { class: "acts" }, demo.actions.map((a) => h("li", {}, h("b", {}, a.text), h("small", {}, a.reason)))) : h("p", {}, demo ? "這一天沒有買賣。" : "第一次收盤分析完，它就會自己開始買賣給你看。"),
      next && h("p", {}, next), rest.length ? why("還有呢？", h("p", {}, rest.join(""))) : null, h("a", { href: "#practice" }, "和我的成績比一比"));
}

export const unknownLine = (unknown) => (unknown?.length ? h("p", { class: "warnline" }, icon("care"), `AI 提到的這些數字在資料裡找不到，先不要相信：${unknown.join("、")}`) : null);
