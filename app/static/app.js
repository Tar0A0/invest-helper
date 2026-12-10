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
  pendingCheck: null,
  editingOrderId: null,
  classGroup: "",
  selectedCategoryKey: "",
  allClasses: [],
  orderClassQuotes: [],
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
  activeSource: "yahoo",
  aiStatus: { configured: false, model: "", env_var: "GEMINI_API_KEY", loaded: false },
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
  { key: "system_signal", label: "系統白話建議", warn: false },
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

function isEtfSymbol(symbol) {
  const code = String(symbol || "").trim().split(".")[0] || "";
  return code.startsWith("00");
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

function calcTwCosts(symbol, side, shares, price) {
  const { feeDiscount, minFeeLot, minFeeOdd } = getAccountFeeConfig();
  const notional = shares > 0 && price > 0 ? Math.round(shares * price * 100) / 100 : 0;
  const isOddLot = shares % 1000 !== 0;
  const minFee = isOddLot ? minFeeOdd : minFeeLot;
  const fee = notional > 0 ? Math.max(minFee, Math.floor(notional * 0.001425 * feeDiscount)) : 0;
  const taxRate = isEtfSymbol(symbol) ? 0.001 : 0.003;
  const tax = side === "SELL" && notional > 0 ? Math.floor(notional * taxRate) : 0;
  return {
    notional,
    isOddLot,
    fee,
    tax,
    taxRate,
    totalCost: fee + tax,
    netCashDelta: side === "BUY" ? -(notional + fee) : notional - fee - tax,
  };
}

function estimateRoundtripLoss(symbol, shares, price, sl) {
  const buy = calcTwCosts(symbol, "BUY", shares, price);
  if (sl !== null && Number.isFinite(sl) && sl > 0 && sl < price) {
    const sellAtSl = calcTwCosts(symbol, "SELL", shares, sl);
    const priceLoss = (price - sl) * shares;
    return {
      priceLoss,
      buyFee: buy.fee,
      estSellFee: sellAtSl.fee,
      estSellTax: sellAtSl.tax,
      netMaxLoss: priceLoss + buy.fee + sellAtSl.fee + sellAtSl.tax,
    };
  }
  return {
    priceLoss: buy.notional,
    buyFee: buy.fee,
    estSellFee: 0,
    estSellTax: 0,
    netMaxLoss: buy.notional + buy.fee,
  };
}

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
    desc: "今日成交量除以近 5 日平均量。1.0x 代表平常熱度；1.5x 以上代表市場突然聚焦。若「價漲量增」代表買氣有跟上；若「爆量長黑下跌」則要提防大戶急著撤退。",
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
    desc: "停損價是下單前就先決定好「看錯最多願意賠多少就自動賣出」，避免小虧滾成大套牢；停利價是漲到目標就先落袋為安，防止帳面獲利坐過山車又吐回去。",
    tip: "新手口訣：進場前先設好停損價（常見買價 -5% 或參考防守價下方），再決定買幾股。",
  },
  {
    key: "max_drawdown",
    title: "歷史最大回撤與獲利因子",
    code: "MDD / PROFIT FACTOR",
    metaphor: "生活比喻：「從山頂摔到谷底最痛的一次」與「賺的錢是賠的錢的幾倍」。",
    desc: "歷史最大連續回檔（最大回撤）顯示回測期間訊號最慘曾連續回吐多少百分比，用來預先評估心理承受度；獲利因子＝總獲利÷總虧損，大於 1 代表長期賺多賠少，數值越高策略越穩健。",
    tip: "新手口訣：不能只看命中率，同時看最大回檔與賺賠比，才知道策略扛不扛得住逆風。",
  },
  {
    key: "risk_guard",
    title: "單標上限 20% 與冷靜鎖",
    code: "RISK GUARD",
    metaphor: "生活比喻：「雞蛋不放同一個籃子」加上「衝動暫停鍵」。",
    desc: "本系統規定單一股票最多只佔模擬總資產 20%，避免重壓一檔踩雷傷筋動骨；當日已實現虧損達 -5% 或短時間內連續頻繁下單時，系統會自動鎖住買進功能，強迫先冷靜再做決定。",
    tip: "新手口訣：風控不是為了限制獲利，而是確保你在最衝動的時候不會把本金輸光。",
  },
  {
    key: "tw_trade_costs",
    title: "整張 / 零股與台股費稅",
    code: "FEE & TAX",
    metaphor: "生活比喻：買股票像搭計程車，有「起跳價（低消）」與賣出時的「過路費（證交稅）」。",
    desc: "台股 1 張等於 1,000 股；資金較小時可用零股買 1～999 股。買進與賣出各收一次 0.1425% × 券商折數（預設 2.8 折，整張低消 20 元、零股低消 1 元）；賣出時政府另收證交稅（個股 0.3%、ETF 如 0050/0056 僅 0.1%）。",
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
  const envVar = state.aiStatus?.env_var || "GEMINI_API_KEY";
  return el("div", { class: "ai-setup-card" }, [
    el("strong", { text: `尚未偵測到伺服器環境變數 ${envVar}` }),
    el("p", {
      class: "muted-text",
      text: `${contextLabel ? `${contextLabel}：` : ""}為確保金鑰安全，本網站不提供網頁輸入 API Key，請先於終端設定環境變數後重啟伺服器：`,
    }),
    el("code", {
      class: "ai-code-cmd",
      text: `$env:${envVar}="你的金鑰"; python -m app.web`,
    }),
    el("span", { class: "muted-text", text: "未設定時，系統既有白話量化分析與模擬交易功能皆可正常運作。" }),
  ]);
}

function updateAiStatusBadge() {
  const pill = document.getElementById("ai-status-pill");
  const btn = document.getElementById("btn-ai-daily-brief");
  if (pill) {
    if (!state.aiStatus.loaded) {
      pill.textContent = "AI 檢查中...";
      pill.classList.remove("is-ready");
    } else if (state.aiStatus.configured) {
      pill.textContent = `Gemini · ${state.aiStatus.model || "已啟用"}`;
      pill.title = "已透過伺服器環境變數 GEMINI_API_KEY 安全啟用";
      pill.classList.add("is-ready");
    } else {
      pill.textContent = "Gemini 未啟用";
      pill.title = "尚未設定伺服器環境變數 GEMINI_API_KEY";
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
        el("span", { class: "eyebrow", text: "GEMINI DAILY INSIGHT · 環境變數啟用指引" }),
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
      el("span", { class: "eyebrow", text: "GEMINI DAILY INSIGHT" }),
      el("p", { class: "muted-text", text: "正在整合目前自選股量化指標與盤面健康度，請稍候..." }),
    );
    return;
  }

  if (state.aiDailyError) {
    box.replaceChildren(
      el("div", { class: "ai-box-head" }, [
        el("span", { class: "eyebrow", text: "GEMINI DAILY INSIGHT" }),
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
    d.model || state.aiStatus.model || "Gemini",
    d.generated_at ? `產出 ${formatTaipeiTime(d.generated_at)}` : "",
    d.cached ? "快取命中" : "即時產出",
  ].filter(Boolean);

  box.replaceChildren(
    ...[
      el("div", { class: "ai-box-head" }, [
        el("div", {}, [
          el("span", { class: "eyebrow", text: "GEMINI DAILY INSIGHT · AI 深度盤勢解讀" }),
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
    if (res.ok && res.data) {
      state.aiStatus = {
        configured: Boolean(res.data.configured),
        model: res.data.model || "",
        env_var: res.data.env_var || "GEMINI_API_KEY",
        loaded: true,
      };
    } else {
      state.aiStatus = { configured: false, model: "", env_var: "GEMINI_API_KEY", loaded: true };
    }
  } catch {
    state.aiStatus = { configured: false, model: "", env_var: "GEMINI_API_KEY", loaded: true };
  }
  updateAiStatusBadge();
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
      state.aiStatus.configured = false;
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
      const cacheKey = `${sym}::${state.activeSource}`;
      state.aiStockCache[cacheKey] = res.data;
    } else if (res.status === 503 || res.data?.configured === false) {
      state.aiStatus.configured = false;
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
      state.aiStatus.configured = false;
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
  const cacheKey = `${sym}::${state.activeSource}`;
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
      cachedData.model || state.aiStatus.model || "Gemini",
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
        text: "點擊右側按鈕，由 Gemini 依據本系統已驗證的量化指標產出白話深度診斷、短中期趨勢走向與多空觀察價位。",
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
      : "設定 GEMINI_API_KEY 環境變數後即可啟用白話問答",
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
      ? el("p", { class: "muted-text", text: `Gemini 正在整理 ${stock.name} 數據並撰寫白話回覆...` })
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
                text: [item.model || "Gemini", item.generated_at ? formatTaipeiTime(item.generated_at) : ""].filter(Boolean).join(" · "),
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
          el("span", { class: "eyebrow", text: "GEMINI AI · 深度診斷與趨勢走向" }),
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

  const chgCls = stock.change_pct >= 0 ? "pos" : "neg";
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
    return `距現價 ${diff >= 0 ? "+" : ""}${diff.toFixed(1)}%`;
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
          el("span", { text: "參考價位與建議停損／停利" }),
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
              el("span", { text: "建議停損價" }),
              helpTipBtn("stop_loss_profit", "了解停損價與停利價"),
            ]),
            el("strong", {
              class: "level-val mono neg",
              text: hasSuggestedSl ? `${fmtMoney(stock.suggested_stop_loss)} 元` : "--",
            }),
            hasSuggestedSl ? el("span", { class: "level-meta mono", text: pctFromClose(stock.suggested_stop_loss) }) : null,
          ]),
          el("div", { class: "level-item" }, [
            el("span", { class: "level-label", text: "建議停利價" }),
            el("strong", {
              class: "level-val mono pos",
              text: hasSuggestedTp ? `${fmtMoney(stock.suggested_take_profit)} 元` : "--",
            }),
            hasSuggestedTp ? el("span", { class: "level-meta mono", text: pctFromClose(stock.suggested_take_profit) }) : null,
          ]),
        ]),
      ])
    : null;

  const orderBtnLabel = hasSuggestedSl || hasSuggestedTp
    ? "依建議停損／停利前往模擬下單"
    : "前往模擬下單";

  const coreNodes = [
    el("div", { class: "inspector-header" }, [
      el("div", {}, [
        el("span", { class: "eyebrow", text: `${stock.symbol} · ${stock.ma_trend}` }),
        el("h2", { style: "font-size: 1.2rem; margin-top: 2px;", text: stock.name }),
        el("div", { style: "margin-top: 6px;" }, [
          el("span", { class: `tag tag-${stock.action}`, text: `建議：${stock.action_label}` }),
        ]),
      ]),
      el("div", { class: `inspector-price mono ${chgCls}` }, [
        el("div", { text: `${fmtMoney(stock.latest_close)}` }),
        el("div", {
          style: "font-size: 0.84rem; margin-top: 2px;",
          text: `${stock.change_pct >= 0 ? "+" : ""}${stock.change_pct}%`,
        }),
      ]),
    ]),
    el("div", { class: "metric-grid" }, [
      el("div", { class: "metric-box" }, [
        el("div", { class: "metric-label-row" }, [el("span", { text: "健康度評分" })]),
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
        el("div", { class: "metric-label-row" }, [el("span", { text: "近 10 日上漲勝率" })]),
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
    el("div", { class: "btn-group inspector-actions" }, [
      el("button", {
        type: "button",
        class: "btn btn-primary",
        text: orderBtnLabel,
        onclick: () => prefillOrder(stock),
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
    panel.replaceChildren(coreSlot, aiSlot);
  }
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

function renderOverview(data) {
  const { portfolio, daily_report: report, stocks } = data;
  state.stocks = stocks;
  state.portfolio = portfolio || null;
  if (data.active_source) {
    if (state.activeSource !== data.active_source) {
      state.activeSource = data.active_source;
      state.aiDailyBrief = null;
      state.aiDailyExpanded = false;
      renderAiDailyBrief();
    } else {
      state.activeSource = data.active_source;
    }
  }
  renderAccountsBar(data);

  // 資料源指示與降級提示
  const sourceSel = document.getElementById("source-select");
  if (data.active_source) sourceSel.value = data.active_source;
  const dot = document.getElementById("source-dot");
  dot.classList.toggle("mock", data.active_source === "mock");

  const quotePill = document.getElementById("latest-quote-pill");
  if (data.latest_quote_time) {
    quotePill.textContent = `行情 ${formatTaipeiShort(data.latest_quote_time)}`;
    quotePill.title = `最新 K 線報價時間（台北時間，休市期間維持最近一筆）：${data.latest_quote_time}`;
  } else {
    quotePill.textContent = report.report_date;
    quotePill.title = `報表日期：${report.report_date}`;
  }

  const noticeBanner = document.getElementById("source-notice-banner");
  if (data.source_notice) {
    noticeBanner.textContent = data.source_notice;
    noticeBanner.classList.remove("hidden");
  } else {
    noticeBanner.classList.add("hidden");
  }

  const banner = document.getElementById("lockout-banner");
  if (portfolio.active_lockout) {
    banner.textContent = `冷靜保護中（暫停買進至 ${portfolio.active_lockout.unlock_at}）：${portfolio.active_lockout.reason}`;
    banner.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
  }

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
  document.getElementById("kpi-cash").textContent = `${fmtMoney(portfolio.cash_balance)} 元`;
  const pnlEl = document.getElementById("kpi-pnl");
  pnlEl.textContent = `${portfolio.daily_realized_pnl >= 0 ? "+" : ""}${fmtMoney(portfolio.daily_realized_pnl)} 元`;
  pnlEl.className = `strip-value mono ${portfolio.daily_realized_pnl >= 0 ? "pos" : "neg"}`;
  document.getElementById("kpi-health").textContent = `${report.avg_health_score} / 100`;
  document.getElementById("kpi-health-note").textContent = data.source_label || report.report_date;

  // 報社盤後摘要
  document.getElementById("report-headline").textContent = report.headline;
  document.getElementById("report-date").textContent = report.report_date;
  document.getElementById("report-summary").textContent = report.summary;
  document.getElementById("report-counts").replaceChildren(
    el("span", { class: "tag tag-HEAVY_BUY", text: `重壓 ${report.counts.HEAVY_BUY || 0}` }),
    el("span", { class: "tag tag-ADD", text: `補倉 ${report.counts.ADD || 0}` }),
    el("span", { class: "tag tag-HOLD", text: `繼續蹲 ${report.counts.HOLD || 0}` }),
    el("span", { class: "tag tag-SELL", text: `拋出 ${report.counts.SELL || 0}` }),
  );

  // 確保選中有效標的
  if (!state.selectedSymbol || !stocks.some((s) => s.symbol === state.selectedSymbol)) {
    state.selectedSymbol = stocks.length ? stocks[0].symbol : null;
  }

  const tbody = document.getElementById("watchlist-body");
  tbody.replaceChildren(
    ...stocks.map((s) => {
      const chgCls = s.change_pct >= 0 ? "pos" : "neg";
      const fill = el("div", { class: "health-fill" });
      fill.style.width = `${s.health_score}%`;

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
        el("td", {}, [buildSparkline(s.sparkline, s.change_pct >= 0)]),
        el("td", { class: `num ${chgCls}` }, [
          el("div", { style: "font-weight: 600;", text: fmtMoney(s.latest_close) }),
          el("div", { style: "font-size: 0.76rem;", text: `${s.change_pct >= 0 ? "+" : ""}${s.change_pct}%` }),
        ]),
        el("td", { class: "num" }, [
          el("div", { class: "health-mini" }, [
            el("div", { class: "health-track" }, [fill]),
            el("span", { text: `${s.health_score}` }),
          ]),
        ]),
        el("td", {}, [el("span", { class: `tag tag-${s.action}`, text: s.action_label })]),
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
  updateOrderRiskPreview();
}

function syncSymbolSelects(stocks) {
  const forecastSel = document.getElementById("forecast-symbol");
  const curForecast = forecastSel.value;
  const forecastKeys = [...forecastSel.options].map((o) => o.value).join(",");
  const nextKeys = stocks.map((s) => s.symbol).join(",");
  if (document.activeElement !== forecastSel || forecastKeys !== nextKeys) {
    forecastSel.replaceChildren(
      ...stocks.map((s) => el("option", { value: s.symbol, text: `${s.name} (${s.symbol}) · ${s.latest_close} 元` })),
    );
    if (curForecast && stocks.some((s) => s.symbol === curForecast)) {
      forecastSel.value = curForecast;
    }
  }

  // 若目前模擬交易下拉為核心自選清單，同步更新選項
  const catSel = document.getElementById("order-category");
  if (!catSel.options.length) {
    populateOrderCategories();
  } else if (catSel.value === "__watchlist__") {
    renderOrderSymbolOptionsFromWatchlist();
  }
}

function renderOrderSymbolOptionsFromWatchlist(preferredSymbol = null) {
  const orderSel = document.getElementById("order-symbol");
  const curOrder = preferredSymbol || orderSel.value;
  const existingKeys = [...orderSel.options].map((o) => o.value).join(",");
  const nextKeys = state.stocks.map((s) => s.symbol).join(",");
  if (preferredSymbol || document.activeElement !== orderSel || existingKeys !== nextKeys) {
    orderSel.replaceChildren(
      ...state.stocks.map((s) => el("option", { value: s.symbol, text: `${s.symbol} · ${s.name} (${s.latest_close} 元)` })),
    );
    if (curOrder && state.stocks.some((s) => s.symbol === curOrder)) {
      orderSel.value = curOrder;
    }
  }
  const priceInput = document.getElementById("order-price");
  if (!priceInput.value || preferredSymbol) {
    prefillPriceForSelected();
  } else {
    // 唯讀最新市價隨行情同步，但不覆蓋使用者手動填好的停損／停利價
    syncReadonlyMarketPriceOnly();
  }
}

function populateOrderCategories(preferredCategoryKey = null) {
  const groupVal = document.getElementById("order-group").value;
  const catSel = document.getElementById("order-category");
  const prevCat = preferredCategoryKey || catSel.value;
  catSel.replaceChildren();

  if (groupVal === "" || groupVal === "__watchlist__") {
    catSel.appendChild(el("option", { value: "__watchlist__", text: `核心自選清單 (${state.stocks.length} 檔)` }));
  }

  if (groupVal !== "__watchlist__") {
    const filtered = groupVal
      ? state.allClasses.filter((c) => c.group_type === groupVal)
      : state.allClasses;

    const byGroup = new Map();
    for (const c of filtered) {
      if (!byGroup.has(c.group_type)) byGroup.set(c.group_type, []);
      byGroup.get(c.group_type).push(c);
    }

    for (const [grpName, items] of byGroup.entries()) {
      const og = el("optgroup", { label: grpName });
      for (const c of items) {
        og.appendChild(el("option", { value: c.category_key, text: `${c.name} (${c.stock_count} 檔)` }));
      }
      catSel.appendChild(og);
    }
  }

  if (prevCat && [...catSel.options].some((o) => o.value === prevCat)) {
    catSel.value = prevCat;
  }
  loadOrderSymbolsForCategory();
}

async function loadOrderSymbolsForCategory(preferredSymbol = null) {
  const catKey = document.getElementById("order-category").value;
  if (!catKey || catKey === "__watchlist__") {
    state.orderClassQuotes = [];
    renderOrderSymbolOptionsFromWatchlist(preferredSymbol);
    return;
  }

  const res = await api(`/api/classes/${encodeURIComponent(catKey)}/quotes`);
  if (!res.ok) return;
  const quotes = (res.data.quotes || []).filter((q) => q.price !== null && q.price > 0);
  state.orderClassQuotes = quotes;

  const orderSel = document.getElementById("order-symbol");
  const prevSym = preferredSymbol || orderSel.value;
  if (!quotes.length) {
    orderSel.replaceChildren(el("option", { value: "", text: "此類別尚無有效報價" }));
    return;
  }

  orderSel.replaceChildren(
    ...quotes.map((q) =>
      el("option", {
        value: q.symbol,
        text: `${q.symbol} · ${q.symbol_name} (${fmtMoney(q.price)} 元)`,
      }),
    ),
  );
  if (prevSym && quotes.some((q) => q.symbol === prevSym)) {
    orderSel.value = prevSym;
  }
  prefillPriceForSelected();
}

function setOrderSide(side) {
  const normalized = side === "SELL" ? "SELL" : "BUY";
  document.getElementById("order-side").value = normalized;
  document.getElementById("side-buy-btn").classList.toggle("active-buy", normalized === "BUY");
  document.getElementById("side-sell-btn").classList.toggle("active-sell", normalized === "SELL");
  updateOrderRiskPreview();
}

function setLotMode(mode) {
  const normalized = mode === "lot" ? "lot" : "odd";
  const prevMode = document.getElementById("order-lot-mode").value;
  document.getElementById("order-lot-mode").value = normalized;
  document.getElementById("lot-mode-lot").classList.toggle("active-mode", normalized === "lot");
  document.getElementById("lot-mode-odd").classList.toggle("active-mode", normalized === "odd");

  const qtyInput = document.getElementById("order-qty");
  const qtyLabel = document.getElementById("order-qty-label");
  if (normalized === "lot") {
    qtyLabel.textContent = "委託張數（1張 = 1,000股）";
    qtyInput.removeAttribute("max");
    if (prevMode !== "lot") qtyInput.value = "1";
  } else {
    qtyLabel.textContent = "委託股數（零股 1~999）";
    qtyInput.setAttribute("max", "999");
    if (prevMode !== "odd" || Number(qtyInput.value) > 999) qtyInput.value = "100";
  }
  updateOrderRiskPreview();
}

function getOrderActualShares() {
  const lotMode = document.getElementById("order-lot-mode")?.value || "odd";
  const rawQty = Math.floor(Number(document.getElementById("order-qty").value));
  if (!Number.isFinite(rawQty) || rawQty <= 0) return { lotMode, rawQty: 0, shares: 0 };
  return {
    lotMode,
    rawQty,
    shares: lotMode === "lot" ? rawQty * 1000 : rawQty,
  };
}

function findCurrentSymbolMarketPrice() {
  const sym = document.getElementById("order-symbol").value;
  const catKey = document.getElementById("order-category").value;
  let price = null;
  let stockMeta = null;
  if (catKey && catKey !== "__watchlist__") {
    const foundCls = state.orderClassQuotes.find((q) => q.symbol === sym);
    if (foundCls) price = Number(foundCls.price);
  }
  const foundWatch = state.stocks.find((s) => s.symbol === sym);
  if (foundWatch) {
    stockMeta = foundWatch;
    if (price === null) price = Number(foundWatch.latest_close);
  }
  return { price, stockMeta };
}

function syncReadonlyMarketPriceOnly() {
  const { price } = findCurrentSymbolMarketPrice();
  if (price !== null && price > 0) {
    document.getElementById("order-price").value = price;
  }
  updateOrderRiskPreview();
}

function prefillPriceForSelected() {
  const { price, stockMeta } = findCurrentSymbolMarketPrice();
  if (price !== null && price > 0) {
    document.getElementById("order-price").value = price;
    const slVal = stockMeta && isFiniteNum(stockMeta.suggested_stop_loss) && Number(stockMeta.suggested_stop_loss) > 0
      ? Number(stockMeta.suggested_stop_loss)
      : price * 0.95;
    const tpVal = stockMeta && isFiniteNum(stockMeta.suggested_take_profit) && Number(stockMeta.suggested_take_profit) > 0
      ? Number(stockMeta.suggested_take_profit)
      : price * 1.1;
    document.getElementById("order-sl").value = slVal.toFixed(2);
    document.getElementById("order-tp").value = tpVal.toFixed(2);
  }
  updateOrderRiskPreview();
}

function prefillOrder(stock) {
  document.getElementById("order-group").value = "__watchlist__";
  populateOrderCategories("__watchlist__");
  document.getElementById("order-symbol").value = stock.symbol;
  setOrderSide(stock.action === "SELL" ? "SELL" : "BUY");
  prefillPriceForSelected();
  if (isFiniteNum(stock.latest_close) && Number(stock.latest_close) > 0) {
    const price = Number(stock.latest_close);
    document.getElementById("order-price").value = price;
    document.getElementById("order-sl").value = (
      isFiniteNum(stock.suggested_stop_loss) && Number(stock.suggested_stop_loss) > 0
        ? Number(stock.suggested_stop_loss)
        : price * 0.95
    ).toFixed(2);
    document.getElementById("order-tp").value = (
      isFiniteNum(stock.suggested_take_profit) && Number(stock.suggested_take_profit) > 0
        ? Number(stock.suggested_take_profit)
        : price * 1.1
    ).toFixed(2);
  }
  updateOrderRiskPreview();
  switchTab("tab-trade");
  switchTradeSubtab("subtab-order");
}

function updateOrderRiskPreview() {
  const box = document.getElementById("order-risk-preview");
  if (!box) return;

  const side = document.getElementById("order-side").value || "BUY";
  const symbol = document.getElementById("order-symbol").value || "";
  const { lotMode, rawQty, shares } = getOrderActualShares();
  const price = Number(document.getElementById("order-price").value);
  const slRaw = document.getElementById("order-sl").value.trim();
  const tpRaw = document.getElementById("order-tp").value.trim();
  const sl = slRaw !== "" ? Number(slRaw) : null;
  const tp = tpRaw !== "" ? Number(tpRaw) : null;

  const qtyHint = document.getElementById("order-qty-hint");
  if (qtyHint) {
    if (shares <= 0) qtyHint.textContent = "請輸入大於 0 的整數";
    else if (lotMode === "lot") qtyHint.textContent = `換算：${fmtMoney(shares)} 股（${rawQty} 張）`;
    else qtyHint.textContent = `零股實際股數：${fmtMoney(shares)} 股`;
  }

  const oddOverflow = lotMode === "odd" && rawQty > 999;
  const validOrder = shares > 0 && !oddOverflow && Number.isFinite(price) && price > 0;
  const costs = validOrder ? calcTwCosts(symbol, side, shares, price) : null;
  const orderValue = costs ? costs.notional : 0;
  const totalEquity = state.portfolio && isFiniteNum(state.portfolio.total_equity)
    ? Number(state.portfolio.total_equity)
    : 0;
  const cashBalance = state.portfolio && isFiniteNum(state.portfolio.cash_balance)
    ? Number(state.portfolio.cash_balance)
    : null;
  const allocPct = totalEquity > 0 && validOrder ? (orderValue / totalEquity) * 100 : null;
  const { feeDiscount } = getAccountFeeConfig();
  const taxRateLabel = isEtfSymbol(symbol) ? "ETF 0.1%" : "個股 0.3%";

  let existingValue = 0;
  if (state.portfolio && Array.isArray(state.portfolio.positions) && symbol) {
    const pos = state.portfolio.positions.find((p) => p.symbol === symbol);
    if (pos && isFiniteNum(pos.quantity) && isFiniteNum(pos.current_price)) {
      existingValue = Number(pos.quantity) * Number(pos.current_price);
    }
  }
  const combinedPct = totalEquity > 0 && validOrder ? ((existingValue + orderValue) / totalEquity) * 100 : null;

  const notes = [];
  let stateClass = "";

  if (!validOrder) {
    box.className = "risk-preview";
    box.replaceChildren(
      el("div", { class: "risk-preview-head" }, [
        el("span", { text: "下單前即時風險與費稅試算" }),
        helpTipBtn("tw_trade_costs", "了解手續費、證交稅與單標上限"),
      ]),
      el("p", {
        class: `risk-note ${oddOverflow ? "risk-note-warn" : "risk-note-ok"}`,
        text: oddOverflow
          ? "零股模式限輸入 1～999 股，若要買 1,000 股以上請切換為「整張」。"
          : "請選擇標的並輸入有效數量，系統會即時試算費稅、佔比與含費稅最大虧損。",
      }),
    );
    return;
  }

  let lossDisplay = "--";
  let lossSubCls = "";
  let feeTaxSummary = "";

  if (side === "BUY") {
    const estSellAtNow = calcTwCosts(symbol, "SELL", shares, price);
    feeTaxSummary = `買手續費 ${fmtMoney(costs.fee)} 元（${formatDiscountZh(feeDiscount)}）｜ 賣出預估稅 ${fmtMoney(estSellAtNow.tax)} 元（${taxRateLabel}）`;

    const overSingle = allocPct !== null && allocPct > 20;
    const overCombined = !overSingle && existingValue > 0 && combinedPct !== null && combinedPct > 20;
    if (overSingle) {
      stateClass = "risk-state-danger";
      notes.push({
        cls: "risk-note-danger",
        text: "超過單標 20% 安全線，送單時會被風控攔截",
      });
    } else if (overCombined) {
      stateClass = "risk-state-danger";
      notes.push({
        cls: "risk-note-danger",
        text: `加上既有持倉後達 ${combinedPct.toFixed(1)}%，超過單標 20% 安全線，送單時會被風控攔截`,
      });
    }

    const totalCashNeeded = orderValue + costs.fee;
    if (cashBalance !== null && totalCashNeeded > cashBalance) {
      stateClass = "risk-state-danger";
      notes.push({
        cls: "risk-note-danger",
        text: `委託金額加手續費（${fmtMoney(totalCashNeeded)} 元）超過可用現金（${fmtMoney(cashBalance)} 元）`,
      });
    }

    if (sl === null || !Number.isFinite(sl) || sl <= 0) {
      const rt = estimateRoundtripLoss(symbol, shares, price, null);
      lossDisplay = `-${fmtMoney(rt.netMaxLoss)} 元（未設停損）`;
      lossSubCls = "risk-note-warn";
      if (!stateClass) stateClass = "risk-state-warn";
      notes.push({
        cls: "risk-note-warn",
        text: `尚未設定停損價，建議至少設在買價 -5%（約 ${(price * 0.95).toFixed(2)} 元）`,
      });
    } else if (sl >= price) {
      lossDisplay = "設定無效";
      lossSubCls = "risk-note-warn";
      if (!stateClass) stateClass = "risk-state-warn";
      notes.push({
        cls: "risk-note-warn",
        text: `停損價需低於最新市價（${fmtMoney(price)} 元）才能發揮止損保護`,
      });
    } else {
      const rt = estimateRoundtripLoss(symbol, shares, price, sl);
      const slDistPct = ((price - sl) / price) * 100;
      lossDisplay = `-${fmtMoney(rt.netMaxLoss)} 元（含費稅）`;
      notes.push({
        cls: "risk-note-ok",
        text: `停損價差 -${fmtMoney(rt.priceLoss)} 元（-${slDistPct.toFixed(1)}%）＋ 買賣預估費稅 ${fmtMoney(rt.buyFee + rt.estSellFee + rt.estSellTax)} 元`,
      });
      if (slDistPct > 15) {
        if (!stateClass) stateClass = "risk-state-warn";
        notes.push({
          cls: "risk-note-warn",
          text: `停損距離達 ${slDistPct.toFixed(1)}%（超過 15%），空間偏寬恐失去風險保護意義`,
        });
      }
      if (tp !== null && Number.isFinite(tp) && tp > price) {
        const sellAtTp = calcTwCosts(symbol, "SELL", shares, tp);
        const netGain = (tp - price) * shares - costs.fee - sellAtTp.fee - sellAtTp.tax;
        const rr = rt.netMaxLoss > 0 ? netGain / rt.netMaxLoss : 0;
        notes.push({
          cls: "risk-note-ok",
          text: `若達停利預估淨賺 ${netGain >= 0 ? "+" : ""}${fmtMoney(netGain)} 元（含費稅賺賠比 ${rr.toFixed(1)} : 1）`,
        });
      }
    }

    if (!notes.length) {
      notes.push({
        cls: "risk-note-ok",
        text: "單標配置在 20% 安全線內且已設停損，可點擊下方按鈕進行風控預覽。",
      });
    }
  } else {
    feeTaxSummary = `賣手續費 ${fmtMoney(costs.fee)} 元（${formatDiscountZh(feeDiscount)}）｜ 證交稅 ${fmtMoney(costs.tax)} 元（${taxRateLabel}）`;
    lossDisplay = `實拿 ${fmtMoney(costs.netCashDelta)} 元`;
    notes.push({
      cls: "risk-note-ok",
      text: "賣出將減少持倉並扣除手續費與證交稅後入帳現金（不受 20% 上限與冷靜鎖限制）。",
    });
  }

  const barFill = el("div", {
    class: `risk-bar-fill${side === "BUY" && ((allocPct !== null && allocPct > 20) || (combinedPct !== null && combinedPct > 20)) ? " over-limit" : ""}`,
  });
  const barPct = allocPct !== null ? Math.min(100, (allocPct / 25) * 100) : 0;
  barFill.style.width = `${barPct.toFixed(1)}%`;

  box.className = `risk-preview${stateClass ? ` ${stateClass}` : ""}`;
  box.replaceChildren(
    el("div", { class: "risk-preview-head" }, [
      el("span", { text: "下單前即時風險與費稅試算" }),
      helpTipBtn("tw_trade_costs", "了解台股費稅與單標上限"),
    ]),
    el("div", { class: "risk-preview-grid" }, [
      el("div", { class: "risk-metric" }, [
        el("span", { text: "委託金額 / 佔總資產" }),
        el("strong", {
          class: `mono${side === "BUY" && allocPct !== null && allocPct > 20 ? " pos" : ""}`,
          text: allocPct !== null
            ? `${fmtMoney(orderValue)} 元 (${allocPct.toFixed(1)}%)`
            : `${fmtMoney(orderValue)} 元`,
        }),
      ]),
      el("div", { class: "risk-metric" }, [
        el("span", { text: side === "BUY" ? "含費稅最大可能虧損" : "扣除費稅預估實拿" }),
        el("strong", { class: `mono ${lossSubCls}`, text: lossDisplay }),
      ]),
    ]),
    el("div", { class: "field-hint mono", text: feeTaxSummary }),
    side === "BUY" && allocPct !== null ? el("div", { class: "risk-bar-track" }, [barFill]) : null,
    el(
      "div",
      { class: "risk-notes" },
      notes.map((n) => el("p", { class: `risk-note ${n.cls}`, text: n.text })),
    ),
  );
}

async function removeWatchlistSymbol(symbol) {
  const fb = document.getElementById("watchlist-feedback");
  const res = await api(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" });
  if (res.ok) {
    fb.textContent = `已從核心追蹤移除 ${symbol}。`;
    if (Number(state.accountId) !== 1) {
      await loadOverview();
    } else {
      renderOverview(res.data);
    }
    await loadRealityCheck();
  } else {
    fb.textContent = res.data.error || "移除失敗";
  }
}

function renderPortfolioTables(portfolio) {
  const posBody = document.getElementById("positions-body");
  if (!portfolio.positions.length) {
    posBody.replaceChildren(
      el("tr", {}, [el("td", { colspan: "5", class: "muted-text", text: "目前尚無模擬持倉，可於左側試著買進第一筆。" })]),
    );
  } else {
    posBody.replaceChildren(
      ...portfolio.positions.map((p) => {
        const qtyNum = Number(p.quantity || 0);
        const qtyText = qtyNum >= 1000 && qtyNum % 1000 === 0
          ? `${fmtMoney(qtyNum)} (${qtyNum / 1000}張)`
          : `${fmtMoney(qtyNum)}`;
        const netUnrealized = isFiniteNum(p.net_unrealized_pnl) ? Number(p.net_unrealized_pnl) : Number(p.unrealized_pnl || 0);
        const netPct = isFiniteNum(p.net_unrealized_pct) ? Number(p.net_unrealized_pct) : Number(p.unrealized_pct || 0);
        const splitText = typeof p.split_notice === "string"
          ? p.split_notice
          : (p.split_notice
              ? (p.split_notice.message || `除權提醒：${p.split_notice.ex_date || ""} (${p.split_notice.ratio_text || ""})`)
              : "");

        return el("tr", {}, [
          el("td", { class: "wrap-cell" }, [
            el("div", { text: `${p.name} (${p.symbol})` }),
            splitText ? el("span", { class: "pos-split-note", text: splitText }) : null,
          ]),
          el("td", { class: "num", text: qtyText }),
          el("td", { class: "num", text: `${fmtMoney(p.avg_cost)} / ${fmtMoney(p.current_price)}` }),
          el("td", {
            class: `num ${netUnrealized >= 0 ? "pos" : "neg"}`,
            text: `${netUnrealized >= 0 ? "+" : ""}${fmtMoney(netUnrealized)} (${netPct >= 0 ? "+" : ""}${netPct}%)`,
          }),
          el("td", { class: "num", text: `${p.stop_loss_price ?? "--"} / ${p.take_profit_price ?? "--"}` }),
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
        const orderId = o.order_id ?? o.id;

        return el("tr", {}, [
          el("td", { class: "mono", title: o.created_at, text: formatTaipeiShort(o.created_at) || o.created_at }),
          el("td", { class: "mono", text: o.symbol }),
          el("td", { text: `${o.side === "BUY" ? "買進" : "賣出"}` }),
          el("td", { class: "num", text: `${fmtMoney(o.quantity)} × ${fmtMoney(o.price)}` }),
          el("td", { class: "num", text: `${fmtMoney(feeVal)} / ${fmtMoney(taxVal)}` }),
          el("td", {
            class: `num ${hasRealized ? (rpnl >= 0 ? "pos" : "neg") : "muted-text"}`,
            text: hasRealized ? `${rpnl >= 0 ? "+" : ""}${fmtMoney(rpnl)} 元` : "--",
          }),
          el("td", { class: "wrap-cell" }, [
            el("div", {}, [
              el("span", { class: `tag tag-${o.status}`, text: o.status }),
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
            orderId
              ? el("button", {
                  type: "button",
                  class: "btn btn-ghost btn-sm",
                  text: "編輯筆記",
                  onclick: () => openJournalModal(o),
                })
              : el("span", { class: "muted-text", text: "--" }),
          ]),
        ]);
      }),
    );
  }
}

const JOB_LABELS = {
  fetch_pre_market: "盤前行情抓取",
  fetch_intraday: "盤中定時更新",
  fetch_post_market: "盤後完整抓取",
  run_strategy_analysis: "策略健康度評分",
  generate_daily_report: "產出小白日報",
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
          el("td", { class: "mono", text: l.started_at }),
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

function buildPerformanceChart(snapshots) {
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
  svg.setAttribute("aria-label", "我的含息總報酬與 0050.TW 同期報酬比較折線圖");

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
  bmPts.forEach(([x, y]) => {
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
  myPts.forEach(([x, y]) => {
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
    lbl.textContent = String(snapshots[idx].snapshot_date || "").slice(5) || "--";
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
        el("span", { text: "0050.TW 同期報酬" }),
        el("strong", {
          class: `mono ${bmRet !== null ? (bmRet > 0 ? "pos" : (bmRet < 0 ? "neg" : "")) : ""}`,
          text: bmRet !== null ? `${bmRet >= 0 ? "+" : ""}${bmRet.toFixed(2)}%` : "--",
        }),
      ]),
      el("div", { class: "perf-kpi-card" }, [
        el("span", { text: "相對大盤超額報酬" }),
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
  const splits = Array.isArray(d.split_notices) ? d.split_notices : [];
  if (splitBox) {
    if (splits.length) {
      splitBox.classList.remove("hidden");
      splitBox.replaceChildren(
        el("strong", { text: "近期持倉除權 / 股票分割提醒（本系統僅提醒不自動變動股數）" }),
        el(
          "ul",
          {},
          splits.map((sp) =>
            el("li", {
              text: typeof sp === "string"
                ? sp
                : (sp.message || `${sp.symbol} 於 ${sp.ex_date || "--"} 有除權／分割事件（比例 ${sp.ratio_text || sp.amount || "--"}），請留意參考價位調整。`),
            }),
          ),
        ),
      );
    } else {
      splitBox.classList.add("hidden");
      splitBox.replaceChildren();
    }
  }

  const divBody = document.getElementById("dividends-body");
  const dividends = Array.isArray(d.dividends) ? d.dividends : [];
  if (divBody) {
    if (!dividends.length) {
      divBody.replaceChildren(
        el("tr", {}, [
          el("td", {
            colspan: "6",
            class: "muted-text",
            text: "目前尚無入帳現金股利。若於除息日前持有配息標的，點擊上方「同步除權息與股利」將自動結算入帳。",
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
  const res = await api("/api/reality-check");
  if (!res.ok) return;
  const d = res.data;
  const summaryEl = document.getElementById("reality-summary");

  const extraChips = [];
  if (isFiniteNum(d.max_drawdown_pct)) {
    const mddVal = Math.abs(Number(d.max_drawdown_pct)).toFixed(2);
    extraChips.push(
      el("span", { class: "reality-chip" }, [
        el("span", { text: "歷史最大連續回檔" }),
        el("strong", { class: Number(mddVal) > 0 ? "neg" : "", text: `-${mddVal}%` }),
        helpTipBtn("max_drawdown", "了解歷史最大連續回檔與獲利因子"),
      ]),
    );
  }
  if (isFiniteNum(d.profit_factor)) {
    extraChips.push(
      el("span", { class: "reality-chip" }, [
        el("span", { text: "獲利因子（總賺÷總賠）" }),
        el("strong", { text: `${Number(d.profit_factor).toFixed(2)}x` }),
      ]),
    );
  } else if (d.profit_factor === null && Number(d.directional_signals || 0) > 0) {
    extraChips.push(
      el("span", { class: "reality-chip" }, [
        el("span", { text: "獲利因子" }),
        el("strong", { text: "尚無虧損樣本" }),
      ]),
    );
  }
  if (isFiniteNum(d.win_loss_ratio)) {
    extraChips.push(
      el("span", { class: "reality-chip" }, [
        el("span", { text: "平均賺賠比" }),
        el("strong", { text: `${Number(d.win_loss_ratio).toFixed(2)}` }),
      ]),
    );
  }

  summaryEl.replaceChildren(
    ...[
      el("strong", {
        class: "mono",
        text: `資料源 ${d.source} ｜ 方向命中率 ${d.accuracy_pct}%（${d.directional_signals} 筆訊號）｜ 平均報酬 ${d.avg_signal_return_pct >= 0 ? "+" : ""}${d.avg_signal_return_pct}% ｜ 平均 ${d.horizon_days} 日波動 ${d.mae_pct}%`,
      }),
      extraChips.length ? el("div", { class: "reality-metrics" }, extraChips) : null,
      el("p", { style: "margin: 8px 0 0;", text: d.calibration_hint }),
    ].filter(Boolean),
  );

  const body = document.getElementById("reality-body");
  if (!d.per_symbol.length) {
    body.replaceChildren(el("tr", {}, [el("td", { colspan: "4", class: "muted-text", text: "歷史資料筆數尚不足 25 筆，暫無法計算回測。" })]));
    return;
  }
  body.replaceChildren(
    ...d.per_symbol.map((r) =>
      el("tr", {}, [
        el("td", { text: `${r.name} (${r.symbol})` }),
        el("td", { class: "num", text: `${r.directional_signals}` }),
        el("td", { class: "num", text: r.accuracy_pct !== null ? `${r.accuracy_pct}%` : "無方向訊號" }),
        el("td", {
          class: `num ${(r.avg_signal_return_pct || 0) >= 0 ? "pos" : "neg"}`,
          text: r.avg_signal_return_pct !== null ? `${r.avg_signal_return_pct >= 0 ? "+" : ""}${r.avg_signal_return_pct}%` : "--",
        }),
      ]),
    ),
  );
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

function openConfirmModal(orderPayload, check) {
  state.pendingOrder = orderPayload;
  state.pendingCheck = check;
  const cb = check.cost_breakdown || {};
  const fillPrice = isFiniteNum(cb.market_price) ? Number(cb.market_price) : Number(orderPayload.price);
  const shares = isFiniteNum(orderPayload.quantity) ? Number(orderPayload.quantity) : 0;
  const notional = isFiniteNum(cb.notional) ? Number(cb.notional) : shares * fillPrice;
  const sideZh = orderPayload.side === "BUY" ? "買進" : "賣出";

  document.getElementById("modal-summary").textContent =
    `準備以最新市價 ${fmtMoney(fillPrice)} 元${sideZh} ${orderPayload.symbol} 共 ${fmtMoney(shares)} 股（委託總額 ${fmtMoney(notional)} 元）。`;
  document.getElementById("modal-max-loss").textContent = `${fmtMoney(check.max_loss_estimate)} 元`;

  const localCost = calcTwCosts(orderPayload.symbol, orderPayload.side, shares, fillPrice);
  const localRt = estimateRoundtripLoss(
    orderPayload.symbol,
    shares,
    fillPrice,
    isFiniteNum(orderPayload.stop_loss_price) ? Number(orderPayload.stop_loss_price) : null,
  );
  const fee = isFiniteNum(cb.fee) ? Number(cb.fee) : localCost.fee;
  const tax = isFiniteNum(cb.tax) ? Number(cb.tax) : localCost.tax;
  const estSellFee = isFiniteNum(cb.est_sell_fee) ? Number(cb.est_sell_fee) : localRt.estSellFee;
  const estSellTax = isFiniteNum(cb.est_sell_tax) ? Number(cb.est_sell_tax) : localRt.estSellTax;
  const netMaxLoss = isFiniteNum(cb.net_max_loss_estimate)
    ? Number(cb.net_max_loss_estimate)
    : (orderPayload.side === "BUY" ? localRt.netMaxLoss : fee + tax);

  const costBox = document.getElementById("modal-cost-breakdown");
  if (costBox) {
    costBox.replaceChildren(
      el("div", { class: "modal-cost-row" }, [
        el("span", { text: orderPayload.side === "BUY" ? "買進手續費" : "賣出手續費" }),
        el("strong", { class: "mono", text: `${fmtMoney(fee)} 元` }),
      ]),
      el("div", { class: "modal-cost-row" }, [
        el("span", { text: orderPayload.side === "SELL" ? "賣出證交稅" : "停損賣出預估費 / 稅" }),
        el("strong", {
          class: "mono",
          text: orderPayload.side === "SELL"
            ? `${fmtMoney(tax)} 元`
            : `${fmtMoney(estSellFee)} / ${fmtMoney(estSellTax)} 元`,
        }),
      ]),
      el("div", { class: "modal-cost-row", style: "grid-column: 1 / -1;" }, [
        el("span", { text: orderPayload.side === "BUY" ? "含費稅真實最大虧損估算" : "本次交易費稅合計" }),
        el("strong", { class: "mono pos", text: `${fmtMoney(netMaxLoss)} 元` }),
      ]),
    );
  }

  const list = document.getElementById("modal-reasons");
  list.replaceChildren(...(check.reasons || []).map((r) => el("li", { text: r })));

  renderMindsetChips("modal-mindset-chips", []);
  const noteInput = document.getElementById("modal-journal-note");
  if (noteInput) noteInput.value = "";

  document.getElementById("confirm-modal").classList.remove("hidden");
  document.getElementById("modal-confirm").focus();
}

function closeConfirmModal() {
  state.pendingOrder = null;
  state.pendingCheck = null;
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
  state.editingOrderId = order.order_id ?? order.id;
  const sideZh = order.side === "BUY" ? "買進" : "賣出";
  document.getElementById("journal-modal-meta").textContent =
    `單號 #${state.editingOrderId} · ${order.symbol} ${sideZh} ${fmtMoney(order.quantity)} 股 @ ${fmtMoney(order.price)} 元`;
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
  const box = document.getElementById("forecast-result");
  const minVal = Math.min(d.low_price, d.latest_close) * 0.99;
  const maxVal = Math.max(d.high_price, d.latest_close) * 1.01;
  const span = maxVal - minVal || 1;
  const pct = (v) => `${Math.max(0, Math.min(100, ((v - minVal) / span) * 100)).toFixed(1)}%`;

  const band = el("div", { class: "gauge-band" });
  band.style.left = pct(d.low_price);
  band.style.width = `${Math.max(4, ((d.high_price - d.low_price) / span) * 100).toFixed(1)}%`;

  const nowMark = el("div", { class: "gauge-marker gauge-marker-now", title: `現價 ${d.latest_close}` });
  nowMark.style.left = pct(d.latest_close);

  const expMark = el("div", { class: "gauge-marker gauge-marker-exp", title: `中位推估 ${d.expected_price}` });
  expMark.style.left = pct(d.expected_price);

  const riskCls = d.risk_level === "高" ? "tag-HEAVY_BUY" : (d.risk_level === "中" ? "tag-HOLD" : "tag-ADD");

  box.replaceChildren(
    el("div", { class: "panel-head", style: "margin-bottom: 0;" }, [
      el("strong", { text: `${d.name} (${d.symbol}) · 現價 ${fmtMoney(d.latest_close)} 元` }),
      el("span", { class: `tag ${riskCls}`, text: `波動風險：${d.risk_level}` }),
    ]),
    el("div", { class: "gauge-wrap" }, [
      el("div", { class: "gauge-legend" }, [
        el("span", { class: "mono", text: `低標 ${fmtMoney(d.low_price)}` }),
        el("span", { class: "mono", text: `中位 ${fmtMoney(d.expected_price)}` }),
        el("span", { class: "mono", text: `高標 ${fmtMoney(d.high_price)}` }),
      ]),
      el("div", { class: "gauge-bar" }, [band, nowMark, expMark]),
      el("div", { class: "gauge-legend" }, [
        el("span", { text: "灰標：目前股價" }),
        el("span", { text: "藍標：情境預期中位" }),
      ]),
    ]),
    el("div", { class: "forecast-range" }, [
      el("div", {}, [el("span", { class: "muted-text", text: "保守低標" }), el("strong", { class: "mono", text: `${fmtMoney(d.low_price)} 元` })]),
      el("div", {}, [el("span", { class: "muted-text", text: "中位推估" }), el("strong", { class: "mono", text: `${fmtMoney(d.expected_price)} (${d.expected_return_pct >= 0 ? "+" : ""}${d.expected_return_pct}%)` })]),
      el("div", {}, [el("span", { class: "muted-text", text: "樂觀高標" }), el("strong", { class: "mono", text: `${fmtMoney(d.high_price)} 元` })]),
    ]),
    el("p", { class: "rationale-box", style: "margin-bottom: 0;", text: d.plain_explanation }),
  );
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
        renderAiDailyBrief();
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

  document.getElementById("order-group").addEventListener("change", () => populateOrderCategories());
  document.getElementById("order-category").addEventListener("change", () => loadOrderSymbolsForCategory());
  document.getElementById("order-symbol").addEventListener("change", prefillPriceForSelected);
  document.getElementById("side-buy-btn").addEventListener("click", () => setOrderSide("BUY"));
  document.getElementById("side-sell-btn").addEventListener("click", () => setOrderSide("SELL"));
  document.getElementById("lot-mode-lot").addEventListener("click", () => setLotMode("lot"));
  document.getElementById("lot-mode-odd").addEventListener("click", () => setLotMode("odd"));
  ["order-qty", "order-price", "order-sl", "order-tp"].forEach((id) => {
    const input = document.getElementById(id);
    if (input) {
      input.addEventListener("input", updateOrderRiskPreview);
      input.addEventListener("change", updateOrderRiskPreview);
    }
  });
  updateOrderRiskPreview();

  const wlInput = document.getElementById("watchlist-input");
  wlInput.addEventListener("input", () => {
    clearTimeout(state.searchTimer);
    const q = wlInput.value.trim();
    if (!q) return;
    state.searchTimer = setTimeout(async () => {
      const res = await api(`/api/stocks/search?q=${encodeURIComponent(q)}`);
      if (!res.ok) return;
      document.getElementById("watchlist-suggestions").replaceChildren(
        ...(res.data.items || []).map((item) =>
          el("option", { value: `${item.symbol} - ${item.symbol_name}` }),
        ),
      );
    }, 180);
  });

  document.getElementById("watchlist-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("watchlist-feedback");
    const raw = wlInput.value.trim();
    if (!raw) return;
    fb.textContent = "正在抓取並驗證報價...";
    const res = await api("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({ symbol: raw }),
    });
    if (res.ok) {
      wlInput.value = "";
      fb.textContent = "已新增至核心追蹤清單！";
      const stocks = res.data.stocks || [];
      if (stocks.length) state.selectedSymbol = stocks[stocks.length - 1].symbol;
      if (Number(state.accountId) !== 1) {
        await loadOverview();
      } else {
        renderOverview(res.data);
      }
      await loadRealityCheck();
    } else {
      fb.textContent = res.data.error || "新增失敗";
    }
  });

  document.getElementById("source-select").addEventListener("change", async (e) => {
    const res = await api("/api/source", {
      method: "POST",
      body: JSON.stringify({ source: e.target.value }),
    });
    if (res.ok) {
      if (Number(state.accountId) !== 1) {
        await loadOverview();
      } else {
        renderOverview(res.data);
      }
      await Promise.all([loadRealityCheck(), loadPerformance()]);
    } else {
      const notice = document.getElementById("source-notice-banner");
      notice.textContent = res.data.error || "切換資料源失敗";
      notice.classList.remove("hidden");
      await loadOverview();
    }
  });

  document.getElementById("btn-refresh-market").addEventListener("click", async () => {
    state.liveRefreshing = true;
    renderLiveSyncStatus();
    try {
      await api("/api/schedules/fetch_post_market/run", { method: "POST" });
      await Promise.all([loadOverview(), loadSchedules(), loadRealityCheck()]);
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
    const { lotMode, rawQty, shares } = getOrderActualShares();
    if (shares <= 0 || (lotMode === "odd" && rawQty > 999)) {
      fb.textContent = lotMode === "odd" ? "零股請輸入 1～999 股。" : "請輸入至少 1 張以上。";
      return;
    }
    const payload = {
      account_id: state.accountId,
      symbol: document.getElementById("order-symbol").value,
      side: document.getElementById("order-side").value,
      lot_mode: lotMode,
      ...(lotMode === "lot" ? { lots: rawQty } : {}),
      quantity: shares,
      price: Number(document.getElementById("order-price").value),
      stop_loss_price: document.getElementById("order-sl").value || null,
      take_profit_price: document.getElementById("order-tp").value || null,
    };

    const res = await api("/api/orders/preview", { method: "POST", body: JSON.stringify(payload) });
    if (!res.ok) {
      fb.textContent = `輸入格式錯誤：${res.data.error}`;
      return;
    }
    if (res.data.requires_confirmation) {
      fb.textContent = "";
      openConfirmModal(payload, res.data);
    } else {
      fb.textContent = `風控攔截：${(res.data.reasons || []).join("；")}`;
      await loadOverview();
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
      const ord = res.data.order || {};
      const feePart = isFiniteNum(ord.fee) ? `，手續費 ${fmtMoney(ord.fee)} 元` : "";
      const taxPart = isFiniteNum(ord.tax) && Number(ord.tax) > 0 ? `、證交稅 ${fmtMoney(ord.tax)} 元` : "";
      fb.textContent = `模擬下單成功（單號 #${ord.order_id}，市價 ${fmtMoney(ord.price)} 元${feePart}${taxPart}）！`;
    } else {
      const reasons = res.data.check?.reasons?.join("；") || res.data.error || "下單未通過";
      fb.textContent = `無法下單：${reasons}`;
    }
    await Promise.all([loadOverview(), loadPerformance()]);
  });

  document.getElementById("btn-check-triggers").addEventListener("click", async () => {
    const fb = document.getElementById("order-feedback");
    const res = await api("/api/positions/check-triggers", {
      method: "POST",
      body: JSON.stringify({ account_id: state.accountId }),
    });
    if (res.ok) {
      fb.textContent = res.data.triggered.length
        ? `已自動觸發 ${res.data.triggered.length} 筆停損/停利單！`
        : "目前持倉尚未觸及停損或停利價格。";
      await Promise.all([loadOverview(), loadPerformance()]);
    }
  });

  const mktInput = document.getElementById("forecast-mkt");
  const volInput = document.getElementById("forecast-vol");
  mktInput.addEventListener("input", () => {
    document.getElementById("val-mkt").textContent = `${Number(mktInput.value) >= 0 ? "+" : ""}${Number(mktInput.value).toFixed(1)}%`;
  });
  volInput.addEventListener("input", () => {
    document.getElementById("val-vol").textContent = `${Number(volInput.value).toFixed(1)} 倍`;
  });

  document.getElementById("forecast-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await api("/api/forecast/simulate", {
      method: "POST",
      body: JSON.stringify({
        symbol: document.getElementById("forecast-symbol").value,
        market_change_pct: Number(mktInput.value),
        volume_multiplier: Number(volInput.value),
        news_sentiment: document.getElementById("forecast-news").value,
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
  if (!state.classGroup && !q) {
    state.allClasses = d.categories || [];
    populateOrderCategories();
  }
  const totalCats = Object.values(d.group_counts).reduce((a, b) => a + b, 0);
  document.getElementById("classes-summary").textContent = d.categories.length
    ? `共 ${totalCats} 個分類 · 收錄 ${d.unique_symbols} 檔不重複台股（${d.total_quote_rows} 筆）· 更新：${d.last_updated_at || "--"}`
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

  const { category, quotes } = res.data;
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
            onclick: async () => {
              document.getElementById("order-group").value = category.group_type || "";
              populateOrderCategories(category.category_key);
              await loadOrderSymbolsForCategory(item.symbol);
              setOrderSide("BUY");
              switchTab("tab-trade");
              switchTradeSubtab("subtab-order");
            },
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
        : `同步完成：共 ${s.synced_categories} 類別、${s.total_quote_rows} 筆報價（${s.last_finished_at || ""}）`;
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
  ["live-sync-status", "latest-quote-pill"].forEach((id) => {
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
    const tasks = [loadOverview(), loadSchedules(), loadRealityCheck()];
    if (document.getElementById("tab-trade").classList.contains("active")) {
      tasks.push(loadPerformance());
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
  await Promise.all([loadOverview(), loadAiStatus(), loadPerformance(), loadSchedules(), loadRealityCheck(), loadClasses(), pollLiveStatus()]);
  setInterval(renderLiveSyncStatus, 1000);
  setInterval(pollLiveStatus, 5000);
});
