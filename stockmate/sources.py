"""外部資料來源（都不需要金鑰）：證交所、櫃買中心、Yahoo 日線、FinMind 歷史資料。

fetch_* 連網，parse_* 只解析，測試只碰 parse_*。連不上或被擋是 OSError，格式改變是 RuntimeError，查無此股是 ValueError。
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from bisect import bisect_left
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http.client import HTTPException
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from stockmate.market import INDEX, TAIPEI

Bar = tuple[str, float, float, float, float, int]  # 日期、開、高、低、收、量（股）
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
GAPS = {"www.twse.com.tw": 2.0, "www.tpex.org.tw": 0.5, "mis.twse.com.tw": 2.0}  # 同一主機兩次連線至少隔幾秒，太密會被證交所封鎖
CODE = re.compile(r"00\d{2,4}[A-Z]?|[1-9]\d{3}[A-Z]?|91\d{4}")  # 股票、ETF、存託憑證；不含權證與債券


class QuotaError(OSError):
    """FinMind 額度用完或被擋；至少等 10 分鐘再試，連續重試會被封鎖 IP。"""


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    day: str
    time: str  # 台北時間 ISO 字串
    price: float | None  # 今天還沒成交時為 None
    prev_close: float | None  # 除權息日是交易所算好的參考價
    open: float | None
    high: float | None
    low: float | None
    volume: int  # 股


@dataclass(frozen=True)
class History:
    """bars 與 dividends 都換算成現在的股數（已還原分割），沒有還原股利。splits：每 1 股舊股變成幾股。

    同一天又配股又配息時，dividends 是每 1 股「新股」的現金。
    """
    bars: list[Bar]
    dividends: dict[str, float] = field(default_factory=dict)
    splits: dict[str, float] = field(default_factory=dict)


def _num(value: Any) -> float | None:
    """正數才回傳；「-」「--」、0、NaN 都視為沒有資料。"""
    num = _signed(value)
    return num if num and num > 0 else None


def _signed(value: Any) -> float | None:
    try:
        num = float(str(value).replace(",", "").replace(" ", ""))
    except ValueError:
        return None
    return num if math.isfinite(num) else None


_turn = threading.Lock()
_next: dict[str, float] = {}


def fetch(url: str, *, timeout: float = 20.0) -> str:
    host = urlsplit(url).hostname or ""
    for last in (False, True):
        with _turn:
            start = max(time.monotonic(), _next.get(host, 0.0))
            _next[host] = start + GAPS.get(host, 0.0)
        time.sleep(max(0.0, start - time.monotonic()))
        try:
            with urlopen(Request(url, headers=HEADERS), timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except (OSError, HTTPException) as e:  # 證交所偶爾單次逾時、櫃買中心偶爾回 5xx，重試一次即可
            if last or isinstance(e, HTTPError) and e.code < 500:
                if isinstance(e, OSError):
                    raise
                raise OSError(f"{host} 傳到一半就斷線") from e
            time.sleep(1)
    raise AssertionError


def fetch_json(url: str, **kwargs: Any) -> Any:
    try:
        return json.loads(fetch(url, **kwargs))
    except json.JSONDecodeError as e:  # 連線太密時證交所會回一頁 HTML
        raise OSError(f"{urlsplit(url).hostname} 沒有回傳資料，可能暫時擋住連線") from e


@contextmanager
def _shape() -> Iterator[None]:
    """包住 fetch_*：對方回了合法但長相不對的 JSON 時，解析會撞到各種例外，統一成「格式改變」。"""
    try:
        yield
    except (AttributeError, IndexError, KeyError, TypeError) as e:
        raise RuntimeError(f"資料格式改變：{e!r}") from e


# ---------------------------------------------------------------- 即時報價


def parse_quote(item: dict[str, Any]) -> Quote | None:
    code, exchange, day = str(item.get("c") or ""), item.get("ex"), str(item.get("d") or "")
    if not code or exchange not in ("tse", "otc") or len(day) != 8:
        return None
    is_index = code == "t00"
    trade = item.get("trade") if isinstance(item.get("trade"), dict) else {}
    stamp = _num(item.get("tlong"))
    volume = _num(item.get("v"))
    return Quote(
        symbol=INDEX if is_index else f"{code}.{'TW' if exchange == 'tse' else 'TWO'}",
        name="加權指數" if is_index else str(item.get("n") or code).strip(),
        day=f"{day[:4]}-{day[4:6]}-{day[6:]}",
        time=datetime.fromtimestamp(stamp / 1000 if stamp else time.time(), TAIPEI).isoformat(timespec="seconds"),
        price=_num(item.get("z")) or _num(trade.get("z")),  # 兩筆成交之間 z 會是「-」
        prev_close=_num(item.get("y")),
        open=_num(item.get("o")), high=_num(item.get("h")), low=_num(item.get("l")),
        volume=int(volume * 1000) if volume and not is_index else 0,
    )


@_shape()
def fetch_quotes(symbols: list[str]) -> dict[str, Quote]:
    channels = []
    for s in dict.fromkeys(symbols):
        code, _, market = s.partition(".")
        channels.append("tse_t00.tw" if s == INDEX else f"{'otc' if market == 'TWO' else 'tse'}_{code}.tw")
    quotes: dict[str, Quote] = {}
    for i in range(0, len(channels), 100):  # 一次問 200 檔會失敗
        query = urlencode({"ex_ch": "|".join(channels[i : i + 100]), "json": "1", "delay": "0"})
        payload = fetch_json(f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?{query}")
        if payload.get("rtcode") != "0000":
            raise OSError(f"證交所即時報價沒有回應：{payload.get('rtmessage')}")
        for item in payload.get("msgArray") or []:
            if q := parse_quote(item):
                quotes[q.symbol] = q
    return quotes


def count_breadth(quotes: dict[str, Quote]) -> dict[str, Any] | None:
    traded = [q for q in quotes.values() if q.price and q.prev_close and q.symbol != INDEX]
    if not traded:
        return None
    last = max(q.day for q in traded)
    moves = [q.price - q.prev_close for q in traded if q.day == last]  # type: ignore[operator]
    return {"at": max(q.time for q in traded), "up": sum(m > 0 for m in moves), "down": sum(m < 0 for m in moves), "flat": sum(m == 0 for m in moves)}


def fetch_breadth(symbols: list[str]) -> dict[str, Any] | None:
    """盤中漲跌家數。沒有公開的現成數字，所以逐檔問全部上市股票的報價自己數，順利時 21 個連線、約 45 秒。

    shortcut: 證交所忙的時候最多補問 10 分鐘，各檔的時間會差幾分鐘；要更準就得換付費的即時資料。"""
    quotes: dict[str, Quote] = {}
    waiting, end = [symbols[i : i + 100] for i in range(0, len(symbols), 100)], time.monotonic() + 600
    while waiting:
        part = waiting.pop(0)
        try:
            quotes |= fetch_quotes(part)
        except OSError:  # 剛開盤時證交所很忙，常有幾批失敗：先問別批，最後再補；少一批就不能算整個股市
            if time.monotonic() > end:
                raise
            waiting.append(part)
            time.sleep(5)
    return count_breadth(quotes)


# ---------------------------------------------------------------- Yahoo 歷史日線


def _effective(day: str, bars: list[Bar]) -> str:
    """颱風休市或停牌時，除權息延到下一個有交易的日子才反映在股價上。"""
    i = bisect_left(bars, day, key=lambda b: b[0])
    return bars[i][0] if i < len(bars) else day


def parse_history(payload: dict[str, Any]) -> History:
    """Yahoo 圖表 JSON → 日線（已還原分割）、現金股利、分割（含股票股利與減資）。"""
    chart = payload["chart"]
    if chart.get("error"):
        raise ValueError(f"Yahoo 沒有這檔的資料：{chart['error'].get('description')}")
    result = (chart.get("result") or [{}])[0]

    def day_of(ts: float) -> str:
        return datetime.fromtimestamp(ts, TAIPEI).date().isoformat()

    block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    columns = [block.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
    bars: dict[str, Bar] = {}
    for ts, *raw, volume in zip(result.get("timestamp") or [], *columns):
        prices = [_num(x) for x in raw]
        if None in prices:  # 停牌或尚未成交
            continue
        o, h, l, c = (round(p, 4) for p in prices)  # type: ignore[arg-type]
        bars[day_of(ts)] = (day_of(ts), o, max(o, h, c), min(o, l, c), c, int(volume or 0))

    meta = result.get("meta") or {}
    if meta and not bars:  # 只有最新報價、沒有日線；當成歷史會把存好的 10 年蓋掉
        raise OSError("Yahoo 這次沒有給每日股價")
    # 日線陣列常比 meta 慢一天，用 meta 的收盤補上最後一根
    ts, price = meta.get("regularMarketTime"), _num(meta.get("regularMarketPrice"))
    if ts and price:
        day, price = day_of(ts), round(price, 4)
        old = bars.get(day)
        if old or day > max(bars):
            first = old[1] if old else price
            high = max(x for x in (first, price, old and old[2], _num(meta.get("regularMarketDayHigh"))) if x)
            low = min(x for x in (first, price, old and old[3], _num(meta.get("regularMarketDayLow"))) if x)
            bars[day] = (day, first, high, low, price, int(meta.get("regularMarketVolume") or (old[5] if old else 0)))
    ordered = [bars[d] for d in sorted(bars)]
    # Yahoo 偶爾有一天的價格差 100 倍；漲跌限制是 10%，不可能一天漲跌超過一倍又回到原位
    kept = [b for i, b in enumerate(ordered)
            if not 0 < i < len(ordered) - 1 or min(ordered[i - 1][4], ordered[i + 1][4]) / 2 < b[4] < max(ordered[i - 1][4], ordered[i + 1][4]) * 2]
    # 事件保留原本的日期：Yahoo 漏掉那天的股價時，之後會用官方價格補上
    events = result.get("events") or {}
    splits = {day_of(e["date"]): e["numerator"] / e["denominator"] for e in (events.get("splits") or {}).values()
              if _num(e.get("numerator")) and _num(e.get("denominator"))}
    # 同一天又配股又配息時，Yahoo 給的是每 1 股舊股的現金（2026 年 4 筆都是），換算成每 1 股新股才和股價一致
    dividends = {(day := day_of(e["date"])): round(e["amount"] / splits.get(day, 1.0), 6)
                 for e in (events.get("dividends") or {}).values() if _num(e.get("amount"))}
    return History(kept, dividends, splits)


@_shape()
def fetch_history(symbol: str, years: int = 10) -> History:
    now = int(time.time())
    query = urlencode({"period1": now - int(years * 365.25 * 86400), "period2": now, "interval": "1d", "events": "div,splits"})
    try:
        payload = fetch_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?{query}")
    except HTTPError as e:
        if e.code == 404:
            raise ValueError("Yahoo 沒有這檔的資料，可能已經下市或代號不對") from e
        raise
    history = parse_history(payload)
    if not history.bars:
        raise ValueError("Yahoo 沒有這檔的股價")
    return history


def parse_official_month(symbol: str, payload: dict[str, Any]) -> list[Bar]:
    bars: list[Bar] = []
    if payload.get("stat") not in ("OK", "ok"):  # 該月沒有資料
        return bars
    if symbol == INDEX:
        rows = [(*r, "0") for r in _table(payload, "日期", "開盤指數", "最高指數", "最低指數", "收盤指數")]
        unit = 0
    elif symbol.endswith(".TWO"):  # 欄名 2016 年是「成交仟股」，現在是「成交張數」
        names = [re.sub(r"\s", "", f) for f in payload["tables"][0]["fields"]]
        rows, unit = _table(payload, "日期", "開盤", "最高", "最低", "收盤", "成交張數" if "成交張數" in names else "成交仟股"), 1000
    else:
        rows, unit = _table(payload, "日期", "開盤價", "最高價", "最低價", "收盤價", "成交股數"), 1
    for day, *raw, volume in rows:
        prices = [_num(p) for p in raw]
        if None not in prices:  # 當天沒有成交
            bars.append((_roc_dates(day)[0], *prices, int(_signed(volume) or 0) * unit))  # type: ignore[arg-type]
    return bars


@_shape()
def fetch_official_month(symbol: str, month: str) -> list[Bar]:
    """官方單月日成交（month 為 YYYY-MM），用來補 Yahoo 漏掉的交易日；價格沒有還原分割。"""
    code, _, market = symbol.partition(".")
    if symbol == INDEX:
        payload = _twse("TAIEX/MI_5MINS_HIST", f"{month}-01")
    elif market == "TWO":
        payload = _tpex("afterTrading/tradingStock", f"{month}-01", code=code)
    else:
        payload = _twse("afterTrading/STOCK_DAY", f"{month}-01", stockNo=code)
    return parse_official_month(symbol, payload)


# ---------------------------------------------------------------- FinMind 歷史資料


def _finmind(dataset: str, symbol: str, start: str) -> list[dict[str, Any]]:
    query = urlencode({"dataset": dataset, "data_id": "TAIEX" if symbol == INDEX else symbol.split(".")[0], "start_date": start})
    try:
        payload = fetch_json(f"https://api.finmindtrade.com/api/v4/data?{query}", timeout=60)
    except HTTPError as e:
        if e.code in (402, 403, 429):
            raise QuotaError(f"FinMind 額度用完（{e.code}）") from e
        raise
    if payload.get("status") in (402, 403, 429):
        raise QuotaError(f"FinMind 額度用完：{payload.get('msg')}")
    if payload.get("status") != 200 or "data" not in payload:
        raise RuntimeError(f"FinMind {dataset} 格式改變：{payload.get('msg')}")
    return payload["data"]


def parse_prices(rows: list[dict[str, Any]]) -> list[tuple]:
    """原始成交價（沒有還原分割），欄位和整個市場的每日收盤行情相同。"""
    out = []
    for r in rows:
        prices = [_num(r[k]) for k in ("open", "max", "min", "close")]
        if None not in prices:  # 當天沒有成交
            before = prices[3] - r["spread"]
            out.append((r["date"], None, *prices, int(r["Trading_Volume"]), float(r["Trading_money"]), round(r["spread"] / before * 100, 2) if before > 0 else None))
    return out


def parse_chips(rows: list[dict[str, Any]]) -> list[tuple]:
    """每天外資（不含外資自營商）與投信的買賣超股數。"""
    days: dict[str, list[int]] = {}
    for r in rows:
        net = days.setdefault(r["date"], [0, 0])  # 當天只有自營商買賣時，外資與投信就是 0
        if r["name"] in ("Foreign_Investor", "Investment_Trust"):
            net[r["name"] == "Investment_Trust"] += r["buy"] - r["sell"]
    return [(day, *net) for day, net in sorted(days.items())]


FINMIND = {  # 種類: (資料集, 每列要存的內容)
    "prices": ("TaiwanStockPrice", parse_prices),
    "chips": ("TaiwanStockInstitutionalInvestorsBuySell", parse_chips),
    "margin": ("TaiwanStockMarginPurchaseShortSale", lambda rows: [(r["date"], r["MarginPurchaseTodayBalance"]) for r in rows]),
    "valuation": ("TaiwanStockPER", lambda rows: [(r["date"], _num(r["PER"]), _num(r["PBR"]), _signed(r["dividend_yield"])) for r in rows]),
    "revenue": ("TaiwanStockMonthRevenue", lambda rows: [(f"{r['revenue_year']}-{r['revenue_month']:02}", r["revenue"]) for r in rows]),
    "earnings": ("TaiwanStockFinancialStatements", lambda rows: [(r["date"], r["value"]) for r in rows if r["type"] == "EPS"]),
}


@_shape()
def fetch_finmind(kind: str, symbol: str, start: str = "2016-12-01") -> list[tuple]:
    dataset, parse = FINMIND[kind]
    return parse(_finmind(dataset, symbol, start))


def fetch_fundamentals(symbol: str, start: str = "2016-12-01") -> dict[str, list[tuple]]:
    return {kind: fetch_finmind(kind, symbol, start) for kind in FINMIND if kind != "prices"}


# ---------------------------------------------------------------- 整個市場的每日檔案


def _roc_dates(text: Any) -> list[str]:
    """民國日期（1151224、115/12/24、115.12.24、116年01月07日）→ ISO。"""
    return [f"{int(y) + 1911}-{m}-{d}" for y, m, d in re.findall(r"(?<!\d)(1\d\d)\D?(\d\d)\D?(\d\d)(?!\d)", str(text))]


def _pick(rows: list[dict[str, Any]], *names: str) -> list[tuple]:
    """OpenAPI 的清單，照欄名取值。"""
    if not isinstance(rows, list) or rows and not all(n in rows[0] for n in names):
        raise RuntimeError(f"資料格式改變，找不到欄位 {'、'.join(names)}")
    return [tuple(str(r[n]).strip() for n in names) for r in rows]



def _table(payload: dict[str, Any], *names: str) -> list[tuple]:
    """找出同時有這些欄位的表，照順序取出；欄名重複時取第一個。"""
    for table in payload.get("tables") or [payload]:
        fields = [re.sub(r"\s", "", str(f)) for f in table.get("fields") or []]
        if all(n in fields for n in names):
            where = [fields.index(n) for n in names]
            return [tuple(str(row[i]).strip() for i in where) for row in table.get("data") or []]
    raise RuntimeError(f"資料格式改變，找不到欄位 {'、'.join(names)}")


def _published(payload: dict[str, Any], day: str) -> bool:
    """尚未公布或休市時：證交所只回一句話，櫃買中心回空表或別天的資料。"""
    if payload.get("date") != day.replace("-", ""):
        return False
    return any(t.get("data") for t in payload.get("tables") or [payload])


def _twse(path: str, day: str, **query: str) -> dict[str, Any]:
    return fetch_json("https://www.twse.com.tw/rwd/zh/" + path + "?" + urlencode({"response": "json", "date": day.replace("-", ""), **query}))


def _tpex(path: str, day: str, **query: str) -> dict[str, Any]:
    return fetch_json("https://www.tpex.org.tw/www/zh-tw/" + path + "?" + urlencode({"response": "json", "date": day.replace("-", "/"), **query}))


def parse_market_prices(market: str, payload: dict[str, Any]) -> list[tuple]:
    """（代號, 名稱, 開, 高, 低, 收, 股數, 成交金額, 漲跌 %）；當天沒成交的不列，除權息日的漲跌 % 是 None。"""
    if market == "TW":
        rows = _table(payload, "證券代號", "證券名稱", "開盤價", "最高價", "最低價", "收盤價", "成交股數", "成交金額", "漲跌價差", "漲跌(+/-)")
    else:
        rows = [(*r, "") for r in _table(payload, "代號", "名稱", "開盤", "最高", "最低", "收盤", "成交股數", "成交金額(元)", "漲跌")]
    out = []
    for code, name, *prices, volume, turnover, change, sign in rows:
        prices = [_num(p) for p in prices]
        if not CODE.fullmatch(code) or None in prices:
            continue
        diff = None if "X" in sign else _signed(change)
        if diff is not None and "-" in re.sub(r"<[^>]*>", "", sign):
            diff = -diff
        before = prices[3] - diff if diff is not None else 0
        out.append((f"{code}.{market}", name, *prices, int(_signed(volume) or 0), _signed(turnover) or 0.0,
                    round(diff / before * 100, 2) if before > 0 else None))
    return out



def parse_breadth(market: str, payload: dict[str, Any]) -> dict[str, int]:
    """一般股票的漲跌家數（不含 ETF 與權證），up 與 down 已包含漲停與跌停。"""
    if market == "TW":
        counts = {kind[:2]: [int(n) for n in re.findall(r"\d+", stocks.replace(",", ""))] for kind, stocks in _table(payload, "類型", "股票")}
        (up, limit_up), (down, limit_down), (flat, *_) = counts["上漲"], counts["下跌"], counts["持平"]
    else:
        row = _table(payload, "上漲家數", "下跌家數", "平盤家數", "漲停家數", "跌停家數")[0]
        up, down, flat, limit_up, limit_down = (int(n.replace(",", "")) for n in row)
    return {"up": up, "down": down, "flat": flat, "limit_up": limit_up, "limit_down": limit_down}


INDUSTRY = {  # 證交所與櫃買中心共用的產業代碼
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維", "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷",
    "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業", "14": "建材營造", "15": "航運業", "16": "觀光餐旅",
    "17": "金融保險業", "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學工業", "22": "生技醫療業", "23": "油電燃氣業",
    "24": "半導體業", "25": "電腦及週邊設備業", "26": "光電業", "27": "通信網路業", "28": "電子零組件業", "29": "電子通路業",
    "30": "資訊服務業", "31": "其他電子業", "32": "文化創意業", "33": "農業科技", "35": "綠能環保", "36": "數位雲端",
    "37": "運動休閒", "38": "居家生活", "91": "存託憑證"}


def parse_sector_index(market: str, payload: dict[str, Any]) -> list[tuple]:
    """（市場, 產業名稱, 指數, 漲跌 %）；名稱和 companies.industry 相同，跨產業的合併指數不列。"""
    names = ("指數", "收盤指數", "漲跌百分比(%)") if market == "TW" else ("指數", "收市指數", "漲跌幅度(%)")
    out = {}
    for name, close, pct in _table(payload, *names):
        base = name.removesuffix("類指數")
        industry = next((i for i in INDUSTRY.values() if i in (base, base + "業", base + "工業")), None)
        if industry and _num(close):
            out[industry] = (market, industry, _num(close), 0.0 if pct == "--" else _signed(pct))  # 漲跌太小、四捨五入是 0 時寫「--」
    return list(out.values())


@_shape()
def fetch_market_prices(day: str) -> tuple[list[tuple], dict[str, dict[str, int]], list[tuple]]:
    """（收盤行情, 漲跌家數, 類股指數）；上市與上櫃都公布了才回傳，否則是空的。"""
    twse = _twse("afterTrading/MI_INDEX", day, type="ALLBUT0999")
    if not _published(twse, day):
        return [], {}, []
    tpex = {name: _tpex(f"afterTrading/{name}", day) for name in ("dailyQuotes", "highlight", "indexSummary")}
    if not all(_published(p, day) for p in tpex.values()):
        return [], {}, []
    listed, otc = parse_market_prices("TW", twse), parse_market_prices("TWO", tpex["dailyQuotes"])
    if not listed or not otc:  # 指數表先出來，個股還沒有
        return [], {}, []
    return (listed + otc,
            {"TW": parse_breadth("TW", twse), "TWO": parse_breadth("TWO", tpex["highlight"])},
            parse_sector_index("TW", twse) + parse_sector_index("TWO", tpex["indexSummary"]))


def parse_market_chips(market: str, payload: dict[str, Any]) -> list[tuple]:
    """（代號, 外資買賣超, 投信買賣超）單位股，外資不含外資自營商，和 FinMind 的歷史資料同一個算法。"""
    if market == "TW":
        rows = _table(payload, "證券代號", "外陸資買賣超股數(不含外資自營商)", "投信買賣超股數")
    else:  # 櫃買中心每一組欄名都一樣，只能照位置：外資不含自營商、外資自營商、外資合計、投信、自營商……
        table = payload["tables"][0]
        if len(table["fields"]) != 24 or any(table["fields"][i] != "買賣超股數" for i in (4, 13)):
            raise RuntimeError("櫃買中心三大法人資料格式改變")
        rows = [(str(r[0]).strip(), r[4], r[13]) for r in table["data"]]
    return [(f"{code}.{market}", int(_signed(foreign) or 0), int(_signed(trust) or 0)) for code, foreign, trust in rows if CODE.fullmatch(code)]


def parse_market_margin(market: str, payload: dict[str, Any]) -> list[tuple]:
    """（代號, 融資餘額）單位張。"""
    rows = _table(payload, "代號", "今日餘額" if market == "TW" else "資餘額")  # 證交所第一個「今日餘額」是融資，第二個是融券
    return [(f"{code}.{market}", int(balance)) for code, raw in rows if CODE.fullmatch(code) and (balance := _signed(raw)) is not None]


def parse_market_valuation(market: str, payload: dict[str, Any]) -> list[tuple]:
    """（代號, 本益比, 股價淨值比, 殖利率 %）；虧損的公司沒有本益比。"""
    rows = _table(payload, "證券代號" if market == "TW" else "股票代號", "本益比", "股價淨值比", "殖利率(%)")
    return [(f"{code}.{market}", _num(per), _num(pbr), _signed(rate)) for code, per, pbr, rate in rows if CODE.fullmatch(code)]


def _both(day: str, parse: Any, twse: dict[str, Any], tpex: Any) -> list[tuple]:
    if not _published(twse, day) or not _published(other := tpex(), day):
        return []
    listed, otc = parse("TW", twse), parse("TWO", other)
    return listed + otc if listed and otc else []  # 只公布一個市場時，合計表可能已經有數字


@_shape()
def fetch_market_chips(day: str) -> list[tuple]:
    return _both(day, parse_market_chips, _twse("fund/T86", day, selectType="ALLBUT0999"),
                 lambda: _tpex("insti/dailyTrade", day, type="Daily", sect="EW"))


@_shape()
def fetch_market_margin(day: str) -> list[tuple]:
    return _both(day, parse_market_margin, _twse("marginTrading/MI_MARGN", day, selectType="ALL"), lambda: _tpex("margin/balance", day))


@_shape()
def fetch_market_valuation(day: str) -> list[tuple]:
    return _both(day, parse_market_valuation, _twse("afterTrading/BWIBBU_d", day, selectType="ALL"), lambda: _tpex("afterTrading/peQryDate", day))


# ---------------------------------------------------------------- 10 年回推用：官方的除權息、減資、分割結果

Event = tuple[str, str, float, float]  # 代號、日期、每 1 股舊股發多少現金、變成幾股


def _amounts(cells: tuple) -> list[float]:
    """「6 元／股」→ 6.0；空白 → 0"""
    return [float(m[0].replace(",", "")) if (m := re.search(r"[\d,]+(\.\d+)?", c)) else 0.0 for c in cells]


def parse_tpex_events(payload: dict[str, Any]) -> list[Event]:
    return [(f"{code}.TWO", _roc_dates(day)[0], _signed(cash) or 0.0, 1 + (_signed(free) or 0.0) / 1000)
            for code, day, cash, free in _table(payload, "代號", "除權息日期", "現金股利", "每仟股無償配股")]


def parse_tpex_reductions(payload: dict[str, Any]) -> list[Event]:
    out = []
    for code, day, detail in _table(payload, "股票代號", "恢復買賣日期", "詳細資料"):
        cells = dict(re.findall(r"<th>(.*?):</th><td>(.*?)</td>", detail))
        ratio, refund = _amounts((cells["每壹仟股換發新股票"], cells["每股退還股款"]))
        out.append((f"{code}.TWO", _roc_dates(day)[0], refund, ratio / 1000))
    return out


@_shape()
def fetch_events(year: int, codes: set[str]) -> list[Event]:
    """整個市場一年內的除權息、減資與分割。證交所的配股明細要一檔一檔查，只查 codes 裡的代號。"""
    first, last = f"{year}0101", f"{year}1231"

    def twse(path: str, *names: str) -> list[tuple]:
        payload = fetch_json(f"https://www.twse.com.tw/rwd/zh/{path}?" + urlencode({"response": "json", "startDate": first, "endDate": last}))
        return _table(payload, *names) if payload.get("data") else []  # 那一年沒有就沒有欄名

    def detail(path: str, code: str, *names: str, **query: str) -> list[float]:
        payload = fetch_json(f"https://www.twse.com.tw/rwd/zh/{path}?" + urlencode({"response": "json", "STK_NO": code, **query}))
        return _amounts(_table(payload, *names)[0])

    def tpex(path: str) -> dict[str, Any]:
        return fetch_json(f"https://www.tpex.org.tw/www/zh-tw/{path}?" + urlencode({"response": "json", "startDate": f"{year}/01/01", "endDate": f"{year}/12/31"}))

    events = parse_tpex_events(tpex("bulletin/exDailyQ")) + parse_tpex_reductions(tpex("bulletin/revivt"))
    # 「減除股利參考價」不含現金增資：沒有參加增資的人，持股和現金都沒有變
    for code, day, before, after, kind in twse("exRight/TWT49U", "股票代號", "資料日期", "除權息前收盤價", "減除股利參考價", "權/息"):
        price, reference = _num(before), _num(after)
        if code not in codes or not price or not reference:
            continue
        day = _roc_dates(day)[0]
        if kind == "權息":
            cash, free = detail("exRight/TWT49UDetail", code, "(每股配發現金股利)除息", "A.按普通股股東持股比例每千股無償配股", T1=day.replace("-", ""))
            events.append((f"{code}.TW", day, cash, 1 + free / 1000))
        else:
            events.append((f"{code}.TW", day, price - reference, 1.0) if kind == "息" else (f"{code}.TW", day, 0.0, price / reference))
    for code, day, more in twse("reducation/TWTAUU", "股票代號", "恢復買賣日期", "詳細資料"):
        if code in codes:
            ratio, refund, cash = detail("reducation/TWTAVUDetail", code, "每壹仟股換發新股票：", "每股退還股款：", "原股每股配發現金股利：", FILE_DATE=more.split(",")[1])
            events.append((f"{code}.TW", _roc_dates(day)[0], refund + cash, ratio / 1000))
    for path, name in (("change/TWTB8U", "股票代號"), ("split/TWTCAU", "ETF代號")):
        for code, day, before, after in twse(path, name, "恢復買賣日期", "停止買賣前收盤價格", "恢復買賣參考價"):
            events.append((f"{code}.TW", _roc_dates(day)[0], 0.0, round((_num(before) or 1) / (_num(after) or 1), 2)))
    return events


def adjust(bars: list[Bar], events: list[Event]) -> History:
    """原始成交價＋官方事件 → 和 Yahoo 相同的換算方式，但減資退還的現金也算股利。"""
    splits: dict[str, float] = {}
    cash: dict[str, float] = {}
    for _, day, amount, ratio in events:  # 同一天可能有兩個事件
        if bars and bars[0][0] < day <= bars[-1][0]:
            day = _effective(day, bars)
            splits[day] = splits.get(day, 1.0) * ratio
            cash[day] = cash.get(day, 0.0) + amount

    def after(day: str, same: bool) -> float:
        return math.prod(r for d, r in splits.items() if d > day or same and d == day)

    return History(
        [(b[0], *(round(p / after(b[0], False), 4) for p in b[1:5]), round(b[5] * after(b[0], False))) for b in bars],
        {d: round(a / after(d, True), 6) for d, a in cash.items() if a > 0},  # 現金照舊股數發，當天的配股也要換算
        {d: r for d, r in splits.items() if r != 1})


# ---------------------------------------------------------------- 公司、營收、警示、除權息、休市日


def _openapi(name: str) -> list[dict[str, Any]]:
    host = "https://openapi.twse.com.tw/v1/opendata/" if name.endswith("_L") else "https://www.tpex.org.tw/openapi/v1/"
    return fetch_json(host + name, timeout=60)


def parse_revenue(market: str, rows: list[dict[str, Any]]) -> list[tuple]:
    """（代號, 月份, 營收元）；同時帶出去年同月，沒有歷史資料的股票也算得出年增率。"""
    out = []
    for code, month, amount, last_year in _pick(rows, "公司代號", "資料年月", "營業收入-當月營收", "營業收入-去年當月營收"):
        year, m = int(month[:-2]) + 1911, month[-2:]
        for y, value in ((year, _signed(amount)), (year - 1, _signed(last_year))):
            if CODE.fullmatch(code) and value is not None:
                out.append((f"{code}.{market}", f"{y}-{m}", value * 1000))
    return out


@_shape()
def fetch_latest_revenue() -> list[tuple]:
    return parse_revenue("TW", _openapi("t187ap05_L")) + parse_revenue("TWO", _openapi("mopsfin_t187ap05_O"))


def parse_companies(market: str, companies: list[dict[str, Any]], funds: list[dict[str, Any]]) -> list[tuple]:
    if market == "TW":
        rows, etfs = _pick(companies, "公司代號", "公司簡稱", "產業別"), _pick(funds, "基金代號", "基金簡稱")
    else:
        rows = _pick(companies, "SecuritiesCompanyCode", "CompanyAbbreviation", "SecuritiesIndustryCode")
        etfs = [r for r in _pick(funds, "SecuritiesCompanyCode", "CompanyName") if r[0].startswith("00")]
    rows += [(code, name, "ETF") for code, name in etfs]
    return [(f"{code}.{market}", name, INDUSTRY.get(kind, "ETF" if kind == "ETF" else "其他"), market) for code, name, kind in rows if CODE.fullmatch(code)]


@_shape()
def fetch_companies() -> list[tuple[str, str, str, str]]:
    """（代號, 名稱, 產業, TW 上市或 TWO 上櫃），含 ETF。"""
    return (parse_companies("TW", _openapi("t187ap03_L"), _openapi("t187ap47_L"))
            + parse_companies("TWO", _openapi("mopsfin_t187ap03_O"), _openapi("tpex_mainboard_quotes")))


def parse_warnings(market: str, kind: str, payload: Any) -> list[tuple[str, str, str, str, str]]:
    """（代號, notice 注意或 punish 處置, 開始日, 結束日, 交易所原文）"""
    if isinstance(payload, dict) and payload.get("stat") == "OK" and "fields" not in payload:  # 今天沒有任何一檔
        return []
    if market == "TW":
        rows = _table(payload, "證券代號", *(("注意交易資訊", "日期") if kind == "notice" else ("處置內容", "處置起迄時間")))
    else:
        rows = _pick(payload, "SecuritiesCompanyCode", *(("TradingInformation", "Date") if kind == "notice" else ("DisposalCondition", "DispositionPeriod")))
    return [(f"{code}.{market}", kind, days[0], days[-1], re.sub(r"\s+", " ", text).strip())
            for code, text, period in rows if CODE.fullmatch(code) and (days := _roc_dates(period))]


@_shape()
def fetch_warnings() -> list[tuple[str, str, str, str, str]]:
    twse = "https://www.twse.com.tw/rwd/zh/announcement/"
    return [row for market, kind, payload in (
        ("TW", "notice", lambda: fetch_json(twse + "notice?response=json")),
        ("TW", "punish", lambda: fetch_json(twse + "punish?response=json")),
        ("TWO", "notice", lambda: _openapi("tpex_trading_warning_information")),
        ("TWO", "punish", lambda: _openapi("tpex_disposal_information")),
    ) for row in parse_warnings(market, kind, payload())]


def parse_exdates(market: str, payload: Any) -> list[tuple[str, str, str, float | None, float | None]]:
    """（代號, 除權息日, 息／權／權息, 每股現金, 每 1 股配幾股）；還沒公告的是 None。

    「權」也包含現金增資：那時配股率是 0，持股不會變多。
    """
    if market == "TW":
        rows = _table(payload, "股票代號", "除權除息日期", "除權息", "現金股利", "無償配股率")
    else:
        rows = _pick(payload, "SecuritiesCompanyCode", "ExRrightsExDividendDate", "ExRrightsExDividend", "CashDividend", "StockDividendRatio")
    return [(f"{code}.{market}", days[0], kind.replace("除", ""), _num(cash) if "息" in kind else 0.0, _signed(stock))
            for code, day, kind, cash, stock in rows if CODE.fullmatch(code) and (days := _roc_dates(day))]


@_shape()
def fetch_exdates() -> list[tuple[str, str, str, float | None, float | None]]:
    return (parse_exdates("TW", fetch_json("https://www.twse.com.tw/rwd/zh/exRight/TWT48U?response=json"))
            + parse_exdates("TWO", _openapi("tpex_exright_prepost")))


def parse_holidays(payload: dict[str, Any]) -> dict[str, str]:
    """年度開休市表同時列出「開始／最後交易日」，那些是正常交易日，要排除。"""
    return {day: name for day, name in _table(payload, "日期", "名稱")
            if re.fullmatch(r"\d{4}-\d\d-\d\d", day) and "開始交易" not in name and "最後交易" not in name}


@_shape()
def fetch_holidays(year: int) -> dict[str, str]:
    payload = _twse("holidaySchedule/holidaySchedule", f"{year}-01-01")
    if int(payload.get("queryYear") or 0) != year or not payload.get("data"):
        raise RuntimeError(f"證交所尚未公布 {year} 年休市日")
    return parse_holidays(payload)
