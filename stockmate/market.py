"""台股時間與交易規則：交易日、盤別、升降單位、漲跌停、證交稅。"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
INDEX = "^TWII"
SYMBOL = re.compile(r"\^TWII|\d{4,6}[A-Z]?\.(TW|TWO)")
SETTLED = time(14, 5)  # Yahoo 台股延遲約 20 分鐘，過了這時間今天的 K 棒才算完成


def is_trading_day(day: date, holidays: dict[str, str]) -> bool:
    return day.weekday() < 5 and day.isoformat() not in holidays


def next_trading_day(day: date, holidays: dict[str, str]) -> date:
    day += timedelta(days=1)
    while not is_trading_day(day, holidays):
        day += timedelta(days=1)
    return day


def session(now: datetime, holidays: dict[str, str], index_date: str | None = None) -> dict[str, str]:
    """目前盤別。index_date 是大盤最新報價日期，用來發現颱風假這類不在年度休市表的日子。"""
    now = now.astimezone(TAIPEI)
    today, clock = now.date().isoformat(), now.time()
    if not is_trading_day(now.date(), holidays):
        return {"state": "closed", "label": f"休市（{holidays.get(today, '週末')}）"}
    if clock < time(9):
        return {"state": "closed", "label": "還沒開盤"}
    if clock >= time(9, 10) and index_date and index_date < today:
        return {"state": "closed", "label": "今天沒有開盤（可能臨時休市）"}
    if clock < time(13, 30):
        return {"state": "open", "label": "開盤中"}
    return {"state": "closed", "label": "已收盤"}


def last_settled_day(now: datetime, holidays: dict[str, str]) -> date:
    """最近一個日 K 棒已經完成的交易日。"""
    now = now.astimezone(TAIPEI)
    day = now.date() if now.time() >= SETTLED else now.date() - timedelta(days=1)
    while not is_trading_day(day, holidays):
        day -= timedelta(days=1)
    return day


def is_etf(symbol: str) -> bool:
    return symbol.startswith("00")


def sell_tax_rate(symbol: str) -> float:
    if symbol == INDEX:
        return 0.0
    if is_etf(symbol):
        return 0.0 if symbol.split(".")[0].endswith("B") else 0.001  # 債券 ETF 停徵證交稅
    return 0.001 if symbol.startswith("91") else 0.003  # 91 開頭是存託憑證（台財稅第 811672688 號函）


def tick(symbol: str, price: float) -> float:
    """升降單位：這個價位每跳一格是多少元。"""
    if symbol == INDEX:
        return 0.01
    over_1000 = 1 if datetime.now(TAIPEI).date() >= date(2027, 7, 5) else 5  # 證交所 2026-11-18 公告的新制
    steps = ((50, 0.01), (math.inf, 0.05)) if is_etf(symbol) else (
        (10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1), (math.inf, over_1000))
    return next(step for ceiling, step in steps if price < ceiling)


def round_down_to_tick(symbol: str, price: float) -> float:
    step = tick(symbol, price)
    return round(math.floor(price / step + 1e-6) * step, 2)


def price_limits(symbol: str, prev_close: float) -> tuple[float, float]:
    """（跌停價, 漲停價）"""
    # shortcut: 一律當成 10%，國外成分與槓桿 ETF 的限制其實比較寬或沒有，等練習帳戶要精準擋單時再分
    low = prev_close * 0.9
    step = tick(symbol, low)
    return round(math.ceil(low / step - 1e-6) * step, 2), round_down_to_tick(symbol, prev_close * 1.1)
