"""問股伴：新手常問的問題，由程式用電腦裡的資料直接回答，不用 AI，也不上網查新聞。

每個數字都算得出來源和日期；查不到就說查不到。「能不能買」只轉述「看股票」第 5 步的結論，這裡不另外下判斷。
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from datetime import date, timedelta
from typing import Any, Callable

from stockmate import coach
from stockmate.coach import fact, rise, when
from stockmate.engine import ETF
from stockmate.forecast import past_moves, worst_drop
from stockmate.market import INDEX, is_etf
from stockmate.rules import AVOID, ENTER, Series, money, sma

HIGH_DIVIDEND = "0056.TW"
FACTS = 5  # 一次最多幾項，再多新手看不完
PERIODS = ((5, "最近一週"), (20, "最近一個月"), (60, "最近三個月"), (250, "最近一年"))  # 交易日，和「看股票」頁一樣
KD_DAYS = 30  # KD 從 50 開始算，前面幾天會被這個起點影響，天數夠了才給
UNTESTED = "股伴沒有檢驗過這些指標能不能猜中之後的漲跌，所以它們不是買進或賣出的訊號。"

# ------------------------------------------------------------ 聽懂問題

ALIAS = {"台積": "2330.TW", "TSMC": "2330.TW", "護國神山": "2330.TW", "中華電信": "2412.TW", "台灣50": ETF, "台灣50正2": "00631L.TW", "0050正2": "00631L.TW", "0050正二": "00631L.TW",
         "台灣50反1": "00632R.TW", "0050反1": "00632R.TW", "0050反一": "00632R.TW", "大盤": INDEX, "加權指數": INDEX, "台股": INDEX,
         "正2": "00631L.TW", "正二": "00631L.TW", "反1": "00632R.TW", "反一": "00632R.TW"}  # 只說「正2」的人，也要聽到新手不要買
# 公司名稱剛好也是平常說話的字（「成交大量」「0050和大盤」），後面接著股價、股票這些字才當成公司
COMMON_WORDS = set("""幸福 大成 統一 大量 數字 世界 全國 全台 有益 安心 信義 遠見 巨大 大同 三星 中華 冠軍 無敵 創意 全新 上品 王座 強新 國產 國建 地球 進階 大田 正道 太子
    好德 時報 先益 中天 互動 光明 合一 正文 大山 建國 台南 大中 海灣 華夏 關中 宏觀 精確 典範 冠好 能率 得力 直得 新產 新建 三商 恆大 合機 新興 至上 樂意 全家 大將 安國 光環 美時 利機 長盛 聯合
    和大 和益 和成 和勤 和桐 可成 力成 是方 達能 信立 強茂 年興 如興 日友 立端 正新 大江 大立 加高 南港 東元 中工 中視 第一 惠普 天品 天良 順發 順達 大洋 東洋 台名 新保 科定 益安 安可 上奇 大宇 新鼎 三竹 綠電 雙喜 農林 生達 致新""".split())
STOCK_WORD = r"\s*(股價|股票|這檔|這支|這家|的股價|的股票|能買|可以買|還能買|還可以買|現在多少)"
CODE = re.compile(r"(?<![\d.])(\d{4,6}(?:[A-Z](?![A-Z]))?)(?:\.?(TWO|TW))?(?!\d|\s*(?:元|塊|張|點|萬|億|年|天|日|%|股(?![價票市利息])))")
PAID = re.compile(r"(買在|賣在|成本|均價|買進價|價位|跌到|漲到)\s*(是|約|大概)?\s*$")  # 後面的四位數是價錢，不是代號
NO_NEWS = r"川普|拜登|選舉|總統|政治|政策|兩岸|戰爭|關稅|新聞|消息|(?<!股)利多|利空|聯準會|升息|降息|通膨|匯率|為什麼.*(漲|跌)|(漲|跌).*(為什麼|原因)"
WEIGHTS = r"占比|佔比|權重|比重|成分|持股|(占|佔).*(多少|幾|比)|裡面有(什麼|哪些)"
ABROAD = r"美股|那斯達克|NASDAQ|道瓊|標普|S&P|費半|輝達|NVIDIA|特斯拉|蘋果|ADR|比特幣|日股|韓股"
WANT = r"買|追|投資|進場|存|好嗎|如何"
RULES = [(name, re.compile(pattern)) for name, pattern in (  # 從上往下，第一個對到的就是。股票的名稱會先拿掉，不會混進來
    # 會讓人欠債、被騙的先攔，不能只看到「可以買」就去回答能不能買
    ("scam", r"老師|群組|(?<![A-Z])LINE(?![A-Z])|內線|帶單|投顧|匯款|朋友.*(說|叫|推薦|報)"),
    ("borrow", r"^(?!.*(還清|還完|沒有?(貸款|房貸|學貸|車貸|卡債|借錢))).*(借錢|借款|借來|跟.*借|貸款|增貸|房貸|信貸|學貸|車貸|卡債|信用卡|預借)"),
    ("margin", r"融資|融券|當沖|槓桿|期貨|選擇權|權證"),
    ("living", r"(用|拿|把).*(生活費|房租|學費|急用|預備金)|沒有?錢"),
    ("all_in", r"ALL\s*-?\s*IN|梭哈|歐印|全押|身家|(全部|所有)的?(錢|存款|積蓄|薪水)|(錢|存款|積蓄|薪水)(全部|都|全)(拿|買|投|放)"),
    ("guarantee", r"穩賺|包賺|保證(?!金)|一定(會|能|可以)?(賺|漲)|不會賠"),
    ("term", r"(零股|定期定額|手續費|證交稅|配息|股利|股息|殖利率|本益比|EPS).*(是什麼|是啥|是甚麼|什麼意思|意思)|(什麼是|何謂|啥是)\s*(零股|定期定額|手續費|證交稅|配息|股利|股息|殖利率|本益比|EPS)|手續費.*(多少|幾|貴)"),
    ("hours", r"(幾點|什麼時候|何時).*(開盤|收盤)|(開盤|收盤).*(幾點|時間)|(今天|明天|後天|週.|星期.|禮拜.).*開盤嗎"),
    ("sector", rf"(AI|航運|生技|金融|半導體|電子|鋼鐵|營建|觀光|軍工|綠能|重電|記憶體|塑化|傳產|ETF以外)(股|類股|概念股|族群|產業|板塊)?[^,，。]*({WANT})"),
    ("high_yield", r"高股息|高配息"),
    ("gain", r"(可以|能|會|可能)賺(多少|幾)|怎麼賺錢"),
    ("budget", r"(每個?月|一個月)[^,，。]*(存|投|買)[^,，。]*(千|萬|百|元|塊)|我有[^,，。]*(萬|千|元|塊)[^,，。]*(怎麼|該)"),
    ("no_data", f"{NO_NEWS}|{WEIGHTS}|{ABROAD}"),
    ("signals", r"技術(分析|面|指標|線)|指標|RSI|KD|MACD|均線|平均線|月線|季線|黃金交叉|死亡交叉|訊號|超買|超賣"),
    ("hot", r"最熱|熱門|夯|漲停|(大漲|大跌|漲最多|跌最多|最強|最弱)的?(股票|公司)|(產業|類股|族群|行業|板塊).*(熱|強|弱|漲|跌|好|紅)|(熱|強|弱|漲|跌|好|紅).*(產業|類股|族群|行業|板塊)"),
    ("stop_loss", r"停損|設損|(什麼時候|何時|多少|幾元)(該|要|可以|能|再|才)*賣"),
    ("how", r"(怎麼|如何|怎樣)(買|下單|開戶)|開戶|券商|下單|零股|手續費|定期定額"),
    ("buy_price", r"低點|高點|抄底|目標價|合理價|便宜價|進場點|買點|貴不貴|太貴|(什麼|哪個|哪一個|多少|幾)(價位?|價錢|錢|元|塊)?(時候|以下)?(才|再|可以|能|該)*(買|進場)|(什麼時候|何時)(可以|能|該|再)*(買|進場)|買在(哪|什麼|多少)|跌到(多少|哪|什麼)"),
    ("etf_what", r"(什麼是|何謂|啥是|認識)\s*ETF|ETF\s*(是什麼|是啥|是甚麼|什麼意思|意思)|ETF.*(股票|個股).*(差|不同|區別|分別)|(股票|個股).*ETF.*(差|不同|區別|分別)|^\s*ETF\s*[?？]?$"),
    ("pick", r"推薦|明牌|買(什麼|哪)|(哪|那)(一)?(檔|支|個).*(買|會漲|賺)"),
    ("compare", r"比較\s*($|[\s?？,，和跟與])|^\s*(幫我)?比較|差在哪|差別|有什麼不同|哪(一)?(個|檔|支)(比較)?好|\bVS\b|(和|跟|與).*比"),
    ("dropped", r"套牢|被套|(跌|賠|虧).*(怕|慌|睡不著|緊張|受不了)|好(可)?怕|(跌|賠|虧).*(怎麼辦|該怎麼|怎麼做|要賣|該賣|會怕)|(賠|虧)(錢)?了|該賣|要不要賣|攤平"),
    ("risk", r"會倒|不會倒|倒閉|風險|危險|安全嗎|最慘|最壞|最多.*(賠|跌)|會賠|擔心|小心|注意(什麼|哪些)|缺點"),
    ("can_buy", r"(能|可以|可不可以|該|要|適合|值得|想|現在|再).*(買|投資|進場)|買.*(嗎|好不好|多少)|(值得|可以|能).*存|(進場|投資).*嗎|分析|建議|看法"),
    ("future", r"明天|下週|下星期|下個月|以後|未來|預測|還?會不?會?.*(漲|跌)"),
    ("numbers", r"配息|股利|股息|殖利率|本益比|EPS|營收|財報|獲利|賺錢"),
    ("what", r"是什麼|是啥|做什麼|介紹|哪一行"),
    ("price", r"多少錢|股價|價格|價錢|現價|報價|幾元|幾塊|收盤|開盤|漲|跌|走勢|成交量"),
    ("how_is", r"多少|表現|今天|現在|最近|怎麼?樣|如何|近況|幾點"),
)]
ABOUT_STOCK = ("price", "signals", "can_buy", "buy_price", "risk", "compare")
INTENTS = (*ABOUT_STOCK, "hot", "etf_what", "stop_loss", "dropped", "no_data")
TALKS = {  # 不看是哪一檔、也不看計畫，答案都一樣的：標題、第一句
    "scam": ("別人叫你買", "不要跟。說一定賺錢、叫你加群組或匯款的，多半是詐騙。遇到了先打 165 反詐騙專線問。"),
    "borrow": ("借錢買股票", "不適合買：不要借錢買股票。股票跌了，借的錢和利息還是要還，0050 過去也曾經從最高點跌掉三成以上。先還清利息高的債，再存 6 個月的生活費，剩下很久用不到的錢才考慮。"),
    "margin": ("融資、當沖這類做法", "新手不要碰。融資是跟證券公司借錢買股票，當沖是同一天買進又賣出，槓桿、期貨和權證會把漲跌放大。這些都可能很快賠掉很多錢，有的還會賠超過你拿出來的錢。"),
    "living": ("用生活要用的錢買", "不適合買：馬上要用的錢不要拿來買股票。股票隨時可能大跌，急著用錢時就得賠錢賣。先存 6 個月的生活費，剩下三年內用不到的錢才考慮。"),
    "all_in": ("一次全押", "不適合這樣買：不要把錢一次全押。先留 6 個月的生活費，剩下的也分很多個月慢慢買，跌的時候才撐得住。"),
    "guarantee": ("有沒有一定賺的", "沒有。任何股票和 ETF 都可能賠錢，0050 過去也曾經從最高點跌掉三成以上。說一定賺錢的人，多半是詐騙。"),
    "hours": ("股市什麼時候開", "平常週一到週五開盤，早上 9 點到下午 1 點半。國定假日和颱風假會休市，畫面最上面會寫今天有沒有開。"),
    "sector": ("整個類股能不能買", "股伴不能判斷一整個類股能不能買。不要因為最近很熱就追，熱門的時候買，常常買在很貴的時候。寫一家公司的名字，股伴可以直接說它現在適不適合買。"),
    "high_yield": ("高股息比較好嗎", "不一定比較好。發現金那天，股價會跟著扣掉差不多的錢，所以發得多不等於賺得多。要看把股利算進去以後，總共漲多少。"),
    "gain": ("可以賺多少", "沒有人能說會賺多少，也可能賠錢。0050 過去長期是漲的，但也曾經從最高點跌掉三成以上，以前漲很多不代表以後也會。"),
    "budget": ("這些錢該怎麼用", "先到「我的計畫」回答 5 個問題，股伴會照你的存款和收入，算出該先存錢，還是每個月可以買多少。"),
}
TERMS = (("零股", "零股就是不用一次買一張（1,000 股），可以只買 1 股。錢不多的新手，用零股買就好。"),
         ("定期定額", "定期定額就是每個月用固定的金額買，不用猜什麼時候便宜。貴的時候買到比較少，便宜的時候買到比較多。"),
         ("手續費|證交稅", "買和賣都要付手續費，最多是成交金額的 0.1425%，很多證券公司有打折，但可能有最低收費。賣的時候還要付稅：股票 0.3%，0050 這類 ETF 0.1%。"),
         ("殖利率", "殖利率就是一年發的現金，占股價的百分之幾。數字高不一定好，也可能是因為股價跌了很多。"),
         ("配息|股利|股息", "配息就是公司或 ETF 把錢發給你。發的那天，股價會跟著扣掉差不多的錢，所以不是多賺的。"),
         ("本益比", "本益比就是股價是公司每股一年賺的錢的幾倍。數字越高，代表大家付的價錢越貴，但不代表一定會跌。"),
         ("EPS", "EPS 就是公司每一股賺了多少錢。數字越高，代表每股賺得越多，要和同一家公司的過去比。"))


FILLER = r"\W|今天|昨天|現在|最近|目前|如何|怎麼?樣|近況|表現|多少|這一?[檔支家]|股票|公司|到底|情況|狀況|幫我|看看|一下|幾點|請問|[它股的了嗎呢啊是看]"


def tidy(text: str) -> str:
    return unicodedata.normalize("NFKC", text).upper().replace("臺", "台")


def short_name(name: str) -> str:
    """公司名單上的「世芯-KY」「國巨*」，大家只會說世芯、國巨。"""
    return re.sub(r"-(KY|創)$|\*$", "", tidy(name)).strip()


def find_symbols(text: str, names: dict[str, dict[str, Any]]) -> tuple[list[str], str, list[str]]:
    """（提到的股票，照出現順序；拿掉股票名稱後的句子；查不到的代號）。名稱長的先認，「富邦金」才不會被別檔搶走。"""
    spans: list[tuple[int, int, str]] = []
    free = lambda a, b: all(b <= x or a >= y for x, y, _ in spans)
    words = {n: s for s, c in sorted(names.items(), key=lambda x: (len(x[0]), x[0]), reverse=True) if len(n := short_name(c["name"])) >= 2}
    for word, symbol in sorted((words | ALIAS).items(), key=lambda x: -len(x[0])):
        for m in re.finditer(re.escape(word) + (STOCK_WORD if word in COMMON_WORDS else ""), text) if word in text else ():
            if free(m.start(), m.start() + len(word)):
                spans.append((m.start(), m.start() + len(word), symbol))
    unknown = []
    several = re.search(r"和|跟|與|比|還是|、|,|VS", text)
    for m in CODE.finditer(text):
        year = spans and not several and re.fullmatch(r"20\d\d", m[1]) and not m[2] and not re.match(STOCK_WORD, text[m.end():])  # 「0050 在 2022 跌多少」
        if free(*m.span()) and not year and not PAID.search(text[:m.start()]):
            symbol = next((s for market in ([m[2]] if m[2] else ["TW", "TWO"]) if (s := f"{m[1]}.{market}") in names), None)
            if symbol:
                spans.append((*m.span(), symbol))
            elif not m[1].endswith("000") and (len(m[1]) == 4 or m[1].startswith("00")):  # 5000、12345 多半是在說金額
                unknown.append(m[1])
    spans.sort()
    for a, b, symbol in reversed(spans):
        text = f"{text[:a]} {text[b:]}"
    symbols = list(dict.fromkeys(s for *_, s in spans))
    if len(symbols) == 2 and INDEX in symbols and topic(text) in ("can_buy", "dropped", "risk", "buy_price"):  # 「大盤跌這麼多，0050 可以買嗎」問的是 0050
        symbols.remove(INDEX)
    return symbols, text, unknown


def topic(rest: str) -> str | None:
    return next((name for name, pattern in RULES if pattern.search(rest)), None)


def match(rest: str, symbols: list[str], current: str | None = None) -> str | None:
    """拿掉股票名稱後的句子 → 哪一種問題。同時說了兩檔就是要比較；只說一檔、沒說別的，就是想看股價。"""
    found = topic(rest)
    if found in TALKS and not (found in ("sector", "high_yield") and symbols):  # 說了是哪一檔，就回答那一檔
        return found
    if len(symbols) >= 2 and not re.search(f"{NO_NEWS}|{WEIGHTS}", rest):
        return "compare"
    if found in ("sector", "high_yield"):
        found = next((name for name, pattern in RULES if name not in TALKS and pattern.search(rest)), None)
    if found == "compare" and not symbols and re.search(r"基金|債|定存|房", rest):  # 沒有這些資料，不能拿 0050 和 0056 代替
        return None
    if found == "how_is" and not symbols and len(re.sub(FILLER, "", rest)) >= 2:  # 還剩看不懂的字，例如天氣、晚餐
        return None
    if found in ("how_is", "what") and not (symbols or current):  # 「今天天氣如何」不是在問股票
        return None
    if found == "how_is":
        return "price"
    return found or ("price" if symbols and len(re.sub(r"\W", "", rest)) <= 2 else None)


# ------------------------------------------------------------ 技術指標（只用給進來的這些天，資料不夠時是 None）


def rsi(closes: list[float], n: int = 14) -> float | None:
    """Wilder 的 RSI：先取前 n 天漲跌的平均，之後每天用 (n-1):1 混進新的一天。"""
    if len(closes) <= n:
        return None
    moves = [b - a for a, b in zip(closes, closes[1:])]
    up, down = (sum(max(sign * m, 0) for m in moves[:n]) / n for sign in (1, -1))
    for m in moves[n:]:
        up, down = (up * (n - 1) + max(m, 0)) / n, (down * (n - 1) + max(-m, 0)) / n
    return 50.0 if up + down == 0 else up / (up + down) * 100


def kd(bars: list[tuple], n: int = 9) -> tuple[float, float] | None:
    """台灣券商常用的 KD（9, 3, 3）：K、D 都從 50 開始，每天混進三分之一。"""
    if len(bars) < KD_DAYS:
        return None
    k = d = 50.0
    for i in range(n - 1, len(bars)):
        high, low = max(b[2] for b in bars[i - n + 1 : i + 1]), min(b[3] for b in bars[i - n + 1 : i + 1])
        rsv = (bars[i][4] - low) / (high - low) * 100 if high > low else k  # 9 天都同一個價錢，看不出強弱，沿用前一天
        k = k * 2 / 3 + rsv / 3
        d = d * 2 / 3 + k / 3
    return k, d


def ema(values: list[float], n: int) -> list[float]:
    """第一個值是前 n 天的平均，所以比原本少 n - 1 個。"""
    if len(values) < n:
        return []
    out = [sum(values[:n]) / n]
    for v in values[n:]:
        out.append(out[-1] + (v - out[-1]) * 2 / (n + 1))
    return out


def macd(closes: list[float]) -> tuple[float, float] | None:
    """（快線 DIF, 慢線 MACD）：12 天和 26 天平均的差，以及這個差的 9 天平均。"""
    slow = ema(closes, 26)
    fast = ema(closes, 12)[-len(slow):] if slow else []
    signal = ema([a - b for a, b in zip(fast, slow)], 9)
    return (fast[-1] - slow[-1], signal[-1]) if signal else None


def indicators(s: Series) -> dict[str, Any]:
    return {"rsi": rsi(s.close), "kd": kd(s.bars), "macd": macd(s.close), "ma20": sma(s.close, 20)[-1], "ma60": sma(s.close, 60)[-1]}


# ------------------------------------------------------------ 回答


def go(id: str, text: str, symbol: str | None = None, other: str | None = None) -> dict[str, str]:
    return {"id": id, "text": text} | ({"symbol": symbol} if symbol else {}) | ({"other": other} if other else {})


def unit(symbol: str) -> str:
    return "點" if symbol == INDEX else "元"


def code(symbol: str) -> str:
    return symbol.split(".")[0]


def lots(shares: float) -> str:
    return f"{shares / 1000:,.0f} 張" if shares >= 1000 else f"{shares:,.0f} 股"


class Answers:
    """一次回答。service 只用來拿資料。"""

    def __init__(self, service: Any) -> None:
        self.service = service

    def reply(self, body: dict[str, Any]) -> dict[str, Any]:
        intent, question, symbol, other = (body.get(k) or None for k in ("id", "question", "symbol", "other"))
        if intent is not None and intent not in INTENTS:
            raise ValueError("沒有這個問題，請重新整理頁面再試一次。")
        if question is not None and (not isinstance(question, str) or len(question) > 500):
            raise ValueError("問題請在 500 字以內。")
        question, named = tidy(question or "").strip(), []
        if not intent and not question:
            raise ValueError("先寫下你想問的事。")
        for s in (symbol, other):
            if s is not None:
                self.service.check(s)
        if not intent:
            named, rest, unknown = find_symbols(question, self.service.names)
            for c in unknown:  # 名單裡沒有的，再問一次交易所
                if hit := next((r["symbol"] for r in self.service.search(c) if code(r["symbol"]) == c), None):
                    named.append(hit)
                else:
                    return self._say(None, "找不到這檔股票", f"找不到代號 {c} 的股票。請檢查代號，或直接寫公司名稱。", next=self._usual(symbol))
            intent = match(rest, named, symbol)
            if intent == "compare" and len(named) == 1:
                other = other or (named[0] if symbol and symbol != named[0] else None)
                symbol = symbol if other == named[0] else named[0]
            elif named:
                symbol, other = named[0], named[1] if len(named) > 1 else other
        if intent in TALKS or intent == "term":
            title, lead = TALKS.get(intent) or next(("這是什麼意思", text) for word, text in TERMS if re.search(word, question))
            more = {"high_yield": go("compare", "0050 和 0056 比一比", ETF, HIGH_DIVIDEND), "sector": go("hot", "今天哪些產業漲最多？")}.get(intent)
            return self._say(intent, title, lead, symbol=symbol, next=[*([more] if more else []), go("risk", "0050 有什麼風險？", ETF), go("stop_loss", "什麼是停損？"), go("etf_what", "ETF 和股票差在哪裡？")])
        if intent not in INTENTS:
            return self._unknown(intent, symbol)
        if intent in ABOUT_STOCK:
            guessed, symbol = symbol is None, symbol or ETF
            out = self.compare(symbol, other) if intent == "compare" else getattr(self, intent)(symbol)
            if guessed and intent != "compare":
                out["lead"] = f"你沒有說是哪一檔，先用 0050 回答。{out['lead']}"
            if intent == "compare" and len(named) > 2:
                out["lead"] = f"一次只能比兩檔，{'、'.join(self.service.name_of(s) for s in named[2:])}還沒比。{out['lead']}"
            return out
        return self.no_data(symbol, question) if intent == "no_data" else getattr(self, intent)(symbol)

    def _say(self, id: str | None, title: str, lead: str, *, symbol: str | None = None, facts: list[dict] = [], table: dict | None = None, warn: str | None = None, source: str = "股伴的教學內容，不是今天的資料", next: list[dict]) -> dict[str, Any]:
        return {"id": id, "title": title, "symbol": symbol, "lead": lead, "facts": facts[:FACTS], "table": table, "warn": warn, "source": source, "next": next[:4]}

    def _name(self, symbol: str) -> str:
        return self.service.name_of(symbol) if symbol == INDEX else f"{self.service.name_of(symbol)}（{code(symbol)}）"

    def _usual(self, symbol: str | None) -> list[dict]:
        if symbol:
            name = self.service.name_of(symbol)
            return [go("price", f"{name}現在多少錢？", symbol), go("can_buy", f"{name}可以買嗎？", symbol), go("risk", f"{name}有什麼風險？", symbol)]
        return [go("price", "0050 現在多少錢？", ETF), go("etf_what", "ETF 和股票差在哪裡？"), go("hot", "今天哪些產業漲最多？")]

    def _unknown(self, intent: str | None, symbol: str | None) -> dict[str, Any]:
        """聽得懂但這裡不能回答的，告訴他去哪裡看；真的聽不懂就老實說。"""
        name = self.service.name_of(symbol) if symbol else "一檔股票"
        title, lead = {
            "how": ("怎麼開始買", "要先在證券公司開戶，再用它的 App 下單。股伴不會替你下單，可以先到「練習」頁用假錢買一次，看懂步驟和費用。"),
            "pick": ("該買哪一檔", "股伴不報明牌，也沒有人能保證哪一檔會漲。還沒買過的人，可以先了解一次買進 50 家大公司的 0050。"),
            "future": ("之後會漲還是跌", f"沒有人能確定之後會漲還是會跌。到「看股票」打開{name}，「漲跌分析」有估計的範圍和過去猜對的比例，只能當參考。"),
            "what": ("這是什麼公司", f"到「看股票」打開{name}，第一步「這是什麼」會說它做哪一行、買賣的人多不多。"),
            "numbers": ("公司賺不賺錢、發多少現金", f"這些在「看股票」頁：打開{name}，「有沒有賺錢」看獲利和發的現金，「貴不貴」看股價和獲利比起來高不高。"),
        }.get(intent, ("這題股伴還不會回答", "股伴看不懂這個問題。可以寫股票名稱加上想知道的事，例如「台積電現在多少錢」，或從下面選一題。"))
        return self._say(None, title, lead, symbol=symbol, next=[go("can_buy", "0050 可以買嗎？", ETF), go("etf_what", "ETF 和股票差在哪裡？"), go("risk", "0050 有什麼風險？", ETF)] if intent in ("how", "pick") and not symbol else self._usual(symbol))

    @staticmethod
    def _source(day: str, more: str = "") -> str:
        return f"證交所、櫃買中心與 Yahoo 的每日股價，算到 {day} 收盤{more}"

    def _live_source(self, symbol: str, day: str) -> str:
        """用到最新價錢（service.price_of）的回答，要說那是什麼時候的。"""
        q = self.service.quotes.get(symbol)
        return (f"證交所即時報價，{q.day} {q.time[11:16]}；其他是" if q and q.price and q.day > day else "") + self._source(day)

    def _latest(self, symbol: str, s: Series) -> dict[str, Any]:
        """最新的價錢和當天的開高低量。今天還沒有日線時才用即時報價；收盤後用官方的日線，成交量才完整。"""
        q, b, i = self.service.quotes.get(symbol), s.bars[-1], len(s.days) - 1
        if q and q.price and q.day > b[0]:
            return {"day": q.day, "price": q.price, "before": q.prev_close, "open": q.open, "high": q.high, "low": q.low, "volume": q.volume, "live": self.service.session()["state"] == "open", "at": q.time[11:16]}
        return {"day": b[0], "price": b[4], "before": s.close[i - 1] - s.cash[i] if i else None, "open": b[1], "high": b[2], "low": b[3], "volume": b[5], "live": False, "at": None}

    # -------------------------------- 價錢與指標

    def price(self, symbol: str) -> dict[str, Any]:
        s = self.service.ready(symbol)
        now, name, u, past = self._latest(symbol, s), self._name(symbol), unit(symbol), past_moves(s)
        each = "" if symbol == INDEX else "一股 "
        lead, facts = f"{name}{' ' if symbol == INDEX and not now['live'] else ''}{f'現在{each}' if now['live'] else f'{when(now['day'])}{f' {now['at']} ' if now['at'] and now['at'] < '13:30' else '收盤'}{each}'}".rstrip() + f" {money(now['price'])} {u}", []
        if now["before"]:
            gap = round(now["price"] - now["before"], 2)
            pct = (now["price"] / now["before"] - 1) * 100
            lead += "，和前一個交易日一樣。" if not gap else f"，比前一個交易日{'漲' if gap > 0 else '跌'} {money(abs(gap))} {u}（{abs(pct):.2f}%）。"
            facts.append(fact("這一天的漲跌", rise(pct, 2), "和前一個交易日的收盤價比。遇到發股利的日子，會先扣掉發出去的錢再比。", "good" if gap > 0 else "bad" if gap < 0 else "plain"))
        else:
            lead += "。"
        if now["open"]:
            facts.append(fact("開盤", f"{money(now['open'])} {u}", "這一天第一筆成交的價錢。" if symbol != INDEX else "這一天一開始的點數。"))
        if now["high"] and now["low"]:
            facts.append(fact("最低到最高", f"{money(now['low'])} 到 {money(now['high'])} {u}", "這一天成交過的最低價和最高價。" if symbol != INDEX else "這一天到過的最低點和最高點。"))
        if now["volume"]:
            facts.append(fact("成交量", lots(now["volume"]), "這一天買賣了多少。1 張是 1,000 股。"))
        rows = [[text, rise(past[str(n)]) if past[str(n)] is not None else "上市還不夠久"] for n, text in PERIODS]
        return self._say("price", f"{name}的股價" if symbol != INDEX else "加權指數現在幾點", lead, symbol=symbol, facts=facts, table={"head": ["期間", "漲跌（含股利）" if symbol != INDEX else "漲跌"], "rows": rows},
                         warn="過去漲或跌，不代表接下來也會這樣。", source=(f"證交所即時報價，{now['day']} {now['at']}；過去的漲跌" if now["at"] else "") + self._source(s.days[-1]),
                         next=[go("can_buy", "現在可以買嗎？", symbol), go("signals", "技術指標怎麼看？", symbol), go("risk", "有什麼風險？", symbol)])

    def signals(self, symbol: str) -> dict[str, Any]:
        s = self.service.ready(symbol)
        name, x, c, u, facts, parts = self._name(symbol), indicators(s), s.close[-1], unit(symbol), [], []
        for key, n, text, common in (("ma20", 20, "一個月平均價", "月線"), ("ma60", 60, "三個月平均價", "季線")):
            if x[key] is not None:
                gap = (c / x[key] - 1) * 100
                facts.append(fact(f"{text}（{common}）", f"{money(x[key])} {u}", f"最近 {n} 個交易日收盤的平均。現在{'和它差不多' if abs(gap) < 0.05 else f'比它{'高' if gap > 0 else '低'} {abs(gap):.1f}%'}。"))
                parts.append(f"{'高' if gap >= 0 else '低'}於{text}")
        if x["rsi"] is not None:
            v = round(x["rsi"])
            state = "漲得比較急，常叫「過熱」，但過熱也可能繼續漲" if v >= 70 else "跌得比較急，常叫「超賣」，但也可能繼續跌" if v <= 30 else "漲跌的力道差不多" if 45 <= v <= 55 else f"最近{'漲' if v > 50 else '跌'}的力道比較大，還不到很急"
            facts.append(fact("RSI（14 天）", str(v), f"最近漲的力道占多少，0 到 100。現在{state}。"))
            parts.append(f"RSI 是 {v}，{'漲得比較急' if v >= 70 else '跌得比較急' if v <= 30 else '沒有特別急'}")
        if x["kd"]:
            k, d = x["kd"]
            state = "現在靠近高點" if k >= 80 else "現在靠近低點" if k <= 20 else "現在在中間"
            facts.append(fact("KD（9 天）", f"K {k:.0f}、D {d:.0f}", f"看現在的價錢靠近最近 9 天的高點還是低點，0 到 100，{state}。K {'大於' if k > d else '小於'} D，代表這幾天比前幾天{'強' if k > d else '弱'}。" if round(k, 1) != round(d, 1) else f"看現在的價錢靠近最近 9 天的高點還是低點，0 到 100，{state}。"))
        if x["macd"]:
            dif, dea = x["macd"]
            facts.append(fact("MACD（12, 26, 9）", f"快線 {round(dif, 2) + 0:.2f}、慢線 {round(dea, 2) + 0:.2f}", f"比較短期和較長期的平均價。快線在慢線{'上面，代表短期的走勢正在變強' if dif > dea else '下面，代表短期的走勢正在變弱'}；{'大於 0，短期平均比較高' if dif > 0 else '小於 0，短期平均比較低'}。"))
        lead = f"{name}的收盤價{'，'.join(parts)}。這些只是整理過去的股價，不能告訴你明天會漲還是跌。" if parts else f"{name}上市還不夠久，算不出這些指標。"
        return self._say("signals", f"{name}的技術指標", lead, symbol=symbol, facts=facts, warn=UNTESTED, source=self._source(s.days[-1], "。股票分割已換算，沒有把股利加回去"),
                         next=[go("can_buy", "那現在可以買嗎？", symbol), go("price", "最近漲跌多少？", symbol), go("risk", "有什麼風險？", symbol)])

    # -------------------------------- 能不能買

    def can_buy(self, symbol: str) -> dict[str, Any]:
        d = self.service.stock(symbol)
        step, name = d["steps"][-1], self._name(symbol)
        checks = sorted(d["checks"], key=lambda c: c["ok"])  # 沒達到的先說
        facts = step["facts"] + [fact(c["title"], "達到" if c["ok"] else "還沒達到", f"{c['detail']}。", "good" if c["ok"] else "bad") for c in checks]
        if d["kind"] == "etf" and d["past"]["worst_drop_pct"] is not None:
            facts.append(self._worst(d))
        warn = "用過去 10 年的資料檢驗，照這些條件買單一公司，沒有贏過只買 0050。只適合用假錢練習。" if d["learning_only"] else "這是照固定條件整理的，不是保證。買股票可能賠錢。"
        return self._say("can_buy", f"{name}能不能買", f"{step['verdict_text']}。{step['text']}", symbol=symbol, facts=facts, warn=warn, source=self._source(d["as_of"], "，和「看股票」第 5 步的結論一樣"),
                         next=[go("risk", "最大的風險是什麼？", symbol), go("buy_price", "什麼價位買比較好？", symbol), go("compare", "和 0056 比一比" if symbol == ETF else "和 0050 比一比", symbol, self._other(symbol)), go("stop_loss", "什麼是停損？")])

    def buy_price(self, symbol: str) -> dict[str, Any]:
        d = self.service.stock(symbol)
        name, u, step, single = self._name(symbol), unit(symbol), d["steps"][-1], d["kind"] == "stock"
        price = self.service.price_of(symbol) or d["bars"][-1][4]
        high, low = max(price, *(b[2] for b in d["bars"])), min(price, *(b[3] for b in d["bars"]))
        facts, broad = [], symbol in coach.BROAD
        if high > low:
            at = (price - low) / (high - low) * 100
            span = "最近一年" if len(d["bars"]) >= 250 else "上市以來"
            facts.append(fact(f"{span}的範圍", f"{money(low)} 到 {money(high)} {u}", f"現在 {money(price)} {u}。把最低當 0、最高當 100，現在在 {at:.0f} 的位置。位置低不代表便宜，之後還可能更低。"))
        if broad:
            facts += [f for f in step["facts"] if f["label"] != "什麼時候賣"]
            facts.append(fact("不用猜低點的做法", "每個月固定買", "貴的時候買到的股數少，便宜的時候買到的多。金額照「我的計畫」，錢還沒準備好就先存錢。"))
        elif single and d["verdict"] == ENTER and not d["warning"]:
            practice = "目前只適合用假錢練習。" if d["learning_only"] else ""
            facts.append(fact("股伴現在的判斷", step["verdict_text"], step["text"]))
            facts.append(fact("跌到多少就賣", f"{money(d['stop'])} 元", f"這叫停損價，比收盤價低 {-d['stop_pct']:.1f}%，先想好才不會越賠越多。{practice}"))
            facts.append(fact("最多放多少錢", f"總資金的 {d['max_position_pct']:g}%", "跌到停損價賣掉時，連費用大約只賠總資金的 1%。"))
        else:
            facts.append(fact("股伴現在的判斷", step["verdict_text"], step["text"], "bad" if d["warning"] or d["verdict"] == AVOID or coach.ETF_RISK.get(coach.etf_kind(symbol)) and not single else "plain"))
            facts.append(fact("現在可以做的", "先不用找價位", "等看懂這檔，也過了「能不能買」那一步，再想買多少。" if symbol != INDEX else "指數不能買。想買整個市場，看 0050 就好。"))
        plan = self.service.plan_result() if broad else None
        ready = plan and plan["ready"]
        todo = ("與其等最低點，不如照計畫每個月固定買。" if ready else f"{step['verdict_text']}。") if broad else "可以先看現在的價錢在一年裡算高還是低。"
        return self._say("buy_price", f"{name}什麼價位買比較好", f"沒有人能可靠地知道最好的買進價或目標價，所以股伴不會給你一個數字。{todo}", symbol=symbol, facts=facts,
                         warn="看到別人喊「目標價」時要小心：那是猜的，沒有人能保證會到。", source=self._live_source(symbol, d["as_of"]),
                         next=[go("can_buy", "現在可以買嗎？", symbol), go("risk", "買了最慘會怎樣？", symbol), go("stop_loss", "什麼是停損？")])

    # -------------------------------- 風險與比較

    @staticmethod
    def _worst(d: dict[str, Any]) -> dict[str, Any]:
        return fact("過去最慘的時候", f"從最高點跌掉 {d['past']['worst_drop_pct']:.0f}%", "從最近 10 年內有資料的日子算。以後可能跌得更多。", "bad")

    def risk(self, symbol: str) -> dict[str, Any]:
        d = self.service.stock(symbol)
        name, kind, etf = self._name(symbol), d["kind"], coach.etf_kind(symbol)
        month, worst = next((e for e in d["forecast"] if e["days"] == 20), None), d["past"]["worst_drop_pct"]
        facts = [fact("交易所正在警告", "處置股票" if d["warning"]["kind"] == "punish" else "注意股票", "最近的買賣不太正常，或是買賣受到限制，想賣時不一定能馬上賣掉。新手先不要買。", "bad")] if d["warning"] else []
        if worst is not None:
            facts.append(self._worst(d))
        if d["against"]:
            sure = next((c for c in d["confidence"] if c["days"] == 20), None)
            known = {"每次都猜": ("猜會漲也常猜錯", lambda: f"最差那年 100 次只對 {sure['worst']['pct']} 次"), "現在比最近": ("已經跌很多，還是可能再跌", lambda: f"比一年最高點低 {-d['drops']['etf']['now_pct']:g}%"),
                     "一個月後": ("一個月後可能的壞情況", lambda: rise(month["low_pct"], 0)), "台積電": ("很依賴一家公司", lambda: "台積電占一半以上")}
            for text in d["against"]:  # 句子由 coach.against 寫好，這裡只加上標題和重點數字
                label, value = next(((a, b()) for start, (a, b) in known.items() if text.startswith(start)), ("為什麼可能不漲", "先看這一點"))
                facts.append(fact(label, value, text, "bad"))
        else:
            if kind == "stock":
                facts.append(fact("只買一家公司", "它出事就全部受傷", "一次買很多家的 ETF，一家出事只傷到一部分。", "bad"))
            elif kind == "etf" and etf == "broad":
                facts.append(fact("很依賴一家公司", "台積電占一半以上", "它大跌時，這檔也會跟著跌。", "bad"))
            elif risky := coach.ETF_RISK.get(etf):
                facts.insert(0, fact("這種 ETF 的風險很高", "新手不要買", risky, "bad"))
            elif kind == "etf":
                facts.append(fact("要先弄清楚裡面買什麼", "到基金公司的網站查", "股伴沒有這檔的成分清單，沒辦法替你看錢放在哪裡。", "bad"))
            if month:
                facts.append(fact("一個月後可能的壞情況", rise(month["low_pct"], 0), "這是估計範圍最低的一邊，股價也可能跌到範圍外面。", "bad" if month["low_pct"] < 0 else "plain"))
            facts += [f for step in d["steps"][1:3] for f in step["facts"] if kind == "stock" and f["tone"] == "bad"]
        lead = f"{name}過去曾經從最高點跌掉 {worst:.0f}%，以後可能跌得更多。" if worst else f"{name}的股價紀錄還很短，看不出最慘會跌多少。"
        if d["warning"]:
            lead = f"{name}正被交易所警告，新手先不要買。" + lead
        lead += "只放很久用不到的錢。" if etf == "broad" and kind == "etf" else "" if kind == "index" else "先想好賠多少你還受得了。"
        return self._say("risk", f"{name}的主要風險", lead, symbol=symbol, facts=facts, warn="這裡只有數字看得到的風險。股伴沒有新聞，突然發生的事不會在裡面。", source=self._source(d["as_of"]),
                         next=[go("dropped", "跌了怎麼辦？", symbol), go("can_buy", "那可以買嗎？", symbol), go("compare", "和 0056 比一比" if symbol == ETF else "和 0050 比一比", symbol, self._other(symbol))])

    @staticmethod
    def _other(symbol: str) -> str:
        return HIGH_DIVIDEND if symbol == ETF else ETF

    def _kind_text(self, symbol: str) -> str:
        if symbol == INDEX:
            return "整個上市股市的分數，不能買"
        if symbol == HIGH_DIVIDEND:
            return "一次買 50 家，挑預測發現金比較多的公司"
        if not is_etf(symbol):
            industry = self.service.names.get(symbol, {}).get("industry")
            return f"單一公司（{industry}）" if industry else "單一公司"
        return {"broad": "一次買台灣最大的 50 家公司", "double": "把每天漲跌放大的 ETF，風險很高", "inverse": "和市場反著走的 ETF，風險很高", "bond": "買債券的 ETF",
                "future": "買商品期貨的 ETF，風險很高", "active": "由經理人挑股票的 ETF"}.get(coach.etf_kind(symbol), "ETF，內容要到基金公司的網站查")

    def compare(self, symbol: str, other: str | None = None) -> dict[str, Any]:
        other = other or self._other(symbol)
        if symbol == other:
            raise ValueError("請選兩檔不一樣的股票來比較。")
        pair = [self.service.ready(s) for s in (symbol, other)]
        names, title = [self.service.name_of(s.symbol) for s in pair], "和".join(self._name(s.symbol) for s in pair) + "比一比"
        days = sorted(set(pair[0].days) & set(pair[1].days))  # 兩檔都有股價的日子，才是同一段期間
        if len(days) < 2:
            return self._say("compare", title, "這兩檔還沒有同一段時間的股價，不能比較。", symbol=symbol, source="每日股價", next=self._usual(symbol))
        places = [{d: i for i, d in enumerate(s.days)} for s in pair]

        base = 1 if symbol == INDEX else 0  # 指數和股票的交易日數可能差一天，照股票的算

        def moved(back: int | None) -> list[float] | None:
            if back is not None and len(days) <= back:
                return None
            start = days[0] if back is None else max((d for d in days if d <= pair[base].days[max(0, places[base][days[-1]] - back)]), default=days[0])  # 照這一檔的交易日數，和它自己的「最近一年」才會一樣
            return [(s.total[at[days[-1]]] / s.total[at[start]] - 1) * 100 for s, at in zip(pair, places)]

        def cash(s: Series, at: dict[str, int]) -> str:
            if s.symbol == INDEX:
                return "指數不發現金"
            year_ago = (date.fromisoformat(days[-1]) - timedelta(days=365)).isoformat()
            if s.days[0] > year_ago:
                return "上市還不到一年"
            paid = sum(c for d, c in zip(s.days, s.cash) if year_ago < d <= days[-1])
            return f"每 100 元約發 {paid / s.close[at[days[-1]]] * 100:.1f} 元" if paid else "沒有發"

        whole, years = moved(None), (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days / 365.25
        drops = [worst_drop([s.total[at[d]] for d in days], days)["pct"] for s, at in zip(pair, places)]
        recent = days[-251:]
        usual = [statistics.fmean(abs(s.total[at[b]] / s.total[at[a]] - 1) * 100 for a, b in zip(recent, recent[1:])) for s, at in zip(pair, places)]
        show = lambda v: ["沒有同一段期間的資料"] * 2 if v is None else [rise(x) for x in v]
        span = f"約 {years:.0f} 年" if years >= 1 else f"{len(days)} 個交易日"
        rows = [["是什麼", *(self._kind_text(s.symbol) for s in pair)], ["收盤價", *(f"{money(s.close[at[days[-1]]])} {unit(s.symbol)}" for s, at in zip(pair, places))], ["最近一個月", *show(moved(20))], ["最近一年", *show(moved(250))],
                [f"{span}總共", *show(whole)], ["最慘跌過", *(f"{d:.0f}%" for d in drops)], ["平常一天漲跌", *(f"約 {v:.1f}%" for v in usual)], ["最近一年發的現金", *(cash(s, at) for s, at in zip(pair, places))]]
        best, deep = max((0, 1), key=lambda k: whole[k]), max((0, 1), key=lambda k: drops[k])
        if {symbol, other} == set(coach.BROAD):
            lead = "這兩檔照同一份 50 家公司的名單買，結果很接近，選一檔就好，兩檔都買不會更分散。"
        elif INDEX in (symbol, other):
            lead = "加權指數只是整個股市的分數，不能買，也沒有把股利算進去，所以不能直接說哪個比較好。它適合拿來看股市整體的漲跌。"
        elif round(whole[0], 1) == round(whole[1], 1):
            lead = "沒有哪一檔一定比較好。同一段期間，兩檔漲跌差不多。"
        else:
            deeper = "兩檔最慘時跌得差不多" if round(drops[0]) == round(drops[1]) else "但最慘時也跌得比較深" if best == deep else "最慘時也跌得比較少"
            lead = f"沒有哪一檔一定比較好。過去{span}，{names[best]}的結果比較好，{deeper}，以後不一定一樣。"
        facts = [fact("用同一段時間比", f"{days[0]} 到 {days[-1]}", "期間不同，結果也會不同。" if INDEX in (symbol, other) else "漲跌都把股利算進去。期間不同，結果也會不同。"), fact("最慘跌過", "看你受不受得了", "從最高點買到、放到最低點會賠多少。數字越大，越可能在跌的時候忍不住賣掉。")]
        if INDEX not in (symbol, other):
            facts.append(fact("發的現金多", "不等於賺得多", "發現金那天，股價會跟著扣掉同樣的錢，所以要看含股利的漲跌。"))
        else:
            facts.append(fact("指數沒有算股利", "會看起來漲比較少", "另一檔有把股利算進去，兩個數字不能完全照著比。"))
        if single := [n for n, s in zip(names, pair) if s.symbol != INDEX and not is_etf(s.symbol)]:
            facts.append(fact("單一公司的風險", "、".join(single), "只靠一家公司，出事時會傷得比較重。過去漲得多的公司，現在回頭看才知道。", "bad"))
        risky = [n for n, s in zip(names, pair) if is_etf(s.symbol) and coach.etf_kind(s.symbol) in ("double", "inverse", "future")]
        if risky:
            facts.append(fact("新手不要買", "、".join(risky), "這種 ETF 放久了，結果會和你想的差很多。", "bad"))
        return self._say("compare", title, lead, symbol=symbol, facts=facts, table={"head": ["", *names], "rows": rows}, warn="過去的結果不能保證以後，不要只看哪一檔漲得多就買。", source=self._source(days[-1], "，兩檔用同一段期間"),
                         next=[*(go("risk", f"{n}有什麼風險？", s.symbol) for n, s in zip(names, pair)), go("can_buy", f"{names[0]}可以買嗎？", symbol)])

    # -------------------------------- 整個市場與觀念

    def hot(self, symbol: str | None = None) -> dict[str, Any]:
        d = self.service.sectors()
        rows = d["sectors"]
        following = [go("no_data", "為什麼漲？"), go("price", "0050 現在多少錢？", ETF), go("compare", "0050 和 0056 差在哪裡？", ETF, HIGH_DIVIDEND)]
        if not rows:
            return self._say("hot", "哪些產業最熱", "還沒有各產業的漲跌資料，收盤後股伴會自動抓，晚一點再問。", source="證交所與櫃買中心的產業指數", next=following[1:])
        label = lambda r: f"{r['name']}（{'上市' if r['market'] == 'TW' else '上櫃'}）"
        top = rows[:3]
        bottom = [r for r in rows[::-1][:3] if r not in top]
        lead = f"{when(d['day'])}最強的產業是{label(rows[0])}，{rise(rows[0]['pct'])}" + (f"；最弱的是{label(rows[-1])}，{rise(rows[-1]['pct'])}。" if bottom else "。") + "這只是一天的結果，不代表明天也會這樣。"
        facts = [fact("一天的強弱", "不能猜下一天", "今天漲最多的產業，明天可能漲，也可能跌。不要因為怕錯過就追著買。"), fact("為什麼漲跌", "股伴不知道原因", "股伴沒有新聞，只看得到漲跌的數字。"),
                 fact("上市和上櫃", "兩個不同的市場", "同一個產業會分開算。上櫃的公司通常比較小，都能用同一個券商 App 買。")]
        table = {"head": ["產業", "當天漲跌", "漲的／跌的公司"], "rows": [[label(r), rise(r["pct"]), f"{r['up']}／{r['down']}"] for r in [*top, *bottom[::-1]]]}
        return self._say("hot", "哪些產業最強、哪些最弱", lead, facts=facts, table=table, warn="排在最前面不是叫你買。追漲最多的，很容易買在最貴的時候。", source=f"證交所與櫃買中心的產業指數，{d['day']} 收盤", next=following)

    def etf_what(self, symbol: str | None = None) -> dict[str, Any]:
        rows = [["買到什麼", "一籃子股票或債券", "一家公司的一小部分"], ["一家公司出事", "只傷到一部分", "全部受傷"], ["要研究什麼", "它照什麼規則挑", "公司賺不賺錢、貴不貴"], ["賣的時候的稅", "0.1%（多數債券 ETF 不用）", "0.3%"], ["會不會賠", "會", "會"]]
        return self._say("etf_what", "ETF 和股票差在哪裡", "股票是買一家公司的一小部分；ETF 是基金公司先買好的一籃子，買 1 股就等於每一樣都買一點點。", table={"head": ["", "ETF", "股票"], "rows": rows},
                         facts=[fact("最常見的例子", "0050", "一次買進台灣最大的 50 家上市公司，不過台積電就占一半以上。"), fact("不是每檔 ETF 都適合新手", "名字有「正2」「反1」的先不要碰", "它們會把漲跌放大，或和市場反著走，放久了容易賠。", "bad")],
                         warn="ETF 比較分散，但一樣會跌，也一樣可能賠錢。", next=[go("compare", "0050 和 0056 差在哪裡？", ETF, HIGH_DIVIDEND), go("risk", "0050 有什麼風險？", ETF), go("can_buy", "0050 可以買嗎？", ETF)])

    def stop_loss(self, symbol: str | None = None) -> dict[str, Any]:
        facts = [fact("舉例", "100 元買，90 元就賣", "買之前先決定 90 元是停損價。跌到了就照做，一股賠 10 元，不會一直賠下去。"), fact("為什麼要先決定", "跌的時候很難冷靜", "沒有先寫下來，常會想「再等等就會漲回來」，結果越賠越多。"),
                 fact("0050 這種 ETF", "通常不用設", "它是每月固定買、放很多年的計畫。前提是只放很久用不到的錢。"), fact("停損價不是保證", "可能賣得更低", "股價一下子跌很多時，真正賣掉的價錢會比停損價低。", "bad")]
        held = symbol and self.service.holdings().get(symbol)
        if held and held["stop"]:
            facts.insert(0, fact(f"你記錄的{self.service.name_of(symbol)}", f"停損價 {money(held['stop'])} 元", f"買進價是 {money(held['price'])} 元。跌到停損價時，股伴會跳出通知。"))
        following = [go("dropped", "股票跌了怎麼辦？", symbol), go("risk", f"{self.service.name_of(symbol or ETF)}有什麼風險？", symbol or ETF), go("etf_what", "ETF 和股票差在哪裡？")]
        return self._say("stop_loss", "什麼是停損", "停損就是買之前先決定「跌到多少就賣」，讓一次看錯只賠一小筆。", facts=facts, warn="停損只能讓你少賠，不會讓你賺錢。", next=following)

    def dropped(self, symbol: str | None = None) -> dict[str, Any]:
        facts, source, lead = [], "股伴的教學內容，不是今天的資料", "先不要急著賣，也不要急著加買。先看你買的是一籃子的 ETF，還是單一公司的股票，做法不一樣。"
        long_term = fact("0050、006208", "照計畫繼續放", "跌的時候賣掉，就真的賠了。計畫沒變、也不急著用錢，就照原本的金額繼續買。")
        single = fact("單一公司的股票", "看停損價", "跌到你買之前決定的停損價，就照計畫賣。當初沒有決定，現在先寫下最多願意賠多少。")
        if symbol and symbol != INDEX:
            s, kind, name = self.service.ready(symbol), coach.etf_kind(symbol), self._name(symbol)
            price, held, past = self.service.price_of(symbol) or s.close[-1], self.service.holdings().get(symbol), past_moves(s)
            source = self._live_source(symbol, s.days[-1])
            if past["20"] is not None:
                facts.append(fact(f"{self.service.name_of(symbol)}最近一個月", rise(past["20"]), "這是到最近一次收盤為止，已經把股利算進去。", "good" if past["20"] > 0 else "bad" if past["20"] < 0 else "plain"))
            if held and held["rights"]:
                lead = f"{name}的股數變過，你記錄的買進價已經不準，先重新記一次再判斷。"
                facts.append(fact("你記錄的買進價", "要重新記", held["rights"], "bad"))
            elif held and held["stop"]:
                hit = price <= held["stop"]
                lead = f"{name}已經跌到你的停損價，照原本的計畫該考慮賣出。" if hit else f"{name}還沒跌到你的停損價，照原本的計畫先不用動。"
                facts.append(fact("你的停損價", f"{money(held['stop'])} 元", f"現在 {money(price)} 元，買進價 {money(held['price'])} 元。", "bad" if hit else "plain"))
            elif symbol in coach.BROAD:
                lead = f"{name}是一次買很多家的 ETF。計畫沒變、也不急著用錢的話，跌的時候不用賣。"
            elif is_etf(symbol) and (risky := coach.ETF_RISK.get(kind)):
                lead = f"{name}不適合新手長期放著等它漲回來，先弄清楚它怎麼漲跌，再決定要不要留。"
                facts.append(fact("這種 ETF 的風險很高", "不要一直等", risky, "bad"))
            elif is_etf(symbol):
                lead = f"先弄清楚{name}照什麼規則挑股票。當初買的理由還在、也不急著用錢，就不用因為跌了馬上賣。"
            else:
                lead = f"先看{name}有沒有跌到你買之前決定的停損價。跌到了就照計畫賣，還沒跌到就先不用動。"
            facts.append(long_term if symbol in coach.BROAD else single if not is_etf(symbol) else fact("先看一件事", "這筆錢多久以後要用", "快要用到的錢，不要放在會大漲大跌的地方。"))
        else:
            facts += [long_term, single]
        facts += [fact("跌了又再買", "先想清楚", "這叫「攤平」：買更多，讓平均買進價變低。如果是公司變差才跌，會越賠越多。每月固定買 0050 是照計畫，不算。"), fact("快要用到的錢", "不要放在股票裡", "三年內要用的錢，跌了可能等不到漲回來。")]
        named = symbol if symbol and symbol != INDEX else None
        return self._say("dropped", f"{self._name(named)}跌了怎麼辦" if named else "股票跌了怎麼辦", lead, symbol=named, facts=facts, warn="沒有人知道會不會漲回來，也沒有人知道還會不會再跌。", source=source,
                         next=[go("stop_loss", "什麼是停損？", named), go("risk", "最慘可能跌多少？", named or ETF), go("price", "現在多少錢？", named or ETF)])

    def no_data(self, symbol: str | None = None, question: str = "") -> dict[str, Any]:
        news = fact("公司發布的消息", "公開資訊觀測站", "公司的重大消息和財報，都要在這個官方網站公布。")
        if re.search(WEIGHTS, question):
            title, lead = "ETF 裡面買了哪些公司", "股伴沒有 ETF 每天的持股比例。只知道 0050 裡台積電占一半以上，確切的數字要到基金公司的網站查。"
            facts = [fact("0050、0056", "元大投信的網站", "找這檔 ETF 的「持股」或「成分股」，會列出每家公司占幾 %。"), fact("006208", "富邦投信的網站", "一樣找「持股」或「成分股」。"), fact("看到數字以後", "先看第一名占多少", "占得越多，這檔就越跟著那家公司漲跌。")]
        elif re.search(ABROAD, question):
            title, lead = "國外的股市和商品", "股伴只有台灣股市的資料，沒有美股、其他國家的股票或比特幣，所以不能回答。"
            facts = [fact("想看美股的價錢", "你的券商 App", "有國外股票功能的券商，會顯示報價。先看清楚是不是即時的。"), fact("看到美股大漲大跌", "不用急著跟著買賣", "台股隔天不一定照著走。照自己的計畫就好。")]
        else:
            title, lead = "新聞、政治和漲跌的原因", "股伴沒有新聞，不知道這件事會讓股票漲還是跌，也不會亂猜原因。"
            facts = [news, fact("政府和股市的公告", "證交所、金管會的網站", "先看官方怎麼說，再看新聞怎麼解釋。"), fact("看到大新聞時", "先不要急著買賣", "大家看到新聞時，股價可能已經動過了。照自己的計畫做就好。"), fact("群組裡的「內線消息」", "多半是詐騙", "叫你加群組、匯款或保證賺錢的，都不要相信。", "bad")]
        s = symbol or ETF
        name = self.service.name_of(s)
        return self._say("no_data", title, lead, facts=facts, source="股伴沒有這項資料，上面是可以查的地方", next=[go("price", f"{name}最近漲跌多少？", s), go("risk", f"{name}有什麼風險？", s), go("hot", "今天哪些產業漲最多？")])


def reply(service: Any, body: dict[str, Any]) -> dict[str, Any]:
    return Answers(service).reply(body)
