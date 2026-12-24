"use strict";

const state = {
  stocks: [],
  portfolio: null,
  accounts: [],
  currentAccount: null,
  accountId: Number(localStorage.getItem("stockmate-account-id")) || 1,
  performance: null,
  selectedSymbol: null,
  pendingOrder: null,
  editingOrderId: null,
  classGroup: "",
  selectedCategoryKey: "",
  orderSymbol: null,
  orderQuote: null,
  previewTimer: null,
  previewSeq: 0,
  chartSymbol: null,
  syncTimer: null,
  lastDataVersion: null,
  lastTickCount: null,
  lastTickAt: null,
  liveState: null,
  serverClockOffsetMs: 0,
  liveRefreshing: false,
  livePollInFlight: false,
  lastZeroPollAt: 0,
  initialOverviewLoadedAt: 0,
  searchTimer: null,
  aiStatus: { configured: false, model: "", reason: "", message: "", loaded: false },
  aiDailyBrief: null,
  aiDailyLoading: false,
  aiDailyError: null,
  aiDailyExpanded: false,
  aiStockCache: {},
  aiStockLoading: {},
  aiStockError: {},
  aiQaHistory: {},
  aiQaLoading: {},
  aiQaError: {},
  aiQaDraft: {},
};

const AI_QUICK_QUESTIONS = [
  "現在適合買嗎？",
  "跌破哪裡要停損？",
  "這檔現在會不會太貴？",
];

const fmtMoney = (n) => Number(n).toLocaleString("zh-TW", { maximumFractionDigits: 2 });
const isFiniteNum = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
const GUIDE_STORAGE_KEY = "stockmate-guide-dismissed";
const ACCOUNT_STORAGE_KEY = "stockmate-account-id";

const MINDSET_TAG_DEFS = [
  { key: "system_signal", label: "看系統趨勢狀態", warn: false },
  { key: "value_hold", label: "存股價值", warn: false },
  { key: "pullback_add", label: "回檔分批", warn: false },
  { key: "social_tip", label: "聽社群報牌", warn: true },
  { key: "fomo_chase", label: "怕錯過追高", warn: true },
  { key: "panic_sell", label: "恐慌殺低", warn: true },
];
const MINDSET_TAG_MAP = Object.fromEntries(MINDSET_TAG_DEFS.map((t) => [t.key, t]));

function parseMindsetTags(raw) {
  if (!raw) return [];
  const list = Array.isArray(raw) ? raw : String(raw).split(",");
  const seen = new Set();
  const out = [];
  for (const item of list) {
    const k = String(item || "").trim();
    if (k && MINDSET_TAG_MAP[k] && !seen.has(k)) {
      seen.add(k);
      out.push(k);
    }
  }
  return out;
}

function getAccountFeeConfig() {
  const acct = state.currentAccount || {};
  return {
    feeDiscount: isFiniteNum(acct.fee_discount) ? Number(acct.fee_discount) : 0.28,
    minFeeLot: isFiniteNum(acct.min_fee_lot) ? Number(acct.min_fee_lot) : 20,
    minFeeOdd: isFiniteNum(acct.min_fee_odd) ? Number(acct.min_fee_odd) : 1,
  };
}

function formatDiscountZh(discount) {
  const val = Number(discount);
  if (!Number.isFinite(val) || val <= 0) return "--";
  if (val >= 0.995) return "無折扣";
  return `${Number((val * 10).toFixed(2))} 折`;
}

const signed = (n, digits = 2) => `${Number(n) >= 0 ? "+" : ""}${Number(n).toFixed(digits)}`;
const signedMoney = (n) => `${Number(n) >= 0 ? "+" : ""}${fmtMoney(n)}`;
const signCls = (n) => (Number(n) > 0 ? "pos" : (Number(n) < 0 ? "neg" : ""));

function formatTaipeiTime(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  try {
    return new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    }).format(d);
  } catch {
    return d.toTimeString().slice(0, 8);
  }
}

function formatTaipeiShort(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  try {
    const parts = new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      hour12: false,
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).formatToParts(d);
    const get = (t) => (parts.find((p) => p.type === t) || {}).value || "";
    return `${get("month")}/${get("day")} ${get("hour")}:${get("minute")}`;
  } catch {
    return String(isoStr);
  }
}

const GLOSSARY_TERMS = [
  {
    key: "ma20",
    title: "月線 (MA20)",
    code: "MA20",
    metaphor: "生活比喻：過去一個月買進這檔股票的「大家平均成本線」。",
    desc: "把最近 20 個交易日的收盤價加起來平均。股價站在月線上方，代表近一個月買的人多數賺錢、籌碼相對安定；跌破月線則代表近期進場者開始虧損，容易遇到解套賣壓。",
    tip: "新手口訣：先看股價在月線之上還是之下，順著大方向比較省力。",
  },
  {
    key: "bias",
    title: "乖離率 (Bias)",
    code: "BIAS %",
    metaphor: "生活比喻：股價與月線之間的「橡皮筋拉扯程度」。",
    desc: "衡量目前股價離月線有多遠。正乖離太大（例如超過 +8%），代表短線漲太急、像橡皮筋拉太緊隨時可能回彈修正；負乖離過大則代表短線急跌。",
    tip: "新手口訣：看到正乖離偏高先忍住不追高，等股價拉回靠近月線更安全。",
  },
  {
    key: "volume_ratio",
    title: "成交量倍數",
    code: "VOL RATIO",
    metaphor: "生活比喻：店門口今天的「排隊人潮和平常比多了幾倍」。",
    desc: "最近一個收盤日的成交量除以近 20 日平均量。1.0x 代表平常熱度；1.5x 以上代表市場突然聚焦。若「價漲量增」代表買氣有跟上；若「爆量長黑下跌」則要提防大戶急著撤退。",
    tip: "新手口訣：價漲搭配溫和放量較健康，無量上漲或爆量下殺都要提高警覺。",
  },
  {
    key: "rsi",
    title: "RSI 體溫計 (14 日)",
    code: "RSI14",
    metaphor: "生活比喻：測量市場買賣情緒的「體溫計（0～100 度）」。",
    desc: "比較近 14 天漲幅與跌幅的力道。70 以上像發燒「過熱」，短線追高容易燙傷；45～70 屬於健康或偏強區間；30 以下像體溫過低「超賣」，代表賣壓宣洩過度、可能醞釀反彈，但仍要等止跌訊號。",
    tip: "新手口訣：過熱(>70)不急著追，超賣(<30)不急著一把接刀，分批最安心。",
  },
  {
    key: "atr",
    title: "平均波動幅度 (ATR 14 日)",
    code: "ATR14 %",
    metaphor: "生活比喻：這檔股票平常一天會「搖晃多大」的避震器讀數。",
    desc: "統計近 14 個交易日平均每日價格震盪百分比。數值低（1%～2%）像搭公車般平穩；數值高（3.5% 以上）像搭雲霄飛車，單日上下劇烈，部位應該縮小、停損空間也要留得更合理。",
    tip: "新手口訣：波動越大的股票，投入金額越要縮小，才不會被正常震盪嚇出場。",
  },
  {
    key: "support_resistance",
    title: "支撐價 / 壓力價",
    code: "SUPPORT / RESISTANCE",
    metaphor: "生活比喻：股價近期的「地板（防守價）」與「天花板（壓力價）」。",
    desc: "支撐價是近 20 日跌到附近就常有買盤承接的參考地板；壓力價是漲到附近常有人想先獲利了結的參考天花板。離地板近時防守容易算，逼近天花板時則要觀察能不能放量突破。",
    tip: "新手口訣：參考防守價可用來思考停損點，買在接近天花板位置則報酬空間較窄。",
  },
  {
    key: "stop_loss_profit",
    title: "停損價 / 停利價",
    code: "STOP LOSS / TAKE PROFIT",
    metaphor: "生活比喻：投資的「安全氣囊」與「到站下車鬧鐘」。",
    desc: "停損價是下單前就先決定好「看錯最多願意賠多少就自動賣出」；股價跳空或跌停鎖死時，實際賣價可能更差。停利價是漲到目標就先落袋為安，防止帳面獲利坐過山車又吐回去。",
    tip: "新手口訣：進場前先設好停損價（常見買價 -5% 或參考防守價下方），再決定買幾股。",
  },
  {
    key: "max_drawdown",
    title: "最大回撤",
    code: "MAX DRAWDOWN",
    metaphor: "生活比喻：從山頂摔到谷底最痛的那一次。",
    desc: "回測期間，資產從最高點往下跌最多跌掉幾 %。數字越大，代表中途要忍受的帳面虧損越大；例如 50% 回撤要再漲 100% 才會回本。",
    tip: "新手口訣：先問自己能不能忍受這個跌幅，再看報酬率。",
  },
  {
    key: "risk_guard",
    title: "單標上限 20% 與冷靜鎖",
    code: "RISK GUARD",
    metaphor: "生活比喻：「雞蛋不放同一個籃子」加上「衝動暫停鍵」。",
    desc: "本系統規定單一股票最多只佔模擬總資產 20%，避免重壓一檔踩雷傷筋動骨；當日已實現虧損達 -5% 時，買進會鎖到隔天；1 小時內手動下單超過 3 次也會先暫停，強迫先冷靜再做決定。賣出不受限制。",
    tip: "新手口訣：風控不是為了限制獲利，而是確保你在最衝動的時候不會把本金輸光。",
  },
  {
    key: "order_type",
    title: "市價與限價",
    code: "MARKET / LIMIT",
    metaphor: "生活比喻：市價是「多少錢都現在買」，限價是「超過這個價我就不買」。",
    desc: "市價單會依即時五檔由最好的價格往下吃，量大時平均價會變差。限價單只在價格到你指定的位置（或更好）才成交，當天沒成交就失效。",
    tip: "新手口訣：冷門股、買賣價差大的股票，用限價比較不會買貴。",
  },
  {
    key: "tw_trade_costs",
    title: "整張 / 零股與台股費稅",
    code: "FEE & TAX",
    metaphor: "生活比喻：買股票像搭計程車，有「起跳價（低消）」與賣出時的「過路費（證交稅）」。",
    desc: "台股 1 張等於 1,000 股；資金較小時可用零股買 1～999 股。買進與賣出各收一次 0.1425% × 券商折數（預設 2.8 折，整張低消 20 元、零股低消 1 元）；賣出時政府另收證交稅（個股 0.3%、ETF 0.1%、債券 ETF 免稅）。",
    tip: "新手口訣：頻繁短進短出會被手續費與證交稅吃掉獲利，下單前務必看含費稅的真實損益。",
  },
];

function helpTipBtn(termKey, ariaLabel) {
  return el("button", {
    type: "button",
    class: "help-tip-btn",
    "data-glossary": termKey,
    "aria-label": ariaLabel || "查看名詞白話解釋",
    text: "?",
  });
}

function syncGuideRestoreButton() {
  const restoreBtn = document.getElementById("btn-restore-guide");
  if (!restoreBtn) return;
  const dismissed = localStorage.getItem(GUIDE_STORAGE_KEY) === "1";
  restoreBtn.textContent = dismissed ? "重新顯示 3 步驟導引" : "3 步驟導引已顯示";
  restoreBtn.disabled = !dismissed;
}

function applyGuideVisibility() {
  const guide = document.getElementById("beginner-guide");
  if (!guide) return;
  const dismissed = localStorage.getItem(GUIDE_STORAGE_KEY) === "1";
  guide.classList.toggle("hidden", dismissed);
  syncGuideRestoreButton();
}

function dismissGuide() {
  localStorage.setItem(GUIDE_STORAGE_KEY, "1");
  applyGuideVisibility();
}

function restoreGuide() {
  localStorage.removeItem(GUIDE_STORAGE_KEY);
  applyGuideVisibility();
  switchTab("tab-market");
  closeGlossary();
  const guide = document.getElementById("beginner-guide");
  if (guide) guide.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function renderGlossary(highlightKey = null) {
  const body = document.getElementById("glossary-body");
  if (!body) return;
  body.replaceChildren(
    ...GLOSSARY_TERMS.map((item) =>
      el(
        "article",
        {
          class: `glossary-item${highlightKey === item.key ? " highlighted" : ""}`,
          "data-term-key": item.key,
        },
        [
          el("div", { class: "glossary-item-head" }, [
            el("h4", { text: item.title }),
            el("span", { class: "glossary-term-code", text: item.code }),
          ]),
          el("p", { class: "glossary-metaphor", text: item.metaphor }),
          el("p", { class: "glossary-desc", text: item.desc }),
          el("p", { class: "glossary-tip", text: item.tip }),
        ],
      ),
    ),
  );
}

function openGlossary(termKey = null) {
  const modal = document.getElementById("glossary-modal");
  if (!modal) return;
  renderGlossary(termKey);
  syncGuideRestoreButton();
  modal.classList.remove("hidden");
  if (termKey) {
    const target = modal.querySelector(`[data-term-key="${termKey}"]`);
    if (target) {
      requestAnimationFrame(() => target.scrollIntoView({ behavior: "smooth", block: "center" }));
    }
  }
  const closeBtn = document.getElementById("glossary-close");
  if (closeBtn) closeBtn.focus();
}

function closeGlossary() {
  const modal = document.getElementById("glossary-modal");
  if (modal) modal.classList.add("hidden");
}

function rsiTagClass(rsiLabel, rsi14) {
  const label = String(rsiLabel || "");
  const val = isFiniteNum(rsi14) ? Number(rsi14) : null;
  if (label.includes("過熱") || (val !== null && val > 70)) return "tag-HEAVY_BUY";
  if (label.includes("偏強") || (val !== null && val >= 55)) return "tag-ADD";
  if (label.includes("超賣") || (val !== null && val < 30)) return "tag-SELL";
  if (label.includes("偏弱") || (val !== null && val < 45)) return "tag-HOLD";
  return "tag-neutral";
}

function atrPlainDesc(atrPct) {
  const val = Number(atrPct);
  if (val >= 3.5) return "波動偏大・部位宜縮小";
  if (val >= 2.0) return "波動適中";
  return "相對平穩";
}

/** 安全建立 DOM 節點，全部動態文字皆透過 textContent 寫入以避免 XSS。 */
function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const child of children) {
    if (typeof child === "string") node.appendChild(document.createTextNode(child));
    else if (child) node.appendChild(child);
  }
  return node;
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json();
  return { ok: res.ok, status: res.status, data };
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("stockmate-theme", theme);
  const label = document.getElementById("theme-label");
  if (label) label.textContent = theme === "dark" ? "淺色紙面模式" : "深色終端模式";
}

function buildSparkline(values, isUp) {
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", "0 0 120 32");
  svg.setAttribute("class", "sparkline");
  svg.setAttribute("aria-hidden", "true");
  if (!values || values.length < 2) return svg;

  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const coords = values.map((v, i) => {
    const x = (i / (values.length - 1)) * 116 + 2;
    const y = 28 - ((v - min) / span) * 24;
    return [Number(x.toFixed(1)), Number(y.toFixed(1))];
  });
  const pts = coords.map(([x, y]) => `${x},${y}`).join(" ");
  const color = isUp ? "var(--up)" : "var(--down)";

  const area = document.createElementNS(svgNS, "polygon");
  area.setAttribute("points", `2,30 ${pts} 118,30`);
  area.setAttribute("fill", color);
  area.setAttribute("fill-opacity", "0.10");

  const poly = document.createElementNS(svgNS, "polyline");
  poly.setAttribute("fill", "none");
  poly.setAttribute("stroke", color);
  poly.setAttribute("stroke-width", "1.6");
  poly.setAttribute("points", pts);

  svg.append(area, poly);
  return svg;
}

function buildAiSetupCard(contextLabel = "") {
  const { model, reason, message } = state.aiStatus;
  const command = `ollama pull ${model}`;
  const nodes = [
    el("strong", { text: message || "本機 AI 尚未就緒" }),
    el("p", {
      class: "muted-text",
      text: `${contextLabel ? `${contextLabel}：` : ""}AI 在這台電腦上執行，不需要金鑰，資料也不會傳到外部。`,
    }),
  ];
  if (reason === "not_running") {
    nodes.push(
      el("p", {}, [
        el("a", {
          href: "https://ollama.com/download",
          target: "_blank",
          rel: "noopener noreferrer",
          text: "下載 Ollama",
        }),
        el("span", { text: "，安裝並開啟後，在終端機下載模型（只需一次）：" }),
      ]),
    );
  }
  if (reason === "not_running" || reason === "model_missing") {
    nodes.push(el("code", { class: "ai-code-cmd", text: command }));
  }
  nodes.push(
    el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "重新檢查", onclick: loadAiStatus }),
    el("span", { class: "muted-text", text: "沒有 AI 時，行情、量化分析與模擬交易都能正常使用。" }),
  );
  return el("div", { class: "ai-setup-card" }, nodes);
}

function updateAiStatusBadge() {
  const pill = document.getElementById("ai-status-pill");
  const btn = document.getElementById("btn-ai-daily-brief");
  if (pill) {
    if (!state.aiStatus.loaded) {
      pill.textContent = "AI 檢查中...";
      pill.classList.remove("is-ready");
    } else if (state.aiStatus.configured) {
      pill.textContent = `本機 AI · ${state.aiStatus.model}`;
      pill.title = "在這台電腦上執行，資料不會傳到外部";
      pill.classList.add("is-ready");
    } else {
      pill.textContent = "本機 AI 未就緒";
      pill.title = state.aiStatus.message;
      pill.classList.remove("is-ready");
    }
  }
  if (btn) {
    btn.disabled = Boolean(state.aiDailyLoading);
    if (state.aiDailyLoading) btn.textContent = "AI 解讀中...";
    else if (state.aiDailyBrief && state.aiDailyExpanded) btn.textContent = "收合 AI 解讀";
    else btn.textContent = "AI 深度解讀";
  }
}

function renderAiDailyBrief() {
  updateAiStatusBadge();
  const box = document.getElementById("ai-daily-brief-box");
  if (!box) return;
  if (!state.aiDailyExpanded && !state.aiDailyLoading && !state.aiDailyError) {
    box.classList.add("hidden");
    box.replaceChildren();
    return;
  }

  box.classList.remove("hidden");

  if (!state.aiStatus.configured && !state.aiDailyLoading) {
    box.replaceChildren(
      el("div", { class: "ai-box-head" }, [
        el("span", { class: "eyebrow", text: "本機 AI · 啟用方式" }),
        el("button", {
          type: "button",
          class: "btn btn-ghost btn-sm",
          text: "關閉",
          onclick: () => {
            state.aiDailyExpanded = false;
            renderAiDailyBrief();
          },
        }),
      ]),
      buildAiSetupCard("啟用 AI 盤後深度解讀"),
    );
    return;
  }

  if (state.aiDailyLoading) {
    box.replaceChildren(
      el("span", { class: "eyebrow", text: "本機 AI · 盤勢解讀" }),
      el("p", { class: "muted-text", text: "正在整合目前自選股量化指標與趨勢分數，請稍候..." }),
    );
    return;
  }

  if (state.aiDailyError) {
    box.replaceChildren(
      el("div", { class: "ai-box-head" }, [
        el("span", { class: "eyebrow", text: "本機 AI · 盤勢解讀" }),
        el("button", {
          type: "button",
          class: "btn btn-ghost btn-sm",
          text: "重試",
          onclick: () => requestAiDailyBrief(true),
        }),
      ]),
      el("p", { class: "risk-note risk-note-warn", text: state.aiDailyError }),
    );
    return;
  }

  const d = state.aiDailyBrief;
  if (!d || !d.brief) {
    box.classList.add("hidden");
    return;
  }
  const b = d.brief;
  const focusPoints = Array.isArray(b.focus_points) ? b.focus_points.filter((p) => String(p || "").trim()) : [];
  const metaParts = [
    d.model || state.aiStatus.model || "本機 AI",
    d.generated_at ? `產出 ${formatTaipeiTime(d.generated_at)}` : "",
    d.cached ? "快取命中" : "即時產出",
  ].filter(Boolean);

  box.replaceChildren(
    ...[
      el("div", { class: "ai-box-head" }, [
        el("div", {}, [
          el("span", { class: "eyebrow", text: "本機 AI · 深度盤勢解讀" }),
          el("span", { class: "ai-meta-line", text: metaParts.join(" · ") }),
        ]),
        el("div", { class: "btn-group" }, [
          el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "重新產生",
            onclick: () => requestAiDailyBrief(true),
          }),
          el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "收合",
            onclick: () => {
              state.aiDailyExpanded = false;
              renderAiDailyBrief();
            },
          }),
        ]),
      ]),
      b.headline ? el("h3", { class: "ai-box-title", text: b.headline }) : null,
      b.market_mood ? el("p", { class: "ai-box-body", text: b.market_mood }) : null,
      focusPoints.length
        ? el(
            "ul",
            { class: "ai-focus-list" },
            focusPoints.map((pt) => el("li", { text: String(pt) })),
          )
        : null,
      b.caution ? el("p", { class: "ai-caution", text: `留意風險：${b.caution}` }) : null,
      d.disclaimer ? el("p", { class: "ai-disclaimer", text: d.disclaimer }) : null,
    ].filter(Boolean),
  );
}

async function loadAiStatus() {
  try {
    const res = await api("/api/ai/status");
    if (!res.ok) throw new Error();
    state.aiStatus = { ...res.data, loaded: true };
  } catch {
    state.aiStatus = { configured: false, model: "", reason: "", message: "無法取得本機 AI 狀態", loaded: true };
  }
  renderAiDailyBrief();
  const curStock = state.stocks.find((s) => s.symbol === state.selectedSymbol);
  if (curStock) renderInspectorAiSlot(curStock);
}

async function requestAiDailyBrief(forceRefresh = false) {
  state.aiDailyExpanded = true;
  if (!state.aiStatus.configured) {
    renderAiDailyBrief();
    return;
  }
  if (state.aiDailyLoading) return;
  state.aiDailyLoading = true;
  state.aiDailyError = null;
  renderAiDailyBrief();
  try {
    const res = await api("/api/ai/daily-brief", {
      method: "POST",
      body: JSON.stringify({ force_refresh: Boolean(forceRefresh) }),
    });
    if (res.ok && res.data) {
      state.aiDailyBrief = res.data;
    } else if (res.status === 503 || res.data?.configured === false) {
      await loadAiStatus();
      state.aiDailyBrief = null;
    } else {
      state.aiDailyError = res.data?.error || "AI 盤勢解讀暫時無法取得，請稍後再試。";
    }
  } catch {
    state.aiDailyError = "連線逾時或發生錯誤，請稍後再試。";
  } finally {
    state.aiDailyLoading = false;
    renderAiDailyBrief();
  }
}

async function requestAiStockAnalysis(stock, forceRefresh = false) {
  if (!stock || !stock.symbol) return;
  const sym = stock.symbol;
  if (!state.aiStatus.configured) {
    state.aiStockError[sym] = null;
    renderInspectorAiSlot(stock);
    return;
  }
  if (state.aiStockLoading[sym]) return;
  state.aiStockLoading[sym] = true;
  state.aiStockError[sym] = null;
  renderInspectorAiSlot(stock);
  try {
    const res = await api("/api/ai/stock-analysis", {
      method: "POST",
      body: JSON.stringify({ symbol: sym, force_refresh: Boolean(forceRefresh) }),
    });
    if (res.ok && res.data) {
      const cacheKey = sym;
      state.aiStockCache[cacheKey] = res.data;
    } else if (res.status === 503 || res.data?.configured === false) {
      await loadAiStatus();
    } else {
      state.aiStockError[sym] = res.data?.error || "AI 個股診斷暫時無法取得，請稍後再試。";
    }
  } catch {
    state.aiStockError[sym] = "連線逾時或發生錯誤，請稍後再試。";
  } finally {
    state.aiStockLoading[sym] = false;
    const current = state.stocks.find((s) => s.symbol === state.selectedSymbol);
    if (current && current.symbol === sym) renderInspectorAiSlot(current);
  }
}

async function submitAiStockQuestion(stock, rawQuestion) {
  if (!stock || !stock.symbol) return;
  const sym = stock.symbol;
  const question = String(rawQuestion || "").trim();
  if (!question) {
    state.aiQaError[sym] = "請先輸入想問的問題，或點擊上方快捷提問。";
    renderInspectorAiSlot(stock);
    return;
  }
  if (question.length > 400) {
    state.aiQaError[sym] = "提問長度請控制在 400 字以內。";
    renderInspectorAiSlot(stock);
    return;
  }
  if (!state.aiStatus.configured) {
    state.aiQaError[sym] = null;
    renderInspectorAiSlot(stock);
    return;
  }
  if (state.aiQaLoading[sym]) return;
  state.aiQaLoading[sym] = true;
  state.aiQaError[sym] = null;
  state.aiQaDraft[sym] = "";
  renderInspectorAiSlot(stock);
  try {
    const res = await api("/api/ai/stock-qa", {
      method: "POST",
      body: JSON.stringify({ symbol: sym, question }),
    });
    if (res.ok && res.data) {
      if (!Array.isArray(state.aiQaHistory[sym])) state.aiQaHistory[sym] = [];
      state.aiQaHistory[sym].unshift({
        question: res.data.question || question,
        answer: res.data.answer || "",
        model: res.data.model || state.aiStatus.model,
        generated_at: res.data.generated_at || "",
        disclaimer: res.data.disclaimer || "",
      });
      if (state.aiQaHistory[sym].length > 6) {
        state.aiQaHistory[sym] = state.aiQaHistory[sym].slice(0, 6);
      }
    } else if (res.status === 503 || res.data?.configured === false) {
      await loadAiStatus();
    } else {
      state.aiQaError[sym] = res.data?.error || "AI 小助教暫時無法回答，請稍後再試。";
    }
  } catch {
    state.aiQaError[sym] = "連線逾時或發生錯誤，請稍後再試。";
  } finally {
    state.aiQaLoading[sym] = false;
    const current = state.stocks.find((s) => s.symbol === state.selectedSymbol);
    if (current && current.symbol === sym) renderInspectorAiSlot(current);
  }
}

function buildInspectorAiNodes(stock) {
  const sym = stock.symbol;
  const cacheKey = sym;
  const cachedData = state.aiStockCache[cacheKey] || null;
  const isLoadingAnalysis = Boolean(state.aiStockLoading[sym]);
  const analysisError = state.aiStockError[sym] || null;
  const isConfigured = Boolean(state.aiStatus.configured);
  const qaLoading = Boolean(state.aiQaLoading[sym]);
  const qaError = state.aiQaError[sym] || null;
  const qaList = Array.isArray(state.aiQaHistory[sym]) ? state.aiQaHistory[sym] : [];

  const analysisBodyNodes = [];
  if (!isConfigured) {
    analysisBodyNodes.push(buildAiSetupCard(`啟用 ${stock.name} AI 深度診斷與走向推演`));
  } else if (isLoadingAnalysis) {
    analysisBodyNodes.push(
      el("p", {
        class: "muted-text",
        text: `正在結合 ${stock.name}（${sym}）近 20 日走勢、MA20、RSI 與支撐壓力進行趨勢與風險診斷...`,
      }),
    );
  } else if (analysisError) {
    analysisBodyNodes.push(el("p", { class: "risk-note risk-note-warn", text: analysisError }));
  } else if (cachedData && cachedData.analysis) {
    const a = cachedData.analysis;
    const kl = a.key_levels || {};
    const metaParts = [
      cachedData.model || state.aiStatus.model || "本機 AI",
      cachedData.generated_at ? `產出 ${formatTaipeiTime(cachedData.generated_at)}` : "",
      cachedData.cached ? "快取命中" : "即時產出",
    ].filter(Boolean);

    analysisBodyNodes.push(
      el("div", { class: "ai-analysis-stack" }, [
        el("span", { class: "ai-meta-line", text: metaParts.join(" · ") }),
        a.summary
          ? el("div", { class: "ai-analysis-block" }, [
              el("span", { class: "ai-block-label", text: "白話深度健檢" }),
              el("p", { class: "ai-box-body", text: a.summary }),
            ])
          : null,
        a.trend_outlook
          ? el("div", { class: "ai-analysis-block" }, [
              el("span", { class: "ai-block-label", text: "短中期趨勢與走向推演" }),
              el("p", { class: "ai-box-body", text: a.trend_outlook }),
            ])
          : null,
        kl.bullish_watch || kl.bearish_watch
          ? el("div", { class: "ai-levels-row" }, [
              el("div", { class: "ai-level-box is-bull" }, [
                el("span", { class: "ai-block-label", text: "關鍵偏多觀察（站穩）" }),
                el("div", { text: kl.bullish_watch || "--" }),
              ]),
              el("div", { class: "ai-level-box is-bear" }, [
                el("span", { class: "ai-block-label", text: "關鍵轉弱警戒（跌破）" }),
                el("div", { text: kl.bearish_watch || "--" }),
              ]),
            ])
          : null,
        a.action_plan
          ? el("div", { class: "ai-analysis-block" }, [
              el("span", { class: "ai-block-label", text: "紀律操作觀察計畫" }),
              el("p", { class: "ai-box-body", text: a.action_plan }),
            ])
          : null,
        a.risk_warning ? el("p", { class: "ai-caution", text: `風險提醒：${a.risk_warning}` }) : null,
        cachedData.disclaimer ? el("p", { class: "ai-disclaimer", text: cachedData.disclaimer }) : null,
      ]),
    );
  } else {
    analysisBodyNodes.push(
      el("p", {
        class: "muted-text",
        text: "點擊右側按鈕，由本機 AI 依據本系統已驗證的量化指標產出白話深度診斷、短中期趨勢走向與多空觀察價位。",
      }),
    );
  }

  const qaInput = el("input", {
    id: "ai-qa-input",
    name: "ai_qa_question",
    type: "text",
    maxlength: "400",
    placeholder: isConfigured
      ? `對 ${stock.name} 有疑問？例如：現在追高風險大嗎？`
      : "本機 AI 就緒後即可提問",
    value: state.aiQaDraft[sym] || "",
  });
  qaInput.disabled = qaLoading;
  qaInput.addEventListener("input", () => {
    state.aiQaDraft[sym] = qaInput.value;
  });

  const qaForm = el(
    "form",
    {
      id: "ai-qa-form",
      class: "ai-qa-form",
      onsubmit: (ev) => {
        ev.preventDefault();
        submitAiStockQuestion(stock, qaInput.value);
      },
    },
    [
      qaInput,
      el("button", {
        type: "submit",
        class: "btn btn-primary btn-sm",
        text: qaLoading ? "思考中..." : "送出提問",
        ...(qaLoading ? { disabled: "disabled" } : {}),
      }),
    ],
  );

  const qaSection = el("section", { class: "ai-qa-section", "aria-label": "個股白話問答小助教" }, [
    el("div", {}, [
      el("span", { class: "eyebrow", text: "AI Q&A ASSISTANT · 個股白話問答小助教" }),
      el("p", {
        class: "muted-text",
        style: "margin-top: 2px;",
        text: `以 ${stock.name}（${sym}）最新驗證行情與指標作答，不報明牌、不捏造價位。`,
      }),
    ]),
    el(
      "div",
      { class: "qa-chip-row" },
      AI_QUICK_QUESTIONS.map((qText) =>
        el("button", {
          type: "button",
          class: "qa-chip",
          text: qText,
          ...(qaLoading ? { disabled: "disabled" } : {}),
          onclick: () => {
            qaInput.value = qText;
            state.aiQaDraft[sym] = qText;
            submitAiStockQuestion(stock, qText);
          },
        }),
      ),
    ),
    qaForm,
    !isConfigured ? buildAiSetupCard("啟用個股白話問答小助教") : null,
    qaLoading
      ? el("p", { class: "muted-text", text: `本機 AI 正在整理 ${stock.name} 數據並撰寫白話回覆...` })
      : null,
    qaError ? el("p", { class: "risk-note risk-note-warn", text: qaError }) : null,
    qaList.length
      ? el(
          "div",
          { class: "ai-qa-list" },
          qaList.map((item) =>
            el("article", { class: "ai-qa-card" }, [
              el("p", { class: "ai-qa-q", text: `問：${item.question}` }),
              el("p", { class: "ai-qa-a", text: item.answer }),
              el("span", {
                class: "ai-meta-line",
                text: [item.model || "本機 AI", item.generated_at ? formatTaipeiTime(item.generated_at) : ""].filter(Boolean).join(" · "),
              }),
              item.disclaimer ? el("p", { class: "ai-disclaimer", text: item.disclaimer }) : null,
            ]),
          ),
        )
      : null,
  ]);

  return [
    el("section", { class: "ai-inspector-section", "aria-label": "AI 深度診斷與走向推演" }, [
      el("div", { class: "ai-box-head" }, [
        el("div", {}, [
          el("span", { class: "eyebrow", text: "本機 AI · 深度診斷與趨勢走向" }),
        ]),
        el("div", { class: "btn-group" }, [
          el("button", {
            id: "btn-ai-stock-analysis",
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: isLoadingAnalysis ? "分析中..." : (cachedData ? "重新分析" : "產出 AI 深度診斷"),
            ...(isLoadingAnalysis ? { disabled: "disabled" } : {}),
            onclick: () => requestAiStockAnalysis(stock, Boolean(cachedData)),
          }),
        ]),
      ]),
      ...analysisBodyNodes,
    ]),
    qaSection,
  ];
}

function renderInspectorAiSlot(stock) {
  const aiSlot = document.getElementById("inspector-ai");
  if (!aiSlot || !stock) return;
  aiSlot.replaceChildren(...buildInspectorAiNodes(stock));
}

/** 有今日即時報價就用即時價，否則退回最近收盤價。 */
function displayQuote(stock) {
  const live = stock.live;
  if (live) {
    return { price: live.price, changePct: live.change_pct, label: `${live.trade_date.slice(5)} ${formatTaipeiTime(live.trade_time)}` };
  }
  return stock.ready
    ? { price: stock.latest_close, changePct: stock.change_pct, label: `${stock.as_of} 收盤` }
    : { price: null, changePct: 0, label: "尚無報價" };
}

function svgEl(tag, attrs, text = null) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  if (text !== null) n.textContent = text;
  return n;
}

async function loadPriceChart(symbol) {
  state.chartSymbol = symbol;
  const res = await api(`/api/stocks/${encodeURIComponent(symbol)}/chart`);
  const box = document.getElementById("inspector-chart");
  if (!box || state.chartSymbol !== symbol) return;
  if (!res.ok) {
    box.replaceChildren(el("p", { class: "muted-text", text: res.data.error }));
    return;
  }
  const bars = res.data.bars;
  const W = 420, H = 210, padR = 46, priceH = 150, volTop = 164, volH = 30;
  const plotW = W - padR;
  const hi = Math.max(...bars.map((b) => Math.max(b.high, b.ma20 ?? 0)));
  const lo = Math.min(...bars.map((b) => Math.min(b.low, b.ma20 ?? Infinity)));
  const maxVol = Math.max(...bars.map((b) => b.volume), 1);
  const step = plotW / bars.length;
  const x = (i) => (i + 0.5) * step;
  const y = (v) => 8 + ((hi - v) / (hi - lo || 1)) * (priceH - 8);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${symbol} 近 ${bars.length} 個交易日 K 線與月線` });
  for (const v of [hi, (hi + lo) / 2, lo]) {
    svg.append(
      svgEl("line", { x1: 0, x2: plotW, y1: y(v), y2: y(v), stroke: "var(--border)", "stroke-width": 0.6 }),
      svgEl("text", { x: plotW + 5, y: y(v) + 3.5, fill: "var(--muted)", "font-size": 10, "font-family": "var(--font-mono)" }, fmtMoney(Number(v.toFixed(1)))),
    );
  }
  bars.forEach((b, i) => {
    const color = b.close >= b.open ? "var(--up)" : "var(--down)";
    const top = y(Math.max(b.open, b.close));
    svg.append(
      svgEl("line", { x1: x(i), x2: x(i), y1: y(b.high), y2: y(b.low), stroke: color, "stroke-width": 0.8 }),
      svgEl("rect", { x: x(i) - step * 0.36, y: top, width: step * 0.72, height: Math.max(0.8, y(Math.min(b.open, b.close)) - top), fill: color }),
      svgEl("rect", { x: x(i) - step * 0.36, y: volTop + volH * (1 - b.volume / maxVol), width: step * 0.72, height: volH * (b.volume / maxVol), fill: color, "fill-opacity": 0.35 }),
    );
  });
  svg.append(svgEl("polyline", {
    fill: "none", stroke: "var(--accent)", "stroke-width": 1.4,
    points: bars.map((b, i) => (b.ma20 === null ? null : `${x(i).toFixed(1)},${y(b.ma20).toFixed(1)}`)).filter(Boolean).join(" "),
  }));
  const cursor = svgEl("line", { y1: 4, y2: volTop + volH, stroke: "var(--muted)", "stroke-width": 0.7, "stroke-dasharray": "3 2", visibility: "hidden" });
  svg.append(
    cursor,
    svgEl("text", { x: 0, y: H - 3, fill: "var(--muted)", "font-size": 10, "font-family": "var(--font-mono)" }, bars[0].date),
    svgEl("text", { x: plotW, y: H - 3, "text-anchor": "end", fill: "var(--muted)", "font-size": 10, "font-family": "var(--font-mono)" }, bars[bars.length - 1].date),
  );
  const readout = el("p", { class: "chart-readout mono" });
  const show = (i) => {
    const b = bars[i];
    readout.textContent = `${b.date.slice(5)} 開${fmtMoney(b.open)} 高${fmtMoney(b.high)} 低${fmtMoney(b.low)} 收${fmtMoney(b.close)} 月線${b.ma20 === null ? "--" : fmtMoney(b.ma20)}`;
  };
  show(bars.length - 1);
  svg.addEventListener("pointermove", (ev) => {
    const r = svg.getBoundingClientRect();
    const i = Math.max(0, Math.min(bars.length - 1, Math.floor((((ev.clientX - r.left) / r.width) * W) / step)));
    cursor.setAttribute("x1", x(i));
    cursor.setAttribute("x2", x(i));
    cursor.setAttribute("visibility", "visible");
    show(i);
  });
  svg.addEventListener("pointerleave", () => {
    cursor.setAttribute("visibility", "hidden");
    show(bars.length - 1);
  });
  box.replaceChildren(readout, svg);
}

function renderInspector(stock) {
  const panel = document.getElementById("stock-inspector");
  if (!stock) {
    panel.dataset.symbol = "";
    panel.replaceChildren(el("p", { class: "muted-text", text: "請選擇左側標的檢視詳細診斷。" }));
    return;
  }

  const sameSymbol = panel.dataset.symbol === stock.symbol;
  const activeInQa = document.activeElement && document.activeElement.id === "ai-qa-input";
  panel.dataset.symbol = stock.symbol;

  if (!stock.ready) {
    state.chartSymbol = null;
    panel.replaceChildren(
      el("h2", { text: `${stock.name} (${stock.symbol})` }),
      el("p", { class: "muted-text", text: "歷史日線尚未下載完成或上市未滿 20 個交易日，暫時無法分析。" }),
      el("button", { type: "button", class: "btn btn-ghost", text: "移除追蹤", onclick: () => removeWatchlistSymbol(stock.symbol) }),
    );
    return;
  }
  const quote = displayQuote(stock);
  const chgCls = signCls(quote.changePct);
  const closePrice = isFiniteNum(stock.latest_close) ? Number(stock.latest_close) : null;
  const hasRsi = isFiniteNum(stock.rsi14);
  const hasAtr = isFiniteNum(stock.atr14_pct);
  const hasSupport = isFiniteNum(stock.support_price);
  const hasResistance = isFiniteNum(stock.resistance_price);
  const hasSuggestedSl = isFiniteNum(stock.suggested_stop_loss);
  const hasSuggestedTp = isFiniteNum(stock.suggested_take_profit);
  const hasLevels = hasSupport || hasResistance || hasSuggestedSl || hasSuggestedTp;

  const pctFromClose = (target) => {
    if (!closePrice || closePrice <= 0 || !isFiniteNum(target)) return "";
    const diff = ((Number(target) - closePrice) / closePrice) * 100;
    return `距收盤 ${diff >= 0 ? "+" : ""}${diff.toFixed(1)}%`;
  };

  const rsiValueChildren = hasRsi
    ? [
        el("strong", { class: "mono", text: `${Number(stock.rsi14).toFixed(2)}` }),
        stock.rsi_label
          ? el("span", {
              class: `tag metric-inline-tag ${rsiTagClass(stock.rsi_label, stock.rsi14)}`,
              text: stock.rsi_label,
            })
          : null,
      ]
    : [el("strong", { class: "mono", text: "--" })];

  const atrBoxChildren = [
    el("div", { class: "metric-label-row" }, [
      el("span", { text: "近 14 日平均波動" }),
      helpTipBtn("atr", "了解近 14 日平均波動幅度 ATR"),
    ]),
    el("strong", {
      class: "mono",
      text: hasAtr ? `${Number(stock.atr14_pct).toFixed(2)}%` : "--",
    }),
    hasAtr ? el("span", { class: "metric-sub", text: atrPlainDesc(stock.atr14_pct) }) : null,
  ];

  const levelsCard = hasLevels
    ? el("div", { class: "levels-card" }, [
        el("div", { class: "levels-head" }, [
          el("span", { text: "參考價位" }),
          helpTipBtn("support_resistance", "了解支撐價與壓力價"),
        ]),
        el("div", { class: "levels-grid" }, [
          el("div", { class: "level-item" }, [
            el("span", { class: "level-label", text: "參考防守價（支撐）" }),
            el("strong", {
              class: "level-val mono",
              text: hasSupport ? `${fmtMoney(stock.support_price)} 元` : "--",
            }),
            hasSupport ? el("span", { class: "level-meta mono", text: pctFromClose(stock.support_price) }) : null,
          ]),
          el("div", { class: "level-item" }, [
            el("span", { class: "level-label", text: "參考壓力價" }),
            el("strong", {
              class: "level-val mono",
              text: hasResistance ? `${fmtMoney(stock.resistance_price)} 元` : "--",
            }),
            hasResistance ? el("span", { class: "level-meta mono", text: pctFromClose(stock.resistance_price) }) : null,
          ]),
          el("div", { class: "level-item" }, [
            el("span", { class: "level-label" }, [
              el("span", { text: "波動停損參考" }),
              helpTipBtn("stop_loss_profit", "了解停損價與停利價"),
            ]),
            el("strong", {
              class: "level-val mono neg",
              text: hasSuggestedSl ? `${fmtMoney(stock.suggested_stop_loss)} 元` : "--",
            }),
            hasSuggestedSl ? el("span", { class: "level-meta mono", text: pctFromClose(stock.suggested_stop_loss) }) : null,
          ]),
          el("div", { class: "level-item" }, [
            el("span", { class: "level-label", text: "波動停利參考" }),
            el("strong", {
              class: "level-val mono pos",
              text: hasSuggestedTp ? `${fmtMoney(stock.suggested_take_profit)} 元` : "--",
            }),
            hasSuggestedTp ? el("span", { class: "level-meta mono", text: pctFromClose(stock.suggested_take_profit) }) : null,
          ]),
        ]),
      ])
    : null;

  const headNodes = [
    el("div", { class: "inspector-header" }, [
      el("div", {}, [
        el("span", { class: "eyebrow", text: `${stock.symbol} · ${stock.ma_trend}` }),
        el("h2", { style: "font-size: 1.2rem; margin-top: 2px;", text: stock.name }),
        el("div", { style: "margin-top: 6px;" }, [
          el("span", { class: `tag tag-${stock.action}`, text: `趨勢狀態：${stock.action_label}` }),
        ]),
      ]),
      el("div", { class: `inspector-price mono ${chgCls}` }, [
        el("div", { text: fmtMoney(quote.price) }),
        el("div", { style: "font-size: 0.84rem; margin-top: 2px;", text: `${signed(quote.changePct)}%` }),
        el("div", { class: "muted-text", style: "font-size: 0.72rem;", text: quote.label }),
      ]),
    ]),
  ];
  const coreNodes = [
    el("p", { class: "muted-text", style: "margin: 10px 0 6px;", text: `以下指標依 ${stock.as_of} 收盤日線計算，盤中不會變動。` }),
    el("div", { class: "metric-grid" }, [
      el("div", { class: "metric-box" }, [
        el("div", { class: "metric-label-row" }, [el("span", { text: "趨勢分數" })]),
        el("strong", { class: "mono", text: `${stock.health_score} / 100` }),
      ]),
      el("div", { class: "metric-box" }, [
        el("div", { class: "metric-label-row" }, [
          el("span", { text: "月線 MA20 / 乖離" }),
          helpTipBtn("ma20", "了解月線 MA20 與乖離率"),
        ]),
        el("strong", { class: "mono", text: `${fmtMoney(stock.ma20)} (${stock.bias_pct >= 0 ? "+" : ""}${stock.bias_pct}%)` }),
      ]),
      el("div", { class: "metric-box" }, [
        el("div", { class: "metric-label-row" }, [
          el("span", { text: "成交量能倍數" }),
          helpTipBtn("volume_ratio", "了解成交量倍數"),
        ]),
        el("strong", { class: "mono", text: `${stock.volume_ratio}x` }),
      ]),
      el("div", { class: "metric-box" }, [
        el("div", { class: "metric-label-row" }, [el("span", { text: "近 10 日上漲天數" })]),
        el("strong", { class: "mono", text: `${stock.win_rate_nd}%` }),
      ]),
      el("div", { class: "metric-box" }, [
        el("div", { class: "metric-label-row" }, [
          el("span", { text: "RSI 體溫狀態" }),
          helpTipBtn("rsi", "了解 RSI 體溫計"),
        ]),
        el("div", {}, rsiValueChildren),
      ]),
      el("div", { class: "metric-box" }, atrBoxChildren),
    ]),
    levelsCard,
    el("p", { class: "rationale-box", text: stock.plain_reason }),
    el("p", { class: "muted-text", text: "趨勢狀態只是整理過去走勢，不是買賣建議；有沒有用請看「情境與回測」。" }),
    el("div", { class: "btn-group inspector-actions" }, [
      el("button", {
        type: "button",
        class: "btn btn-primary",
        text: "用這檔模擬下單",
        onclick: () => openOrderFor(stock.symbol),
      }),
      el("button", {
        type: "button",
        class: "btn btn-ghost",
        text: "情境壓力測試",
        onclick: () => {
          document.getElementById("forecast-symbol").value = stock.symbol;
          switchTab("tab-forecast");
        },
      }),
      el("button", {
        type: "button",
        class: "btn btn-ghost",
        text: "移除追蹤",
        onclick: () => removeWatchlistSymbol(stock.symbol),
      }),
    ]),
  ];

  let coreSlot = document.getElementById("inspector-core");
  let aiSlot = document.getElementById("inspector-ai");
  if (!coreSlot || !aiSlot) {
    coreSlot = el("div", { id: "inspector-core" });
    aiSlot = el("div", { id: "inspector-ai" });
    panel.replaceChildren(el("div", { id: "inspector-head" }), el("div", { id: "inspector-chart", class: "price-chart" }), coreSlot, aiSlot);
    state.chartSymbol = null;
  }
  document.getElementById("inspector-head").replaceChildren(...headNodes);
  if (state.chartSymbol !== stock.symbol) loadPriceChart(stock.symbol);
  coreSlot.replaceChildren(...coreNodes);
  // 若使用者正在同一檔標的的 AI 問答欄輸入中，背景更新不打斷輸入焦點
  if (!(sameSymbol && activeInQa)) {
    aiSlot.replaceChildren(...buildInspectorAiNodes(stock));
  }
}

function renderAccountsBar(data) {
  const accounts = Array.isArray(data.accounts) ? data.accounts : [];
  const current = data.current_account || accounts.find((a) => Number(a.id) === Number(state.accountId)) || accounts[0] || null;
  if (accounts.length) state.accounts = accounts;
  if (current) {
    state.currentAccount = current;
    state.accountId = Number(current.id) || 1;
    localStorage.setItem(ACCOUNT_STORAGE_KEY, String(state.accountId));
  }

  const sel = document.getElementById("account-select");
  if (sel && state.accounts.length && document.activeElement !== sel) {
    sel.replaceChildren(
      ...state.accounts.map((a) => {
        const initCash = isFiniteNum(a.initial_cash) ? Number(a.initial_cash) : Number(a.initial_capital || 0);
        return el("option", {
          value: String(a.id),
          text: `${a.name}（本金 ${fmtMoney(initCash)} 元）`,
        });
      }),
    );
    sel.value = String(state.accountId);
  }

  const rulesPill = document.getElementById("account-rules-pill");
  if (rulesPill) {
    const { feeDiscount, minFeeLot, minFeeOdd } = getAccountFeeConfig();
    const divs = data.portfolio && isFiniteNum(data.portfolio.cumulative_dividends)
      ? Number(data.portfolio.cumulative_dividends)
      : 0;
    rulesPill.textContent = `手續費 ${formatDiscountZh(feeDiscount)}（整張低消${minFeeLot} / 零股${minFeeOdd}元）· 累計股利 ${fmtMoney(divs)} 元`;
  }

  // 同步帳戶設定表單（不打斷使用者編輯）
  const settingsForm = document.getElementById("account-settings-form");
  if (settingsForm && state.currentAccount && !settingsForm.contains(document.activeElement)) {
    document.getElementById("acct-set-name").value = state.currentAccount.name || "";
    const disc = isFiniteNum(state.currentAccount.fee_discount) ? Number(state.currentAccount.fee_discount) : 0.28;
    document.getElementById("acct-set-discount").value = disc;
    document.getElementById("acct-discount-zh").textContent = `（${formatDiscountZh(disc)}）`;
    document.getElementById("acct-set-min-lot").value = isFiniteNum(state.currentAccount.min_fee_lot) ? Number(state.currentAccount.min_fee_lot) : 20;
    document.getElementById("acct-set-min-odd").value = isFiniteNum(state.currentAccount.min_fee_odd) ? Number(state.currentAccount.min_fee_odd) : 1;
    const resetInput = document.getElementById("acct-reset-capital");
    const initCash = isFiniteNum(state.currentAccount.initial_cash)
      ? Number(state.currentAccount.initial_cash)
      : (isFiniteNum(state.currentAccount.initial_capital) ? Number(state.currentAccount.initial_capital) : null);
    if (resetInput && document.activeElement !== resetInput && initCash !== null) {
      resetInput.value = initCash;
    }
  }
}

function renderMarketStatus(data) {
  const { session, index, portfolio } = data;
  const pill = document.getElementById("session-pill");
  pill.textContent = session.reason ? `${session.label}（${session.reason}）` : session.label;
  pill.title = session.trade_date === session.today ? "" : `現在送出的委託屬於 ${session.trade_date}`;
  pill.classList.toggle("is-open", session.state === "OPEN");
  const idx = document.getElementById("index-pill");
  idx.textContent = index ? `加權指數 ${fmtMoney(index.price)} ${signed(index.change_pct)}%` : "加權指數 --";
  idx.className = `mono-pill ${index ? signCls(index.change_pct) : ""}`;
  if (index) idx.title = `${index.trade_date} ${formatTaipeiTime(index.trade_time)}`;

  const notices = Object.values(data.blocked);
  const names = { realtime: "證交所即時報價", history: "歷史日線", calendar: "休市日曆" };
  for (const [k, v] of Object.entries(data.feed_errors)) {
    notices.push(`${names[k] || k}暫時無法更新，畫面是上次成功的資料（${v}）`);
  }
  if (!session.calendar_known) notices.push("尚未取得今年的證交所休市日曆，國定假日可能被誤判為交易日。");
  const bad = portfolio.suspicious_fills;
  if (bad.length) {
    const eg = bad[0];
    notices.push(
      `此帳戶有 ${bad.length} 筆成交價不可能是真的（例如 ${eg.symbol} 以 ${eg.price} 元${eg.side === "BUY" ? "買進" : "賣出"}，但當時真實價格只在 ${eg.low}～${eg.high} 元），`
      + "是舊版「模擬市場」留下的，損益與報酬率不準。建議到「模擬交易 → 績效曲線與帳戶設定」重設，或新建帳戶重新開始。",
    );
  }
  const notice = document.getElementById("source-notice-banner");
  notice.replaceChildren(...notices.map((t) => el("p", { text: t })));
  notice.classList.toggle("hidden", !notices.length);

  const lock = portfolio.active_lockout;
  const banner = document.getElementById("lockout-banner");
  banner.textContent = lock ? `冷靜保護中（暫停買進至 ${formatTaipeiShort(lock.unlock_at)}）：${lock.reason}` : "";
  banner.classList.toggle("hidden", !lock);
}

function renderOverview(data) {
  const { portfolio, daily_report: report, stocks } = data;
  state.stocks = stocks;
  state.portfolio = portfolio || null;
  renderAccountsBar(data);

  renderMarketStatus(data);

  // 帳戶摘要條（含息總報酬 + 累計現金股利）
  document.getElementById("kpi-equity").textContent = `${fmtMoney(portfolio.total_equity)} 元`;
  const totalRetWithDiv = isFiniteNum(portfolio.total_return_with_div_pct)
    ? Number(portfolio.total_return_with_div_pct)
    : Number(portfolio.total_return_pct || 0);
  const cumDivs = isFiniteNum(portfolio.cumulative_dividends) ? Number(portfolio.cumulative_dividends) : 0;
  const retEl = document.getElementById("kpi-return");
  retEl.textContent = `含息總報酬 ${totalRetWithDiv >= 0 ? "+" : ""}${totalRetWithDiv.toFixed(2)}%`;
  retEl.className = `strip-sub mono ${totalRetWithDiv > 0 ? "pos" : (totalRetWithDiv < 0 ? "neg" : "")}`;
  const divEl = document.getElementById("kpi-dividends");
  if (divEl) {
    divEl.textContent = `累計現金股利 ${fmtMoney(cumDivs)} 元`;
  }
  document.getElementById("kpi-cash").textContent = `${fmtMoney(portfolio.available_cash)} 元`;
  const pnlEl = document.getElementById("kpi-pnl");
  pnlEl.textContent = `${fmtMoney(portfolio.daily_realized_pnl)} 元`;
  pnlEl.className = `strip-value mono ${signCls(portfolio.daily_realized_pnl)}`;
  document.getElementById("kpi-health").textContent = `${report.avg_health_score} / 100`;
  document.getElementById("kpi-health-note").textContent = report.report_date ? `依 ${report.report_date} 收盤` : "尚無資料";

  // 報社盤後摘要
  document.getElementById("report-headline").textContent = report.headline;
  document.getElementById("report-date").textContent = report.report_date || "--";
  document.getElementById("report-summary").textContent = report.summary;
  document.getElementById("report-counts").replaceChildren(
    el("span", { class: "tag tag-HEAVY_BUY", text: `趨勢偏多 ${report.counts.HEAVY_BUY || 0}` }),
    el("span", { class: "tag tag-ADD", text: `多頭拉回 ${report.counts.ADD || 0}` }),
    el("span", { class: "tag tag-HOLD", text: `方向不明 ${report.counts.HOLD || 0}` }),
    el("span", { class: "tag tag-SELL", text: `過熱或轉弱 ${report.counts.SELL || 0}` }),
  );

  // 確保選中有效標的
  if (!state.selectedSymbol || !stocks.some((s) => s.symbol === state.selectedSymbol)) {
    state.selectedSymbol = stocks.length ? stocks[0].symbol : null;
  }

  const tbody = document.getElementById("watchlist-body");
  tbody.replaceChildren(
    ...stocks.map((s) => {
      const q = displayQuote(s);
      const chgCls = signCls(q.changePct);
      const fill = el("div", { class: "health-fill" });
      fill.style.width = `${s.health_score || 0}%`;

      return el("tr", {
        class: `watch-row ${s.symbol === state.selectedSymbol ? "selected" : ""}`,
        tabindex: "0",
        onclick: () => {
          state.selectedSymbol = s.symbol;
          renderOverview(data);
        },
        onkeydown: (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            state.selectedSymbol = s.symbol;
            renderOverview(data);
          }
        },
      }, [
        el("td", {}, [
          el("strong", { text: s.name }),
          el("div", { class: "mono muted-text", style: "font-size: 0.74rem;", text: s.symbol }),
        ]),
        el("td", {}, [buildSparkline(s.sparkline, q.changePct >= 0)]),
        el("td", { class: `num ${chgCls}` }, [
          el("div", { style: "font-weight: 600;", text: q.price === null ? "--" : fmtMoney(q.price) }),
          el("div", { style: "font-size: 0.76rem;", text: q.price === null ? "" : `${signed(q.changePct)}%` }),
        ]),
        el("td", { class: "num" }, [
          el("div", { class: "health-mini" }, [
            el("div", { class: "health-track" }, [fill]),
            el("span", { text: `${s.health_score ?? "--"}` }),
          ]),
        ]),
        el("td", {}, [el("span", { class: `tag tag-${s.action || "neutral"}`, text: s.action_label || "資料準備中" })]),
        el("td", {}, [
          el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "移除",
            onclick: (ev) => {
              ev.stopPropagation();
              removeWatchlistSymbol(s.symbol);
            },
          }),
        ]),
      ]);
    }),
  );

  renderInspector(stocks.find((s) => s.symbol === state.selectedSymbol) || null);
  syncSymbolSelects(stocks);
  renderPortfolioTables(portfolio);
}

function syncSymbolSelects(stocks) {
  const forecastSel = document.getElementById("forecast-symbol");
  const curForecast = forecastSel.value;
  const forecastKeys = [...forecastSel.options].map((o) => o.value).join(",");
  const nextKeys = stocks.map((s) => s.symbol).join(",");
  if (document.activeElement !== forecastSel || forecastKeys !== nextKeys) {
    forecastSel.replaceChildren(
      ...stocks.map((s) => el("option", { value: s.symbol, text: `${s.name} (${s.symbol}) ` })),
    );
    if (curForecast && stocks.some((s) => s.symbol === curForecast)) {
      forecastSel.value = curForecast;
    }
  }
}

const ORDER_FIELD = (id) => document.getElementById(id);

/** 選定下單標的：向證交所確認代碼並取得即時五檔。 */
async function pickOrderSymbol(raw) {
  const box = ORDER_FIELD("order-quote");
  if (!raw.trim()) return;
  box.replaceChildren(el("p", { class: "muted-text", text: "正在向證交所查詢..." }));
  const changed = await loadOrderQuote(raw);
  if (!changed) return;
  const q = state.orderQuote;
  ORDER_FIELD("order-symbol-input").value = `${q.symbol} - ${q.name}`;
  ORDER_FIELD("order-limit").value = q.price ?? "";
  ORDER_FIELD("order-sl").value = q.suggested_stop_loss && q.suggested_stop_loss < q.price ? q.suggested_stop_loss : "";
  ORDER_FIELD("order-tp").value = "";
  scheduleOrderPreview();
}

async function loadOrderQuote(raw) {
  const res = await api(`/api/quote?symbol=${encodeURIComponent(raw)}`);
  if (!res.ok) {
    state.orderQuote = null;
    state.orderSymbol = null;
    ORDER_FIELD("order-quote").replaceChildren(el("p", { class: "risk-note risk-note-danger", text: res.data.error }));
    scheduleOrderPreview();
    return false;
  }
  const q = res.data;
  state.orderQuote = q;
  state.orderSymbol = q.symbol;
  const level = ([price, size]) => el("li", {}, [
    el("strong", { class: `mono ${signCls(price - q.prev_close)}`, text: fmtMoney(price) }),
    el("span", { class: "mono muted-text", text: `${fmtMoney(size / 1000)} 張` }),
  ]);
  const side = (title, rows) => el("div", {}, [
    el("span", { class: "muted-text", text: title }),
    rows.length ? el("ol", {}, rows.map(level)) : el("p", { class: "muted-text", text: "目前無掛單" }),
  ]);
  ORDER_FIELD("order-quote").replaceChildren(
    el("div", { class: "quote-head" }, [
      el("strong", { text: `${q.name} (${q.symbol})` }),
      el("strong", { class: `mono ${signCls(q.change_pct)}`, text: `${fmtMoney(q.price)} 元 ${signed(q.change_pct)}%` }),
    ]),
    el("p", { class: "field-hint mono", text: `${q.traded ? "" : "今日尚未成交，顯示昨收 · "}${q.trade_date} ${formatTaipeiTime(q.trade_time)} · 漲停 ${q.limit_up ?? "無"} / 跌停 ${q.limit_down ?? "無"}` }),
    el("div", { class: "quote-levels" }, [side("買方出價", q.bids), side("賣方出價", q.asks)]),
  );
  return true;
}

function setSegment(inputId, value, buttons) {
  ORDER_FIELD(inputId).value = value;
  for (const [id, val, cls] of buttons) ORDER_FIELD(id).classList.toggle(cls, val === value);
}

function setOrderSide(side) {
  setSegment("order-side", side, [["side-buy-btn", "BUY", "active-buy"], ["side-sell-btn", "SELL", "active-sell"]]);
  ORDER_FIELD("order-exits").classList.toggle("hidden", side === "SELL");
  scheduleOrderPreview();
}

function setPriceType(type) {
  setSegment("order-price-type", type, [["price-market-btn", "MARKET", "active-mode"], ["price-limit-btn", "LIMIT", "active-mode"]]);
  ORDER_FIELD("order-limit").classList.toggle("hidden", type !== "LIMIT");
  scheduleOrderPreview();
}

function setLotMode(mode) {
  const changed = ORDER_FIELD("order-lot-mode").value !== mode;
  setSegment("order-lot-mode", mode, [["lot-mode-lot", "lot", "active-mode"], ["lot-mode-odd", "odd", "active-mode"]]);
  const qty = ORDER_FIELD("order-qty");
  ORDER_FIELD("order-qty-label").textContent = mode === "lot" ? "委託張數（1 張 = 1,000 股）" : "委託股數（零股 1~999）";
  if (mode === "lot") qty.removeAttribute("max");
  else qty.setAttribute("max", "999");
  if (changed) qty.value = mode === "lot" ? "1" : "10";
  scheduleOrderPreview();
}

function buildOrderPayload() {
  const lots = ORDER_FIELD("order-lot-mode").value === "lot";
  return {
    account_id: state.accountId,
    symbol: state.orderSymbol,
    side: ORDER_FIELD("order-side").value,
    quantity: Number(ORDER_FIELD("order-qty").value) * (lots ? 1000 : 1),
    price_type: ORDER_FIELD("order-price-type").value,
    limit_price: ORDER_FIELD("order-limit").value || null,
    stop_loss_price: ORDER_FIELD("order-sl").value || null,
    take_profit_price: ORDER_FIELD("order-tp").value || null,
  };
}

/** 費稅、風控與成交價一律由伺服器試算，畫面不另外算一套，避免兩邊不一致。 */
function scheduleOrderPreview() {
  clearTimeout(state.previewTimer);
  ORDER_FIELD("order-submit").disabled = true;
  if (!state.orderSymbol) {
    ORDER_FIELD("order-risk-preview").replaceChildren(el("p", { class: "muted-text", text: "選好股票後，這裡會試算成交價、費稅與最大虧損。" }));
    return;
  }
  state.previewTimer = setTimeout(refreshOrderPreview, 350);
}

async function refreshOrderPreview() {
  const seq = ++state.previewSeq;
  const payload = buildOrderPayload();
  const res = await api("/api/orders/preview", { method: "POST", body: JSON.stringify(payload) });
  if (seq !== state.previewSeq) return;
  const box = ORDER_FIELD("order-risk-preview");
  if (!res.ok) {
    box.className = "risk-preview risk-state-danger";
    box.replaceChildren(el("p", { class: "risk-note risk-note-danger", text: res.data.error }));
    return;
  }
  const { requires_confirmation: passed, reasons, estimate: est } = res.data;
  const buy = payload.side === "BUY";
  const equity = state.portfolio ? Number(state.portfolio.total_equity) : 0;
  const metric = (label, value) => el("div", { class: "risk-metric" }, [el("span", { text: label }), el("strong", { class: "mono", text: value })]);
  box.className = `risk-preview${passed ? "" : " risk-state-danger"}`;
  box.replaceChildren(
    ...(est ? [
      el("div", { class: "risk-preview-grid" }, [
        metric(est.immediate ? "預估成交均價" : "參考價（尚未成交）", `${fmtMoney(est.est_price)} 元`),
        metric(buy ? "金額 / 佔總資產" : "成交金額", `${fmtMoney(est.notional)} 元${buy && equity ? ` (${((est.notional / equity) * 100).toFixed(1)}%)` : ""}`),
        metric("手續費 / 證交稅", `${fmtMoney(est.fee)} / ${fmtMoney(est.tax)} 元`),
        metric(buy ? "最大可能虧損（含費稅）" : "扣費稅後入帳", `${fmtMoney(buy ? est.max_loss : est.net_cash_delta)} 元`),
      ]),
    ] : []),
    el("div", { class: "risk-notes" }, reasons.map((t) => el("p", { class: `risk-note ${passed ? "risk-note-ok" : "risk-note-danger"}`, text: t }))),
  );
  ORDER_FIELD("order-submit").disabled = !passed;
}

function openOrderFor(symbol, side = "BUY") {
  switchTab("tab-trade");
  switchTradeSubtab("subtab-order");
  setOrderSide(side);
  ORDER_FIELD("order-symbol-input").value = symbol;
  return pickOrderSymbol(symbol);
}

async function removeWatchlistSymbol(symbol) {
  const fb = document.getElementById("watchlist-feedback");
  const res = await api(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" });
  if (res.ok) {
    fb.textContent = `已移除 ${symbol}。`;
    await loadOverview();
  } else {
    fb.textContent = res.data.error || "移除失敗";
  }
}

function renderPortfolioTables(portfolio) {
  const posBody = document.getElementById("positions-body");
  if (!portfolio.positions.length) {
    posBody.replaceChildren(
      el("tr", {}, [el("td", { colspan: "5", class: "muted-text", text: "目前沒有持股。" })]),
    );
  } else if (!posBody.contains(document.activeElement)) {
    posBody.replaceChildren(
      ...portfolio.positions.map((p) => {
        const lots = p.quantity >= 1000 && p.quantity % 1000 === 0 ? ` (${p.quantity / 1000}張)` : "";
        const exit = (label, value) => el("input", {
          class: "mono exit-input", type: "number", min: "0.01", step: "any", placeholder: label, "aria-label": `${p.name} ${label}`, value: value ?? "",
        });
        const sl = exit("停損", p.stop_loss_price);
        const tp = exit("停利", p.take_profit_price);
        return el("tr", {}, [
          el("td", { class: "wrap-cell" }, [
            el("div", { text: `${p.name} (${p.symbol})` }),
            el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "賣出", onclick: () => sellPosition(p) }),
          ]),
          el("td", { class: "num", text: `${fmtMoney(p.quantity)}${lots}` }),
          el("td", { class: "num", text: `${fmtMoney(p.avg_cost)} / ${p.price_known ? fmtMoney(p.current_price) : "尚無報價"}` }),
          el("td", {
            class: `num ${signCls(p.net_unrealized_pnl)}`,
            text: `${signedMoney(p.net_unrealized_pnl)} (${signed(p.net_unrealized_pct)}%)`,
          }),
          el("td", { class: "num" }, [
            el("div", { class: "exit-edit" }, [sl, tp, el("button", {
              type: "button", class: "btn btn-ghost btn-sm", text: "儲存",
              onclick: async (ev) => {
                ev.target.blur();
                const res = await api(`/api/positions/${encodeURIComponent(p.symbol)}`, {
                  method: "PUT",
                  body: JSON.stringify({ account_id: state.accountId, stop_loss_price: sl.value || null, take_profit_price: tp.value || null }),
                });
                ORDER_FIELD("order-feedback").textContent = res.ok ? `已更新 ${p.name} 的停損／停利價。` : res.data.error;
                if (res.ok) await loadOverview();
              },
            })]),
          ]),
        ]);
      }),
    );
  }

  const ordBody = document.getElementById("orders-body");
  if (!portfolio.recent_orders.length) {
    ordBody.replaceChildren(
      el("tr", {}, [el("td", { colspan: "8", class: "muted-text", text: "尚無下單紀錄。" })]),
    );
  } else {
    ordBody.replaceChildren(
      ...portfolio.recent_orders.map((o) => {
        const feeVal = isFiniteNum(o.fee) ? Number(o.fee) : 0;
        const taxVal = isFiniteNum(o.tax) ? Number(o.tax) : 0;
        const hasRealized = isFiniteNum(o.realized_pnl);
        const rpnl = hasRealized ? Number(o.realized_pnl) : null;
        const tags = parseMindsetTags(o.mindset_tags);
        const noteText = String(o.journal_note || "").trim();

        return el("tr", {}, [
          el("td", { class: "mono", title: o.created_at, text: formatTaipeiShort(o.created_at) || o.created_at }),
          el("td", {}, [el("div", { text: o.name }), el("div", { class: "mono muted-text", style: "font-size: 0.74rem;", text: o.symbol })]),
          el("td", { text: `${o.side === "BUY" ? "買進" : "賣出"}${{ STOP_LOSS: "（停損）", TAKE_PROFIT: "（停利）" }[o.order_type] || ""}` }),
          el("td", { class: "num", text: `${fmtMoney(o.quantity)} × ${o.price === null ? (o.limit_price === null ? "市價" : `限 ${fmtMoney(o.limit_price)}`) : fmtMoney(o.price)}` }),
          el("td", { class: "num", text: `${fmtMoney(feeVal)} / ${fmtMoney(taxVal)}` }),
          el("td", {
            class: `num ${hasRealized ? (rpnl >= 0 ? "pos" : "neg") : "muted-text"}`,
            text: hasRealized ? `${rpnl >= 0 ? "+" : ""}${fmtMoney(rpnl)} 元` : "--",
          }),
          el("td", { class: "wrap-cell" }, [
            el("div", {}, [
              el("span", { class: `tag tag-${o.status}`, text: ORDER_STATUS[o.status] || o.status }),
              o.reject_reason ? el("span", { text: ` ${o.reject_reason}` }) : null,
            ]),
            tags.length
              ? el(
                  "div",
                  { class: "blotter-tags" },
                  tags.map((tk) => {
                    const def = MINDSET_TAG_MAP[tk];
                    return el("span", {
                      class: `tag ${def && def.warn ? "tag-mindset-warn" : "tag-mindset"}`,
                      text: def ? def.label : tk,
                    });
                  }),
                )
              : null,
            noteText ? el("div", { class: "blotter-note", text: `筆記：${noteText}` }) : null,
          ]),
          el("td", {}, [
            o.status === "PENDING"
              ? el("button", {
                  type: "button",
                  class: "btn btn-danger-ghost btn-sm",
                  text: "取消委託",
                  onclick: async () => {
                    const res = await api(`/api/orders/${o.id}/cancel`, { method: "POST" });
                    ORDER_FIELD("order-feedback").textContent = res.ok ? `已取消委託 #${o.id}。` : res.data.error;
                    await loadOverview();
                  },
                })
              : el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "編輯筆記", onclick: () => openJournalModal(o) }),
          ]),
        ]);
      }),
    );
  }
}

const ORDER_STATUS = { PENDING: "等待成交", FILLED: "已成交", CANCELLED: "已取消", EXPIRED: "已失效", REJECTED: "未通過", LOCKED: "冷靜鎖" };

async function sellPosition(p) {
  setLotMode(p.quantity >= 1000 ? "lot" : "odd");
  ORDER_FIELD("order-qty").value = p.quantity >= 1000 ? Math.floor(p.quantity / 1000) : p.quantity;
  await openOrderFor(p.symbol, "SELL");
}

const JOB_LABELS = {
  fetch_pre_market: "盤前更新（日線、除權息）",
  fetch_post_market: "盤後更新（日線、資產快照）",
  sync_yahoo_classes: "台股全類別同步",
};

const STATUS_LABELS = {
  SUCCESS: "成功",
  PARTIAL: "部分異常",
  FAILED: "失敗",
};

const pad2 = (n) => String(n).padStart(2, "0");

function parseCronToSimple(expr) {
  const s = String(expr || "").trim();
  let m = s.match(/^(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+(1-5|\*)$/);
  if (m) {
    return { mode: "fixed", minute: Number(m[1]), hour: Number(m[2]), days: m[3] };
  }
  m = s.match(/^\*\/(\d{1,2})\s+(\d{1,2})-(\d{1,2})\s+\*\s+\*\s+(1-5|\*)$/);
  if (m) {
    return { mode: "interval", every: Number(m[1]), startHour: Number(m[2]), endHour: Number(m[3]), days: m[4] };
  }
  m = s.match(/^0\s+(\d{1,2})-(\d{1,2})\s+\*\s+\*\s+(1-5|\*)$/);
  if (m) {
    return { mode: "interval", every: 60, startHour: Number(m[1]), endHour: Number(m[2]), days: m[3] };
  }
  return { mode: "custom", raw: s };
}

function simpleToCron(cfg) {
  if (cfg.mode === "fixed") {
    return `${Number(cfg.minute)} ${Number(cfg.hour)} * * ${cfg.days}`;
  }
  if (cfg.mode === "interval") {
    const start = Number(cfg.startHour);
    const end = Math.max(start, Number(cfg.endHour));
    const every = Number(cfg.every);
    if (every === 60) return `0 ${start}-${end} * * ${cfg.days}`;
    return `*/${every} ${start}-${end} * * ${cfg.days}`;
  }
  return String(cfg.raw || "").trim();
}

function describeSchedule(cfg) {
  const daysText = cfg.days === "1-5" ? "週一至週五（開盤日）" : "每天";
  if (cfg.mode === "fixed") {
    return `${daysText} ${pad2(cfg.hour)}:${pad2(cfg.minute)} 執行一次`;
  }
  if (cfg.mode === "interval") {
    const start = Number(cfg.startHour);
    const end = Math.max(start, Number(cfg.endHour));
    return `${daysText} ${pad2(start)}:00–${pad2(end)}:59 每 ${cfg.every} 分鐘輪詢`;
  }
  return `進階設定（${cfg.raw}）`;
}

function buildScheduleEditor(cronExpr, jobName = "job") {
  const safeKey = String(jobName || "job").replace(/[^a-zA-Z0-9_-]/g, "_");
  let cfg = parseCronToSimple(cronExpr);
  if (cfg.mode === "custom") {
    cfg = { mode: "custom", raw: cronExpr, hour: 9, minute: 0, every: 15, startHour: 9, endHour: 13, days: "1-5" };
  } else {
    cfg = { hour: 9, minute: 0, every: 15, startHour: 9, endHour: 13, days: "1-5", ...cfg };
  }

  const modeSel = el("select", { id: `sched-${safeKey}-mode`, name: `sched_${safeKey}_mode`, "aria-label": "執行方式" }, [
    el("option", { value: "fixed", text: "固定時間" }),
    el("option", { value: "interval", text: "時段輪詢" }),
    ...(cfg.mode === "custom" ? [el("option", { value: "custom", text: "進階格式" })] : []),
  ]);
  modeSel.value = cfg.mode;

  const daysSel = el("select", { id: `sched-${safeKey}-days`, name: `sched_${safeKey}_days`, "aria-label": "執行星期" }, [
    el("option", { value: "1-5", text: "週一至週五（開盤日）" }),
    el("option", { value: "*", text: "每天" }),
  ]);
  daysSel.value = cfg.days;

  const timeInput = el("input", {
    id: `sched-${safeKey}-time`,
    name: `sched_${safeKey}_time`,
    type: "time",
    class: "mono",
    "aria-label": "執行時間",
    value: `${pad2(cfg.hour)}:${pad2(cfg.minute)}`,
  });

  const everySel = el("select", { id: `sched-${safeKey}-every`, name: `sched_${safeKey}_every`, "aria-label": "輪詢間隔" }, [
    ...[5, 10, 15, 30, 60].map((m) => el("option", { value: String(m), text: `每 ${m} 分鐘` })),
  ]);
  if (![5, 10, 15, 30, 60].includes(cfg.every)) {
    everySel.appendChild(el("option", { value: String(cfg.every), text: `每 ${cfg.every} 分鐘` }));
  }
  everySel.value = String(cfg.every);

  const hourOpts = () =>
    Array.from({ length: 24 }, (_, h) => el("option", { value: String(h), text: `${pad2(h)}:00` }));
  const startSel = el("select", { id: `sched-${safeKey}-start`, name: `sched_${safeKey}_start`, "aria-label": "開始小時" }, hourOpts());
  startSel.value = String(cfg.startHour);
  const endSel = el("select", { id: `sched-${safeKey}-end`, name: `sched_${safeKey}_end`, "aria-label": "結束小時" }, hourOpts());
  endSel.value = String(cfg.endHour);

  const customInput = el("input", {
    id: `sched-${safeKey}-custom`,
    name: `sched_${safeKey}_custom`,
    type: "text",
    class: "mono input-compact",
    "aria-label": "自訂 Cron 格式",
    value: cfg.raw || cronExpr,
  });
  const previewEl = el("div", { class: "sched-preview" });
  const controlsRow = el("div", { class: "sched-controls" });

  function readCfg() {
    const mode = modeSel.value;
    if (mode === "fixed") {
      const [hh, mm] = (timeInput.value || "09:00").split(":").map(Number);
      return { mode, hour: hh || 0, minute: mm || 0, days: daysSel.value };
    }
    if (mode === "interval") {
      const startHour = Number(startSel.value);
      const endHour = Math.max(startHour, Number(endSel.value));
      endSel.value = String(endHour);
      return { mode, every: Number(everySel.value), startHour, endHour, days: daysSel.value };
    }
    return { mode: "custom", raw: customInput.value };
  }

  function syncLayout() {
    const mode = modeSel.value;
    if (mode === "fixed") {
      controlsRow.replaceChildren(daysSel, modeSel, timeInput);
    } else if (mode === "interval") {
      controlsRow.replaceChildren(
        daysSel,
        modeSel,
        startSel,
        el("span", { class: "sched-sep", text: "到" }),
        endSel,
        everySel,
      );
    } else {
      controlsRow.replaceChildren(modeSel, customInput);
    }
    previewEl.textContent = describeSchedule(readCfg());
  }

  [modeSel, daysSel, timeInput, everySel, startSel, endSel, customInput].forEach((ctrl) => {
    ctrl.addEventListener("change", syncLayout);
  });
  syncLayout();

  return {
    root: el("div", { class: "sched-editor" }, [controlsRow, previewEl]),
    getCron: () => simpleToCron(readCfg()),
  };
}

function renderSchedules(data) {
  const schedBody = document.getElementById("schedules-body");
  if (!schedBody.contains(document.activeElement)) {
    schedBody.replaceChildren(
      ...data.schedules.map((s) => {
        const safeKey = String(s.job_name || "job").replace(/[^a-zA-Z0-9_-]/g, "_");
        const editor = buildScheduleEditor(s.cron_expr, s.job_name);
        const friendlyName = JOB_LABELS[s.job_name] || s.job_name;
        const enabledChk = el("input", {
          id: `sched-${safeKey}-enabled`,
          name: `sched_${safeKey}_enabled`,
          type: "checkbox",
          "aria-label": `啟用 ${friendlyName}`,
        });
        enabledChk.checked = Boolean(s.enabled);

        return el("tr", {}, [
          el("td", { class: "wrap-cell" }, [
            el("strong", { text: friendlyName }),
            el("div", { class: "muted-text", style: "font-size: 0.76rem;", text: s.description }),
          ]),
          el("td", {}, [editor.root]),
          el("td", {}, [enabledChk]),
          el("td", {}, [
            el("div", { class: "btn-group" }, [
              el("button", {
                class: "btn btn-ghost btn-sm",
                type: "button",
                text: "儲存",
                onclick: async () => {
                  const fb = document.getElementById("schedule-feedback");
                  const res = await api(`/api/schedules/${encodeURIComponent(s.job_name)}`, {
                    method: "PUT",
                    body: JSON.stringify({ cron_expr: editor.getCron(), enabled: enabledChk.checked }),
                  });
                  fb.textContent = res.ok ? `已更新「${friendlyName}」排程設定。` : `更新失敗：${res.data.error}`;
                  if (res.ok) await loadSchedules();
                },
              }),
              el("button", {
                class: "btn btn-primary btn-sm",
                type: "button",
                text: "立即執行",
                onclick: async () => {
                  const fb = document.getElementById("schedule-feedback");
                  const res = await api(`/api/schedules/${encodeURIComponent(s.job_name)}/run`, { method: "POST" });
                  fb.textContent = res.ok
                    ? `已手動執行「${friendlyName}」：${STATUS_LABELS[res.data.status] || res.data.status}，處理 ${res.data.records_processed} 筆 (${res.data.duration_ms} ms)`
                    : `執行失敗：${res.data.error}`;
                  await Promise.all([loadOverview(), loadSchedules()]);
                },
              }),
            ]),
          ]),
        ]);
      }),
    );
  }

  const logsBody = document.getElementById("logs-body");
  if (!data.logs.length) {
    logsBody.replaceChildren(el("tr", {}, [el("td", { colspan: "6", class: "muted-text", text: "尚無排程執行紀錄。" })]));
  } else {
    logsBody.replaceChildren(
      ...data.logs.map((l) =>
        el("tr", {}, [
          el("td", { class: "mono", text: formatTaipeiShort(l.started_at) }),
          el("td", { text: JOB_LABELS[l.job_name] || l.job_name }),
          el("td", { text: l.trigger_type === "manual" ? "手動重跑" : "定時排程" }),
          el("td", {}, [el("span", { class: `tag tag-${l.status}`, text: STATUS_LABELS[l.status] || l.status })]),
          el("td", { class: "num", text: `${l.duration_ms} ms / 重試 ${l.retry_count}` }),
          el("td", { class: "wrap-cell", text: l.error_message || `處理 ${l.records_processed} 筆` }),
        ]),
      ),
    );
  }
}

async function loadOverview() {
  const res = await api(`/api/overview?account_id=${encodeURIComponent(state.accountId)}`);
  if (res.ok) {
    renderOverview(res.data);
    return;
  }
  if (res.status === 404 && Number(state.accountId) !== 1) {
    state.accountId = 1;
    localStorage.setItem(ACCOUNT_STORAGE_KEY, "1");
    const retry = await api("/api/overview?account_id=1");
    if (retry.ok) renderOverview(retry.data);
    await loadPerformance();
  }
}

async function loadPerformance() {
  const res = await api(`/api/performance?account_id=${encodeURIComponent(state.accountId)}`);
  if (!res.ok) {
    if (res.status === 404 && Number(state.accountId) !== 1) {
      state.accountId = 1;
      localStorage.setItem(ACCOUNT_STORAGE_KEY, "1");
      const retry = await api("/api/performance?account_id=1");
      if (retry.ok) {
        state.performance = retry.data;
        renderPerformance(retry.data);
      }
    }
    return;
  }
  state.performance = res.data;
  renderPerformance(res.data);
}

function buildPerformanceChart(snapshots, label = "我的含息總報酬與 0050 同期報酬比較折線圖") {
  const svgNS = "http://www.w3.org/2000/svg";
  const W = 640;
  const H = 220;
  const padL = 48;
  const padR = 20;
  const padT = 18;
  const padB = 30;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("class", "perf-svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", label);

  const myVals = snapshots.map((s) => (isFiniteNum(s.my_return_pct) ? Number(s.my_return_pct) : 0));
  const bmVals = snapshots.map((s) => (isFiniteNum(s.benchmark_return_pct) ? Number(s.benchmark_return_pct) : null));
  const allVals = [0, ...myVals, ...bmVals.filter((v) => v !== null)];
  let minY = Math.min(...allVals);
  let maxY = Math.max(...allVals);
  const spread = maxY - minY;
  const padVal = spread < 1 ? 2 : spread * 0.18;
  minY -= padVal;
  maxY += padVal;
  const spanY = maxY - minY || 1;

  const xAt = (i) => (snapshots.length === 1 ? padL + plotW / 2 : padL + (i / (snapshots.length - 1)) * plotW);
  const yAt = (v) => padT + ((maxY - v) / spanY) * plotH;

  const makeSvg = (tag, attrs) => {
    const n = document.createElementNS(svgNS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    return n;
  };

  // Y 軸網格線與百分比標籤
  const ticks = [maxY, 0, minY];
  const seenTicks = new Set();
  for (const tv of ticks) {
    const rounded = Number(tv.toFixed(1));
    if (seenTicks.has(rounded)) continue;
    seenTicks.add(rounded);
    const y = yAt(tv);
    const isZero = Math.abs(tv) < 0.001;
    svg.appendChild(makeSvg("line", {
      x1: padL,
      y1: y.toFixed(1),
      x2: W - padR,
      y2: y.toFixed(1),
      stroke: isZero ? "var(--muted)" : "var(--border)",
      "stroke-width": isZero ? "1.1" : "0.8",
      "stroke-dasharray": isZero ? "4 3" : "2 3",
    }));
    const lbl = makeSvg("text", {
      x: padL - 6,
      y: (y + 3.5).toFixed(1),
      "text-anchor": "end",
      fill: "var(--muted)",
      "font-size": "10",
      "font-family": "var(--font-mono)",
    });
    lbl.textContent = `${rounded >= 0 ? "+" : ""}${rounded}%`;
    svg.appendChild(lbl);
  }

  // 0050.TW 基準折線（虛線）
  const bmPts = [];
  snapshots.forEach((s, i) => {
    if (bmVals[i] !== null) bmPts.push([xAt(i), yAt(bmVals[i])]);
  });
  if (bmPts.length >= 2) {
    svg.appendChild(makeSvg("polyline", {
      fill: "none",
      stroke: "var(--warn)",
      "stroke-width": "1.8",
      "stroke-dasharray": "5 3",
      points: bmPts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" "),
    }));
  }
  const showDots = snapshots.length <= 30;
  if (showDots) bmPts.forEach(([x, y]) => {
    svg.appendChild(makeSvg("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: "3.2", fill: "var(--warn)" }));
  });

  // 我的含息總報酬折線（實線）
  const myPts = snapshots.map((s, i) => [xAt(i), yAt(myVals[i])]);
  if (myPts.length >= 2) {
    svg.appendChild(makeSvg("polyline", {
      fill: "none",
      stroke: "var(--accent)",
      "stroke-width": "2.2",
      points: myPts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" "),
    }));
  }
  if (showDots) myPts.forEach(([x, y]) => {
    svg.appendChild(makeSvg("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: "3.6", fill: "var(--accent)" }));
  });

  // X 軸日期標籤（頭、中、尾）
  const labelIndices = snapshots.length <= 3
    ? snapshots.map((_, i) => i)
    : [0, Math.floor((snapshots.length - 1) / 2), snapshots.length - 1];
  for (const idx of new Set(labelIndices)) {
    const lbl = makeSvg("text", {
      x: xAt(idx).toFixed(1),
      y: H - 8,
      "text-anchor": idx === 0 && snapshots.length > 1 ? "start" : (idx === snapshots.length - 1 && snapshots.length > 1 ? "end" : "middle"),
      fill: "var(--muted)",
      "font-size": "10",
      "font-family": "var(--font-mono)",
    });
    lbl.textContent = String(snapshots[idx].snapshot_date || "--");
    svg.appendChild(lbl);
  }

  return svg;
}

function renderPerformance(d) {
  if (!d) return;
  const snapshots = Array.isArray(d.snapshots) ? d.snapshots : [];
  const latestSnap = snapshots.length ? snapshots[snapshots.length - 1] : null;
  const myRet = latestSnap && isFiniteNum(latestSnap.my_return_pct)
    ? Number(latestSnap.my_return_pct)
    : (state.portfolio && isFiniteNum(state.portfolio.total_return_with_div_pct) ? Number(state.portfolio.total_return_with_div_pct) : 0);
  const bmRet = latestSnap && isFiniteNum(latestSnap.benchmark_return_pct)
    ? Number(latestSnap.benchmark_return_pct)
    : null;
  const alpha = bmRet !== null ? myRet - bmRet : null;
  const cumDivs = isFiniteNum(d.cumulative_dividends)
    ? Number(d.cumulative_dividends)
    : (latestSnap && isFiniteNum(latestSnap.cumulative_dividends)
        ? Number(latestSnap.cumulative_dividends)
        : (state.portfolio && isFiniteNum(state.portfolio.cumulative_dividends) ? Number(state.portfolio.cumulative_dividends) : 0));

  const kpiRow = document.getElementById("perf-kpi-row");
  if (kpiRow) {
    kpiRow.replaceChildren(
      el("div", { class: "perf-kpi-card" }, [
        el("span", { text: "我的含息總報酬" }),
        el("strong", {
          class: `mono ${myRet > 0 ? "pos" : (myRet < 0 ? "neg" : "")}`,
          text: `${myRet >= 0 ? "+" : ""}${myRet.toFixed(2)}%`,
        }),
      ]),
      el("div", { class: "perf-kpi-card" }, [
        el("span", { text: "0050 含息同期報酬" }),
        el("strong", {
          class: `mono ${bmRet !== null ? (bmRet > 0 ? "pos" : (bmRet < 0 ? "neg" : "")) : ""}`,
          text: bmRet !== null ? `${bmRet >= 0 ? "+" : ""}${bmRet.toFixed(2)}%` : "--",
        }),
      ]),
      el("div", { class: "perf-kpi-card" }, [
        el("span", { text: "贏過 0050 多少" }),
        el("strong", {
          class: `mono ${alpha !== null ? (alpha > 0 ? "pos" : (alpha < 0 ? "neg" : "")) : ""}`,
          text: alpha !== null ? `${alpha >= 0 ? "+" : ""}${alpha.toFixed(2)}%` : "--",
        }),
      ]),
      el("div", { class: "perf-kpi-card" }, [
        el("span", { text: "累計現金股利入帳" }),
        el("strong", { class: "mono", text: `${fmtMoney(cumDivs)} 元` }),
      ]),
    );
  }

  const chartWrap = document.getElementById("perf-chart-wrap");
  if (chartWrap) {
    if (!snapshots.length) {
      chartWrap.replaceChildren(
        el("p", { class: "muted-text", text: "尚無每日績效快照，執行模擬交易或更新行情後系統將自動建立第一筆基準點。" }),
      );
    } else {
      chartWrap.replaceChildren(
        ...[
          el("div", { class: "perf-legend" }, [
            el("div", { class: "perf-legend-items" }, [
              el("span", { class: "perf-legend-item" }, [
                el("span", { class: "legend-swatch legend-swatch-my" }),
                el("span", { text: `我的含息總報酬 (${myRet >= 0 ? "+" : ""}${myRet.toFixed(2)}%)` }),
              ]),
              el("span", { class: "perf-legend-item" }, [
                el("span", { class: "legend-swatch legend-swatch-bm" }),
                el("span", { text: `0050.TW 同期報酬 (${bmRet !== null ? `${bmRet >= 0 ? "+" : ""}${bmRet.toFixed(2)}%` : "--"})` }),
              ]),
            ]),
            el("span", { class: "mono", text: `累計 ${snapshots.length} 個交易日快照` }),
          ]),
          buildPerformanceChart(snapshots),
          snapshots.length === 1
            ? el("p", {
                class: "perf-chart-note",
                text: `目前累計 1 個交易日快照（${snapshots[0].snapshot_date}），後續每日自動記錄後將連成完整雙折線走勢。`,
              })
            : null,
        ].filter(Boolean),
      );
    }
  }

  // 心態勝率排行榜
  const insightEl = document.getElementById("mindset-insight");
  const insightText = d.journal_insight || d.mindset_insight || (d.mindset_summary && d.mindset_summary.insight) || "";
  if (insightEl) {
    insightEl.textContent = insightText || "尚無足夠的平倉復盤資料，賣出平倉並標記心態後即可看到「哪種心態最容易賠錢」白話診斷。";
  }

  const statsBody = document.getElementById("mindset-stats-body");
  if (statsBody) {
    let rawStats = d.mindset_stats || (d.mindset_summary && d.mindset_summary.stats) || [];
    if (!Array.isArray(rawStats) && typeof rawStats === "object") {
      rawStats = Object.entries(rawStats).map(([k, v]) => ({ tag: k, ...v }));
    }
    if (!rawStats.length) {
      statsBody.replaceChildren(
        el("tr", {}, [el("td", { colspan: "5", class: "muted-text", text: "尚無含心態標籤的平倉統計紀錄。" })]),
      );
    } else {
      statsBody.replaceChildren(
        ...rawStats.map((row) => {
          const tagKey = row.tag || row.key || "";
          const def = MINDSET_TAG_MAP[tagKey];
          const label = row.label || (def ? def.label : tagKey);
          const totalPnl = isFiniteNum(row.total_pnl) ? Number(row.total_pnl) : 0;
          const avgPnl = isFiniteNum(row.avg_pnl) ? Number(row.avg_pnl) : 0;
          const winRate = isFiniteNum(row.win_rate_pct) ? Number(row.win_rate_pct) : 0;
          return el("tr", {}, [
            el("td", {}, [
              el("span", {
                class: `tag ${def && def.warn ? "tag-mindset-warn" : "tag-mindset"}`,
                text: label,
              }),
            ]),
            el("td", { class: "num", text: `${row.trades ?? 0}` }),
            el("td", { class: "num", text: `${winRate.toFixed(1)}%` }),
            el("td", {
              class: `num ${totalPnl > 0 ? "pos" : (totalPnl < 0 ? "neg" : "")}`,
              text: `${totalPnl >= 0 ? "+" : ""}${fmtMoney(totalPnl)} 元`,
            }),
            el("td", {
              class: `num ${avgPnl > 0 ? "pos" : (avgPnl < 0 ? "neg" : "")}`,
              text: `${avgPnl >= 0 ? "+" : ""}${fmtMoney(avgPnl)} 元`,
            }),
          ]);
        }),
      );
    }
  }

  // 除權提醒與現金股利明細
  const splitBox = document.getElementById("split-notices-box");
  const splits = d.splits || [];
  splitBox.classList.toggle("hidden", !splits.length);
  splitBox.replaceChildren(
    el("strong", { text: "已依股票分割／配股自動調整持股" }),
    el("ul", {}, splits.map((sp) => el("li", { text: `${sp.symbol} ${sp.ex_date}：${fmtMoney(sp.shares_before)} 股 → ${fmtMoney(sp.shares_before + sp.shares_delta)} 股` }))),
  );

  const divBody = document.getElementById("dividends-body");
  const dividends = Array.isArray(d.dividends) ? d.dividends : [];
  if (divBody) {
    if (!dividends.length) {
      divBody.replaceChildren(
        el("tr", {}, [
          el("td", {
            colspan: "6",
            class: "muted-text",
            text: "目前尚無入帳現金股利。若於除息日前持有配息標的，會自動入帳。",
          }),
        ]),
      );
    } else {
      divBody.replaceChildren(
        ...dividends.map((dv) =>
          el("tr", {}, [
            el("td", { class: "mono", text: dv.ex_date || "--" }),
            el("td", { class: "mono", text: dv.symbol || "--" }),
            el("td", { class: "num", text: `${fmtMoney(dv.shares || 0)}` }),
            el("td", { class: "num", text: `${fmtMoney(dv.cash_per_share || 0)} 元` }),
            el("td", { class: "num pos", text: `+${fmtMoney(dv.total_cash || 0)} 元` }),
            el("td", { class: "mono", text: formatTaipeiShort(dv.credited_at) || dv.credited_at || "--" }),
          ]),
        ),
      );
    }
  }
}

async function loadSchedules() {
  const res = await api("/api/schedules");
  if (res.ok) renderSchedules(res.data);
}

async function loadRealityCheck() {
  const summary = document.getElementById("reality-summary");
  summary.textContent = "正在用 5 年日線重算...";
  const res = await api("/api/reality-check");
  if (!res.ok) {
    summary.textContent = res.data.error;
    return;
  }
  const d = res.data;
  summary.replaceChildren(el("strong", { text: d.verdict }));
  const pct = (v) => el("td", { class: `num ${signCls(v)}`, text: `${signed(v)}%` });
  const showCurve = (r) => document.getElementById("reality-chart").replaceChildren(
    el("div", { class: "perf-legend" }, [
      el("div", { class: "perf-legend-items" }, [
        el("strong", { text: `${r.name}（${r.from} ～ ${r.to}）` }),
        el("span", { class: "perf-legend-item" }, [el("span", { class: "legend-swatch legend-swatch-my" }), el("span", { text: "照規則進出" })]),
        el("span", { class: "perf-legend-item" }, [el("span", { class: "legend-swatch legend-swatch-bm" }), el("span", { text: "直接抱著" })]),
      ]),
    ]),
    buildPerformanceChart(
      r.curve.map((c) => ({ snapshot_date: c.date, my_return_pct: c.strategy, benchmark_return_pct: c.hold })),
      `${r.name} 照規則進出與直接抱著的累積報酬`,
    ),
  );
  document.getElementById("reality-body").replaceChildren(
    ...d.per_symbol.map((r) => el("tr", {
      class: "watch-row", tabindex: "0", onclick: () => showCurve(r), onkeydown: (ev) => { if (ev.key === "Enter") showCurve(r); },
    }, [
      el("td", { text: `${r.name} (${r.symbol})` }),
      pct(r.strategy_return_pct),
      pct(r.hold_return_pct),
      el("td", { class: "num", text: `-${r.strategy_mdd_pct}% / -${r.hold_mdd_pct}%` }),
      el("td", { class: "num", text: `${r.trades} / ${r.win_rate_pct ?? "--"}%` }),
      el("td", { class: "num", text: `${r.exposure_pct}%` }),
    ])),
  );
  document.getElementById("states-body").replaceChildren(
    ...d.states.map((s) => el("tr", {}, s.samples ? [
      el("td", {}, [el("span", { class: `tag tag-${s.action}`, text: s.label })]),
      el("td", { class: "num", text: fmtMoney(s.samples) }),
      pct(s.avg_return_pct),
      pct(s.excess_pct),
      pct(s.net_return_pct),
      el("td", { class: "num", text: `${s.up_ratio_pct}%` }),
      el("td", { text: s.significant ? "是" : "否，可能只是運氣" }),
    ] : [el("td", { text: s.label }), el("td", { colspan: "6", class: "muted-text", text: "沒有樣本" })])),
  );
  if (d.per_symbol.length) showCurve(d.per_symbol[0]);
}

function switchTab(tabId) {
  document.querySelectorAll(".nav-btn").forEach((b) => {
    const active = b.dataset.tab === tabId;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
    if (active && b.dataset.title) {
      document.getElementById("page-title").textContent = b.dataset.title;
    }
  });
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === tabId));
  if (tabId === "tab-forecast") loadRealityCheck();
}

function switchTradeSubtab(subtabId) {
  document.querySelectorAll(".subtab-btn").forEach((b) => {
    const active = b.dataset.subtab === subtabId;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".subtab-panel").forEach((p) => p.classList.toggle("active", p.id === subtabId));
  if (subtabId === "subtab-perf" || subtabId === "subtab-review") {
    loadPerformance();
  }
}

function renderMindsetChips(containerId, selectedKeys = []) {
  const wrap = document.getElementById(containerId);
  if (!wrap) return;
  const selected = new Set(parseMindsetTags(selectedKeys));
  wrap.replaceChildren(
    ...MINDSET_TAG_DEFS.map((t) => {
      const btn = el("button", {
        type: "button",
        class: `mindset-chip${t.warn ? " mindset-chip-warn" : ""}${selected.has(t.key) ? " selected" : ""}`,
        "data-mindset-key": t.key,
        "aria-pressed": selected.has(t.key) ? "true" : "false",
        text: t.label,
        onclick: () => {
          const isNow = !btn.classList.contains("selected");
          btn.classList.toggle("selected", isNow);
          btn.setAttribute("aria-pressed", isNow ? "true" : "false");
        },
      });
      return btn;
    }),
  );
}

function readSelectedMindsetChips(containerId) {
  const wrap = document.getElementById(containerId);
  if (!wrap) return [];
  return [...wrap.querySelectorAll(".mindset-chip.selected")].map((b) => b.dataset.mindsetKey).filter(Boolean);
}

function openConfirmModal(order, check) {
  state.pendingOrder = order;
  const est = check.estimate;
  const buy = order.side === "BUY";
  const how = est.immediate ? `預估以 ${fmtMoney(est.est_price)} 元立即成交` : "會先掛單等待成交";
  document.getElementById("modal-summary").textContent =
    `${buy ? "買進" : "賣出"} ${state.orderQuote?.name || ""} ${order.symbol} 共 ${fmtMoney(order.quantity)} 股，${order.price_type === "LIMIT" ? `限價 ${fmtMoney(order.limit_price)} 元` : "市價"}，${how}。`;
  document.getElementById("modal-max-loss").parentElement.classList.toggle("hidden", !buy);
  document.getElementById("modal-max-loss").textContent = `${fmtMoney(est.max_loss)} 元`;
  const row = (label, value) => el("div", { class: "modal-cost-row" }, [el("span", { text: label }), el("strong", { class: "mono", text: `${fmtMoney(value)} 元` })]);
  document.getElementById("modal-cost-breakdown").replaceChildren(
    row("成交金額", est.notional),
    row("手續費", est.fee),
    ...(buy ? [row("需要現金", est.cash_needed)] : [row("證交稅", est.tax), row("扣費稅後入帳", est.net_cash_delta)]),
  );
  document.getElementById("modal-reasons").replaceChildren(...check.reasons.map((r) => el("li", { text: r })));
  renderMindsetChips("modal-mindset-chips", []);
  document.getElementById("modal-journal-note").value = "";
  document.getElementById("confirm-modal").classList.remove("hidden");
  document.getElementById("modal-confirm").focus();
}

function closeConfirmModal() {
  state.pendingOrder = null;
  document.getElementById("confirm-modal").classList.add("hidden");
}

function openAccountModal() {
  document.getElementById("new-account-name").value = "";
  document.getElementById("new-account-capital").value = "300000";
  document.getElementById("new-account-feedback").textContent = "";
  document.getElementById("account-modal").classList.remove("hidden");
  document.getElementById("new-account-name").focus();
}

function closeAccountModal() {
  document.getElementById("account-modal").classList.add("hidden");
}

function openJournalModal(order) {
  state.editingOrderId = order.id;
  const sideZh = order.side === "BUY" ? "買進" : "賣出";
  document.getElementById("journal-modal-meta").textContent =
    `單號 #${state.editingOrderId} · ${order.symbol} ${sideZh} ${fmtMoney(order.quantity)} 股${order.price === null ? "" : ` @ ${fmtMoney(order.price)} 元`}`;
  renderMindsetChips("journal-mindset-chips", parseMindsetTags(order.mindset_tags));
  document.getElementById("journal-edit-note").value = order.journal_note || "";
  document.getElementById("journal-edit-feedback").textContent = "";
  document.getElementById("journal-modal").classList.remove("hidden");
  document.getElementById("journal-edit-note").focus();
}

function closeJournalModal() {
  state.editingOrderId = null;
  document.getElementById("journal-modal").classList.add("hidden");
}

function openResetAccountModal() {
  const cap = Number(document.getElementById("acct-reset-capital").value);
  const acctName = state.currentAccount?.name || `帳戶 #${state.accountId}`;
  document.getElementById("reset-modal-summary").textContent =
    `即將重設「${acctName}」初始本金為 ${fmtMoney(cap)} 元，並清空該帳戶的所有持倉、委託紀錄、股利與績效快照（其他帳戶不受影響）。確定要繼續嗎？`;
  document.getElementById("reset-account-modal").classList.remove("hidden");
  document.getElementById("reset-modal-cancel").focus();
}

function closeResetAccountModal() {
  document.getElementById("reset-account-modal").classList.add("hidden");
}

function renderForecastResult(d) {
  const minVal = Math.min(d.low_price, d.price) * 0.99;
  const span = Math.max(d.high_price, d.price) * 1.01 - minVal;
  const pct = (v) => `${(((v - minVal) / span) * 100).toFixed(1)}%`;
  const band = el("div", { class: "gauge-band" });
  band.style.left = pct(d.low_price);
  band.style.width = `${(((d.high_price - d.low_price) / span) * 100).toFixed(1)}%`;
  const mark = (cls, value, title) => {
    const node = el("div", { class: `gauge-marker ${cls}`, title });
    node.style.left = pct(value);
    return node;
  };
  const cell = (label, price, ret) => el("div", {}, [
    el("span", { class: "muted-text", text: label }),
    el("strong", { class: "mono", text: `${fmtMoney(price)} 元` }),
    el("span", { class: `mono ${signCls(ret)}`, text: `${signed(ret)}%` }),
  ]);
  const fit = d.r_squared >= 0.5 ? "大盤可以解釋大部分波動" : (d.r_squared >= 0.2 ? "大盤只能解釋一部分波動" : "和大盤關係很弱，這個推算參考價值低");
  document.getElementById("forecast-result").replaceChildren(
    el("strong", { text: `${d.name} (${d.symbol}) · 現價 ${fmtMoney(d.price)} 元` }),
    el("div", { class: "gauge-wrap" }, [
      el("div", { class: "gauge-bar" }, [band, mark("gauge-marker-now", d.price, "現價"), mark("gauge-marker-exp", d.expected_price, "中間值")]),
      el("div", { class: "gauge-legend" }, [el("span", { text: "灰標：現價" }), el("span", { text: "藍標：連動中間值" })]),
    ]),
    el("div", { class: "forecast-range" }, [
      cell("較差情況", d.low_price, d.low_return_pct),
      cell("中間值", d.expected_price, d.expected_return_pct),
      cell("較好情況", d.high_price, d.high_return_pct),
    ]),
    el("p", {
      class: "rationale-box",
      style: "margin-bottom: 0;",
      text: `過去 ${d.samples} 個 5 日區間中，大盤每變動 1%，這檔平均變動 ${d.beta}%（R² ${d.r_squared}，${fit}）。`
        + `若大盤 5 日 ${signed(d.market_change_pct, 1)}%，歷史上約八成情況落在這個區間。這是過去連動的換算，不是預測。`
        + (d.extrapolated ? ` 注意：這段期間大盤 5 日最大變動只有 ${d.max_seen_market_move_pct}%，你假設的幅度沒有發生過，結果不可靠。` : ""),
    }),
  );
}

function wireStockSearch(inputId, listId) {
  const input = document.getElementById(inputId);
  input.addEventListener("input", () => {
    clearTimeout(state.searchTimer);
    const q = input.value.trim();
    if (!q || q.includes(" - ")) return;
    state.searchTimer = setTimeout(async () => {
      const res = await api(`/api/stocks/search?q=${encodeURIComponent(q)}`);
      if (!res.ok) return;
      document.getElementById(listId).replaceChildren(
        ...res.data.items.map((item) => el("option", { value: `${item.symbol} - ${item.symbol_name}` })),
      );
    }, 180);
  });
}

function wireEvents() {
  const savedTheme = localStorage.getItem("stockmate-theme") || "light";
  applyTheme(savedTheme);
  document.getElementById("btn-theme-toggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(cur);
  });

  applyGuideVisibility();
  const dismissGuideBtn = document.getElementById("btn-dismiss-guide");
  if (dismissGuideBtn) dismissGuideBtn.addEventListener("click", dismissGuide);
  const restoreGuideBtn = document.getElementById("btn-restore-guide");
  if (restoreGuideBtn) restoreGuideBtn.addEventListener("click", restoreGuide);
  const guideGlossaryBtn = document.getElementById("btn-guide-glossary");
  if (guideGlossaryBtn) guideGlossaryBtn.addEventListener("click", () => openGlossary());
  const openGlossaryBtn = document.getElementById("btn-open-glossary");
  if (openGlossaryBtn) openGlossaryBtn.addEventListener("click", () => openGlossary());
  const glossaryCloseBtn = document.getElementById("glossary-close");
  if (glossaryCloseBtn) glossaryCloseBtn.addEventListener("click", closeGlossary);
  const glossaryModal = document.getElementById("glossary-modal");
  if (glossaryModal) {
    glossaryModal.addEventListener("click", (ev) => {
      if (ev.target === glossaryModal) closeGlossary();
    });
  }

  const guideStep1 = document.getElementById("guide-step-1");
  if (guideStep1) {
    guideStep1.addEventListener("click", () => {
      const inspector = document.getElementById("stock-inspector");
      if (inspector) inspector.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  }
  const guideStep2 = document.getElementById("guide-step-2");
  if (guideStep2) guideStep2.addEventListener("click", () => switchTab("tab-trade"));
  const guideStep3 = document.getElementById("guide-step-3");
  if (guideStep3) guideStep3.addEventListener("click", () => switchTab("tab-forecast"));

  const aiDailyBtn = document.getElementById("btn-ai-daily-brief");
  if (aiDailyBtn) {
    aiDailyBtn.addEventListener("click", () => {
      if (state.aiDailyBrief && state.aiDailyExpanded) {
        state.aiDailyExpanded = false;
        renderAiDailyBrief();
        return;
      }
      if (!state.aiStatus.configured) {
        state.aiDailyExpanded = !state.aiDailyExpanded;
        loadAiStatus(); // Ollama 可能在開啟網頁後才啟動
        return;
      }
      if (state.aiDailyBrief) {
        state.aiDailyExpanded = true;
        renderAiDailyBrief();
        return;
      }
      requestAiDailyBrief(false);
    });
  }

  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".help-tip-btn[data-glossary]");
    if (!btn) return;
    ev.preventDefault();
    ev.stopPropagation();
    openGlossary(btn.dataset.glossary);
  });

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.querySelectorAll(".subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTradeSubtab(btn.dataset.subtab));
  });

  // 多帳戶切換與新建帳戶
  document.getElementById("account-select").addEventListener("change", async (e) => {
    const nextId = Number(e.target.value);
    if (!Number.isFinite(nextId) || nextId <= 0) return;
    state.accountId = nextId;
    localStorage.setItem(ACCOUNT_STORAGE_KEY, String(nextId));
    await Promise.all([loadOverview(), loadPerformance()]);
  });

  document.getElementById("btn-new-account").addEventListener("click", openAccountModal);
  document.getElementById("account-modal-cancel").addEventListener("click", closeAccountModal);
  const accountModal = document.getElementById("account-modal");
  accountModal.addEventListener("click", (ev) => {
    if (ev.target === accountModal) closeAccountModal();
  });
  document.querySelectorAll("[data-capital-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("new-account-capital").value = btn.dataset.capitalPreset;
    });
  });
  document.getElementById("new-account-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("new-account-feedback");
    const name = document.getElementById("new-account-name").value.trim();
    const initialCapital = Number(document.getElementById("new-account-capital").value);
    if (!name || !Number.isFinite(initialCapital) || initialCapital < 10000) {
      fb.textContent = "請輸入帳戶名稱與有效初始本金（至少 10,000 元）。";
      return;
    }
    const res = await api("/api/accounts", {
      method: "POST",
      body: JSON.stringify({ name, initial_cash: initialCapital }),
    });
    if (res.ok && res.data) {
      const created = res.data.account || res.data;
      if (created && created.id) {
        state.accountId = Number(created.id);
        localStorage.setItem(ACCOUNT_STORAGE_KEY, String(state.accountId));
      }
      closeAccountModal();
      await Promise.all([loadOverview(), loadPerformance()]);
    } else {
      fb.textContent = res.data?.error || "建立帳戶失敗";
    }
  });

  // 帳戶設定、重設本金與復盤筆記
  const discountInput = document.getElementById("acct-set-discount");
  discountInput.addEventListener("input", () => {
    document.getElementById("acct-discount-zh").textContent = `（${formatDiscountZh(discountInput.value)}）`;
  });
  document.getElementById("account-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("acct-settings-feedback");
    const payload = {
      name: document.getElementById("acct-set-name").value.trim(),
      fee_discount: Number(document.getElementById("acct-set-discount").value),
      min_fee_lot: Number(document.getElementById("acct-set-min-lot").value),
      min_fee_odd: Number(document.getElementById("acct-set-min-odd").value),
    };
    const res = await api(`/api/accounts/${encodeURIComponent(state.accountId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      fb.textContent = "已儲存帳戶手續費與名稱設定！";
      await Promise.all([loadOverview(), loadPerformance()]);
    } else {
      fb.textContent = `儲存失敗：${res.data?.error || "請確認輸入值"}`;
    }
  });

  document.querySelectorAll("[data-reset-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("acct-reset-capital").value = btn.dataset.resetPreset;
    });
  });
  document.getElementById("btn-open-reset-modal").addEventListener("click", () => {
    const cap = Number(document.getElementById("acct-reset-capital").value);
    const fb = document.getElementById("acct-reset-feedback");
    if (!Number.isFinite(cap) || cap < 10000) {
      fb.textContent = "請輸入至少 10,000 元的重設本金。";
      return;
    }
    fb.textContent = "";
    openResetAccountModal();
  });
  const resetModal = document.getElementById("reset-account-modal");
  document.getElementById("reset-modal-cancel").addEventListener("click", closeResetAccountModal);
  resetModal.addEventListener("click", (ev) => {
    if (ev.target === resetModal) closeResetAccountModal();
  });
  document.getElementById("reset-modal-confirm").addEventListener("click", async () => {
    const cap = Number(document.getElementById("acct-reset-capital").value);
    closeResetAccountModal();
    const fb = document.getElementById("acct-reset-feedback");
    const res = await api(`/api/accounts/${encodeURIComponent(state.accountId)}/reset`, {
      method: "POST",
      body: JSON.stringify({ initial_cash: cap }),
    });
    if (res.ok) {
      fb.textContent = `已重設帳戶本金為 ${fmtMoney(cap)} 元並清空歷史紀錄。`;
      if (res.data && res.data.overview) {
        renderOverview(res.data.overview);
        await loadPerformance();
      } else {
        await Promise.all([loadOverview(), loadPerformance()]);
      }
    } else {
      fb.textContent = `重設失敗：${res.data?.error || "請稍後再試"}`;
    }
  });

  document.getElementById("btn-refresh-perf").addEventListener("click", loadPerformance);

  document.getElementById("btn-sync-dividends").addEventListener("click", async () => {
    const fb = document.getElementById("dividend-sync-feedback");
    fb.textContent = "正在向市場查詢近期除權息與現金股利...";
    const res = await api("/api/dividends/sync", {
      method: "POST",
      body: JSON.stringify({ account_id: state.accountId }),
    });
    if (res.ok) {
      const credited = Array.isArray(res.data?.newly_credited)
        ? res.data.newly_credited.length
        : (res.data?.credited_count ?? 0);
      const totalCash = isFiniteNum(res.data?.credited_total_cash)
        ? Number(res.data.credited_total_cash)
        : 0;
      const errCount = res.data?.fetch_errors ? Object.keys(res.data.fetch_errors).length : 0;
      const errSuffix = errCount > 0 ? `（另有 ${errCount} 檔暫無法抓取除權息）` : "";
      fb.textContent = credited > 0
        ? `同步完成：新入帳 ${credited} 筆現金股利（共 +${fmtMoney(totalCash)} 元）！${errSuffix}`
        : `同步完成：目前無新增符合條件的未入帳股利。${errSuffix}`;
      if (res.data?.performance) {
        state.performance = res.data.performance;
        renderPerformance(res.data.performance);
      }
      await loadOverview();
      if (!res.data?.performance) await loadPerformance();
    } else {
      fb.textContent = `同步失敗：${res.data?.error || "請稍後再試"}`;
    }
  });

  const journalModal = document.getElementById("journal-modal");
  document.getElementById("journal-modal-cancel").addEventListener("click", closeJournalModal);
  journalModal.addEventListener("click", (ev) => {
    if (ev.target === journalModal) closeJournalModal();
  });
  document.getElementById("journal-edit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.editingOrderId) return;
    const fb = document.getElementById("journal-edit-feedback");
    const tags = readSelectedMindsetChips("journal-mindset-chips");
    const note = document.getElementById("journal-edit-note").value.trim();
    const res = await api(`/api/orders/${encodeURIComponent(state.editingOrderId)}/journal`, {
      method: "PUT",
      body: JSON.stringify({ mindset_tags: tags, journal_note: note }),
    });
    if (res.ok) {
      closeJournalModal();
      await Promise.all([loadOverview(), loadPerformance()]);
    } else {
      fb.textContent = res.data?.error || "儲存筆記失敗";
    }
  });

  document.getElementById("order-symbol-input").addEventListener("change", (e) => pickOrderSymbol(e.target.value));
  document.getElementById("side-buy-btn").addEventListener("click", () => setOrderSide("BUY"));
  document.getElementById("side-sell-btn").addEventListener("click", () => setOrderSide("SELL"));
  document.getElementById("lot-mode-lot").addEventListener("click", () => setLotMode("lot"));
  document.getElementById("lot-mode-odd").addEventListener("click", () => setLotMode("odd"));
  document.getElementById("price-market-btn").addEventListener("click", () => setPriceType("MARKET"));
  document.getElementById("price-limit-btn").addEventListener("click", () => setPriceType("LIMIT"));
  ["order-qty", "order-limit", "order-sl", "order-tp"].forEach((id) => {
    document.getElementById(id).addEventListener("input", scheduleOrderPreview);
  });
  scheduleOrderPreview();
  wireStockSearch("order-symbol-input", "order-suggestions");
  wireStockSearch("watchlist-input", "watchlist-suggestions");

  const wlInput = document.getElementById("watchlist-input");
  document.getElementById("watchlist-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("watchlist-feedback");
    const raw = wlInput.value.trim();
    if (!raw) return;
    fb.textContent = "正在向證交所確認並下載 5 年日線...";
    const res = await api("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({ symbol: raw }),
    });
    if (res.ok) {
      wlInput.value = "";
      fb.textContent = `已新增 ${res.data.name}。${res.data.warning ? `歷史日線稍後重試（${res.data.warning}）` : ""}`;
      state.selectedSymbol = res.data.symbol;
      await loadOverview();
    } else {
      fb.textContent = res.data.error || "新增失敗";
    }
  });

  document.getElementById("btn-refresh-market").addEventListener("click", async () => {
    state.liveRefreshing = true;
    renderLiveSyncStatus();
    try {
      await api("/api/refresh", { method: "POST" });
      await loadOverview();
    } finally {
      state.liveRefreshing = false;
      await pollLiveStatus();
      renderLiveSyncStatus();
    }
  });

  document.getElementById("live-interval-select").addEventListener("change", async (e) => {
    const val = Number(e.target.value);
    const body = val === 0 ? { enabled: false } : { enabled: true, interval_sec: val };
    const res = await api("/api/live", { method: "POST", body: JSON.stringify(body) });
    if (res.ok) {
      applyLivePayload(res.data);
      if (res.data.enabled) {
        setTimeout(() => pollLiveStatus(), 1800);
      }
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollLiveStatus();
  });

  document.getElementById("btn-run-reality-check").addEventListener("click", loadRealityCheck);

  document.getElementById("btn-sync-classes").addEventListener("click", async () => {
    const msgEl = document.getElementById("classes-sync-msg");
    const res = await api("/api/classes/sync", { method: "POST" });
    if (res.ok) {
      msgEl.textContent = res.data.started ? "已啟動全類別背景同步，正在抓取最新成分股報價..." : "全類別同步已在執行中...";
      startSyncPolling();
    }
  });

  document.getElementById("class-search").addEventListener("input", () => loadClasses());
  document.getElementById("quote-search").addEventListener("input", () => {
    if (state.selectedCategoryKey) loadCategoryQuotes(state.selectedCategoryKey);
  });

  document.getElementById("order-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("order-feedback");
    const payload = buildOrderPayload();
    const res = await api("/api/orders/preview", { method: "POST", body: JSON.stringify(payload) });
    if (res.ok && res.data.requires_confirmation) {
      fb.textContent = "";
      openConfirmModal(payload, res.data);
    } else {
      fb.textContent = res.ok ? res.data.reasons.join("；") : res.data.error;
    }
  });

  const modal = document.getElementById("confirm-modal");
  document.getElementById("modal-cancel").addEventListener("click", closeConfirmModal);
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) closeConfirmModal();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    if (!document.getElementById("reset-account-modal").classList.contains("hidden")) {
      closeResetAccountModal();
      return;
    }
    if (!document.getElementById("journal-modal").classList.contains("hidden")) {
      closeJournalModal();
      return;
    }
    if (!document.getElementById("account-modal").classList.contains("hidden")) {
      closeAccountModal();
      return;
    }
    const gModal = document.getElementById("glossary-modal");
    if (gModal && !gModal.classList.contains("hidden")) {
      closeGlossary();
      return;
    }
    if (!modal.classList.contains("hidden")) closeConfirmModal();
  });

  document.getElementById("modal-confirm").addEventListener("click", async () => {
    if (!state.pendingOrder) return;
    const mindsetTags = readSelectedMindsetChips("modal-mindset-chips");
    const journalNote = (document.getElementById("modal-journal-note")?.value || "").trim();
    const payload = {
      ...state.pendingOrder,
      mindset_tags: mindsetTags,
      journal_note: journalNote,
      confirmed_by_user: true,
    };
    closeConfirmModal();

    const fb = document.getElementById("order-feedback");
    const res = await api("/api/orders", { method: "POST", body: JSON.stringify(payload) });
    if (res.ok && res.data.ok) {
      const ord = res.data.order;
      fb.textContent = res.data.status === "FILLED"
        ? `已成交（單號 #${ord.id}）：${fmtMoney(ord.quantity)} 股 @ ${fmtMoney(ord.price)} 元，手續費 ${fmtMoney(ord.fee)} 元${ord.tax ? `、證交稅 ${fmtMoney(ord.tax)} 元` : ""}。`
        : `委託已掛出（單號 #${ord.id}），等待 ${ord.trade_date} 撮合。`;
    } else {
      fb.textContent = `無法下單：${res.data.reasons?.join("；") || res.data.error}`;
    }
    await Promise.all([loadOverview(), loadPerformance()]);
  });

  const mktInput = document.getElementById("forecast-mkt");
  mktInput.addEventListener("input", () => {
    document.getElementById("val-mkt").textContent = `${Number(mktInput.value) >= 0 ? "+" : ""}${Number(mktInput.value).toFixed(1)}%`;
  });
  document.getElementById("forecast-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await api("/api/scenario", {
      method: "POST",
      body: JSON.stringify({
        symbol: document.getElementById("forecast-symbol").value,
        market_change_pct: Number(mktInput.value),
      }),
    });

    if (!res.ok) {
      document.getElementById("forecast-result").replaceChildren(
        el("p", { class: "feedback-msg", text: `試算失敗：${res.data.error}` }),
      );
      return;
    }
    renderForecastResult(res.data);
  });
}

async function loadClasses() {
  const q = document.getElementById("class-search").value.trim();
  const params = new URLSearchParams();
  if (state.classGroup) params.set("group", state.classGroup);
  if (q) params.set("q", q);
  const res = await api(`/api/classes?${params.toString()}`);
  if (!res.ok) return;

  const d = res.data;
  const totalCats = Object.values(d.group_counts).reduce((a, b) => a + b, 0);
  document.getElementById("classes-summary").textContent = d.categories.length
    ? `共 ${totalCats} 個分類 · 收錄 ${d.unique_symbols} 檔不重複台股（${d.total_quote_rows} 筆）· 更新：${formatTaipeiShort(d.last_updated_at) || "--"}`
    : "尚未同步台股全類別資料，請點擊右側「立即同步全類別」。";

  const exportLink = document.getElementById("btn-export-csv");
  const expParams = new URLSearchParams();
  if (state.classGroup) expParams.set("group", state.classGroup);
  else if (state.selectedCategoryKey) expParams.set("category_key", state.selectedCategoryKey);
  exportLink.href = `/api/classes/export.csv?${expParams.toString()}`;

  const groups = ["", "上市", "上櫃", "興櫃", "概念股", "集團股", "電子產業"];
  document.getElementById("class-group-pills").replaceChildren(
    ...groups.map((g) => {
      const label = g ? `${g} (${d.group_counts[g] || 0})` : "全部";
      return el("button", {
        type: "button",
        class: `pill-btn ${state.classGroup === g ? "active" : ""}`,
        text: label,
        onclick: () => {
          state.classGroup = g;
          state.selectedCategoryKey = "";
          loadClasses();
        },
      });
    }),
  );

  const listEl = document.getElementById("class-list");
  if (!d.categories.length) {
    listEl.replaceChildren(el("p", { class: "muted-text", text: "目前無符合條件的分類。" }));
    document.getElementById("class-quotes-body").replaceChildren();
    return;
  }

  if (!state.selectedCategoryKey || !d.categories.some((c) => c.category_key === state.selectedCategoryKey)) {
    state.selectedCategoryKey = d.categories[0].category_key;
  }

  listEl.replaceChildren(
    ...d.categories.map((c) => {
      const avgText = c.avg_change_pct !== null ? `${c.avg_change_pct >= 0 ? "+" : ""}${c.avg_change_pct}%` : "--";
      return el("button", {
        type: "button",
        class: `class-item ${c.category_key === state.selectedCategoryKey ? "active" : ""}`,
        onclick: () => {
          state.selectedCategoryKey = c.category_key;
          loadClasses();
        },
      }, [
        el("div", {}, [
          el("div", { class: "class-item-name", text: c.name }),
          el("div", { class: "class-item-meta", text: `${c.group_type} · ${c.stock_count} 檔 (漲${c.up_count}/跌${c.down_count})` }),
        ]),
        el("span", {
          class: `mono ${(c.avg_change_pct || 0) >= 0 ? "pos" : "neg"}`,
          style: "font-weight: 600; font-size: 0.82rem;",
          text: avgText,
        }),
      ]);
    }),
  );

  if (d.sync_status?.running) startSyncPolling();
  await loadCategoryQuotes(state.selectedCategoryKey);
}

async function loadCategoryQuotes(categoryKey, refresh = false) {
  const q = document.getElementById("quote-search").value.trim();
  const qs = new URLSearchParams();
  if (q) qs.set("q", q);
  if (refresh) qs.set("refresh", "1");
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const res = await api(`/api/classes/${encodeURIComponent(categoryKey)}/quotes${suffix}`);
  if (!res.ok) return;

  const { category, quotes, refresh_error: refreshError } = res.data;
  if (refreshError) document.getElementById("classes-sync-msg").textContent = refreshError;
  document.getElementById("selected-class-title").textContent = `${category.group_type} · ${category.name}（${quotes.length} 檔）`;

  const body = document.getElementById("class-quotes-body");
  if (!quotes.length) {
    body.replaceChildren(el("tr", {}, [el("td", { colspan: "6", class: "muted-text", text: "尚無成分股報價資料。" })]));
    return;
  }

  body.replaceChildren(
    ...quotes.map((item) => {
      const chgCls = (item.change_pct || 0) > 0 ? "pos" : ((item.change_pct || 0) < 0 ? "neg" : "");
      const chgText = item.change_pct !== null
        ? `${item.change >= 0 ? "+" : ""}${item.change} (${item.change_pct >= 0 ? "+" : ""}${item.change_pct}%)`
        : "--";
      const lots = Math.round((item.volume || 0) / 1000);

      return el("tr", {}, [
        el("td", {}, [
          el("div", { style: "display: flex; align-items: center; gap: 6px;" }, [
            el("strong", { text: item.symbol_name }),
            item.limit_up ? el("span", { class: "tag tag-HEAVY_BUY", text: "漲停" }) : null,
            item.limit_down ? el("span", { class: "tag tag-SELL", text: "跌停" }) : null,
          ]),
          el("div", { class: "mono muted-text", style: "font-size: 0.74rem;", text: item.symbol }),
        ]),
        el("td", { class: `num ${chgCls}`, style: "font-weight: 600;", text: item.price !== null ? `${fmtMoney(item.price)}` : "--" }),
        el("td", { class: `num ${chgCls}`, text: chgText }),
        el("td", { class: "num", text: `${item.open ?? "--"} / ${item.high ?? "--"} / ${item.low ?? "--"} / ${item.prev_close ?? "--"}` }),
        el("td", { class: "num", text: `${fmtMoney(lots)} 張 / ${item.turnover_m ?? "--"} M` }),
        el("td", {}, [
          item.price ? el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "帶入下單",
            onclick: () => openOrderFor(item.symbol),
          }) : el("span", { class: "muted-text", text: "--" }),
        ]),
      ]);
    }),
  );
}

function startSyncPolling() {
  if (state.syncTimer) return;
  const track = document.getElementById("classes-sync-progress");
  const bar = document.getElementById("classes-sync-bar");
  track.classList.remove("hidden");

  state.syncTimer = setInterval(async () => {
    const res = await api("/api/classes/sync-status");
    if (!res.ok) return;
    const s = res.data;
    const msgEl = document.getElementById("classes-sync-msg");
    if (s.running) {
      const pct = s.total_categories ? Math.round((s.synced_categories / s.total_categories) * 100) : 10;
      bar.style.width = `${pct}%`;
      msgEl.textContent = `同步進行中：${s.synced_categories} / ${s.total_categories || "?"} 類別（已寫入 ${s.total_quote_rows} 筆報價）...`;
    } else {
      clearInterval(state.syncTimer);
      state.syncTimer = null;
      bar.style.width = "100%";
      setTimeout(() => track.classList.add("hidden"), 400);
      msgEl.textContent = s.last_error
        ? `同步完成（部分異常）：${s.synced_categories} 類別、${s.total_quote_rows} 筆，錯誤：${s.last_error}`
        : `同步完成：共 ${s.synced_categories} 類別、${s.total_quote_rows} 筆報價（${formatTaipeiShort(s.last_finished_at)}）`;
      await Promise.all([loadClasses(), loadSchedules()]);
    }
  }, 1500);
}

function updateLiveBadge(live) {
  const dot = document.getElementById("live-dot");
  const sel = document.getElementById("live-interval-select");
  const statusUpper = String(live.last_status || "").toUpperCase();
  const isSyncing = state.liveRefreshing || Boolean(live.ticking) || statusUpper === "RUNNING" || statusUpper === "SYNCING";
  dot.classList.toggle("paused", !live.enabled && !isSyncing);
  dot.classList.toggle("syncing", isSyncing);
  if (document.activeElement !== sel) {
    sel.value = live.enabled ? String(live.interval_sec) : "0";
  }
}

function applyLivePayload(live) {
  state.liveState = live;
  if (live.server_time) {
    const serverMs = Date.parse(live.server_time);
    if (!Number.isNaN(serverMs)) {
      state.serverClockOffsetMs = serverMs - Date.now();
    }
  }
  updateLiveBadge(live);
  renderLiveSyncStatus();
}

function renderLiveSyncStatus() {
  const pill = document.getElementById("live-sync-status");
  if (!pill) return;
  const live = state.liveState;
  if (!live) {
    pill.textContent = "同步檢查中...";
    return;
  }

  updateLiveBadge(live);
  const statusUpper = String(live.last_status || "").toUpperCase();
  const isBackendSyncing = Boolean(live.ticking) || statusUpper === "RUNNING" || statusUpper === "SYNCING";
  const isSyncing = state.liveRefreshing || isBackendSyncing;
  const lastTimeStr = live.last_tick_at ? formatTaipeiTime(live.last_tick_at) : "";

  let remainSec = null;
  if (live.enabled && live.next_tick_at) {
    const nextMs = Date.parse(live.next_tick_at);
    if (!Number.isNaN(nextMs)) {
      const nowServerMs = Date.now() + state.serverClockOffsetMs;
      remainSec = Math.max(0, Math.ceil((nextMs - nowServerMs) / 1000));
    }
  }

  pill.classList.remove("is-syncing", "is-paused", "is-error");

  if (isSyncing) {
    pill.classList.add("is-syncing");
    pill.textContent = "自動同步中...";
    pill.title = "正在向行情來源拉取最新報價並更新畫面";
    return;
  }

  if (!live.enabled) {
    pill.classList.add("is-paused");
    pill.textContent = lastTimeStr ? `已同步 ${lastTimeStr} · 自動更新已暫停` : "自動更新已暫停";
    pill.title = "可在右側切換自動更新頻率以恢復定時同步";
    return;
  }

  const hasError = statusUpper === "FAILED" || (Boolean(live.last_error) && statusUpper !== "SUCCESS");
  if (hasError) {
    pill.classList.add("is-error");
    const retryPart = remainSec !== null && remainSec > 0 ? `${remainSec}s 後重試` : "即將重試";
    pill.textContent = `同步異常 · ${retryPart}`;
    pill.title = `上次同步訊息：${live.last_error || statusUpper}`;
  } else if (lastTimeStr) {
    const nextPart = remainSec === null
      ? `${live.interval_sec}s 輪詢`
      : (remainSec > 0 ? `${remainSec}s 後更新` : "即將更新");
    pill.textContent = `已同步 ${lastTimeStr} · ${nextPart}`;
    pill.title = `台北時間上次同步：${lastTimeStr}（第 ${live.tick_count || 0} 次同步）`;
  } else {
    const nextPart = remainSec !== null && remainSec > 0 ? `${remainSec}s 後首次同步` : "首次同步準備中...";
    pill.textContent = nextPart;
    pill.title = "伺服器啟動後將自動執行首次行情同步";
  }

  if (live.enabled && remainSec === 0 && !state.livePollInFlight && !document.hidden) {
    const nowMs = Date.now();
    if (nowMs - state.lastZeroPollAt >= 2500) {
      state.lastZeroPollAt = nowMs;
      pollLiveStatus();
    }
  }
}

function flashSyncIndicators() {
  ["live-sync-status", "index-pill"].forEach((id) => {
    const node = document.getElementById(id);
    if (!node) return;
    node.classList.add("flash-updated");
    setTimeout(() => node.classList.remove("flash-updated"), 1200);
  });
}

async function refreshAllLiveViews() {
  state.liveRefreshing = true;
  renderLiveSyncStatus();
  flashSyncIndicators();
  try {
    const tasks = [loadOverview(), loadSchedules()];
    if (state.selectedSymbol) tasks.push(loadPriceChart(state.selectedSymbol));
    if (document.getElementById("tab-trade").classList.contains("active")) {
      tasks.push(loadPerformance());
      if (state.orderSymbol) tasks.push(loadOrderQuote(state.orderSymbol).then(scheduleOrderPreview));
    }
    if (document.getElementById("tab-classes").classList.contains("active") && state.selectedCategoryKey) {
      tasks.push(loadCategoryQuotes(state.selectedCategoryKey, true));
    }
    await Promise.all(tasks);
  } finally {
    state.liveRefreshing = false;
    renderLiveSyncStatus();
  }
}

async function pollLiveStatus() {
  if (document.hidden || state.livePollInFlight) return;
  state.livePollInFlight = true;
  try {
    const res = await api("/api/live");
    if (!res.ok) return;
    const live = res.data;
    applyLivePayload(live);

    if (live.sync_status && live.sync_status.running) {
      startSyncPolling();
    }

    const nextVer = isFiniteNum(live.data_version) ? Number(live.data_version) : 0;
    const nextTick = isFiniteNum(live.tick_count) ? Number(live.tick_count) : 0;
    const nextTickAt = live.last_tick_at || null;

    if (state.lastDataVersion === null) {
      state.lastDataVersion = nextVer;
      state.lastTickCount = nextTick;
      state.lastTickAt = nextTickAt;

      const tickMs = nextTickAt ? Date.parse(nextTickAt) : NaN;
      const tickCompletedAfterInit = !Number.isNaN(tickMs) && state.initialOverviewLoadedAt > 0
        && tickMs >= state.initialOverviewLoadedAt - 1000;
      if (tickCompletedAfterInit && nextTick > 0) {
        await refreshAllLiveViews();
      } else if (live.enabled && nextTick === 0) {
        setTimeout(() => pollLiveStatus(), 2000);
      }
      return;
    }

    const versionChanged = nextVer > state.lastDataVersion;
    const tickChanged = nextTick > (state.lastTickCount ?? 0);
    const tickTimeChanged = Boolean(nextTickAt) && nextTickAt !== state.lastTickAt;

    if (versionChanged || tickChanged || tickTimeChanged) {
      state.lastDataVersion = nextVer;
      state.lastTickCount = nextTick;
      state.lastTickAt = nextTickAt;
      await refreshAllLiveViews();
    } else if (live.ticking) {
      setTimeout(() => pollLiveStatus(), 1500);
    }
  } finally {
    state.livePollInFlight = false;
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  state.initialOverviewLoadedAt = Date.now();
  await Promise.all([loadOverview(), loadAiStatus(), loadPerformance(), loadSchedules(), loadClasses(), pollLiveStatus()]);
  setInterval(renderLiveSyncStatus, 1000);
  setInterval(pollLiveStatus, 5000);
});
