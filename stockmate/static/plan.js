// 我的計畫：5 個問題、計畫、第一課和第一筆假錢買進、10 年檢驗
import { HORIZONS, api, digitsOf, fill, h, memo, messageLine, num, pct, phrases, run, say, share, when, yuan } from "./ui.js";
import { lines } from "./charts.js";
import { accuracyTable } from "./look.js";

export async function open() {
  const data = await api("/api/plan");
  const root = h("div", { class: "page plan" });
  const draft = memo.get("draft");
  if (data.plan) memo.set("planned", true);
  if (data.plan && !draft?.changing) result(root, data);
  else ask(root, data);
  return { node: root, busy: () => root.querySelector("form.question") != null && root.contains(document.activeElement) };
}

// ------------------------------------------------------------ 一次一題

const wan = (n) => (n >= 10000 ? `也就是 ${num(n / 10000, 2)} 萬元` : "");

function ask(root, data, focus = false) {
  const { questions } = data, saved = memo.get("draft");
  const answers = { ...(data.answers || {}), ...(saved?.answers || {}) };
  const changing = Boolean(data.plan);
  let at = Math.min(saved?.at || 0, questions.length - 1);
  const keep = () => memo.set("draft", { answers, at, changing });

  function show(move) {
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
      box = [h("h1", { tabindex: "-1", "data-short": "我的計畫" }, h("label", { for: "answer" }, phrases(q.text))), h("p", { id: "help" }, q.help), h("div", { class: "money" }, input, h("span", {}, "元")), echo];
    } else {
      const options = q.options.map((o, i) => h("label", { class: "option" }, h("input", { type: "radio", name: "answer", value: i, checked: answers[q.id] === o.value, onchange: () => { answers[q.id] = o.value; keep(); say(message, ""); } }), h("span", {}, o.label)));
      read = () => (answers[q.id] == null ? "請選一個。拿不定主意，就選比較保守的。" : "");
      box = [h("h1", { tabindex: "-1", id: "question-text", "data-short": "我的計畫" }, phrases(q.text)), h("p", { id: "help" }, q.help), h("div", { class: "options", role: "radiogroup", "aria-labelledby": "question-text", "aria-describedby": "help" }, options)];
    }
    const form = h("form", { class: "leaf pad question under", novalidate: true, onsubmit: (event) => {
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
      }, "正在算…");
    } }, h("div", { class: "todo" }, box), h("div", { class: "buttons" }, next, at > 0 && h("button", { type: "button", class: "quiet", onclick: () => { at -= 1; keep(); show(true); } }, "上一題")), message);
    root.replaceChildren(h("div", { class: "narrow" },
      at === 0 && !changing ? h("p", { class: "welcome" }, "第一次用股伴，先回答 5 題，大約 2 分鐘。股伴會算出適合你的投資計畫。答案只存在這台電腦裡。") : null,
      h("p", { class: "quiet" }, `第 ${at + 1} 題，共 ${questions.length} 題`),
      h("div", { class: "bar", "aria-hidden": "true" }, questions.map((_, i) => h("i", { class: i < at ? "past" : i === at ? "now" : "" }))), form,
      changing ? h("p", {}, h("button", { type: "button", class: "link", onclick: () => { memo.set("draft", null); result(root, data); root.querySelector("h1").focus(); } }, "不改了，回到原本的計畫"))
        : h("p", { class: "quiet" }, "可以先去看別頁，答過的會留著，回來再接著答。")));
    if (move) { scrollTo(0, 0); (form.querySelector("input:checked") || form.querySelector("input")).focus(); }
  }
  show(focus);
}

// ------------------------------------------------------------ 計畫

async function result(root, data) {
  const p = data.plan, path = h("section", { class: "path", "aria-labelledby": "path" }), proof = h("div", {});
  root.replaceChildren(
    h("section", { class: "leaf pad" }, h("div", { class: "todo" }, h("h1", { tabindex: "-1", "data-short": "我的計畫" }, phrases(p.headline)), split(p),
      p.ready && h("p", {}, `買滿一年後，如果 0050 再跌一次過去最深的 ${share(p.worst_case.pct)}，你會少大約 ${yuan(p.worst_case.amount)}。先問自己撐不撐得住。`)),
      h("details", { class: "math" }, h("summary", {}, "怎麼算的"), h("ol", {}, p.math.map((m) => h("li", {}, m))))),
    path,
    h("section", { class: "sheet" }, h("h2", {}, "照著做"), h("ol", { class: "todo-list" }, p.steps.map((s) => h("li", {}, h("h3", {}, s.title), h("p", {}, s.text)))),
      p.cautions.length ? [h("h3", {}, "要小心的事"), h("ul", { class: "plain" }, p.cautions.map((c) => h("li", {}, c)))] : null,
      h("p", {}, h("button", { type: "button", class: "quiet", onclick: () => { memo.set("draft", { answers: data.answers || {}, at: 0, changing: true }); ask(root, data, true); } }, "重新回答 5 題"))),
    proof);
  fillPath(path);
  fillProof(proof);
}

function split(p) {
  if (!p.stock_pct) return null;
  const etf = h("span", { class: "etf" }, `ETF ${p.stock_pct}%`), bank = h("span", { class: "bank" }, `銀行 ${100 - p.stock_pct}%`);
  etf.style.flexGrow = p.stock_pct;
  bank.style.flexGrow = 100 - p.stock_pct;
  return h("div", { class: "split", role: "img", "aria-label": `每 100 元，${p.stock_pct} 元買 ETF，${100 - p.stock_pct} 元留在銀行` }, etf, p.stock_pct < 100 && bank);
}

// 計畫、第一課、第一筆假錢買進：做到哪裡由伺服器的紀錄決定，不用另外存
async function fillPath(box) {
  const [lessons, practice] = await Promise.all([api("/api/lessons"), api("/api/practice")]).catch(() => []);
  if (!lessons || !practice) { box.remove(); return; }
  const first = lessons.lessons[0], learned = lessons.lessons.some((l) => l.score != null);
  const bought = practice.trades.some((t) => t.account === "me") || practice.orders.some((o) => o.status === "waiting");
  if (learned && bought) { box.remove(); return; }
  const stops = [["定好計畫", true, null], [`上第 1 課：${first.title}（${first.minutes} 分鐘）`, learned, [`#learn/${first.id}`, "開始上課"]], ["用假錢買第一筆 0050", bought, ["#practice/0050.TW", "去練習"]]];
  const now = stops.findIndex(([, done]) => !done);
  box.append(h("h2", { id: "path" }, "接下來"), h("ol", {}, stops.map(([text, done, link], i) => h("li", { class: done ? "done" : i === now ? "now" : "" },
    h("i", { "aria-hidden": "true" }, done ? "○" : i + 1), h("span", {}, text, done && h("span", { class: "sr" }, "，完成了")), i === now && h("a", { class: "button", href: link[0] }, link[1])))));
}

// ------------------------------------------------------------ 10 年檢驗

const earned = (v) => `${v < 0 ? "賠" : "賺"} ${num(Math.abs(v), 0)}%`;

const REPLAY = [{ key: "etf", name: "只買 0050", short: "只買 0050", index: 2 }, { key: "demo", name: "AI 示範帳戶的做法", short: "AI 示範", index: 1 }, { key: "rules", name: "只照規則買賣個股", short: "照規則", index: 3 }];

async function fillProof(box) {
  box.replaceChildren(h("p", { class: "quiet" }, "正在讀取 10 年的檢驗結果…"));
  let d;
  try { d = await api("/api/proof"); } catch (error) {
    const again = h("button", { type: "button", class: "quiet", onclick: () => fillProof(box) }, "再試一次");
    box.replaceChildren(h("section", { class: "sheet" }, h("h2", {}, "股伴的方法，過去 10 年準不準"), h("p", { class: "say bad" }, error.message), again));
    return;
  }
  if (!Object.keys(d?.forecast_test || {}).length) {
    fill(box, h("section", { class: "sheet" }, h("h2", {}, "股伴的方法，過去 10 年準不準"), h("p", { class: "lead" }, "還沒有檢驗結果。在那之前，股伴的估計都只能當參考。")));
    return;
  }
  const r = d.replay, tests = d.forecast_test || {}, passed = Object.values(tests).filter((t) => t.passed).length, rules = d.rules || {};
  const live = Object.entries(d.record || {}).filter(([, x]) => x?.checked);
  fill(box,
    r?.curve?.length > 1 ? h("section", { class: "sheet" }, h("h2", {}, "如果過去 10 年照著做"),
      h("p", { class: "lead" }, r.rules && r.etf ? `只買 0050 ${earned(r.etf.return_pct)}，只照規則買賣個股${earned(r.rules.return_pct)}。` : null),
      h("p", {}, `從 ${r.from.slice(0, 4)} 年到 ${r.to.slice(0, 4)} 年，用當時就能知道的資料一天一天重做，手續費和稅都算。`, r.stocks_used ? "AI 示範帳戶會買少量個股。" : "照規則挑個股的方法沒有通過檢驗，所以 AI 示範帳戶只買 ETF。"),
      lines("過去 10 年三種做法賺賠幾 %", r.curve, REPLAY),
      h("ul", { class: "drops" }, [["只買 0050", r.etf], ["AI 示範帳戶的做法", r.demo], ["只照規則買賣個股", r.rules]].filter(([, x]) => x).map(([name, x]) => h("li", {}, `${name}：總共${earned(x.return_pct)}，中間最慘從最高點跌掉 ${num(Math.abs(x.drawdown_pct), 0)}%`))),
      h("p", {}, "過去這樣，不代表以後也會這樣。")) : null,
    h("section", { class: "sheet" }, h("h2", {}, "股伴猜漲跌準不準"),
      h("p", { class: "lead" }, passed === 0 ? "不夠準。所以每個估計旁邊都寫「僅供參考」，也不會拿來決定買賣。" : passed === Object.keys(tests).length ? "測試時比簡單猜法準一點，但還是常常猜錯。" : `${Object.entries(tests).filter(([, t]) => t.passed).map(([k]) => HORIZONS[k]).join("、")}的估計比簡單猜法準一點，其他的只能參考。`),
      h("p", {}, "拿每一年以前的資料來猜那一年，再和真的結果比。跟兩種不用動腦的猜法放在一起看：每次都猜漲、每次都猜 0%。"),
      accuracyTable(tests),
      h("p", {}, live.length ? `實際使用以來：${live.map(([k, x]) => `${HORIZONS[k]}的估計對過 ${num(x.checked, 0)} 次答案，方向對 ${num(x.direction_pct, 0)}%，落在範圍裡 ${num(x.hit_pct, 0)}%`).join("；")}。` : "股伴每天的估計都會存下來，到期那天自動對答案，結果會出現在這裡。")),
    rules.conditions?.length ? h("section", { class: "sheet" }, h("h2", {}, "挑股票的規則有沒有用"),
      h("p", { class: "lead" }, rules.passed ? "通過檢驗，但只能小量使用，個股加起來最多兩成。" : "沒有贏過只買 0050。所以個股只拿來學習，不建議用真錢照著買。"),
      h("details", {}, h("summary", {}, `${rules.conditions.length} 個條件各自的成績`), h("div", { class: "scroll", tabindex: "0", role: "group", "aria-label": "條件成績表格" }, h("table", {},
        h("thead", {}, h("tr", {}, ["條件", "2017 到 2021 年多賺", "2022 年以後多賺", "有沒有採用"].map((t) => h("th", { scope: "col" }, t)))),
        h("tbody", {}, rules.conditions.map((c) => h("tr", {}, h("th", { scope: "row" }, c.title), h("td", {}, pct(c.design_excess_pct)), h("td", {}, pct(c.verify_excess_pct)), h("td", {}, c.used ? "有" : "沒有")))))),
        h("p", {}, "「多賺」是符合條件的股票，在之後 20 個交易日比同一天的其他股票平均多漲幾 %。負的就是比較差。"))) : null);
}
