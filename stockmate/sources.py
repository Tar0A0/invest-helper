"""外部資料來源（都不需要金鑰）：證交所即時報價與休市表、Yahoo 日線、Yahoo 奇摩類股。"""

from __future__ import annotations

import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from html import unescape
from typing import Any, Callable, Iterator
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from stockmate.market import INDEX, TAIPEI

Bar = tuple[str, float, float, float, float, int]  # 日期、開、高、低、收、量（股）
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    day: str
    time: str  # 台北時間 ISO 字串
    price: float | None  # 今天還沒成交時為 None
    prev_close: float | None
    open: float | None
    high: float | None
    low: float | None
    volume: int


def _num(value: Any) -> float | None:
    """正數才回傳；「-」「--」、0、NaN 都視為沒有資料。"""
    try:
        num = float(str(value).replace(",", ""))
    except ValueError:
        return None
    return num if math.isfinite(num) and num > 0 else None


def fetch(url: str, *, timeout: float = 8.0, opener: Callable[..., Any] = urlopen) -> str:
    for last in (False, True):
        try:
            with opener(Request(url, headers=HEADERS), timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except HTTPError:
            raise
        except OSError:  # 證交所偶爾單次逾時，重試一次即可
            if last:
                raise
            time.sleep(0.5)
    raise AssertionError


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
        volume=int(volume) * 1000 if volume and not is_index else 0,
    )


def fetch_quotes(symbols: list[str]) -> dict[str, Quote]:
    channels = []
    for s in dict.fromkeys(symbols):
        code, _, market = s.partition(".")
        channels.append("tse_t00.tw" if s == INDEX else f"{'otc' if market == 'TWO' else 'tse'}_{code}.tw")
    quotes: dict[str, Quote] = {}
    for i in range(0, len(channels), 40):
        query = urlencode({"ex_ch": "|".join(channels[i : i + 40]), "json": "1", "delay": "0"})
        payload = json.loads(fetch(f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?{query}"))
        for item in payload.get("msgArray") or []:
            if q := parse_quote(item):
                quotes[q.symbol] = q
    return quotes


def parse_holidays(payload: dict[str, Any]) -> dict[str, str]:
    """年度開休市表同時列出「開始／最後交易日」，那些是正常交易日，要排除。"""
    return {
        row[0]: row[1] for row in payload.get("data") or []
        if re.fullmatch(r"\d{4}-\d\d-\d\d", str(row[0])) and "開始交易" not in row[1] and "最後交易" not in row[1]
    }


def fetch_holidays(year: int) -> dict[str, str]:
    payload = json.loads(fetch(f"https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json&date={year}0101"))
    if int(payload.get("queryYear") or 0) != year or not payload.get("data"):
        raise RuntimeError(f"證交所尚未公布 {year} 年休市日")
    return parse_holidays(payload)


# ---------------------------------------------------------------- 歷史日線


def parse_history(payload: dict[str, Any]) -> tuple[list[Bar], dict[str, float]]:
    """Yahoo 圖表 JSON → 日線（已還原分割）與現金股利。"""
    chart = payload.get("chart") or {}
    if chart.get("error"):
        raise ValueError(f"Yahoo 沒有這檔的資料：{chart['error'].get('description')}")
    result = (chart.get("result") or [{}])[0]

    def day_of(ts: int) -> str:
        return datetime.fromtimestamp(ts, TAIPEI).date().isoformat()

    block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    columns = [block.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
    bars: dict[str, Bar] = {}
    for ts, o, h, l, c, v in zip(result.get("timestamp") or [], *columns):
        prices = [_num(x) for x in (o, h, l, c)]
        if None in prices:  # 停牌或尚未成交
            continue
        o, h, l, c = (round(p, 4) for p in prices)  # type: ignore[arg-type]
        bars[day_of(ts)] = (day_of(ts), o, max(o, h, c), min(o, l, c), c, int(v or 0))

    # 日線陣列常比 meta 慢一天，用 meta 的收盤補上最後一根
    meta = result.get("meta") or {}
    ts, price = meta.get("regularMarketTime"), _num(meta.get("regularMarketPrice"))
    if ts and price:
        day, price = day_of(ts), round(price, 4)
        old = bars.get(day)
        if old or not bars or day > max(bars):
            first = old[1] if old else price
            high = max(x for x in (first, price, old and old[2], _num(meta.get("regularMarketDayHigh"))) if x)
            low = min(x for x in (first, price, old and old[3], _num(meta.get("regularMarketDayLow"))) if x)
            bars[day] = (day, first, high, low, price, int(meta.get("regularMarketVolume") or (old[5] if old else 0)))
    events = (result.get("events") or {}).get("dividends") or {}
    dividends = {day_of(e["date"]): e["amount"] for e in events.values() if e.get("date") and _num(e.get("amount"))}
    return [bars[d] for d in sorted(bars)], dividends


def fetch_history(symbol: str, years: int = 10) -> tuple[list[Bar], dict[str, float]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?range={years}y&interval=1d&events=div"
    return parse_history(json.loads(fetch(url, timeout=12)))


def parse_official_month(symbol: str, payload: dict[str, Any]) -> list[Bar]:
    table = (payload.get("tables") or [payload])[0]
    bars: list[Bar] = []
    for row in table.get("data") or []:
        cells = [str(c).replace(",", "").strip() for c in row]
        prices = [_num(c) for c in (cells[1:5] if symbol == INDEX else cells[3:7])]
        if len(prices) != 4 or None in prices:
            continue
        year, month, day = (int(x) for x in cells[0].rstrip("＊*").split("/"))
        volume = 0 if symbol == INDEX else int(float(cells[1])) * (1000 if symbol.endswith(".TWO") else 1)
        bars.append((date(year + 1911, month, day).isoformat(), *prices, volume))  # type: ignore[arg-type]
    return bars


def fetch_official_month(symbol: str, month: str) -> list[Bar]:
    """官方單月日成交（month 為 YYYY-MM），用來補 Yahoo 漏掉的交易日。"""
    code, _, market = symbol.partition(".")
    if symbol == INDEX:
        url = f"https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?response=json&date={month.replace('-', '')}01"
    elif market == "TWO":
        url = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?response=json&code={code}&date={quote(month.replace('-', '/') + '/01')}"
    else:
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?response=json&stockNo={code}&date={month.replace('-', '')}01"
    return parse_official_month(symbol, json.loads(fetch(url)))


# ---------------------------------------------------------------- 注意股與處置股


def _roc_dates(text: Any) -> list[str]:
    """民國日期（1151224、115/12/24、115.12.24、116年01月07日）→ ISO。"""
    return [f"{int(y) + 1911}-{m}-{d}" for y, m, d in re.findall(r"(?<!\d)(1\d\d)\D?(\d\d)\D?(\d\d)(?!\d)", str(text))]


def parse_warnings(market: str, kind: str, payload: Any) -> list[tuple[str, str, str, str, str]]:
    """（代號, notice 或 punish, 開始日, 結束日, 交易所原文）"""
    suffix = {"TWSE": ".TW", "TPEX": ".TWO"}[market]
    if market == "TWSE":
        columns = (1, 4, 5) if kind == "notice" else (2, 8, 6)
        rows = [[row[i] for i in columns] for row in payload.get("data") or []]
    else:
        keys = ("TradingInformation", "Date") if kind == "notice" else ("DisposalCondition", "DispositionPeriod")
        rows = [[row["SecuritiesCompanyCode"], *(row[k] for k in keys)] for row in payload]
    out = []
    for code, text, period in rows:
        if code and (days := _roc_dates(period)):
            out.append((f"{code}{suffix}", kind, days[0], days[-1], re.sub(r"\s+", " ", str(text)).strip()))
    return out


WARNING_URLS = {
    ("TWSE", "notice"): "https://www.twse.com.tw/rwd/zh/announcement/notice?response=json",
    ("TWSE", "punish"): "https://www.twse.com.tw/rwd/zh/announcement/punish?response=json",
    ("TPEX", "notice"): "https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_information",
    ("TPEX", "punish"): "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information",
}


def fetch_warnings(market: str, kind: str) -> list[tuple[str, str, str, str, str]]:
    return parse_warnings(market, kind, json.loads(fetch(WARNING_URLS[market, kind], timeout=15)))


def parse_exdates(market: str, payload: Any) -> list[tuple[str, str, str, float | None]]:
    """（代號, 除權息日, 息／權／權息, 每股現金股利；尚未公告時為 None）"""
    if market == "TWSE":
        rows = [(f"{r[1]}.TW", r[0], r[3], r[7]) for r in payload.get("data") or []]
    else:
        rows = [(f"{r['SecuritiesCompanyCode']}.TWO", r["ExRrightsExDividendDate"], r["ExRrightsExDividend"].replace("除", ""), r["CashDividend"]) for r in payload]
    return [(symbol, days[0], kind, _num(cash)) for symbol, day, kind, cash in rows if (days := _roc_dates(day))]


def fetch_exdates() -> list[tuple[str, str, str, float | None]]:
    urls = {"TWSE": "https://www.twse.com.tw/rwd/zh/exRight/TWT48U?response=json", "TPEX": "https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost"}
    return [row for market, url in urls.items() for row in parse_exdates(market, json.loads(fetch(url, timeout=15)))]


# ---------------------------------------------------------------- 類股

SECTOR_PAGE = "https://tw.stock.yahoo.com/class"
SECTOR_API = "https://tw.stock.yahoo.com/_td-stock/api/resource/StockServices.getClassQuotes"
_SKIP = re.compile(r"認購|認售|牛證|熊證|公司債")  # 權證與債券每類近千檔，對判斷類股強弱沒有意義


def parse_sectors(html: str) -> list[dict[str, str]]:
    sectors: dict[str, dict[str, str]] = {}
    for href, text in re.findall(r'<a\b[^>]*?href="([^"]*/class-quote\?[^"]*)"[^>]*>(.*?)</a>', html, re.S):
        query = {k: v[0] for k, v in parse_qs(urlsplit(unescape(href)).query).items()}
        name = unescape(re.sub(r"<[^>]+>", "", text)).strip()
        if "sectorId" in query and query.get("exchange") in ("TAI", "TWO"):
            group = "上市" if query["exchange"] == "TAI" else "上櫃"
            path = f";exchange={query['exchange']};sectorId={quote(query['sectorId'], safe='')}"
        elif "category" in query and "categoryLabel" in query:
            group, category = query["categoryLabel"], quote(query["category"], safe="")
            path = f";category={category};categoryLabel={quote(group, safe='')};categoryName={category}"
        else:
            continue
        if name and not _SKIP.search(name):
            sectors.setdefault(path, {"key": path, "grp": group, "name": name})
    return list(sectors.values())


def _signed(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("raw")
    try:
        num = float(str(value).replace(",", "").rstrip("%"))
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def fetch_sector_stocks(path: str) -> list[tuple[str, str, float | None, float | None, float | None]]:
    """（代號、名稱、價格、漲跌幅 %、成交值百萬）"""
    stocks: dict[str, tuple] = {}
    offset, seen = 0, set()
    while offset not in seen and len(seen) < 30:
        seen.add(offset)
        data = json.loads(fetch(f"{SECTOR_API};offset={offset}{path}?intl=tw&lang=zh-Hant-TW&region=TW", timeout=12))
        for item in data.get("list") or []:
            if symbol := str(item.get("symbol") or ""):
                stocks[symbol] = (symbol, str(item.get("symbolName") or symbol), _signed(item.get("price")),
                                  _signed(item.get("changePercent")), _signed(item.get("turnoverM")))
        offset = int((data.get("pagination") or {}).get("nextOffset") or 0)
    return list(stocks.values())


def fetch_all_sectors() -> Iterator[tuple[int, dict[str, str], list[tuple] | None]]:
    """逐一產出（總數、類股、成分股）；單一類股失敗或空白時成分股為 None。"""
    sectors = parse_sectors(fetch(SECTOR_PAGE, timeout=12))
    if not sectors:
        raise RuntimeError("Yahoo 類股頁面改版，無法解析")

    def load(sector: dict[str, str]) -> tuple[dict[str, str], list[tuple] | None]:
        try:
            return sector, fetch_sector_stocks(sector["key"]) or None
        except (OSError, ValueError):
            return sector, None

    with ThreadPoolExecutor(6) as pool:
        for sector, stocks in pool.map(load, sectors):
            yield len(sectors), sector, stocks
