"""臺灣證券交易所「基本市況報導」即時報價（上市／上櫃，含最佳五檔）與年度開休市表。免金鑰。"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.adapters.base import Quote
from app.core.market_calendar import TAIPEI_TZ, parse_twse_holidays

MIS_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
HOLIDAY_URL = "https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule"
DAILY_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
INDEX_DAILY_URL = "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST"
OTC_DAILY_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json"}
INDEX_SYMBOL = "^TWII"
BATCH_SIZE = 40


@dataclass(frozen=True)
class BookQuote:
    """單一標的即時快照。五檔數量已換算成「股」。"""

    symbol: str
    name: str
    trade_date: str  # YYYY-MM-DD（台北）
    trade_time: str  # ISO-8601 UTC
    price: float | None  # 今天最近一筆成交價；今天還沒成交則為 None
    prev_close: float | None
    open: float | None
    high: float | None
    low: float | None
    volume: int
    limit_up: float | None  # None 代表無漲跌幅限制
    limit_down: float | None
    asks: list[tuple[float, int]] = field(default_factory=list)
    bids: list[tuple[float, int]] = field(default_factory=list)

    @property
    def reference_price(self) -> float | None:
        return self.price if self.price is not None else self.prev_close

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _num(value: Any) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num > 0 else None


def _levels(prices: Any, sizes: Any) -> list[tuple[float, int]]:
    out: list[tuple[float, int]] = []
    for p, s in zip(str(prices or "").split("_"), str(sizes or "").split("_")):
        price, size = _num(p), _num(s)
        if price is not None and size is not None:
            out.append((price, int(size) * 1000))
    return out


def parse_mis_item(item: dict[str, Any]) -> BookQuote | None:
    code, exchange = str(item.get("c") or "").strip(), str(item.get("ex") or "").strip()
    day = str(item.get("d") or "")
    if not code or exchange not in ("tse", "otc") or len(day) != 8:
        return None
    is_index = code == "t00"
    symbol = INDEX_SYMBOL if is_index else f"{code}.{'TW' if exchange == 'tse' else 'TWO'}"

    # z 在兩筆成交之間會是 "-"，此時改用 trade.z（最近一筆成交）
    trade = item.get("trade") if isinstance(item.get("trade"), dict) else {}
    price = _num(item.get("z")) or _num(trade.get("z"))
    limit_up, limit_down = _num(item.get("u")), _num(item.get("w"))
    if (limit_up is not None and limit_up >= 99999) or (limit_down is not None and limit_down < 0.02):
        limit_up = limit_down = None  # 國外成分／債券 ETF 無漲跌幅限制，官方以 99999.95 / 0.01 表示

    ts = _num(item.get("tlong"))
    traded_at = datetime.fromtimestamp(ts / 1000, tz=timezone.utc) if ts else datetime.now(timezone.utc)
    volume = _num(item.get("v"))
    return BookQuote(
        symbol=symbol,
        name=str(item.get("n") or code).strip(),
        trade_date=f"{day[:4]}-{day[4:6]}-{day[6:]}",
        trade_time=traded_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        price=price,
        prev_close=_num(item.get("y")),
        open=_num(item.get("o")),
        high=_num(item.get("h")),
        low=_num(item.get("l")),
        volume=int(volume) * 1000 if volume and not is_index else 0,
        limit_up=limit_up,
        limit_down=limit_down,
        asks=[] if is_index else _levels(item.get("a"), item.get("f")),
        bids=[] if is_index else _levels(item.get("b"), item.get("g")),
    )


def to_channel(symbol: str) -> str | None:
    if symbol == INDEX_SYMBOL:
        return "tse_t00.tw"
    code, _, suffix = symbol.partition(".")
    if suffix == "TW":
        return f"tse_{code}.tw"
    if suffix == "TWO":
        return f"otc_{code}.tw"
    return None


def parse_daily_rows(symbol: str, payload: dict[str, Any]) -> list[Quote]:
    """解析證交所／櫃買月成交表；停牌日的「--」會略過。"""
    table = (payload.get("tables") or [payload])[0]
    is_index = symbol == INDEX_SYMBOL
    out: list[Quote] = []
    for row in table.get("data") or []:
        cells = [str(c).replace(",", "").strip() for c in row]
        prices = [_num(c) for c in (cells[1:5] if is_index else cells[3:7])]
        year, month, day = (int(x) for x in cells[0].rstrip("＊*").split("/"))
        if len(prices) != 4 or None in prices:
            continue
        volume = 0 if is_index else int(float(cells[1])) * (1000 if symbol.endswith(".TWO") else 1)
        # 與 Yahoo 日線相同的時間戳（09:00 台北），才會落在同一根 K 棒
        stamp = datetime(year + 1911, month, day, 1, tzinfo=timezone.utc)
        out.append(Quote(symbol, stamp, *prices, volume=volume, source="yahoo"))  # type: ignore[arg-type]
    return out


class TwseRealtimeAdapter:
    def __init__(self, *, timeout_sec: float = 8.0, opener: Callable[..., Any] | None = None) -> None:
        self.timeout_sec = timeout_sec
        self._opener = opener or urlopen

    def _get_json(self, url: str) -> dict[str, Any]:
        for attempt in (0, 1):
            try:
                with self._opener(Request(url, headers=HEADERS), timeout=self.timeout_sec) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "replace"))
                break
            except OSError:  # 證交所偶爾單次逾時，重試一次即可
                if attempt:
                    raise
                time.sleep(0.5)
        if not isinstance(payload, dict):
            raise ValueError("證交所回傳格式異常")
        return payload

    def fetch_books(self, symbols: list[str]) -> dict[str, BookQuote]:
        """批次抓即時快照。查無資料（例如興櫃）的標的不會出現在結果中。"""
        channels = [c for c in (to_channel(s) for s in dict.fromkeys(symbols)) if c]
        books: dict[str, BookQuote] = {}
        for i in range(0, len(channels), BATCH_SIZE):
            query = urlencode({"ex_ch": "|".join(channels[i : i + BATCH_SIZE]), "json": "1", "delay": "0"})
            payload = self._get_json(f"{MIS_URL}?{query}")
            if str(payload.get("rtcode") or "0000") != "0000":
                raise RuntimeError(f"證交所即時報價異常：{payload.get('rtmessage')}")
            for item in payload.get("msgArray") or []:
                book = parse_mis_item(item) if isinstance(item, dict) else None
                if book is not None:
                    books[book.symbol] = book
        return books

    def fetch_daily(self, symbol: str, month: str) -> list[Quote]:
        """官方單月日成交（month 為 YYYY-MM），用來補 Yahoo 漏掉的交易日。價格未還原分割。"""
        code, _, market = symbol.partition(".")
        if symbol == INDEX_SYMBOL:
            url = f"{INDEX_DAILY_URL}?{urlencode({'date': month.replace('-', '') + '01', 'response': 'json'})}"
        elif market == "TWO":
            url = f"{OTC_DAILY_URL}?{urlencode({'code': code, 'date': month.replace('-', '/') + '/01', 'response': 'json'})}"
        else:
            url = f"{DAILY_URL}?{urlencode({'date': month.replace('-', '') + '01', 'stockNo': code, 'response': 'json'})}"
        return parse_daily_rows(symbol, self._get_json(url))

    def fetch_holidays(self, year: int) -> dict[str, str]:
        payload = self._get_json(f"{HOLIDAY_URL}?{urlencode({'response': 'json', 'date': f'{year}0101'})}")
        if payload.get("stat") != "ok" or int(payload.get("queryYear") or 0) != year:
            raise RuntimeError(f"證交所尚未公布 {year} 年開休市日期")
        holidays = parse_twse_holidays(payload)
        if not holidays:
            raise RuntimeError(f"證交所 {year} 年開休市表為空")
        return holidays


__all__ = ["BookQuote", "INDEX_SYMBOL", "TAIPEI_TZ", "TwseRealtimeAdapter", "parse_mis_item", "to_channel"]
