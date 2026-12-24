"""台股交易行事曆：以證交所公告的開休市日期判斷今天能不能交易、目前是哪個時段。"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

TAIPEI_TZ = timezone(timedelta(hours=8))

OPEN_TIME = time(9, 0)
AUCTION_TIME = time(13, 25)  # 13:25 起進入收盤集合競價，不再逐筆撮合
CLOSE_TIME = time(13, 30)
CLOSING_PASS_END = time(13, 45)  # 收盤價公布後，留給系統做最後一次撮合的時間

SESSION_LABELS = {
    "PRE": "盤前",
    "OPEN": "盤中",
    "AUCTION": "收盤集合競價",
    "CLOSED": "已收盤",
    "HOLIDAY": "休市",
}


def now_utc(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def to_taipei(now: datetime | None = None) -> datetime:
    return now_utc(now).astimezone(TAIPEI_TZ)


def iso_utc(now: datetime | None = None) -> str:
    return now_utc(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def taipei_date_of(iso_text: str) -> str:
    """把資料庫裡的 UTC 時間字串換成台北日期（YYYY-MM-DD）。"""
    return to_taipei(datetime.fromisoformat(iso_text.replace("Z", "+00:00"))).strftime("%Y-%m-%d")


def parse_twse_holidays(payload: dict[str, Any]) -> dict[str, str]:
    """解析證交所年度開休市表，只回傳「不交易」的日期。

    公告表同時列有「開始交易日」「最後交易日」，這些是正常交易日，不能當成假日。
    """
    holidays: dict[str, str] = {}
    for row in payload.get("data") or []:
        if not isinstance(row, list) or len(row) < 2:
            continue
        day, name = str(row[0]).strip(), str(row[1]).strip()
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        if "開始交易" in name or "最後交易" in name:
            continue
        holidays[day] = name
    return holidays


class TradingCalendar:
    def __init__(self, holidays: dict[str, str] | None = None, years: set[int] | None = None) -> None:
        self.holidays = dict(holidays or {})
        self.years = set(years or set())

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> "TradingCalendar":
        rows = conn.execute("SELECT day, name FROM market_holidays;").fetchall()
        years = {int(r["year"]) for r in conn.execute("SELECT year FROM calendar_years;").fetchall()}
        return cls({r["day"]: r["name"] for r in rows}, years)

    @staticmethod
    def save_year(conn: sqlite3.Connection, year: int, holidays: dict[str, str], now: datetime | None = None) -> None:
        with conn:
            conn.execute("DELETE FROM market_holidays WHERE day LIKE ?;", (f"{year}-%",))
            conn.executemany("INSERT INTO market_holidays (day, name) VALUES (?, ?);", list(holidays.items()))
            conn.execute(
                "INSERT OR REPLACE INTO calendar_years (year, updated_at) VALUES (?, ?);", (year, iso_utc(now))
            )

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day.isoformat() not in self.holidays

    def next_trading_day(self, day: date) -> date:
        nxt = day + timedelta(days=1)
        while not self.is_trading_day(nxt):
            nxt += timedelta(days=1)
        return nxt

    def order_trade_date(self, now: datetime | None = None) -> date:
        """此刻送出的委託屬於哪一個交易日（收盤後就是下一個交易日）。"""
        tpe = to_taipei(now)
        if self.is_trading_day(tpe.date()) and tpe.time() < CLOSE_TIME:
            return tpe.date()
        return self.next_trading_day(tpe.date())

    def session(self, now: datetime | None = None) -> dict[str, Any]:
        tpe = to_taipei(now)
        day, clock = tpe.date(), tpe.time()
        reason = ""
        if not self.is_trading_day(day):
            state = "HOLIDAY"
            reason = self.holidays.get(day.isoformat(), "週末")
        elif clock < OPEN_TIME:
            state = "PRE"
        elif clock < AUCTION_TIME:
            state = "OPEN"
        elif clock < CLOSE_TIME:
            state = "AUCTION"
        else:
            state = "CLOSED"
        return {
            "state": state,
            "label": SESSION_LABELS[state],
            "reason": reason,
            "today": day.isoformat(),
            "trade_date": self.order_trade_date(now).isoformat(),
            "calendar_known": day.year in self.years,
        }
