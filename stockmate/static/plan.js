// 我的計畫：先打招呼、5 個問題、計畫、10 年檢驗
import { HORIZONS, api, digitsOf, fill, h, memo, messageLine, num, pct, phrases, run, say, share, why, yuan } from "./ui.js";
import { art, icon } from "./icons.js";
import { lines } from "./charts.js";
import { accuracyTable } from "./look.js";
import { closePath, loadPath, track } from "./path.js";

export async function open() {
  const data = await api("/api/plan");
  const root = h("div", { class: "page plan" });
  const draft = memo.get("draft");
  if (data.plan) memo.set("planned", true);
  else memo.set("path-done", null);
  if (data.plan && !draft?.changing) await result(root, data);
  else if (!data.plan && !draft) welcome(root, data);
  else ask(root, data);
  return { node: root, busy: () => root.querySelector("form.question") != null && root.contains(document.activeElement) };
}

// ------------------------------------------------------------ 第一次打開

function welcome(root, data) {
  const beats = [["move", "每天自動分析", "漲跌、機會、原因，算好等你看"], ["plan", "告訴你買多少", "照你的存款和目標，算出每月金額"], ["practice", "先用假錢練", "10 萬元假錢，按錯也沒關係"]];
  root.replaceChildren(h("section", { class: "hero welcome" },
    h("div", { class: "say-it" }, h("h1", { tabindex: "-1", "data-short": "歡迎" }, phrases("沒買過股票，從這裡開始")),
      h("ul", { class: "beats" }, beats.map(([name, title, text]) => h("li", {}, h("span", { class: "tile" }, icon(name)), h("span", {}, h("b", {}, title), h("small", {}, text))))),
      h("button", { type: "button", onclick: () => { memo.set("draft", { answers: {}, at: 0, changing: false }); ask(root, data, true); } }, "開始，先回答 5 題"),
      h("p", { class: "small" }, "大約 2 分鐘。答案只存在這台電腦。")),
    h("div", { class: "frame" }, h("p", { class: "sr" }, "一共三步：定計畫、上第一課、用假錢買第一筆。"), art("plan"))));
}

// ------------------------------------------------------------ 一次一題

const wan = (n) => (n >= 10000 ? `${num(n / 10000, 2)} 萬元` : "");
const PRESETS = { savings: [0, 50000, 100000, 300000], monthly: [1000, 3000, 5000, 10000] };

function ask(root, data, focus = false) {
  const { questions } = data, saved = memo.get("draft");
  const answers = { ...(data.answers || {}), ...(saved?.answers || {}) };
  const changing = Boolean(data.plan);
  let at = Math.min(saved?.at || 0, questions.length - 1);
  const keep = () => memo.set("draft", { answers, at, changing });

  function show(move, way = "on") {
    const q = questions[at], last = at === questions.length - 1;
    const message = messageLine(), next = h("button", { type: "submit" }, last ? "算出我的計畫" : "下一題");
    let read, box;
    if (q.type === "money") {
      const echo = h("p", { class: "echo", "aria-live": "polite" });
      const input = h("input", { id: "answer", type: "text", inputmode: "numeric", autocomplete: "off", value: answers[q.id] == null ? "" : num(answers[q.id], 0), "aria-describedby": "help", oninput: () => {
        const value = digitsOf(input.value);
        echo.textContent = Number.isFinite(value) ? wan(value) : "";
        if (Number.isFinite(value) && /^[\d,，]+$/.test(input.value.trim()) && input.selectionStart === input.value.length) input.value = num(value, 0);
        read();
      } });
      echo.textContent = wan(answers[q.id] || 0);
      read = () => {
        const value = digitsOf(input.value);
        if (!Number.isFinite(value)) { delete answers[q.id]; return input.value.trim() ? "請填數字，例如 50000。" : "請填一個數字，沒有就填 0。"; }
        if (!Number.isInteger(value) || value < q.min || value > q.max) return `請填 ${num(q.min, 0)} 到 ${num(q.max, 0)} 之間的整數。`;
        answers[q.id] = value;
        keep();
        return "";
      };
      const set = (v) => { input.value = num(v, 0); echo.textContent = wan(v); read(); say(message, ""); input.focus(); };
      box = [h("h1", { tabindex: "-1", "data-short": "我的計畫" }, h("label", { for: "answer" }, phrases(q.text))), h("p", { id: "help" }, q.help), h("div", { class: "money" }, input, h("span", {}, "元"), echo),
        PRESETS[q.id] && h("div", { class: "chips" }, PRESETS[q.id].map((v) => h("button", { type: "button", class: "chip", onclick: () => set(v) }, num(v, 0))))];
    } else {
      const options = q.options.map((o, i) => {
        const left = q.id === "loss" ? h("span", { class: "left", "aria-hidden": "true" }, h("i", {})) : null;
        if (left) left.firstChild.style.width = `${100 - o.value}%`;
        return h("label", { class: "option" }, h("input", { type: "radio", name: "answer", value: i, checked: answers[q.id] === o.value, onchange: () => { answers[q.id] = o.value; keep(); say(message, ""); } }), h("span", {}, o.label), left);
      });
      read = () => (answers[q.id] == null ? "請選一個。拿不定主意，就選比較保守的。" : "");
      box = [h("h1", { tabindex: "-1", id: "question-text", "data-short": "我的計畫" }, phrases(q.text)), h("p", { id: "help" }, q.help), h("div", { class: "options", role: "radiogroup", "aria-labelledby": "question-text", "aria-describedby": "help" }, options)];
    }
    const form = h("form", { class: "card question", novalidate: true, onsubmit: (event) => {
      event.preventDefault();
      const wrong = read();
      if (wrong) { say(message, wrong, true); form.querySelector("input").focus(); return; }
      if (!last) { at += 1; keep(); show(true); return; }
      run(next, message, async () => {
        const reply = await api("/api/plan", { answers });
        memo.set("draft", null);
        memo.set("planned", true);
        await result(root, reply);
        scrollTo(0, 0);
        root.querySelector("h1").focus({ preventScroll: true });
        return "計畫算好了";
      }, "正在算…");
    } }, box, message, h("div", { class: "buttons dock" }, next, at > 0 && h("button", { type: "button", class: "quiet", onclick: () => { at -= 1; keep(); show(true, "back"); } }, "上一題")));
    root.replaceChildren(h("div", { class: "narrow" },
      h("div", { class: "heading" }, h("p", { class: "quiet" }, `第 ${at + 1} 題，共 ${questions.length} 題`),
        changing ? h("button", { type: "button", class: "link", onclick: () => { memo.set("draft", null); result(root, data).then(() => root.querySelector("h1").focus()); } }, "不改了") : h("p", { class: "quiet" }, "答過的會留著")),
      h("div", { class: "bar", "aria-hidden": "true" }, questions.map((_, i) => h("i", { class: i < at ? "past" : i === at ? "now" : "" }))), h("div", { class: "stage", "data-way": way }, form)));
    if (move) { scrollTo(0, 0); (form.querySelector("input:checked") || form.querySelector("input")).focus({ preventScroll: true }); }
  }
  show(focus);
}

// ------------------------------------------------------------ 計畫

async function result(root, data) {
  const p = data.plan, proof = h("div", { class: "proof" });
  const path = await loadPath();
  const next = path && h("section", { class: "panel path" }, h("h2", {}, path.finished ? "三步都完成了" : "計畫定好了，接著做"), track(path.steps, true),
    path.finished && h("button", { type: "button", class: "quiet", onclick: () => { closePath(); next.remove(); } }, "收起來"));
  const figure = (name, value, label, note) => h("li", {}, icon(name), h("small", {}, label), h("b", {}, value), h("span", {}, note));
  fill(root,
    h("section", { class: "hero" }, h("div", { class: "say-it" }, h("h1", { tabindex: "-1", "data-short": "我的計畫" }, phrases(p.headline)), split(p),
      why("怎麼算的", h("ol", { class: "math" }, p.math.map((m) => h("li", {}, m))))), h("div", { class: "frame" }, art("basket"))),
    next,
    p.ready ? h("ul", { class: "figures" }, figure("basket", yuan(p.monthly_etf), "每月買 ETF", "0050 或 006208，選一檔"), p.keep_cash != null && figure("bank", yuan(p.keep_cash), "留在銀行", "不買股票"),
      figure("dip", yuan(-p.worst_case.amount).replace("-", "−"), "最慘可能少", `買滿一年後，0050 再跌一次 ${share(p.worst_case.pct)}`)) : null,
    h("div", { class: "row" }, h("section", {}, h("h2", {}, "照著做"), h("ol", { class: "steps-list" }, p.steps.map((s, i) => h("li", {}, h("details", { open: i === 0 }, h("summary", {}, h("i", { "aria-hidden": "true" }, i + 1), h("b", {}, s.title), icon("chevron")), h("p", {}, s.text)))))),
    h("div", { class: "side" }, p.cautions.length ? h("div", { class: "panel" }, h("h2", {}, icon("care"), "要小心"), h("ul", { class: "cautions" }, p.cautions.map((c) => h("li", {}, c)))) : null,
      h("button", { type: "button", class: "quiet", onclick: () => { memo.set("draft", { answers: data.answers || {}, at: 0, changing: true }); ask(root, data, true); } }, "重新回答 5 題"))),
    proof);
  fillProof(proof);
}

function split(p) {
  if (!p.stock_pct) return null;
  const etf = h("span", { class: "etf" }, `ETF ${p.stock_pct}%`), bank = h("span", { class: "bank" }, `銀行 ${100 - p.stock_pct}%`);
  etf.style.flexGrow = p.stock_pct;
  bank.style.flexGrow = 100 - p.stock_pct;
  return h("div", { class: "split", role: "img", "aria-label": `每 100 元，${p.stock_pct} 元買 ETF，${100 - p.stock_pct} 元留在銀行` }, etf, p.stock_pct < 100 && bank);
}

// ------------------------------------------------------------ 10 年檢驗

const earned = (v) => `${v < 0 ? "賠" : "賺"} ${num(Math.abs(v), 0)}%`;

const REPLAY = [{ key: "etf", name: "只買 0050", short: "只買 0050", index: 2 }, { key: "demo", name: "AI 示範帳戶的做法", short: "AI 示範", index: 1 }, { key: "rules", name: "只照規則買賣個股", short: "照規則", index: 3 }];

async function fillProof(box) {
  box.replaceChildren(h("p", { class: "quiet" }, "正在讀取 10 年的檢驗結果…"));
  let d;
  try { d = await api("/api/proof"); } catch (error) {
    const again = h("button", { type: "button", class: "quiet", onclick: () => fillProof(box) }, "再試一次");
    box.replaceChildren(h("section", {}, h("h2", {}, "過去 10 年準不準"), h("p", { class: "say bad" }, error.message), again));
    return;
  }
  if (!Object.keys(d?.forecast_test || {}).length) {
    fill(box, h("section", {}, h("h2", {}, "過去 10 年準不準"), h("p", { class: "lead" }, "還沒有檢驗結果。在那之前，股伴的估計都只能當參考。")));
    return;
  }
  const r = d.replay, tests = d.forecast_test || {}, passed = Object.values(tests).filter((t) => t.passed).length, rules = d.rules || {};
  const live = Object.entries(d.record || {}).filter(([, x]) => x?.checked);
  fill(box,
    r?.curve?.length > 1 ? h("section", {}, h("h2", {}, "如果過去 10 年照著做"),
      h("p", { class: "lead" }, r.rules && r.etf ? `只買 0050 ${earned(r.etf.return_pct)}，只照規則買賣個股${earned(r.rules.return_pct)}。` : null),
      h("ul", { class: "drops" }, [["etf", "只買 0050", r.etf], ["demo", "AI 示範帳戶", r.demo], ["rules", "照規則買個股", r.rules]].filter(([, , x]) => x).map(([key, name, x]) => h("li", {}, h("span", {}, h("i", { class: `key ${key}` }), name), h("b", {}, earned(x.return_pct)), h("small", {}, `中間最慘跌 ${num(Math.abs(x.drawdown_pct), 0)}%`)))),
      lines("過去 10 年三種做法賺賠幾 %", r.curve, REPLAY, false),
      why("怎麼測的", h("p", {}, `從 ${r.from.slice(0, 4)} 年到 ${r.to.slice(0, 4)} 年，用當時就能知道的資料一天一天重做，手續費和稅都算，錢全部放在股市。${r.stocks_used ? "AI 示範帳戶會買少量個股。" : "照規則挑個股的方法不夠可靠，所以 AI 示範帳戶只買 ETF。"}`)),
      h("p", { class: "quiet" }, "過去這樣，不代表以後也會這樣。")) : null,
    h("div", { class: "row even" }, h("section", {}, h("h2", {}, "股伴猜漲跌準不準"),
      h("p", { class: "lead" }, passed === 0 ? "不夠準，所以都寫「僅供參考」。" : passed === Object.keys(tests).length ? "測試時比簡單猜法準一點，但還是常常猜錯。" : `${Object.entries(tests).filter(([, t]) => t.passed).map(([k]) => HORIZONS[k]).join("、")}的估計比簡單猜法準一點，其他的只能參考。`),
      accuracyTable(tests), why("怎麼測的", h("p", {}, "拿每一年以前的資料來猜那一年，再和真的結果比。旁邊放兩種不用動腦的猜法：每次都猜漲、每次都猜 0%。")),
      h("p", { class: "quiet" }, live.length ? `實際使用以來：${live.map(([k, x]) => `${HORIZONS[k]}的估計對過 ${num(x.checked, 0)} 次答案，方向對 ${num(x.direction_pct, 0)}%，落在範圍裡 ${num(x.hit_pct, 0)}%`).join("；")}。` : "股伴每天的估計都會存下來，到期那天自動對答案，結果會出現在這裡。")),
    rules.conditions?.length ? h("section", {}, h("h2", {}, "挑股票的規則有沒有用"),
      h("p", { class: "lead" }, rules.passed ? "通過檢驗，但只能小量使用，個股加起來最多兩成。" : "過去 10 年沒有贏過只買 0050，所以個股只拿來學習。"),
      !rules.passed && rules.verify?.rules?.return_pct > rules.verify?.etf?.return_pct && h("p", {}, `只看 2022 年以後，照規則${earned(rules.verify.rules.return_pct)}，只買 0050 ${earned(rules.verify.etf.return_pct)}。但少了賺最多的那一檔就會輸，可能只是運氣好，所以不採用。`),
      h("details", { class: "why" }, h("summary", {}, `${rules.conditions.length} 個條件各自的成績`), h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": "條件成績表格" }, h("table", {},
        h("thead", {}, h("tr", {}, ["條件", "2017 到 2021 年多賺", "2022 年以後多賺", "有沒有採用"].map((t) => h("th", { scope: "col" }, t)))),
        h("tbody", {}, rules.conditions.map((c) => h("tr", {}, h("th", { scope: "row" }, c.title), h("td", {}, pct(c.design_excess_pct)), h("td", {}, pct(c.verify_excess_pct)), h("td", {}, c.used ? "有" : "沒有")))))),
        h("p", {}, "「多賺」是符合條件的股票，在之後 20 個交易日比同一天的其他股票平均多漲幾 %。負的就是比較差。"))) : null));
}
