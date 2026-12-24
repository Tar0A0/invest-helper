"use strict";
const $ = (id) => document.getElementById(id);
const INDEX = "^TWII";
const VERDICT = { enter: "可以考慮買", wait: "先等等", avoid: "先不要買" };
const WARNING = { notice: "注意股", punish: "處置股" };
const state = { symbol: INDEX, report: null, live: null, bars: 120, sectors: [], group: null };

// ---------------------------------------------------------------- 共用

function el(tag, attrs = {}, ...children) {
  const svg = ["svg", "g", "line", "rect", "path", "text"].includes(tag);
  const node = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}
const fmt = (x, digits = 2) => x == null ? "無" : x.toLocaleString("zh-TW", { maximumFractionDigits: digits });
const price = (x) => fmt(x, x >= 1000 ? 0 : x >= 100 ? 1 : 2);
const pct = (x) => x == null ? "無" : `${x > 0 ? "+" : ""}${x.toFixed(2)}%`;
const tone = (x) => x > 0 ? "up" : x < 0 ? "down" : "";
const markCurrent = (node, on) => on ? node.setAttribute("aria-current", "page") : node.removeAttribute("aria-current");
const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };

function explain(err) {
  if (err.name === "TimeoutError") return "等太久沒有回應，請再試一次。";
  if (err instanceof TypeError) return "連不到股伴，請確認啟動程式的視窗還開著。";
  return err.message;
}
async function api(path, { body, timeout = 15000 } = {}) {
  const res = await fetch(path, {
    method: body ? "POST" : "GET", body: body && JSON.stringify(body), signal: AbortSignal.timeout(timeout),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}
function notice(text) { $("notice").hidden = !text; $("notice").textContent = text || ""; }

// 所有會連線的按鈕都走這裡：執行中停用，不論成功、失敗或逾時都一定恢復
async function run(button, busyText, action) {
  if (button.disabled) return;
  const label = button.textContent;
  button.disabled = true;
  if (busyText) button.textContent = busyText;
  notice("");
  try { await action(); } catch (err) { notice(explain(err)); } finally {
    button.disabled = false;
    if (busyText && button.textContent === busyText) button.textContent = label;
  }
}

// ---------------------------------------------------------------- 左側清單與即時價

function change(q) {
  return q && q.price && q.prev_close ? (q.price / q.prev_close - 1) * 100 : null;
}
function renderList() {
  const list = $("list"), seen = new Set();
  for (const item of state.live.watchlist) {
    seen.add(item.symbol);
    let row = [...list.children].find((r) => r.dataset.symbol === item.symbol);
    if (!row) {
      row = el("a", { href: `#stock/${encodeURIComponent(item.symbol)}` },
        el("span", { class: "nm" }, item.name), el("span", { class: "px" }), el("span", { class: "vd" }), el("span", { class: "ch" }));
      row.dataset.symbol = item.symbol;
      list.append(row);
    }
    const [, px, vd, ch] = row.children, q = state.live.quotes[item.symbol], c = change(q);
    setText(px, q ? price(q.price ?? q.prev_close) : "");
    const held = state.live.holdings[item.symbol], broken = held && q?.price && q.price <= held.stop;
    setText(vd, broken ? "跌到停損價" : `${item.verdict ? VERDICT[item.verdict] : item.as_of ? "資料不足" : "分析中"}${item.warning ? `，${WARNING[item.warning]}` : ""}`);
    vd.className = `vd ${broken ? "broken" : item.verdict || ""}`;
    setText(ch, c == null ? "" : pct(c));
    ch.className = `ch ${tone(c)}`;
    markCurrent(row, item.symbol === state.symbol && !$("stock").hidden);
  }
  for (const row of [...list.children]) if (!seen.has(row.dataset.symbol)) row.remove();
}
function renderPrice() {
  const q = state.live?.quotes[state.symbol], r = state.report, box = $("price");
  if (!q || !r) { box.replaceChildren(); return; }
  const c = change(q), shown = q.price ?? q.prev_close;
  box.replaceChildren(el("span", { class: tone(c) }, `${price(shown)} `, el("small", {}, c == null ? "" : pct(c))),
    el("span", { class: "muted" }, q.price ? `  ${q.time.slice(5, 16).replace("T", " ")}` : "  今天還沒成交"));
  let text = "";
  const held = state.live.holdings[state.symbol];
  if (held && q.price && q.price <= held.stop) text = `現在 ${price(q.price)}，已經跌到你的停損價 ${price(held.stop)}。照原本的計畫，這時該考慮賣出。`;
  else if (!held && r.verdict && q.price && q.day > r.as_of) {
    if (q.price <= r.stop) text = `現在 ${price(q.price)}，已跌破停損價 ${price(r.stop)}。`;
    else if (r.verdict !== "avoid" && q.price < r.bars.at(-1)[6] && r.close >= r.bars.at(-1)[6]) text = `現在 ${price(q.price)}，今天跌破了一個月平均價。收盤後判斷可能改變。`;
  }
  $("alert").hidden = !text; setText($("alert"), text);
}
async function poll() {
  let wait = 30000;
  try {
    if (!document.hidden) {
      state.live = await api("/api/live");
      const idle = $("stop").hidden && !$("q").value && !$("question").value && !$("buy-price").value;
      if (state.version && state.version !== state.live.version && idle) return location.reload(); // 程式改版，換上新畫面
      state.version ??= state.live.version;
      const { session, errors, sector_job: job } = state.live;
      setText($("session"), errors.length ? `${session.label}，${errors[0]}` : session.label);
      renderList(); renderPrice(); renderWatch(); renderSectorJob(job);
      const stamp = JSON.stringify(state.live.today) + state.live.watchlist.map((w) => w.as_of);
      if (state.todayStamp !== stamp && !$("today").hidden) loadToday();
      state.todayStamp = stamp;
      if (session.state === "open") wait = 10000;
      if (job.running) wait = 1500;
      else if (state.live.watchlist.some((w) => !w.as_of)) wait = 3000;
      const mine = state.live.watchlist.find((w) => w.symbol === state.symbol);
      if (state.report && mine?.as_of && mine.as_of !== state.report.as_of) loadStock(state.symbol, true);
    }
  } catch { setText($("session"), "連線中斷，正在重試"); wait = 5000; }
  clearTimeout(poll.timer);
  poll.timer = setTimeout(poll, wait);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

$("search").addEventListener("submit", (e) => {
  e.preventDefault();
  run(e.submitter || $("search").querySelector("[type=submit]"), "查詢中", async () => {
    const found = await api(`/api/search?q=${encodeURIComponent($("q").value)}`, { timeout: 25000 });
    if (found.length === 1) return openStock(found[0].symbol);
    $("results").replaceChildren(...(found.length ? found.map((s) =>
      el("button", { type: "button", onclick: () => openStock(s.symbol) }, `${s.name} ${s.symbol.split(".")[0]}`)) : ["找不到。請輸入上市或上櫃股票的代號。"]));
  });
});
function openStock(symbol) {
  $("results").replaceChildren(); $("q").value = "";
  location.hash = `#stock/${encodeURIComponent(symbol)}`;
}

// ---------------------------------------------------------------- 進場分析

function renderWatch() {
  const mine = state.live?.watchlist.some((w) => w.symbol === state.symbol);
  $("watch").hidden = state.symbol === INDEX || !state.live;
  if (!$("watch").disabled) setText($("watch"), mine ? "移出自選" : "加入自選");
  const held = state.live?.holdings[state.symbol];
  $("buy").hidden = !!held || state.symbol === INDEX; $("held").hidden = !held;
  if (held?.rights) setText($("held").firstElementChild, `${held.rights} 除權，股價按比例下降是正常的。舊的停損價已經不準，停損提醒先暫停：請按「已賣出，停止提醒」清掉紀錄，再用券商 App 上調整後的成本價重新記一次。`);
  else if (held) setText($("held").firstElementChild, `你在 ${held.day} 記下買進價 ${price(held.price)}，停損價固定在 ${price(held.stop)}${held.dividends ? `（已扣掉除息的 ${fmt(held.dividends, 4)} 元）` : ""}。跌到時會跳出 Windows 通知，股伴要開著才有用。`);
}
$("watch").addEventListener("click", () => run($("watch"), "處理中", async () => {
  const mine = state.live.watchlist.some((w) => w.symbol === state.symbol);
  await api(mine ? "/api/unwatch" : "/api/watch", { body: { symbol: state.symbol } });
  state.live = await api("/api/live");
  renderList();
}).then(renderWatch));

async function hold(path, body) {
  await api(path, { body: { symbol: state.symbol, ...body }, timeout: 45000 });
  state.live = await api("/api/live");
  renderList(); renderWatch(); renderPrice();
}
$("buy").addEventListener("submit", (e) => {
  e.preventDefault();
  run($("buy").querySelector("button"), "記錄中", async () => { await hold("/api/buy", { price: $("buy-price").valueAsNumber }); $("buy-price").value = ""; });
});
$("sold").addEventListener("click", () => run($("sold"), "處理中", () => hold("/api/sold")));

async function loadStock(symbol, quiet = false) {
  if (!quiet) {
    stopAsk(); asking = null; $("answer").hidden = true; setText($("ai-state"), ""); $("question").value = ""; $("buy-price").value = "";
    state.report = null; $("report").hidden = true; $("loading").hidden = false;
    const known = state.live?.watchlist.find((w) => w.symbol === symbol);
    setText($("name"), known?.name || ""); setText($("code"), symbol === INDEX ? "" : symbol.split(".")[0]);
    renderPrice(); renderWatch();
  }
  try {
    const report = await api(`/api/stock?symbol=${encodeURIComponent(symbol)}`, { timeout: 45000 });
    if (symbol !== state.symbol) return;
    state.report = report;
    renderReport();
    poll();
  } catch (err) { if (symbol === state.symbol && !quiet) notice(explain(err)); } finally {
    if (symbol === state.symbol) $("loading").hidden = true;
  }
}
function renderReport() {
  const r = state.report, ok = !!r.verdict;
  setText($("name"), r.name); $("report").hidden = false;
  const missing = ok ? r.checks.filter((c) => !c.ok) : [];
  const w = r.warning;
  $("warning").hidden = !w; $("warning").open = false;
  if (w) {
    $("warning").className = `notice ${w.kind}`;
    setText($("warning").children[0], w.kind === "punish" ? `處置股，${w.start} 到 ${w.end}：交易異常，交易所限制買賣，想賣時不一定能馬上賣掉。新手不要碰。`
      : `注意股，${w.start} 公布：最近股價或成交量異常，風險比較高。點開看交易所的說明。`);
    setText($("warning").children[1], w.text);
  }
  const x = r.exdate;
  $("exdate").hidden = !x;
  if (x) setText($("exdate"), `${x.day} 除${x.kind}：當天股價會先扣掉${x.cash ? `每股 ${fmt(x.cash, 4)} 元股利` : "要發的股利或股票（金額還沒公布）"}，看起來下跌是正常的，不是大跌。`);
  const title = !ok ? "資料不足，無法判斷" : r.verdict === "enter" ? (w ? `條件雖然符合，但它是${WARNING[w.kind]}，先不要買` : "條件都符合，可以考慮分批買")
    : r.verdict === "wait" ? "先等等，還有條件沒符合" : "先不要買";
  const why = !ok ? r.reason : r.verdict === "enter" ? `全部條件都符合。分批買就是把錢分幾次投入，不要一次買完。買了之後跌破 ${price(r.stop)}，就該考慮賣出。`
    : `${r.verdict === "avoid" && !missing.some((c) => c.key === "liquid") ? "這檔半年來在下跌。" : ""}要等：${missing.map((c) => c.need).join("；")}。`;
  $("verdict").className = `verdict ${r.verdict || ""}`;
  setText($("verdict").children[0], title);
  setText($("verdict").children[1], `${why}${ok ? `（依 ${r.as_of} 收盤，此判斷從 ${r.since} 開始）` : ""}`);
  drawChart(); renderPrice();
  for (const id of ["outlook", "outlook-note", "checks", "plan"]) $(id).replaceChildren();
  $("checks").closest(".cols").hidden = !ok;
  if (!ok) return;

  const spans = { 5: "一週後", 20: "一個月後", 60: "三個月後" };
  $("outlook").replaceChildren(...r.forecast.filter((f) => spans[f.days]).map((f) =>
    el("div", {}, el("span", {}, spans[f.days]), el("b", {}, `${price(f.low)} 到 ${price(f.high)}`),
      f.rise_pct == null ? null : el("p", { class: "up" }, `如果漲，通常漲 ${f.rise_pct}%`),
      f.fall_pct == null ? null : el("p", { class: "down" }, `如果跌，通常跌 ${Math.abs(f.fall_pct)}%`),
      f.hit_pct == null ? null : el("small", {}, `範圍過去估對 ${f.hit_pct}%`))));
  const mid = r.forecast.find((f) => f.days === 20);
  setText($("outlook-note"), mid ? `大字是 8 成機會落在的範圍，依過去的漲跌幅度與目前波動估算。「通常」的意思是有一半的時候比這個多、一半比這個少。「過去估對」是用同樣方法回頭檢查的命中率，每天有新股價就會重新校正，目標是 80%。`
    + `過去任一個月有 ${mid.up_pct}% 的時候上漲，漲跌方向本身無法預測。` : "歷史太短，還不能估算未來區間。");
  $("checks").replaceChildren(...r.checks.map((c) => el("li", {},
    el("details", {}, el("summary", {}, el("span", { class: c.ok ? "ok" : "no" }, c.ok ? "符合" : "還沒有"),
      el("span", {}, el("b", {}, c.title), el("small", {}, c.detail))), el("p", {}, c.why)))));
  const past = r.history[r.verdict], every = r.history.all;
  const rows = [["停損價", price(r.stop), `跌到這裡就先賣掉，避免越賠越多。比現在的收盤價低 ${Math.abs(r.stop_pct)}%。`]];
  if (r.symbol !== INDEX) rows.push(["單檔最多投入", `總資金的 ${r.max_position_pct}%`, `例如有 10 萬元，這一檔最多買 ${fmt(r.max_position_pct * 1000, 0)} 元。跌到停損價時，只賠總資金 1% 左右。`]);
  if (past.days) rows.push([`過去出現「${VERDICT[r.verdict]}」之後一個月`, `平均 ${past.mean_pct > 0 ? "+" : ""}${past.mean_pct}%`,
    `${past.up_pct}% 的時候上漲。任何一天買進的平均是 ${every.mean_pct > 0 ? "+" : ""}${every.mean_pct}%。`]);
  $("plan").replaceChildren(...rows.map(([k, v, note]) => el("div", {}, el("dt", {}, k), el("dd", {}, v, el("small", {}, note)))));
}

const path = (points) => points.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join("");
function drawChart() {
  const r = state.report, bars = r.bars.slice(-state.bars), fan = r.forecast || [];
  if (!bars.length) { $("chart").replaceChildren(); return; }
  const W = Math.max(320, $("chart").clientWidth || 900), H = W < 600 ? 320 : 420, right = 62, bottom = 24, volH = 46;
  const fanW = fan.length ? (W - right) * (W < 600 ? .32 : .28) : 0, step = (W - right - fanW) / bars.length;
  const values = [...bars.flatMap((b) => [b[2], b[3]]), ...fan.flatMap((f) => [f.low, f.high]), ...(r.stop ? [r.stop] : [])];
  const lo = Math.min(...values), hi = Math.max(...values), pad = (hi - lo) * .04 || 1;
  const y = (v) => 10 + (hi + pad - v) / (hi - lo + 2 * pad) * (H - bottom - volH - 16);
  const x = (i) => (i + .5) * step, x0 = x(bars.length - 1), fx = (d) => x0 + d / 60 * (W - right - x0);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${r.name}日 K 線${fan.length ? `，以及未來 60 個交易日的價格區間 ${price(fan.at(-1).low)} 到 ${price(fan.at(-1).high)}` : ""}` });
  for (let i = 0; i <= 4; i++) {
    const v = lo + (hi - lo) * i / 4;
    svg.append(el("line", { class: "grid", x1: 0, x2: W - right, y1: y(v), y2: y(v) }), el("text", { x: W - right + 8, y: y(v) + 4 }, price(v)));
  }
  const maxVol = Math.max(...bars.map((b) => b[5]), 1);
  bars.forEach((b, i) => {
    const cls = b[4] >= b[1] ? "c-up" : "c-down", w = Math.max(1, step * .64), top = y(Math.max(b[1], b[4]));
    svg.append(el("line", { class: cls, x1: x(i), x2: x(i), y1: y(b[2]), y2: y(b[3]) }),
      el("rect", { class: cls, x: x(i) - w / 2, y: top, width: w, height: Math.max(1, y(Math.min(b[1], b[4])) - top) }),
      el("rect", { class: `${cls} vol`, x: x(i) - w / 2, y: H - bottom - b[5] / maxVol * volH, width: w, height: b[5] / maxVol * volH }));
    if (i && b[0].slice(0, 7) !== bars[i - 1][0].slice(0, 7) && x(i) < x0 - 40 && (bars.length < 130 || +b[0].slice(5, 7) % 3 === 1))
      svg.append(el("text", { x: x(i), y: H - 6 }, `${+b[0].slice(5, 7)} 月`));
  });
  for (const [k, cls] of [[6, "ma20"], [7, "ma60"]]) {
    const pts = bars.map((b, i) => [i, b[k]]).filter((p) => p[1] != null).map(([i, v]) => [x(i), y(v)]);
    if (pts.length) svg.append(el("path", { class: cls, d: path(pts) }));
  }
  if (fan.length) {
    const from = [x0, y(r.close)], line = (k) => [from, ...fan.map((f) => [fx(f.days), y(f[k])])];
    const band = (a, b) => `${path(line(a))}L${path(line(b).reverse()).slice(1)}Z`;
    svg.append(el("g", { class: "fan" }, el("path", { class: "f80", d: band("high", "low") }), el("path", { class: "f50", d: band("q75", "q25") })),
      el("line", { class: "today", x1: x0, x2: x0, y1: 4, y2: H - bottom }),
      ...[[20, "1 個月"], [60, "3 個月"]].map(([d, t]) => el("text", { class: "flabel", x: fx(d), y: H - 6, "text-anchor": d === 60 ? "end" : "middle" }, t)));
  }
  if (r.stop) svg.append(el("line", { class: "stop", x1: x0, x2: W - right, y1: y(r.stop), y2: y(r.stop) }));
  const cross = el("line", { class: "cross", x1: -9, x2: -9, y1: 4, y2: H - bottom });
  svg.append(cross);
  const show = (i) => {
    const b = bars[i];
    setText($("readout"), `${b[0]}　開 ${price(b[1])}　高 ${price(b[2])}　低 ${price(b[3])}　收 ${price(b[4])}　藍線一個月平均 ${price(b[6])}　紫線三個月平均 ${price(b[7])}${b[5] ? `　量 ${fmt(b[5] / 1000, 0)} 張` : ""}`);
  };
  svg.addEventListener("pointermove", (e) => {
    const box = svg.getBoundingClientRect(), px = (e.clientX - box.left) / box.width * W;
    const f = px > x0 + step && fan.length && px < W - right ? fan.reduce((a, b) => Math.abs(fx(b.days) - px) < Math.abs(fx(a.days) - px) ? b : a) : null;
    const i = Math.max(0, Math.min(bars.length - 1, Math.floor(px / step)));
    cross.setAttribute("x1", f ? fx(f.days) : x(i)); cross.setAttribute("x2", f ? fx(f.days) : x(i));
    if (f) setText($("readout"), `${f.days} 個交易日後　8 成機會 ${price(f.low)} 到 ${price(f.high)}　5 成機會 ${price(f.q25)} 到 ${price(f.q75)}`); else show(i);
  });
  svg.addEventListener("pointerleave", () => { cross.setAttribute("x1", -9); cross.setAttribute("x2", -9); show(bars.length - 1); });
  show(bars.length - 1);
  $("chart").replaceChildren(svg);
}
$("range").addEventListener("click", (e) => {
  if (!e.target.dataset.n || !state.report) return;
  state.bars = +e.target.dataset.n;
  for (const b of $("range").children) b.setAttribute("aria-pressed", b === e.target);
  drawChart();
});
addEventListener("resize", () => { clearTimeout(drawChart.timer); drawChart.timer = setTimeout(() => { if (state.report && !$("stock").hidden) drawChart(); }, 150); });

// ---------------------------------------------------------------- 本機 AI

let asking = null;
function stopAsk() { asking?.abort(); }
$("stop").addEventListener("click", stopAsk);
$("ask").addEventListener("submit", (e) => {
  e.preventDefault();
  const button = $("ask").querySelector("[type=submit]");
  run(button, null, async () => {
    const control = asking = new AbortController(), start = Date.now(), answer = $("answer");
    // 換股票時這次問答會被中止，之後不可以再改畫面
    const active = () => asking === control && !control.signal.aborted;
    let phase = "模型準備中", last = Date.now();
    const tick = setInterval(() => {
      if (Date.now() - last > 130000) control.abort(new Error("本機模型太久沒有回應，請再試一次。"));
      else if (active()) setText($("ai-state"), `${phase}，已 ${Math.round((Date.now() - start) / 1000)} 秒`);
    }, 1000);
    $("stop").hidden = false; answer.hidden = true; answer.textContent = ""; setText($("ai-state"), phase);
    try {
      const res = await fetch("/api/ask", { method: "POST", body: JSON.stringify({ symbol: state.symbol, question: $("question").value.trim() }), signal: control.signal });
      if (!res.ok) throw new Error((await res.json()).error);
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "", finished = false;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        last = Date.now();
        const lines = (buffer + value).split("\n");
        buffer = lines.pop();
        for (const line of lines) {
          const part = JSON.parse(line);
          if (part.error) throw new Error(part.error);
          if (part.t) { phase = "回答中"; answer.hidden = false; answer.append(part.t); }
          if (part.done) {
            finished = true;
            setText($("ai-state"), part.unknown.length ? `請留意：回答裡的 ${part.unknown.join("、")} 不在分析資料中，可能是 AI 算錯或自己加的。` : "回答裡的數字都出自分析資料，但 AI 可能配錯期間或條件，請以上方畫面為準。");
          }
        }
      }
      if (!finished) throw new Error("回答中斷，請再試一次。");
    } catch (err) {
      if (asking === control) setText($("ai-state"), err.name !== "AbortError" ? explain(err) : answer.textContent ? "已停止，回答不完整。" : "已停止。");
    } finally { clearInterval(tick); $("stop").hidden = true; }
  });
});

$("quick").addEventListener("click", (e) => {
  if (e.target.tagName !== "BUTTON" || $("ask").querySelector("[type=submit]").disabled) return;
  $("question").value = e.target.textContent;
  $("ask").requestSubmit();
});

// ---------------------------------------------------------------- 類股

function renderSectorJob(job) {
  const button = $("refresh");
  button.disabled = job.running;
  setText(button, job.running ? "更新中" : "更新類股");
  const stamp = state.sectors[0]?.updated_at;
  if (job.running) setText($("sector-state"), job.total ? `已更新 ${job.done}／${job.total} 個類股` : "正在取得類股清單");
  else setText($("sector-state"), job.error || (stamp ? `資料時間 ${stamp.slice(0, 16).replace("T", " ")}，平均漲跌是類股內每檔股票的簡單平均` : "還沒有類股資料，請按更新類股。"));
  if (renderSectorJob.was && !job.running && !$("sectors").hidden) loadSectors();
  renderSectorJob.was = job.running;
}
$("refresh").addEventListener("click", async () => {
  try { await api("/api/sectors/refresh", { body: {} }); poll(); } catch (err) { notice(explain(err)); }
});
async function loadSectors() {
  try {
    state.sectors = await api("/api/sectors");
    const groups = [...new Set(state.sectors.map((s) => s.grp))].sort((a, b) => b.localeCompare(a, "zh-Hant"));
    if (!groups.includes(state.group)) state.group = groups.includes("上市") ? "上市" : groups[0];
    $("groups").replaceChildren(...groups.map((g) => el("button", { type: "button", "aria-pressed": g === state.group, onclick: (e) => {
      state.group = g;
      for (const b of $("groups").children) b.setAttribute("aria-pressed", b === e.target);
      renderSectors();
    } }, g)));
    renderSectors();
    if (state.live) renderSectorJob(state.live.sector_job);
  } catch (err) { notice(explain(err)); }
}
function renderSectors() {
  $("sector-table").tBodies[0].replaceChildren(...state.sectors.filter((s) => s.grp === state.group).map((s) => {
    const open = el("button", { type: "button" }, s.name);
    const row = el("tr", {}, el("td", {}, open), el("td", { class: `n ${tone(s.avg_pct)}` }, pct(s.avg_pct)), el("td", { class: "n" }, String(s.up)), el("td", { class: "n" }, String(s.down)));
    open.addEventListener("click", () => run(open, null, async () => {
      const members = await api(`/api/sector?key=${encodeURIComponent(s.key)}`);
      for (const r of row.parentNode?.children || []) r.classList.toggle("on", r === row);
      $("members").replaceChildren(el("h2", {}, s.name), el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "股票"), el("th", { class: "n" }, "股價"), el("th", { class: "n" }, "漲跌"), el("th", { class: "n" }, "成交值"))),
        el("tbody", {}, ...members.map((m) => el("tr", {},
          el("td", {}, el("button", { type: "button", onclick: () => openStock(m.symbol) }, `${m.name} ${m.symbol.split(".")[0]}`)),
          el("td", { class: "n" }, m.price == null ? "無" : price(m.price)), el("td", { class: `n ${tone(m.pct)}` }, pct(m.pct)),
          el("td", { class: "n" }, m.turnover == null ? "無" : `${fmt(m.turnover / 100)} 億`))))));
      $("members").scrollTop = 0;
      if (innerWidth <= 860) $("members").scrollIntoView();
    }));
    return row;
  }));
}

// ---------------------------------------------------------------- 今天重點

async function loadToday() {
  try {
    const { scan, picks, outcomes, digest: latest, digest_error: failed, events, as_of: day } = await api("/api/today");
    const digest = events.length && latest?.day === day ? latest : null;
    $("events").replaceChildren(...(events.length ? events : [day ? `${day} 收盤後，自選股沒有需要留意的變化，判斷和前一個交易日一樣。` : "正在讀取自選股。"]).map((t) => el("li", {}, t)));
    $("digest").hidden = !digest; setText($("digest"), digest?.text || "");
    setText($("digest-note"), digest ? `本機 AI 依 ${digest.day} 收盤整理。${digest.unknown.length ? `其中 ${digest.unknown.join("、")} 不在資料裡，可能是 AI 算錯。` : "AI 可能說錯，以上面列出的變化為準。"}`
      : failed ? `AI 還沒寫重點：${failed}約半小時後會自動再試。` : "有變化的日子，本機 AI 會在 14:45 後自動寫一段說明放在這裡。");
    if (!scan) { setText($("picks-lead"), "每個交易日 14:30 後會自動檢查，第一次約需半分鐘，完成後就會出現在這裡。"); return; }
    const ready = picks.filter((p) => p.ready), shown = ready.length ? ready : picks, { enter, all } = outcomes;
    setText($("picks-lead"), ready.length ? `成交最熱絡的 ${scan.scanned} 檔裡，有 ${ready.length} 檔條件都符合。這是研究的起點，不是買進清單。`
      : picks.length ? `今天沒有條件都符合的股票，因為整體股市還在三個月平均之下。下面 ${picks.length} 檔只差這一項，股市轉強之前先觀察，不要買。`
      : `今天查了 ${scan.scanned} 檔，沒有條件符合的股票。沒有好機會時，不買也是一種選擇。`);
    $("picks").replaceChildren(...(shown.length ? [el("table", {},
      el("thead", {}, el("tr", {}, ...["股票", "收盤價", "平均每天成交", "停損價"].map((t, i) => el("th", { class: i ? "n" : "" }, t)))),
      el("tbody", {}, ...shown.map((p) => el("tr", {},
        el("td", {}, el("button", { type: "button", onclick: () => openStock(p.symbol) }, `${p.name} ${p.symbol.split(".")[0]}`)),
        el("td", { class: "n" }, price(p.close)), el("td", { class: "n" }, `${fmt(p.turnover / 1e8, 1)} 億`), el("td", { class: "n" }, price(p.stop))))))] : []));
    setText($("picks-note"), `依 ${scan.day} 收盤，不含 ETF、注意股與處置股。過去條件都符合的股票，一個月後平均 ${enter.mean_pct > 0 ? "+" : ""}${enter.mean_pct}%，任何一天買進平均 ${all.mean_pct > 0 ? "+" : ""}${all.mean_pct}%，差距不大。`);
  } catch (err) { notice(explain(err)); }
}

// ---------------------------------------------------------------- 判斷準不準

// 檢驗每週自動重做，結論要跟著數字變；t 的絕對值到 2 才算不是運氣
function proofLead(s) {
  const { enter, avoid } = s.outcomes, off = Object.values(s.forecast_hit_pct).some((v) => v < 75 || v > 85);
  return [
    avoid.excess_pct < 0 && avoid.t <= -2 ? "「先不要買」有參考價值，之後的表現明顯比較差。" : "「先不要買」目前看不出參考價值。",
    enter.excess_pct > 0 && enter.t >= 2 ? "「可以考慮買」只有小幅優勢。" : "「可以考慮買」目前看不出優勢。",
    `照規則進出，${s.stocks} 檔裡有 ${s.beat_hold} 檔賺得比一直抱著多，${s.rule_drawdown_pct < s.hold_drawdown_pct ? "好處是跌得比較少。" : "也沒有跌得比較少。"}`,
    off ? "注意：價格區間最近估得不準，請保守看待。" : "",
  ].join("");
}
async function loadProof() {
  const symbol = state.symbol;
  setText($("bt-h"), ""); setText($("bt-text"), "計算中"); $("curve").replaceChildren();
  try {
    const { name, study: s, backtest: b, record } = await api(`/api/backtest?symbol=${encodeURIComponent(symbol)}`, { timeout: 45000 });
    if (symbol !== state.symbol) return;
    setText($("proof-lead"), proofLead(s));
    const signed = (v, unit) => `${v > 0 ? "+" : ""}${v}${unit}`;
    $("study").replaceChildren(el("table", {}, el("thead", {}, el("tr", {}, ...["出現這個判斷之後一個月", "平均報酬", "上漲的比例", "比同一天其他股票"].map((t, i) => el("th", { class: i ? "n" : "" }, t)))),
      el("tbody", {}, ...["enter", "wait", "avoid", "all"].map((k) => { const o = s.outcomes[k]; return el("tr", {},
        el("td", {}, VERDICT[k] || "任何一天買進"), el("td", { class: "n" }, signed(o.mean_pct, "%")), el("td", { class: "n" }, `${o.up_pct}%`),
        el("td", { class: "n" }, o.excess_pct == null ? "" : signed(o.excess_pct, " 個百分點"))); }))));
    setText($("study-note"), `${s.stocks} 檔股票，${s.from} 到 ${s.to}，含息，每週自動重新檢驗。最大跌幅的中位數，照規則是 ${s.rule_drawdown_pct}%，一直抱著是 ${s.hold_drawdown_pct}%。這些都是現在仍在交易的股票，沒有算進已下市的，所以報酬偏樂觀。`);
    $("hits").replaceChildren(...[["5", "一週後"], ["20", "一個月後"], ["60", "三個月後"]].map(([h, t]) =>
      el("div", {}, el("span", {}, t), el("b", {}, `${s.forecast_hit_pct[h]}%`))));
    $("record").replaceChildren(...[[5, "一週後"], [20, "一個月後"], [60, "三個月後"]].map(([days, t]) => {
      const r = record.spans[days] || { made: 0, checked: 0, hits: 0 };
      return el("div", {}, el("span", {}, t), el("b", {}, r.checked ? `${Math.round(r.hits / r.checked * 100)}%` : "還沒到期"),
        el("small", {}, r.checked ? `${r.checked} 筆到期，${r.hits} 筆落在範圍內` : `已記下 ${r.made} 筆`));
    }));
    setText($("record-note"), record.since ? `從 ${record.since} 開始記錄自選股與加權指數。同一天的股票常一起漲跌，累積幾個月後數字才有參考價值。` : "下次收盤後開始記錄。");
    setText($("bt-h"), `${name}：照規則進出和一直抱著`);
    if (!b) { setText($("bt-text"), "歷史太短，無法回測。"); return; }
    setText($("bt-text"), `${b.from} 到 ${b.to}，照規則買進 ${b.trades} 次，報酬 ${signed(b.rule.return_pct, "%")}，中途最多跌 ${b.rule.drawdown_pct}%；一直抱著報酬 ${signed(b.hold.return_pct, "%")}，中途最多跌 ${b.hold.drawdown_pct}%。已算股利、手續費與證交稅。`);
    drawCurve(b.curve);
  } catch (err) { if (symbol === state.symbol) { setText($("bt-text"), ""); notice(explain(err)); } }
}
function drawCurve(curve) {
  const W = Math.max(320, $("curve").clientWidth), H = 300, right = 70, values = curve.flatMap((c) => [c[1], c[2]]);
  const lo = Math.min(0, ...values), hi = Math.max(...values, 1), y = (v) => 14 + (hi - v) / (hi - lo) * (H - 44), x = (i) => i / (curve.length - 1) * (W - right);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "照規則進出與一直抱著的累積報酬" });
  for (let i = 0; i <= 4; i++) { const v = lo + (hi - lo) * i / 4; svg.append(el("line", { class: "grid", x1: 0, x2: W - right, y1: y(v), y2: y(v) }), el("text", { x: W - right + 8, y: y(v) + 4 }, `${fmt(v, 0)}%`)); }
  svg.append(el("path", { class: "hold", d: path(curve.map((c, i) => [x(i), y(c[2])])) }), el("path", { class: "rule", d: path(curve.map((c, i) => [x(i), y(c[1])])) }));
  curve.forEach((c, i) => { if (i && c[0].slice(0, 4) !== curve[i - 1][0].slice(0, 4) && (W > 600 || +c[0].slice(0, 4) % 2 === 0)) svg.append(el("text", { x: x(i), y: H - 6 }, c[0].slice(0, 4))); });
  $("curve").replaceChildren(el("p", { class: "muted" }, "深線是照規則進出，淺線是一直抱著"), svg);
}

// ---------------------------------------------------------------- 換頁

const PAGES = ["today", "stock", "sectors", "proof"];
function route() {
  const [tab, raw] = location.hash.slice(1).split("/");
  const page = PAGES.includes(tab) ? tab : "today";
  let symbol = state.symbol;
  try { if (raw) symbol = decodeURIComponent(raw); } catch { /* 網址打錯就維持原本的股票 */ }
  const changed = symbol !== state.symbol;
  state.symbol = symbol;
  notice("");
  for (const id of PAGES) $(id).hidden = id !== page;
  for (const a of document.querySelectorAll("[data-tab]")) markCurrent(a, a.dataset.tab === page);
  if (state.live) renderList();
  if (page === "stock") { if (changed || !state.report) loadStock(symbol); else drawChart(); }
  if (page === "today") loadToday();
  if (page === "sectors") loadSectors();
  if (page === "proof") loadProof();
}
addEventListener("hashchange", route);
route();
poll();
