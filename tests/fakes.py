"""離線測試共用：固定時鐘、假的 Yahoo 歷史與假的證交所即時報價。"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

from app.adapters.base import Quote
from app.adapters.twse import INDEX_SYMBOL, BookQuote
from app.core.market_calendar import TAIPEI_TZ

TODAY = date(2026, 12, 24)  # 週四、交易日；隔天行憲紀念日休市
HOLIDAYS = {"2026-12-25": "行憲紀念日", "2027-01-01": "開國紀念日"}


def taipei(hour: int, minute: int = 0, day: date = TODAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TAIPEI_TZ).astimezone(timezone.utc)


def trading_days(count: int, end: date = TODAY - timedelta(days=1)) -> list[date]:
    days: list[date] = []
    while len(days) < count:
        if end.weekday() < 5:
            days.append(end)
        end -= timedelta(days=1)
    return days[::-1]


def make_bars(symbol: str, last_close: float, count: int = 200, end: date = TODAY - timedelta(days=1)) -> list[Quote]:
    """溫和波動、最後一根收在 last_close 的日線。"""
    raw = [100 + i * 0.05 + 3 * math.sin(i / 7) for i in range(count)]
    scale = last_close / raw[-1]
    out = []
    for i, day in enumerate(trading_days(count, end)):
        close, opened = raw[i] * scale, raw[max(i - 1, 0)] * scale
        stamp = datetime(day.year, day.month, day.day, 1, tzinfo=timezone.utc)
        out.append(Quote(symbol, stamp, opened, max(opened, close) * 1.005, min(opened, close) * 0.995, close,
                         5_000_000 + i * 1000, "yahoo"))
    return out


def make_book(symbol: str = "2330.TW", price: float | None = 1000.0, **kw: object) -> BookQuote:
    base = 1000.0 if price is None else price
    data: dict = {
        "symbol": symbol, "name": symbol, "trade_date": TODAY.isoformat(), "trade_time": "2026-12-24T02:00:00Z",
        "price": price, "prev_close": base, "open": base, "high": base, "low": base, "volume": 1_000_000,
        "limit_up": round(base * 1.1, 2), "limit_down": round(base * 0.9, 2),
        "asks": [(base, 5000), (base + 5, 5000)], "bids": [(base - 5, 5000), (base - 10, 5000)],
    }
    return BookQuote(**{**data, **kw})


class FakeYahoo:
    def __init__(self, prices: dict[str, float] | None = None) -> None:
        self.prices = prices or {}
        self.actions: dict[str, list[dict]] = {}
        self.fail: set[str] = set()
        self.calls: list[str] = []

    def fetch_history(self, symbol: str) -> tuple[list[Quote], list[dict]]:
        self.calls.append(symbol)
        if symbol in self.fail:
            raise ConnectionError("yahoo down")
        return make_bars(symbol, self.prices.get(symbol, 1000.0)), self.actions.get(symbol, [])


class FakeRealtime:
    def __init__(self, books: dict[str, BookQuote] | None = None) -> None:
        self.books = books or {}
        self.known = {"2330.TW", "2317.TW", "2454.TW", "0050.TW", "0056.TW", INDEX_SYMBOL}
        self.down = False
        self.daily: list[Quote] = []

    def fetch_books(self, symbols: list[str]) -> dict[str, BookQuote]:
        if self.down:
            raise TimeoutError("mis down")
        return {s: self.books.get(s) or make_book(s) for s in symbols if s in self.books or s in self.known}

    def fetch_daily(self, symbol: str, month: str) -> list[Quote]:
        return [q for q in self.daily if q.symbol == symbol]

    def fetch_holidays(self, year: int) -> dict[str, str]:
        return {d: n for d, n in HOLIDAYS.items() if d.startswith(str(year))}
