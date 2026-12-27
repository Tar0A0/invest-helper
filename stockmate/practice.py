"""三個假錢帳戶：我（me）、AI 示範（demo）、只買 0050（etf）。

帳戶的內容永遠從帳本（trades）和除權息重算；下單、成交、過期都在同一筆資料庫交易裡完成，中途當機不會少錢或重複成交。
"""

from __future__ import annotations

import json
import math
import threading
from datetime import date, datetime
from typing import Any, Callable

from stockmate import engine
from stockmate.coach import etf_kind
from stockmate.market import is_etf, price_limits, tick
from stockmate.rules import money
from stockmate.sources import Quote
from stockmate.store import Store
from stockmate.study import ETF_ONLY

ACCOUNTS = ("me", "demo", "etf")


class Practice:
    def __init__(self, store: Store, on_buy: Callable[..., float | None], review: Callable[[dict, dict], dict],
                 today_of: Callable[[], str] = lambda: "9999-12-31", effective: Callable[[str], str] = lambda d: d) -> None:
        self.store = store
        self.on_buy = on_buy  # 我買進成交時要記的停損價
        self.review = review  # 我的每一筆買賣的講評
        self.today_of = today_of
        self.effective = effective
        self.lock = threading.RLock()

    # ------------------------------------------------------------ 帳本 → 帳戶

    def events(self, symbol: str, until: str) -> list[tuple]:
        """到那天為止的除權息與分割。Yahoo 還沒更新時，先用交易所的除權息預告，免得除息當天看起來像賠錢。"""
        history = self.store.history(symbol)
        out = [(self.effective(d), s, k, v) for d, s, k, v in engine.events(symbol, history.dividends, history.splits)]
        known = [date.fromisoformat(e[0]) for e in out]
        for r in self.store.rows("SELECT * FROM exdates WHERE symbol = ? AND day <= ?", (symbol, until)):
            eff = self.effective(r["day"])
            if eff > until or any(abs((date.fromisoformat(x) - d).days) <= 3 for x in (r["day"], eff) for d in known):
                continue
            out += [(eff, symbol, "cash", r["cash"])] if r["cash"] else []
            out += [(eff, symbol, "split", 1 + r["stock_rate"])] if r["stock_rate"] else []
        return [e for e in out if e[0] <= until]

    def state(self, account: str, until: str | None = None) -> dict:
        day = self.today_of() if until is None else until
        trades = self.store.rows("SELECT * FROM trades WHERE account = ? AND day <= ? ORDER BY day, id", (account, day))
        return engine.state(trades, [e for symbol in {t["symbol"] for t in trades} for e in self.events(symbol, day)])

    def symbols(self) -> list[str]:
        """帳本或掛單裡出現的股票。賣光的也會留著：分割過的股數不能直接加減，留著比漏掉安全。"""
        return [r["symbol"] for r in self.store.rows(
            "SELECT symbol FROM trades GROUP BY account, symbol HAVING SUM(CASE side WHEN 'buy' THEN shares ELSE -shares END) != 0 "
            "UNION SELECT symbol FROM orders WHERE status = 'waiting'")]

    def bar(self, symbol: str, day: str) -> tuple | None:
        """那天（沒有交易就是之前最近一天）當時的真實價格；存的日線已經照後來的分割換算過，要還原。"""
        rows = self.store.rows("SELECT * FROM bars WHERE symbol = ? AND day <= ? ORDER BY day DESC LIMIT 1", (symbol, day))
        if not rows:
            return None
        r = rows[0]
        ratio = math.prod(s["ratio"] for s in self.store.rows("SELECT ratio FROM splits WHERE symbol = ? AND day > ?", (symbol, day)))
        return (r["day"], *(round(r[k] * ratio, 2) for k in ("open", "high", "low", "close")), r["volume"])

    # ------------------------------------------------------------ 我的單

    def order(self, now: datetime, day: str, reference: float, symbol: str, name: str, side: Any, shares: Any, limit: Any) -> int:
        """檢查後掛單。reference 是 day 那天漲跌停的計算基準（前一天收盤，除權息日已經扣掉）。"""
        if side not in ("buy", "sell"):
            raise ValueError("請選擇要買還是賣。")
        if isinstance(shares, bool) or not isinstance(shares, int) or shares < 1:
            raise ValueError("股數要填 1 以上的整數。")
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not math.isfinite(limit) or limit <= 0:
            raise ValueError("價錢要填大於 0 的數字。")
        low, high = price_limits(symbol, reference)
        if is_etf(symbol) and etf_kind(symbol) != "broad":  # 買國外股票或放大漲跌的 ETF，漲跌限制比較寬或沒有，只擋明顯填錯的
            if not reference * 0.7 <= limit <= reference * 1.3:
                raise ValueError(f"這個價錢和最近的 {money(reference)} 元差太多，請檢查是不是填錯了。")
        elif not low <= limit <= high:
            raise ValueError(f"股價一天最多漲跌 10%，所以這張單只能填 {money(low)} 到 {money(high)} 元。")
        step = tick(symbol, limit)
        if abs(limit / step - round(limit / step)) > 1e-6:
            below = math.floor(limit / step) * step
            raise ValueError(f"這個價位要照一格 {money(step)} 元填，可以改成 {money(below)} 元或 {money(below + step)} 元。")
        with self.lock:
            state = self.state("me")
            waiting = self.store.rows("SELECT * FROM orders WHERE account = 'me' AND status = 'waiting' AND side = ?", (side,))
            if side == "buy":
                kept = sum(engine.amount(o["limit_price"], o["shares"]) + engine.fee(o["limit_price"], o["shares"]) for o in waiting)
                need, cash = engine.amount(limit, shares) + engine.fee(limit, shares), state["cash"] - kept
                if need > cash:
                    note = f"（帳戶有 {money(state['cash'])} 元，等著成交的單先留了 {money(kept)} 元）" if kept else ""
                    raise ValueError(f"假錢不夠：連手續費要 {need:,} 元，現在能用的有 {money(max(0, cash))} 元{note}。")
            else:
                held = state["positions"].get(symbol, {"shares": 0})["shares"]
                free = held - sum(o["shares"] for o in waiting if o["symbol"] == symbol)
                if shares > free:
                    raise ValueError(f"你沒有{name}可以賣。" if not held else f"你有 {held:,} 股，扣掉已經在等著賣的，最多還能賣 {free:,} 股。")
            with self.store.db() as c:
                return c.execute("INSERT INTO orders (account, symbol, side, shares, limit_price, placed_at, day, status, reason) VALUES ('me', ?, ?, ?, ?, ?, ?, 'waiting', '')",
                                 (symbol, side, shares, limit, now.isoformat(timespec="seconds"), day)).lastrowid

    def cancel(self, order_id: Any) -> None:
        with self.lock, self.store.db() as c:
            if isinstance(order_id, bool) or not isinstance(order_id, int) or not c.execute(
                    "UPDATE orders SET status = 'cancelled' WHERE id = ? AND account = 'me' AND status = 'waiting'", (order_id,)).rowcount:
                raise ValueError("這張單已經成交或取消了。")

    # ------------------------------------------------------------ 成交

    def waiting(self, until: str) -> list[dict]:
        """那天要試著成交的單。預定那天臨時休市時，會留到下一個交易日。"""
        return self.store.rows("SELECT * FROM orders WHERE status = 'waiting' AND day <= ? ORDER BY side DESC, id", (until,))  # 先賣再買

    @staticmethod
    def _before_open(order: dict, day: str) -> bool:
        return order["limit_price"] is None or order["placed_at"][:16] < f"{day}T09:00"

    def _execute(self, order: dict, price: float, day: str, at: str) -> None:
        account = order["account"]
        before = self.state(account, day)
        trade = engine.settle(before, order, price, day, [e for e in self.events(order["symbol"], day) if e[0] >= order["day"]])  # 決定以後才除權息的，停損價要跟著調
        with self.store.db() as c:
            if not c.execute("UPDATE orders SET status = ? WHERE id = ? AND status = 'waiting'", ("filled" if trade else "expired", order["id"])).rowcount:
                return
            if not trade:
                c.execute("UPDATE orders SET reason = '假錢或股票不夠，所以沒有成交。' WHERE id = ?", (order["id"],))
                return
            review = None
            if account == "me":
                if order["side"] == "buy":
                    trade["stop"] = self.on_buy(order["symbol"], price, day)
                review = json.dumps(self.review(trade, before), ensure_ascii=False)
            trade_id = c.execute("INSERT INTO trades (account, day, at, symbol, side, shares, price, fee, tax, stop, reason, review) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (account, day, at, *(trade[k] for k in ("symbol", "side", "shares", "price", "fee", "tax", "stop", "reason")), review)).lastrowid
            c.execute("UPDATE orders SET trade_id = ? WHERE id = ?", (trade_id, order["id"]))

    def fill_live(self, quotes: dict[str, Quote], now: datetime) -> None:
        """開盤中用即時報價成交。開盤前就掛的單看今天到現在的最高最低價，開盤後才掛的單只看現在的價格。"""
        today = now.date().isoformat()
        if now.hour < 9:
            return
        with self.lock:
            for o in self.waiting(today):
                q = quotes.get(o["symbol"])
                if not q or q.day != today or None in (q.price, q.prev_close, q.open, q.high, q.low):
                    continue
                price = engine.fill(o, (q.day, q.open, q.high, q.low, q.price, q.volume) if self._before_open(o, today) else q)
                if price:
                    self._execute(o, price, today, now.isoformat(timespec="seconds"))

    def close_day(self, day: str) -> None:
        """收盤後：還在等的單用整天的日線決定成交或過期（程式當時沒開也補得到），再記下每個帳戶的總資產。"""
        with self.lock:
            for o in self.waiting(day):
                bar = self.bar(o["symbol"], day)
                price, reason = None, "這檔股票那天沒有交易，所以沒有成交。"
                if bar and bar[0] == day:
                    if self._before_open(o, day):
                        price = engine.fill(o, bar)
                    elif bar[4] <= o["limit_price"] if o["side"] == "buy" else bar[4] >= o["limit_price"]:
                        price = bar[4]  # 開盤後才掛的單不能用整天的最低價，那可能是掛單以前的事
                    reason = self._missed(o, bar, self._before_open(o, day))
                if price:
                    self._execute(o, price, day, f"{day}T13:30:00+08:00")
                else:
                    with self.store.db() as c:
                        c.execute("UPDATE orders SET status = 'expired', reason = ? WHERE id = ? AND status = 'waiting'", (reason, o["id"]))
            rows = []
            for account in ACCOUNTS:
                state = self.state(account, day)
                prices = {s: bar[4] if (bar := self.bar(s, day)) else p["avg"] for s, p in state["positions"].items()}
                rows.append((account, day, state["cash"], round(engine.total(state, prices), 2)))
            self.store.save_rows("equity", rows)

    @staticmethod
    def _missed(o: dict, bar: tuple, all_day: bool) -> str:
        buying, limit = o["side"] == "buy", o["limit_price"]
        kept = "假錢沒有少。" if buying else "股票還在。"
        if bar[2] == bar[3]:
            return f"那天整天只有一個價錢，多半是漲跌到一天的上限，買賣不到。{kept}"
        if limit is None:
            return f"那天買賣不到。{kept}"
        if not all_day:
            return f"你送出以後，價錢沒有到你定的 {money(limit)} 元，所以自動取消。{kept}"
        return (f"當天最低只到 {money(bar[3])} 元，沒有跌到你定的 {money(limit)} 元，所以沒買到。{kept}" if buying
                else f"當天最高只到 {money(bar[2])} 元，沒有漲到你定的 {money(limit)} 元，所以沒賣掉。{kept}")

    # ------------------------------------------------------------ 自動帳戶的決定

    def decide(self, day: str, next_day: str, now: datetime, plan_share: float, candidates: list[dict], rules_passed: bool) -> None:
        """用 day 收盤的資料決定 next_day 開盤要下的單。決定和「已決定」的記號一起寫入，不會重複下單。"""
        with self.lock:
            orders = []
            for account, plan in (("demo", {"plan_share": plan_share, "rules_passed": rules_passed}), ("etf", ETF_ONLY)):
                state = self.state(account, day)
                prices = {}
                for symbol in {engine.ETF, *state["positions"], *(c["symbol"] for c in candidates)}:
                    if bar := self.bar(symbol, day):
                        prices[symbol] = bar[4]
                if missing := {engine.ETF, *state["positions"]} - prices.keys():
                    raise RuntimeError(f"還沒有 {'、'.join(missing)} 的股價")
                known = [c for c in candidates if c["symbol"] in prices]
                orders += [(account, o["symbol"], o["side"], o["shares"], o["stop"], now.isoformat(timespec="seconds"), next_day, o["reason"])
                           for o in engine.demo_orders(state, day, prices, candidates=known, **plan)]
            with self.store.db() as c:
                if c.execute("INSERT OR IGNORE INTO jobs VALUES ('decide', ?, ?, '')", (day, now.isoformat(timespec="seconds"))).rowcount:
                    c.executemany("INSERT INTO orders (account, symbol, side, shares, limit_price, stop, placed_at, day, status, reason) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, 'waiting', ?)", orders)

    def reconsider(self, day: str) -> None:
        """計畫改了：day 收盤後做的決定作廢，讓排程照新計畫再決定一次。只能在下一次開盤前呼叫。"""
        with self.lock, self.store.db() as c:
            c.execute("DELETE FROM orders WHERE account != 'me' AND status = 'waiting'")
            c.execute("DELETE FROM jobs WHERE name = 'decide' AND day = ?", (day,))

    # ------------------------------------------------------------ 給畫面的資料

    def view(self, price_of: Callable[[str], float | None], name_of: Callable[[str], str]) -> dict:
        since = {r["account"]: r["day"] for r in self.store.rows("SELECT account, MIN(day) AS day FROM equity GROUP BY account")}
        accounts, positions = {}, {}
        for account in ACCOUNTS:
            state, rows = self.state(account), []
            for symbol, p in state["positions"].items():
                price = price_of(symbol) or p["avg"]
                rows.append({"symbol": symbol, "name": name_of(symbol), "shares": p["shares"], "avg": round(p["avg"], 2), "price": price,
                             "value": round(p["shares"] * price), "profit_pct": round((p["shares"] * price / p["cost"] - 1) * 100, 2), "stop": p["stop"] or None})
            total = state["cash"] + sum(r["shares"] * r["price"] for r in rows)
            positions[account] = rows
            accounts[account] = {"total": round(total), "cash": round(state["cash"]), "profit_pct": round((total / engine.START_CASH - 1) * 100, 2), "since": since.get(account)}
        orders = self.store.rows("SELECT id, symbol, side, shares, limit_price AS \"limit\", status, day, reason FROM orders WHERE account = 'me' ORDER BY id DESC LIMIT 30")
        trades = self.store.rows("SELECT account, day, symbol, side, shares, price, fee, tax, reason, review FROM trades WHERE account != 'etf' ORDER BY day DESC, id DESC")
        days: dict[str, dict[str, float]] = {}
        for r in self.store.rows("SELECT * FROM equity ORDER BY day"):
            days.setdefault(r["day"], {})[r["account"]] = round((r["total"] / engine.START_CASH - 1) * 100, 2)
        return {"accounts": accounts, "positions": positions["me"], "demo_positions": positions["demo"],
                "orders": [o | {"name": name_of(o["symbol"]), "reason": o["reason"] or None} for o in orders],
                "trades": [t | {"name": name_of(t["symbol"]), "review": json.loads(t["review"]) if t["review"] else None} for t in trades],
                "curve": [[day, *(v[a] for a in ACCOUNTS)] for day, v in days.items() if len(v) == len(ACCOUNTS)]}


def reference_price(quote: Quote | None, close: float | None, exdates: list[dict], day: str) -> float | None:
    """day 那天漲跌停的計算基準。exdates 是最後一次報價之後、到 day 為止的除權息。"""
    if quote and quote.day == day and quote.prev_close:
        return quote.prev_close  # 交易所已經算好除權息參考價
    price = (quote.price or quote.prev_close if quote else None) or close
    for x in exdates if price else ():
        price = (price - (x["cash"] or 0)) / (1 + (x["stock_rate"] or 0))
    return price
