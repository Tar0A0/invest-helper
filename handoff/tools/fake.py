"""假後端：照 CONTRACT.md 的格式回傳固定資料，用 cookie 選情境，多個瀏覽器互不影響。

    python -X utf8 fake.py [port] [static 資料夾]        預設 8131 和專案的 static/

cookie  fx=<編號>.<旗標>.<旗標>…   例如 fx=a1.fresh.slow 。沒有 cookie 就是「已有計畫、有資料」。
網址 /__fx?f=fresh.slow 會幫手動測試的人設好 cookie。
旗標：fresh notready trusted demostocks nodigest digesterror emptypractice expired work open untrained
      fail（全部出錯） failpost（只有按鈕出錯） slow（慢 2 秒） gone（連線中斷） noai aibreak aislow newversion errors nostocks
"""
import functools, json, math, random, sys, time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
from stockmate import market, plan  # noqa: E402

STATIC = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "stockmate/static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
STATE, HITS = {}, {}
LAST = date(2026, 12, 24)

STOCKS = {  # 代號: 名稱, 產業, 價格, 每天震盪, 長期漂移
    "0050.TW": ("元大台灣50", "ETF", 68.45, .011, .0007), "006208.TW": ("富邦台50", "ETF", 158.2, .011, .0007),
    "2330.TW": ("台積電", "半導體業", 1085.0, .016, .0011), "2317.TW": ("鴻海", "其他電子業", 212.5, .018, .0005),
    "2603.TW": ("長榮", "航運業", 189.0, .022, -.0003), "6857.TWO": ("宏碁智醫", "生技醫療業", 74.3, .03, .0),
    "7777.TW": ("新上市科技控股", "電腦及週邊設備業", 55.0, .028, .001), "00679B.TWO": ("元大美債20年", "ETF", 27.6, .007, -.0001),
    "2454.TW": ("聯發科", "半導體業", 1390.0, .02, .0006), "2881.TW": ("富邦金", "金融保險業", 92.1, .011, .0004),
    "2002.TW": ("中鋼", "鋼鐵工業", 21.35, .01, -.0004), "3231.TW": ("緯創", "電腦及週邊設備業", 118.5, .024, .0002),
    "2382.TW": ("廣達", "電腦及週邊設備業", 281.0, .021, .0004), "3008.TW": ("大立光", "光電業", 2380.0, .019, .0),
    "1301.TW": ("台塑", "塑膠工業", 43.6, .015, -.0008), "3034.TW": ("聯詠", "半導體業", 478.0, .017, .0001),
    "2409.TW": ("友達", "光電業", 14.2, .018, -.0002), "^TWII": ("加權指數", "大盤", 28450.0, .01, .0006)}


def days(n):
    out, d = [], LAST
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


@functools.lru_cache(None)
def bars(symbol, n=250):
    name, _, price, wild, drift = STOCKS[symbol]
    rnd = random.Random(symbol)
    closes = [1.0]
    for _ in range(n + 59):
        closes.append(closes[-1] * math.exp(rnd.gauss(drift, wild)))
    k = price / closes[-1]
    closes = [round(c * k, 2) for c in closes]
    out = []
    for i, day in enumerate(days(n)):
        j = i + 60
        c, before = closes[j], closes[j - 1]
        o = round(before * (1 + rnd.gauss(0, wild / 3)), 2)
        hi, lo = round(max(o, c) * (1 + abs(rnd.gauss(0, wild / 3))), 2), round(min(o, c) * (1 - abs(rnd.gauss(0, wild / 3))), 2)
        m = lambda w: round(sum(closes[j - w + 1:j + 1]) / w, 2)
        out.append([day, o, hi, lo, c, int(abs(rnd.gauss(2e7, 8e6))) + 1000, m(20), m(60)])
    return out


def estimates(symbol, trusted=False):
    if symbol in ("7777.TW",):
        return []
    _, _, price, wild, _ = STOCKS[symbol]
    rnd = random.Random("e" + symbol)
    bias, out = rnd.gauss(.05, .25), []
    for d in (5, 20, 60):
        s = wild * math.sqrt(d) * 100
        est, low, high = bias * s, bias * s - 1.25 * s, bias * s + 1.33 * s
        out.append({"days": d, "est_pct": round(est, 2), "up_pct": round(50 + bias * 38), "low": round(price * (1 + low / 100), 2), "high": round(price * (1 + high / 100), 2),
                    "low_pct": round(low, 1), "high_pct": round(high, 1), "trusted": trusted and d == 20,
                    "reasons": [{"label": "最近三個月營收比去年多 12.4%", "pct": round(abs(est) * .6 + .3, 1)}, {"label": "外資和投信（大型投資機構）最近一個月賣的比買的多", "pct": -round(abs(est) * .4 + .2, 1)}, {"label": "最近三個月漲 8.2%，最近一個月跌 1.1%", "pct": round(est * .3 + .1, 1)}]})
    return out


def accuracy(trusted=False):
    return {"5": {"direction_pct": 50.4, "always_up_pct": 53.1, "mae_pct": 3.3, "zero_mae_pct": 3.2, "hit_pct": 79.6},
            "20": {"direction_pct": 57.1 if trusted else 51.2, "always_up_pct": 54.8, "mae_pct": 6.4 if trusted else 6.9, "zero_mae_pct": 6.7, "hit_pct": 80.3},
            "60": {"direction_pct": 52.9, "always_up_pct": 58.3, "mae_pct": 12.4, "zero_mae_pct": 12.1, "hit_pct": 70.4}}


def quote(symbol, tickle=0):
    b = bars(symbol)
    price = market.round_down_to_tick(symbol, b[-1][4] * (1 + tickle)) if tickle else b[-1][4]
    return {"price": price, "prev_close": b[-2][4], "pct": round((price / b[-2][4] - 1) * 100, 2), "day": LAST.isoformat(), "time": "13:30:00", "name": STOCKS[symbol][0]}


def row(symbol, trusted=False):
    q, b = quote(symbol), bars(symbol)[-21:]
    return {"symbol": symbol, "name": q["name"], "price": q["price"], "pct": q["pct"], "past20": round((b[-1][4] / b[0][4] - 1) * 100, 1),
            "est": {str(e["days"]): e for e in estimates(symbol, trusted)}, "spark": [x[4] for x in bars(symbol)[-30:]], "verdict": "wait", "warning": "punish" if symbol == "6857.TWO" else None}


STUDY_ETF = {"worst_drop_pct": 34.0, "worst_from": "2022-01-17", "worst_to": "2022-10-25", "years": 10, "avg_year_pct": 15.2}
ANSWERS = {"savings": 150000, "monthly": 8000, "buffer": "yes", "years": "10+", "loss": 20}
NOTREADY = {"savings": 30000, "monthly": 3000, "buffer": "no", "years": "0-3", "loss": 10}
BREADTH = {"day": LAST.isoformat(), "at": "2026-12-24T13:30:00+08:00", "live": False, "up": 1042, "down": 651, "flat": 108, "limit_up": 23, "limit_down": 4}


def without(x):
    """舊資料：沒有小線圖，也沒有命中率"""
    if isinstance(x, dict): return {k: without(v) for k, v in x.items() if k not in ("spark", "hit_pct")}
    return [without(v) for v in x] if isinstance(x, list) else x


def new_state(flags):
    fresh = "fresh" in flags
    waiting = {"id": 7, "symbol": "0050.TW", "name": "元大台灣50", "side": "buy", "shares": 20, "limit": 68.0, "status": "waiting", "day": "2026-12-28", "reason": None}
    expired = {"id": 5, "symbol": "2330.TW", "name": "台積電", "side": "buy", "shares": 3, "limit": 1040.0, "status": "expired", "day": "2026-12-23", "reason": "當天最低只到 1,062 元，沒有跌到你定的 1,040 元，所以沒買到。假錢沒有少。"}
    empty = fresh or "emptypractice" in flags
    return {"answers": None if fresh else dict(NOTREADY if "notready" in flags else ANSWERS), "scores": {} if fresh else {"what-is-stock": 3, "place-order": 2},
            "orders": [] if empty else [waiting] + ([expired] if "expired" in flags else []), "empty": empty, "watch": [] if "nostocks" in flags else ["0050.TW", "006208.TW", "2330.TW", "2317.TW", "6857.TWO", "7777.TW"], "held": {}, "stamp": 1, "live": 0}


def lessons(state):
    p = {s: STOCKS[s][2] for s in ("0050.TW", "2330.TW")}
    text = (ROOT / "stockmate/lessons.json").read_text(encoding="utf-8")
    for key, value in {"p0050": f"{p['0050.TW']:,}", "p2330": f"{p['2330.TW']:,.0f}", "lot2330": f"{p['2330.TW'] * 1000:,.0f}", "odd2330": f"{p['2330.TW'] * 10:,.0f}", "fee10000": "14", "drop0050": "34", "year0050": "15.2"}.items():
        text = text.replace("{{" + key + "}}", value)
    return {"lessons": [x | {"score": state["scores"].get(x["id"])} for x in json.loads(text)]}


def curve(n, names, seed):
    rnd, v, out = random.Random(seed), [0.0] * len(names), []
    for day in days(n):
        out.append([day] + [round((math.exp(x) - 1) * 100, 2) for x in v])
        common = rnd.gauss(.0008, .008)
        v = [x + common * b + rnd.gauss(a, .003) for x, (b, a) in zip(v, names)]
    return out


def practice(state):
    if state["empty"]:
        zero = {"total": 100000, "cash": 100000, "profit_pct": 0.0, "since": "2026-12-24"}
        return {"accounts": {"me": zero, "demo": zero, "etf": zero}, "positions": [], "demo_positions": [], "orders": state["orders"], "trades": [], "curve": []}
    c = curve(46, [(1.1, 0), (.8, 0), (1, 0)], 3)
    c[-1] = [c[-1][0], 1.86, 1.21, 2.34]
    trade = lambda **k: {"account": "me", "tax": 0, "review": None, "reason": ""} | k
    return {"accounts": {"me": {"total": 101860, "cash": 61240, "profit_pct": 1.86, "since": "2026-10-22"}, "demo": {"total": 101210, "cash": 74100, "profit_pct": 1.21, "since": "2026-10-22"}, "etf": {"total": 102340, "cash": 12, "profit_pct": 2.34, "since": "2026-10-22"}},
            "positions": [{"symbol": "0050.TW", "name": "元大台灣50", "shares": 400, "avg": 66.12, "price": 68.45, "value": 27380, "profit_pct": 3.4, "stop": None}, {"symbol": "2330.TW", "name": "台積電", "shares": 12, "avg": 1102.5, "price": 1085, "value": 13020, "profit_pct": -1.7, "stop": 1010}],
            "demo_positions": [{"symbol": "0050.TW", "name": "元大台灣50", "shares": 390, "avg": 66.4, "price": 68.45, "value": 26695, "profit_pct": 3.1, "stop": None}],
            "orders": state["orders"],
            "trades": [trade(day="2026-12-22", symbol="2330.TW", name="台積電", side="buy", shares=12, price=1102.5, fee=18, review={"good": ["只用了總金額的 13%，跌了也不會傷太重。"], "risk": ["一檔個股超過一成。股伴的計畫是一檔最多一成，下次少買 3 股就剛好。", "最近一個月已經漲了 8%，追著買比較容易買在高點。"]}),
                       trade(day="2026-12-01", symbol="0050.TW", name="元大台灣50", side="buy", shares=200, price=66.9, fee=19, review={"good": ["照每個月的計畫買，沒有追高也沒有停買。"], "risk": []}),
                       trade(day="2026-11-12", symbol="2603.TW", name="長榮", side="sell", shares=50, price=184.5, fee=13, tax=27, review={"good": ["跌到停損價就賣，沒有等它漲回來。"], "risk": ["從買進到賣出只有 9 天，兩次手續費加上稅，就吃掉 53 元。"]}),
                       trade(day="2026-11-03", symbol="2603.TW", name="長榮", side="buy", shares=50, price=191.0, fee=13), trade(day="2026-11-02", symbol="0050.TW", name="元大台灣50", side="buy", shares=200, price=65.34, fee=18),
                       trade(day="2026-10-26", symbol="0050.TW", name="元大台灣50", side="buy", shares=1, price=64.2, fee=1),
                       trade(account="demo", day="2026-12-01", symbol="0050.TW", name="元大台灣50", side="buy", shares=125, price=66.9, fee=11, reason="每月第一個交易日買 ETF，金額照計畫走。"),
                       trade(account="demo", day="2026-11-02", symbol="0050.TW", name="元大台灣50", side="buy", shares=130, price=65.34, fee=12, reason="每月第一個交易日買 ETF，金額照計畫走。")],
            "curve": c}


def today(state, flags):
    if "untrained" in flags:
        return {"day": None, "stage": None, "task": {"title": "先看看 0050 是什麼", "why": "股伴正在準備資料，這段時間可以先上第一課。", "label": "開始第 1 課", "href": "#learn/what-is-stock"}, "breadth": None, "index": None, "mine": [], "top": [], "bottom": [], "analysed": 0,
                "trusted": {"5": False, "20": False, "60": False}, "accuracy": {}, "events": [], "digest": None, "digest_error": None, "demo": None}
    trusted = "trusted" in flags
    task = ({"title": "先回答 5 個問題", "why": "股伴會算出每個月該買多少 ETF、最多可能賠多少。大約 2 分鐘。", "label": "開始回答", "href": "#plan"} if not state["answers"] else
            {"title": "上第 1 課：股票與 ETF", "why": "計畫定好了。先知道你買的是什麼，再動手。大約 3 分鐘。", "label": "開始第 1 課", "href": "#learn/what-is-stock"} if not state["scores"] else
            {"title": "用假錢買第一筆", "why": "買 1 股 0050 就好，按錯也沒關係。", "label": "去練習", "href": "#practice/0050.TW"} if state["empty"] and not state["orders"] else
            {"title": "今天不用買也不用賣", "why": "這個月的 0050 已經用假錢買好了。下一次買進是 1 月 4 日，今天可以上第 3 課。", "label": "上第 3 課：費用與稅", "href": "#learn/costs"})
    pool = sorted((s for s in STOCKS if s not in ("^TWII", "7777.TW")), key=lambda s: -next(e for e in estimates(s) if e["days"] == 20)["est_pct"])
    actions = [{"text": "買進 台積電 9 股，一股 1,085 元", "reason": "六個條件都達到。這是規則的判斷，用假錢買給你看。"}, {"text": "賣出 長榮 40 股，一股 189 元", "reason": "跌到停損價 189 元，照規則賣掉。"}] if "demostocks" in flags else []
    return {"day": LAST.isoformat(), "stage": "close" if "open" in flags else "night", "task": task, "breadth": BREADTH | {"text": "漲的比跌的多，1.6 倍"}, "index": {"close": 28450.12, "pct": quote("^TWII")["pct"]},
            "mine": [row(s, trusted) for s in state["watch"]], "top": [row(s, trusted) for s in pool[:5]], "bottom": [row(s, trusted) for s in pool[::-1][:5]], "analysed": 200,
            "trusted": {"5": False, "20": trusted, "60": False}, "accuracy": accuracy(trusted),
            "events": ["台積電 12 月 29 日除息，每股發 6 元現金，那天股價會先扣掉 6 元。", "宏碁智醫被列為處置股票，買賣受到限制。"] if state["watch"] else [],
            "digest": None if "nodigest" in flags or "digesterror" in flags else {"day": LAST.isoformat(), "text": "今天漲的公司比跌的多，加權指數上漲 1.17%。你的自選股裡，台積電和 0050 都跟著上漲。\n\n鴻海最近一個月外資賣的比買的多，不過營收還在成長。這些變化不影響你的計畫，照原本每月買進的安排就好。", "unknown": ["3.7%"] if "demostocks" in flags else []},
            "digest_error": "Ollama 沒有打開。" if "digesterror" in flags else None,
            "demo": {"day": LAST.isoformat(), "actions": actions, "next": "下一次動作：1 月 4 日買進約 2,080 元的 0050。"}}


def stock(symbol, state, flags):
    name, industry, price, wild, _ = STOCKS[symbol]
    kind = "index" if symbol == "^TWII" else "etf" if market.is_etf(symbol) else "stock"
    b = bars(symbol, 34 if symbol == "7777.TW" else 250)
    if symbol == "7777.TW":
        b = [x[:6] + [x[6] if i > 19 else None, None] for i, x in enumerate(b)]
    f = lambda label, value, note="", tone="plain": {"label": label, "value": value, "note": note, "tone": tone}
    etf = kind == "etf"
    closes = [x[4] for x in b]
    past = {str(n): round((closes[-1] / closes[-1 - n] - 1) * 100, 1) if len(closes) > n else None for n in (5, 20, 60)} | {"250": None if symbol == "7777.TW" else 23.4}
    ups = sum(y > x for x, y in zip(closes[-21:], closes[-20:]))
    steps = [
        {"key": "what", "title": "這是什麼", "verdict_text": "一次買進台灣最大的 50 家公司" if etf else f"{name}是{industry}的公司，規模很大", "facts": [f("買的是什麼", "50 家公司的股票" if etf else industry, "台積電一家就占了約六成。" if etf else "主要替別家公司生產晶片。"), f("在哪裡買賣", "上市股票" if symbol.endswith("TW") else "上櫃股票", "在證券交易所買賣，和一般股票一樣下單。"), f("每天成交", "約 312 億元", "買賣的人很多，想賣隨時賣得掉。", "good")], "text": "說不出一家公司靠什麼賺錢，就先不要買。"},
        {"key": "earn", "title": "有沒有賺錢", "verdict_text": "這是 ETF，看裡面的公司整體有沒有賺錢" if etf else "有賺錢，而且賺得比去年多", "facts": [f("最近一年配息", "每股 2.7 元", "每 100 元約拿到 3.9 元現金。", "good")] if etf else [f("最近 3 個月營收", "比去年多 12.4%", "營收是賣東西收到的錢，還沒扣成本。", "good"), f("最近一年每股賺", "52.3 元", "比前一年多 18%。", "good"), f("最近一季", "比上一季少 3%", "第一季常常是淡季。", "bad")], "text": ""},
        {"key": "price", "title": "貴不貴", "verdict_text": "比過去 5 年的平常價位貴一點", "facts": [f("本益比", "20.7 倍", "照現在賺錢的速度，大約 21 年賺回股價。", "bad"), f("和自己的過去比", "比 100 天裡的 72 天貴", "過去 5 年每天的本益比排在一起比。", "bad"), f("每 100 元一年發", "1.9 元現金", "這叫殖利率。")], "text": "貴不代表會跌，便宜也不代表會漲。"},
        {"key": "move", "title": "漲跌分析", "verdict_text": "最近一個月小跌，之後一個月漲跌的機會差不多" if symbol != "7777.TW" else "剛上市不久，還看不出平常怎麼漲跌", "facts": [f("不會顯示", "這一步由專屬欄位畫")], "text": ""},
        {"key": "decide", "title": "能不能買、買多少、何時賣", "verdict_text": "可以照你的計畫每月買" if etf else "先不要買，還有 2 個條件沒達到", "facts": [f("照你的計畫", "每月 4,640 元", "買 0050 或 006208，選一檔就好。")] if etf else [], "text": ""}]
    check = lambda key, ok, title, detail, need, why: {"key": key, "ok": ok, "title": title, "detail": detail, "need": need, "why": why}
    checks = [] if etf or kind == "index" else [
        check("trend", True, "長期在上漲", "股價 1,085 元，半年平均價 1,002 元，股價比它高 8.3%，平均價上升中", "股價高於半年平均價，而且平均價在上升", "半年平均價是最近 120 個交易日收盤價的平均，常叫「半年線」。股價在它上面，代表這半年買的人大多賺錢。"),
        check("revenue", True, "公司生意在成長", "最近 3 個月的營收，平均比去年同期多 12.4%", "最近 3 個月的營收平均比去年同期多", "營收就是公司賣東西收到的錢，每個月 10 日前公布上個月的數字。"),
        check("inst", False, "大機構在買", "外資和投信最近 20 個交易日合計賣出比買進多 18,204 張", "外資和投信買的比賣的多", "外資是國外的投資機構，投信是國內的基金公司，買賣金額很大。1 張是 1,000 股。"),
        check("value", False, "價格不算太貴", "股價是公司每股一年獲利的 20.7 倍", "股價是每股一年獲利的 20 倍以下", "這個倍數叫「本益比」。倍數越高，買得越貴。")]
    held = state["held"].get(symbol)
    return {"symbol": symbol, "name": name, "as_of": LAST.isoformat(), "market": "TWO" if symbol.endswith("TWO") else "TW", "industry": industry, "kind": kind,
            "warning": {"kind": "punish", "start": "2026-12-21", "end": "2027-01-05", "text": "12 月 21 日到 1 月 5 日，大約每 5 分鐘才配對一次買賣，而且要先把錢準備好才能下單。"} if symbol == "6857.TWO" else None,
            "exdate": {"day": "2026-12-29", "kind": "息", "cash": 6.0, "stock_rate": None} if symbol == "2330.TW" else None, "held": held, "watched": symbol in state["watch"], "steps": steps,
            "past": past | {"up_days20": ups, "down_days20": 20 - ups, "vs_market20": -2.1, "worst_drop_pct": 47.6}, "forecast": estimates(symbol, "trusted" in flags), "accuracy": accuracy("trusted" in flags),
            "record": {"5": {"made": 14, "checked": 9, "direction_pct": 55.6, "hit_pct": 77.8}, "20": {"made": 14, "checked": 0, "direction_pct": None, "hit_pct": None}, "60": {"made": 14, "checked": 0, "direction_pct": None, "hit_pct": None}},
            "verdict": None if etf or kind == "index" else "wait", "checks": checks, "stop": None if etf or kind == "index" else round(price * .91, 1), "stop_pct": None if etf or kind == "index" else -9.0, "max_position_pct": None if etf or kind == "index" else 10,
            "suggest": None if etf or kind == "index" else {"shares": 9, "cost": 9765, "text": "跌到停損價賣掉，大約賠 890 元。"}, "learning_only": kind == "stock" and "demostocks" not in flags, "bars": b}


SECTORS = ["半導體業", "電腦及週邊設備業", "光電業", "通信網路業", "電子零組件業", "電子通路業", "資訊服務業", "其他電子業", "金融保險業", "航運業", "鋼鐵工業", "塑膠工業", "食品工業", "紡織纖維", "電機機械", "電器電纜", "化學工業", "生技醫療業", "水泥工業", "造紙工業", "橡膠工業", "汽車工業", "建材營造業", "觀光餐旅", "貿易百貨業", "油電燃氣業", "綠能環保", "數位雲端", "運動休閒", "居家生活"]


def sectors():
    rnd = random.Random(5)
    return {"day": LAST.isoformat(), "sectors": [{"name": n, "market": m, "pct": round(rnd.gauss(.3, 1.3), 2), "up": rnd.randint(3, 60), "down": rnd.randint(3, 60)} for m in ("TW", "TWO") for n in (SECTORS if m == "TW" else SECTORS[:18])]}


def proof(trusted):
    test = {k: {"from": "2019-01-02", "n": 20880, "t": .4, "passed": trusted and k == "20"} | v | {"mean_mae_pct": v["zero_mae_pct"]} for k, v in accuracy(trusted).items()}
    rnd, c, v = random.Random(8), [], [0.0, 0.0, 0.0]
    start = date(2017, 1, 3)
    for i in range(200):
        c.append([(start + timedelta(days=round(i * 3642 / 199))).isoformat()] + [round((math.exp(x) - 1) * 100, 1) for x in v])
        m = rnd.gauss(.0072, .032)
        v = [v[0] + m * .75 + rnd.gauss(0, .003), v[1] + m, v[2] + m * .8 + rnd.gauss(-.0025, .02)]
    end = c[-1]
    cond = lambda title, a, b, used: {"key": title, "title": title, "design_excess_pct": a, "verify_excess_pct": b, "verify_t": .8, "used": used}
    return {"to": LAST.isoformat(), "from": "2017-01-03", "stocks": 171, "delisted": 12, "forecast_test": test,
            "rules": {"conditions": [cond("長期在上漲", .42, .11, True), cond("公司生意在成長", .61, .2, True), cond("大機構在買", .18, -.07, True), cond("借錢買的人沒有變多", .05, -.12, False), cond("價格不算太貴", -.31, .24, False), cond("每年發的現金不少", -.12, .3, False)], "passed": False},
            "replay": {"from": "2017-01-03", "to": LAST.isoformat(), "stocks_used": False, "demo": {"return_pct": end[1], "drawdown_pct": 27.4, "trades": 121}, "etf": {"return_pct": end[2], "drawdown_pct": 34.0}, "rules": {"return_pct": end[3], "drawdown_pct": 31.2}, "curve": c},
            "etf": STUDY_ETF, "record": {"5": {"made": 812, "checked": 540, "direction_pct": 50.9, "hit_pct": 80.7}, "20": {"made": 812, "checked": 0, "direction_pct": None, "hit_pct": None}, "60": {"made": 812, "checked": 0, "direction_pct": None, "hit_pct": None}}}


def get_plan(state):
    return {"questions": plan.QUESTIONS, "answers": state["answers"], "plan": plan.make_plan(state["answers"], STUDY_ETF) if state["answers"] else None}


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    log_message = lambda *_: None

    thin = False
    def send(self, data, status=200, kind="application/json; charset=utf-8", extra=()):
        if self.thin: data = without(data)
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        for k, v in (("Content-Type", kind), ("Content-Length", len(body)), ("Cache-Control", "no-cache"), ("Content-Security-Policy", "default-src 'self'; img-src data:"), *extra):
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def session(self):
        cookie = next((c.split("=", 1)[1] for c in self.headers.get("Cookie", "").split("; ") if c.startswith("fx=")), "manual")
        sid, *flags = cookie.split(".")
        if sid not in STATE:
            STATE[sid] = new_state(flags)
        return STATE[sid], set(flags)

    def handle_one(self, method):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/__back":  # 讓 gone 的連線恢復
            self.session()[0]["back"] = True
            return self.send({"ok": True})
        if url.path == "/__fx":
            return self.send(b"", 302, extra=(("Set-Cookie", f"fx=m{time.time_ns()}.{q.get('f', '')}; Path=/"), ("Location", "/")))
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        state, flags = self.session()
        if not url.path.startswith("/api/"):
            path = (STATIC / (url.path.lstrip("/") or "index.html")).resolve()
            if path.parent != STATIC.resolve() or not path.is_file():
                return self.send({"error": "找不到"}, 404)
            return self.send(path.read_bytes(), kind=TYPES[path.suffix])
        if "gone" in flags and not state.get("back"):
            self.close_connection = True
            return self.connection.close()
        if "slow" in flags:
            time.sleep(2)
        if "fail" in flags or ("failpost" in flags and method == "POST"):
            return self.send({"error": "股伴的資料庫正在忙，請過一分鐘再試。"}, 503)
        try:
            self.thin = "nospark" in flags
            self.reply(method, url.path[5:], q, json.loads(raw), state, flags)
        except ValueError as e:
            self.send({"error": str(e)}, 400)

    def reply(self, method, name, q, body, state, flags):
        symbol = q.get("symbol") or body.get("symbol")
        if symbol is not None and name != "ask" and symbol not in STOCKS:
            raise ValueError("找不到這檔股票。請用看股票頁的搜尋再找一次。")
        if method == "GET" and name == "live":
            state["live"] += 1
            is_open, n = "open" in flags, state["live"]
            stocks = set(state["watch"]) | {"^TWII", "0050.TW", "2330.TW"}
            self.send({"version": "2" if "newversion" in flags and n > 2 else "1", "session": {"state": "open", "label": "開盤中"} if is_open else {"state": "closed", "label": "休市（週末）"},
                       "errors": ["舊版的自選股還沒帶進來。請關掉舊版的股伴，新版會自己再試。", "證交所的融資資料還沒公布，晚上 9 點會再抓一次。", "鴻海的月營收晚了一天，先用上個月的。", "緯創的本益比抓不到，明天再試。"] if "errors" in flags else [],
                       "quotes": {s: quote(s, .001 * (n % 7) if is_open else 0) for s in stocks}, "watchlist": [{"symbol": s, "name": STOCKS[s][0], "spark": [x[4] for x in bars(s)[-30:]], "verdict": "wait", "as_of": LAST.isoformat(), "warning": "punish" if s == "6857.TWO" else None} for s in state["watch"]],
                       "breadth": None if "untrained" in flags else BREADTH | ({"live": True, "up": 1042 + n, "down": 651 - n, "at": "2026-12-24T10:24:00+08:00", "limit_up": None, "limit_down": None} if is_open else {}), "holdings": state["held"], "stamp": str(state["stamp"]),
                       "work": f"正在分析 200 檔股票，已完成 {min(200, 40 * n)} 檔" if "work" in flags or "untrained" in flags else None})
        elif method == "GET" and name == "today": self.send(today(state, flags))
        elif method == "GET" and name == "stock": self.send(stock(symbol, state, flags))
        elif method == "GET" and name == "search":
            t = q.get("q", "")
            self.send([{"symbol": s, "name": v[0], "industry": v[1]} for s, v in STOCKS.items() if s != "^TWII" and (t in v[0] or s.startswith(t) or t in v[1])][:8])
        elif method == "GET" and name == "lessons": self.send(lessons(state))
        elif method == "GET" and name == "plan": self.send(get_plan(state))
        elif method == "GET" and name == "practice": self.send(practice(state))
        elif method == "GET" and name == "sectors": self.send(sectors())
        elif method == "GET" and name == "sector": self.send([{"symbol": s, "name": v[0], "close": v[2], "pct": quote(s)["pct"], "turnover": 1e9} for s, v in STOCKS.items() if s != "^TWII"])
        elif method == "GET" and name == "proof": self.send({} if "untrained" in flags else proof("trusted" in flags) | ({"replay": None, "rules": {}} if "nodigest" in flags else {}))
        elif name == "lesson":
            state["scores"][body["id"]] = int(body["score"]); state["stamp"] += 1; self.send({"ok": True})
        elif name == "plan":
            plan.make_plan(body["answers"], STUDY_ETF)
            state["answers"] = body["answers"]; state["stamp"] += 1; self.send(get_plan(state))
        elif name == "order":
            price, prev = float(body["limit"]), STOCKS[symbol][2]
            low, high = market.price_limits(symbol, prev)
            if not low <= price <= high:
                raise ValueError(f"今天只能填 {low:g} 到 {high:g} 元之間的價錢。")
            if market.round_down_to_tick(symbol, price) != price:
                raise ValueError(f"這個價位要照一格 {market.tick(symbol, price):g} 元填，可以改成 {market.round_down_to_tick(symbol, price):g} 元。")
            order = {"id": 100 + len(state["orders"]), "symbol": symbol, "name": STOCKS[symbol][0], "side": body["side"], "shares": body["shares"], "limit": price, "status": "waiting", "day": "2026-12-28", "reason": None}
            state["orders"].append(order); state["stamp"] += 1
            self.send({"id": order["id"], "text": "收到了。12 月 28 日上午 9 點開始等成交，結果會寫在這一頁。"})
        elif name == "order/cancel":
            for o in state["orders"]:
                if o["id"] == body["id"]: o["status"] = "cancelled"
            state["stamp"] += 1; self.send({"ok": True, "text": "取消了，假錢沒有少。"})
        elif name == "watch":
            if symbol not in state["watch"]: state["watch"].append(symbol)
            self.send({"ok": True})
        elif name == "unwatch":
            if symbol in state["watch"]: state["watch"].remove(symbol)
            self.send({"ok": True})
        elif name == "buy":
            state["held"][symbol] = {"day": LAST.isoformat(), "price": body["price"], "stop": None if symbol in ("2317.TW", "0050.TW") else round(STOCKS[symbol][2] * .91, 1), "rights": "12 月 29 日除息，每股領 6 元現金，算賺賠時要加進去。" if symbol == "2317.TW" else None}; self.send({"ok": True, "text": "記好了。", "held": state["held"][symbol]})
        elif name == "sold":
            state["held"].pop(symbol, None); self.send({"ok": True, "text": "記好了，不會再提醒這一檔。"})
        elif name == "ask": self.ask(flags)
        else: self.send({"error": "沒有這個功能。"}, 404)

    def ask(self, flags):
        if "noai" in flags:
            return self.send({"error": "Ollama 沒有打開。打開 Ollama 之後再問一次。"}, 503)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        text = "最大的風險是買在比較貴的時候。它現在的本益比是 20.7 倍，比過去大部分的日子都貴。<b>另外</b>，外資最近一個月賣的比買的多。如果只是想參與它的成長，買 0050 也會買到它。"
        try:
            for i in range(0, len(text), 4):
                time.sleep(1.2 if "aislow" in flags else .04)
                self.wfile.write((json.dumps({"t": text[i:i + 4]}, ensure_ascii=False) + "\n").encode()); self.wfile.flush()
                if "aibreak" in flags and i > 30:
                    return
            self.wfile.write((json.dumps({"done": True, "unknown": ["42%"] if "demostocks" in flags else []}, ensure_ascii=False) + "\n").encode())
        except OSError:
            pass

    do_GET = lambda self: self.handle_one("GET")
    do_POST = lambda self: self.handle_one("POST")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8131
    print(f"http://127.0.0.1:{port}/", flush=True)
    ThreadingHTTPServer.request_queue_size = 64  # 預設 5，瀏覽器一次要很多檔案時 Windows 會拒絕連線
    ThreadingHTTPServer(("127.0.0.1", port), Fake).serve_forever()
