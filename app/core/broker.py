"""模擬券商：委託、五檔撮合、費稅、除權息與績效。

設計原則：
- 成交價一律來自證交所當下五檔，使用者送來的價格只當作限價條件。
- 非盤中送出的委託會留在 PENDING，等下一個交易時段才撮合；當日沒成交就到期。
- 任何改變現金或持股的動作都在 BEGIN IMMEDIATE 交易內完成，避免併發重複扣款。
"""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Iterator

from app.adapters.twse import BookQuote
from app.core.market_calendar import CLOSE_TIME, CLOSING_PASS_END, TradingCalendar, iso_utc, taipei_date_of, to_taipei
from app.core.risk_guard import OrderRequest, RiskCheckResult, RiskGuard
from app.core.trading_rules import (
    MINDSET_TAGS,
    calculate_tw_trade_costs,
    estimate_roundtrip_max_loss,
    is_valid_tick,
    normalize_mindset_tags,
    price_limit_range,
    summarize_mindset_performance,
    tick_size,
    walk_book,
)

BENCHMARK_SYMBOL = "0050.TW"
PRICE_SOURCE = "yahoo"
PENDING_BUYS = "account_id = ? AND status = 'PENDING' AND side = 'BUY'"


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """取得寫入鎖後才讀取餘額；若外層已在交易中則直接沿用。"""
    if conn.in_transaction:
        yield
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE;")
        yield


def _taipei_date(now: datetime | None = None) -> str:
    return to_taipei(now).strftime("%Y-%m-%d")


def _decode_tags(raw: str | list[str] | None) -> list[str]:
    return normalize_mindset_tags(raw)


def _encode_tags(tags: list[str] | str | None) -> str:
    return ",".join(normalize_mindset_tags(tags))


# ---------------------------------------------------------------- 報價


def load_live_books(conn: sqlite3.Connection) -> dict[str, BookQuote]:
    books: dict[str, BookQuote] = {}
    for row in conn.execute("SELECT symbol, payload FROM live_quotes;").fetchall():
        data = json.loads(row["payload"])
        data["asks"] = [tuple(x) for x in data.get("asks") or []]
        data["bids"] = [tuple(x) for x in data.get("bids") or []]
        books[row["symbol"]] = BookQuote(**data)
    return books


def drop_outdated_books(conn: sqlite3.Connection, books: dict[str, BookQuote]) -> dict[str, BookQuote]:
    """證交所有多台伺服器，偶爾回傳較舊的快照；時間倒退的一律換回已存的那份，避免用過時價格成交。"""
    saved = load_live_books(conn)
    return {s: saved[s] if s in saved and saved[s].trade_time > b.trade_time else b for s, b in books.items()}


def save_live_books(conn: sqlite3.Connection, books: dict[str, BookQuote], now: datetime | None = None) -> None:
    with _transaction(conn):
        conn.executemany(
            "INSERT OR REPLACE INTO live_quotes (symbol, trade_date, payload, fetched_at) VALUES (?, ?, ?, ?);",
            [(b.symbol, b.trade_date, json.dumps(b.to_dict(), ensure_ascii=False), iso_utc(now)) for b in books.values()],
        )


def get_latest_prices(conn: sqlite3.Connection) -> dict[str, float]:
    """每檔最新可用價格：日線與即時快照取日期較新者（同日以即時為準）。"""
    rows = conn.execute(
        """
        SELECT q.symbol, q.close, q.quote_time FROM market_quotes q
        INNER JOIN (SELECT symbol, MAX(quote_time) AS t FROM market_quotes WHERE source = ? GROUP BY symbol) m
            ON q.symbol = m.symbol AND q.quote_time = m.t
        WHERE q.source = ?;
        """,
        (PRICE_SOURCE, PRICE_SOURCE),
    ).fetchall()
    dated = {r["symbol"]: (taipei_date_of(r["quote_time"]), float(r["close"])) for r in rows}
    for symbol, book in load_live_books(conn).items():
        price = book.reference_price
        if price is not None and (symbol not in dated or book.trade_date >= dated[symbol][0]):
            dated[symbol] = (book.trade_date, price)
    return {symbol: price for symbol, (_, price) in dated.items()}


# ---------------------------------------------------------------- 帳戶


def _ensure_account(conn: sqlite3.Connection, account_id: int = 1, *, now: datetime | None = None) -> sqlite3.Row:
    """讀取帳戶；台北跨日時把當日已實現損益歸零。"""
    row = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
    if row is None:
        raise KeyError(f"找不到模擬帳戶：{account_id}")
    today = _taipei_date(now)
    if str(row["pnl_date"] or "") != today:
        with _transaction(conn):
            conn.execute(
                "UPDATE accounts SET daily_realized_pnl = CASE WHEN pnl_date = '' THEN daily_realized_pnl ELSE 0 END, "
                "pnl_date = ?, updated_at = ? WHERE id = ?;",
                (today, iso_utc(now), account_id),
            )
        row = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
    return row


def _reserved_cash(conn: sqlite3.Connection, account_id: int, *, exclude_order: int = 0) -> float:
    row = conn.execute(
        f"SELECT COALESCE(SUM(reserved_cash), 0) AS r FROM orders WHERE {PENDING_BUYS} AND id != ?;",
        (account_id, exclude_order),
    ).fetchone()
    return round(float(row["r"]), 2)


def _account_summary_dict(
    conn: sqlite3.Connection, acct: sqlite3.Row, latest_prices: dict[str, float]
) -> dict[str, Any]:
    acct_id = int(acct["id"])
    value = sum(
        int(p["quantity"]) * latest_prices.get(p["symbol"], float(p["avg_cost"]))
        for p in conn.execute(
            "SELECT symbol, quantity, avg_cost FROM positions WHERE account_id = ? AND quantity > 0;", (acct_id,)
        ).fetchall()
    )
    dividends = float(
        conn.execute(
            "SELECT COALESCE(SUM(total_cash), 0) AS d FROM dividend_logs WHERE account_id = ?;", (acct_id,)
        ).fetchone()["d"]
    )
    initial, cash = float(acct["initial_cash"]), float(acct["cash_balance"])
    equity = round(cash + value, 2)
    reserved = _reserved_cash(conn, acct_id)
    return {
        "id": acct_id,
        "name": str(acct["name"]),
        "initial_cash": round(initial, 2),
        "cash_balance": round(cash, 2),
        "reserved_cash": reserved,
        "available_cash": round(cash - reserved, 2),
        "positions_value": round(value, 2),
        "total_equity": equity,
        "daily_realized_pnl": round(float(acct["daily_realized_pnl"]), 2),
        "fee_discount": float(acct["fee_discount"]),
        "min_fee_lot": int(acct["min_fee_lot"]),
        "min_fee_odd": int(acct["min_fee_odd"]),
        "cumulative_dividends": round(dividends, 2),
        "price_return_pct": round((equity - dividends - initial) / initial * 100.0, 2),
        "total_return_with_div_pct": round((equity - initial) / initial * 100.0, 2),
        "created_at": str(acct["created_at"]),
    }


def list_accounts(conn: sqlite3.Connection, *, now: datetime | None = None) -> list[dict[str, Any]]:
    prices = get_latest_prices(conn)
    ids = [int(r["id"]) for r in conn.execute("SELECT id FROM accounts ORDER BY id;").fetchall()]
    return [_account_summary_dict(conn, _ensure_account(conn, i, now=now), prices) for i in ids]


def create_account(
    conn: sqlite3.Connection,
    name: str,
    initial_cash: float = 1_000_000.0,
    *,
    fee_discount: float = 0.28,
    min_fee_lot: int = 20,
    min_fee_odd: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    """新建模擬交易帳戶（支援自訂名稱、初始本金與台股券商手續費設定）。"""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("請輸入帳戶名稱")
    if len(clean_name) > 40:
        raise ValueError("帳戶名稱不可超過 40 字")
    if not math.isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("初始本金必須為大於 0 的有限數字")
    if not math.isfinite(fee_discount) or not (0.0 < fee_discount <= 1.0):
        raise ValueError("手續費折扣必須介於 0.01 到 1.0 之間（例如 0.28 代表 2.8 折）")
    if min_fee_lot < 0 or min_fee_odd < 0:
        raise ValueError("最低手續費不可為負數")

    init_cash = round(float(initial_cash), 2)
    now_iso = iso_utc(now)
    today_tpe = _taipei_date(now)
    with conn:
        cur = conn.execute(
            """
            INSERT INTO accounts
                (name, initial_cash, cash_balance, daily_realized_pnl, pnl_date,
                 fee_discount, min_fee_lot, min_fee_odd, created_at, updated_at)
            VALUES (?, ?, ?, 0.0, ?, ?, ?, ?, ?, ?);
            """,
            (clean_name, init_cash, init_cash, today_tpe, float(fee_discount), int(min_fee_lot), int(min_fee_odd), now_iso, now_iso),
        )
        new_id = int(cur.lastrowid)

    record_equity_snapshot(conn, new_id, now=now)
    acct = _ensure_account(conn, new_id, now=now)
    return _account_summary_dict(conn, acct, get_latest_prices(conn))


def update_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    name: str | None = None,
    fee_discount: float | None = None,
    min_fee_lot: int | None = None,
    min_fee_odd: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """更新指定帳戶名稱或台股手續費折扣與最低消費設定。"""
    _ensure_account(conn, account_id, now=now)
    updates: list[str] = []
    params: list[Any] = []

    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("帳戶名稱不可為空")
        if len(clean_name) > 40:
            raise ValueError("帳戶名稱不可超過 40 字")
        updates.append("name = ?")
        params.append(clean_name)
    if fee_discount is not None:
        fd = float(fee_discount)
        if not math.isfinite(fd) or not (0.0 < fd <= 1.0):
            raise ValueError("手續費折扣必須介於 0.01 到 1.0 之間")
        updates.append("fee_discount = ?")
        params.append(fd)
    if min_fee_lot is not None:
        mfl = int(min_fee_lot)
        if mfl < 0:
            raise ValueError("整張最低手續費不可為負數")
        updates.append("min_fee_lot = ?")
        params.append(mfl)
    if min_fee_odd is not None:
        mfo = int(min_fee_odd)
        if mfo < 0:
            raise ValueError("零股最低手續費不可為負數")
        updates.append("min_fee_odd = ?")
        params.append(mfo)

    if updates:
        now_iso = iso_utc(now)
        updates.append("updated_at = ?")
        params.extend([now_iso, account_id])
        with conn:
            conn.execute(f"UPDATE accounts SET {', '.join(updates)} WHERE id = ?;", params)

    acct = _ensure_account(conn, account_id, now=now)
    return _account_summary_dict(conn, acct, get_latest_prices(conn))


def reset_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    initial_cash: float | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """重設指定帳戶（清空該帳戶持倉、委託、冷靜鎖、股利與快照，回復初始本金）。"""
    acct = _ensure_account(conn, account_id, now=now)
    if initial_cash is not None:
        if not math.isfinite(initial_cash) or initial_cash <= 0:
            raise ValueError("重設本金必須為大於 0 的有限數字")
        new_init = round(float(initial_cash), 2)
    else:
        new_init = round(float(acct["initial_cash"]), 2)

    now_iso = iso_utc(now)
    today_tpe = _taipei_date(now)
    with conn:
        conn.execute("DELETE FROM positions WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM orders WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM risk_lockouts WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM dividend_logs WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM split_logs WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM equity_snapshots WHERE account_id = ?;", (account_id,))
        conn.execute(
            """
            UPDATE accounts
            SET initial_cash = ?, cash_balance = ?, daily_realized_pnl = 0.0, pnl_date = ?, updated_at = ?
            WHERE id = ?;
            """,
            (new_init, new_init, today_tpe, now_iso, account_id),
        )

    record_equity_snapshot(conn, account_id, now=now)
    refreshed = _ensure_account(conn, account_id, now=now)
    return _account_summary_dict(conn, refreshed, get_latest_prices(conn))


def find_impossible_fills(conn: sqlite3.Connection, account_id: int) -> list[dict[str, Any]]:
    """找出成交價明顯不可能發生在當天真實市場的紀錄（舊版混用隨機模擬行情造成）。"""
    rows = conn.execute(
        """
        SELECT o.id, o.symbol, o.side, o.price, o.filled_at, MIN(q.low) AS low, MAX(q.high) AS high
        FROM orders o
        INNER JOIN market_quotes q ON q.symbol = o.symbol AND q.source = ?
            AND ABS(julianday(q.quote_time) - julianday(o.filled_at)) <= 6
        WHERE o.account_id = ? AND o.status = 'FILLED' AND o.trade_date IS NULL
        GROUP BY o.id
        HAVING o.price > high * 1.21 OR o.price < low * 0.79;
        """,
        (PRICE_SOURCE, account_id),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 投資組合


def _format_order_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["mindset_tags"] = _decode_tags(d.get("mindset_tags"))
    d["journal_note"] = str(d.get("journal_note") or "")
    return d


def _display_name(conn: sqlite3.Connection, symbol: str, names: dict[str, str], books: dict[str, BookQuote]) -> str:
    if symbol in names:
        return names[symbol]
    if symbol in books:
        return books[symbol].name
    row = conn.execute(
        "SELECT symbol_name FROM yahoo_category_quotes WHERE symbol = ? LIMIT 1;", (symbol,)
    ).fetchone()
    return str(row["symbol_name"]) if row else symbol


def get_portfolio(
    conn: sqlite3.Connection,
    symbol_names: dict[str, str] | None = None,
    *,
    account_id: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    acct = _ensure_account(conn, account_id, now=now)
    prices, books, names = get_latest_prices(conn), load_live_books(conn), symbol_names or {}
    summary = _account_summary_dict(conn, acct, prices)

    positions: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT * FROM positions WHERE account_id = ? AND quantity > 0 ORDER BY symbol;", (account_id,)
    ).fetchall():
        symbol, qty, avg_cost = row["symbol"], int(row["quantity"]), float(row["avg_cost"])
        price = prices.get(symbol, avg_cost)
        exit_costs = calculate_tw_trade_costs(
            symbol, "SELL", qty, price,
            fee_discount=float(acct["fee_discount"]),
            min_fee_lot=int(acct["min_fee_lot"]), min_fee_odd=int(acct["min_fee_odd"]),
        )
        gross = (price - avg_cost) * qty
        net = gross - float(exit_costs["total_cost"])  # 現在賣掉真正會落袋的損益
        cost = avg_cost * qty
        positions.append(
            {
                "symbol": symbol,
                "name": _display_name(conn, symbol, names, books),
                "quantity": qty,
                "avg_cost": round(avg_cost, 2),
                "current_price": round(price, 2),
                "price_known": symbol in prices,
                "market_value": round(qty * price, 2),
                "unrealized_pnl": round(gross, 2),
                "net_unrealized_pnl": round(net, 2),
                "net_unrealized_pct": round(net / cost * 100.0, 2) if cost > 0 else 0.0,
                "stop_loss_price": row["stop_loss_price"],
                "take_profit_price": row["take_profit_price"],
                "first_bought_date": row["first_bought_date"],
                "entry_mindset_tags": _decode_tags(row["entry_mindset_tags"]),
            }
        )

    lock = conn.execute(
        "SELECT reason, unlock_at FROM risk_lockouts WHERE account_id = ? AND unlock_at > ? ORDER BY unlock_at DESC LIMIT 1;",
        (account_id, iso_utc(now)),
    ).fetchone()
    risk = conn.execute("SELECT * FROM risk_settings WHERE id = 1;").fetchone()
    orders = [
        {**_format_order_row(r), "name": _display_name(conn, r["symbol"], names, books)}
        for r in conn.execute(
            "SELECT * FROM orders WHERE account_id = ? ORDER BY (status = 'PENDING') DESC, id DESC LIMIT 50;",
            (account_id,),
        ).fetchall()
    ]
    return {
        **{k: v for k, v in summary.items() if k not in ("id", "name")},
        "account_id": account_id,
        "account_name": summary["name"],
        "active_lockout": dict(lock) if lock else None,
        "risk_settings": dict(risk) if risk else {},
        "positions": positions,
        "recent_orders": orders,
        "suspicious_fills": find_impossible_fills(conn, account_id),
    }


# ---------------------------------------------------------------- 下單


@dataclass
class OrderTicket:
    """使用者送出的委託。"""

    symbol: str
    side: str
    quantity: int
    price_type: str = "MARKET"
    limit_price: float | None = None
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    confirmed: bool = False
    mindset_tags: list[str] | str | None = None
    journal_note: str = ""
    order_type: str = "MANUAL"


@dataclass
class OrderResult:
    ok: bool
    status: str  # PREVIEW / FILLED / PENDING / REJECTED
    reasons: list[str] = field(default_factory=list)
    requires_confirmation: bool = False
    locked_until: str | None = None
    estimate: dict[str, Any] | None = None
    order: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fmt(price: float) -> str:
    return f"{price:,.2f}".rstrip("0").rstrip(".")


def _validate_ticket(ticket: OrderTicket, book: BookQuote | None) -> str | None:
    if ticket.side not in ("BUY", "SELL"):
        return "交易方向必須為買進或賣出"
    if ticket.price_type not in ("MARKET", "LIMIT"):
        return "委託類型必須為市價或限價"
    if ticket.quantity <= 0:
        return "下單數量必須大於 0"
    if ticket.quantity >= 1000 and ticket.quantity % 1000:
        return "台股整張與零股是分開的市場，請拆成整張（1000 股的倍數）與零股（1～999 股）兩筆委託"
    for label, value in (("限價", ticket.limit_price), ("停損價", ticket.stop_loss_price), ("停利價", ticket.take_profit_price)):
        if value is not None and (not math.isfinite(value) or value <= 0):
            return f"{label}必須是大於 0 的數字"
    if ticket.price_type == "LIMIT":
        if ticket.limit_price is None:
            return "限價單請輸入委託價格"
        if not is_valid_tick(ticket.symbol, ticket.limit_price):
            return f"{_fmt(ticket.limit_price)} 元不符合升降單位，此價位每檔為 {tick_size(ticket.symbol, ticket.limit_price)} 元"
    if book is None:
        return f"查無 {ticket.symbol} 的證交所報價（可能是興櫃、已下市或代碼錯誤），無法模擬撮合"
    if book.reference_price is None:
        return f"{ticket.symbol} 目前沒有可參考的價格，無法下單"
    return None


def _day_limits(symbol: str, book: BookQuote, trade_date: str) -> tuple[float, float] | None:
    """委託交易日的（跌停, 漲停）；無漲跌幅限制的商品回傳 None。"""
    if book.limit_up is None or book.limit_down is None:
        return None
    if trade_date <= book.trade_date:
        return book.limit_down, book.limit_up
    return price_limit_range(symbol, book.reference_price or 0.0)


def _estimate(ticket: OrderTicket, book: BookQuote, *, matching: bool, trade_date: str, acct: sqlite3.Row) -> dict[str, Any]:
    """估算成交價、費稅與最壞情況虧損。"""
    reference = float(book.reference_price or 0.0)
    levels = book.asks if ticket.side == "BUY" else book.bids
    fill_price, available = walk_book(levels, ticket.quantity, side=ticket.side, limit_price=ticket.limit_price)
    immediate = matching and fill_price is not None
    est_price = fill_price if immediate else (ticket.limit_price or reference)
    limits = _day_limits(ticket.symbol, book, trade_date)

    # 掛單圈存：限價用委託價，市價用漲停價（和真實券商一樣以最壞情況保留）
    reserve_price = ticket.limit_price or (limits[1] if limits else reference * 1.1)
    fee_args = {
        "fee_discount": float(acct["fee_discount"]),
        "min_fee_lot": int(acct["min_fee_lot"]),
        "min_fee_odd": int(acct["min_fee_odd"]),
    }
    costs = calculate_tw_trade_costs(ticket.symbol, ticket.side, ticket.quantity, est_price, **fee_args)
    reserve = calculate_tw_trade_costs(ticket.symbol, "BUY", ticket.quantity, est_price if immediate else reserve_price, **fee_args)
    loss = (
        estimate_roundtrip_max_loss(ticket.symbol, ticket.quantity, est_price, ticket.stop_loss_price, **fee_args)
        if ticket.side == "BUY" else None
    )
    return {
        "immediate": immediate,
        "est_price": est_price,
        "reference_price": reference,
        "quote_time": book.trade_time,
        "best_ask": book.asks[0][0] if book.asks else None,
        "best_bid": book.bids[0][0] if book.bids else None,
        "book_shares": available,
        "limit_down": limits[0] if limits else None,
        "limit_up": limits[1] if limits else None,
        "trade_date": trade_date,
        "notional": costs["notional"],
        "fee": costs["fee"],
        "tax": costs["tax"],
        "tax_rate": costs["tax_rate"],
        "net_cash_delta": costs["net_cash_delta"],
        "cash_needed": round(float(reserve["notional"]) + float(reserve["fee"]), 2) if ticket.side == "BUY" else 0.0,
        "max_loss": loss["net_max_loss"] if loss else 0.0,
        "max_loss_detail": loss,
    }


def submit_order(
    conn: sqlite3.Connection,
    ticket: OrderTicket,
    *,
    book: BookQuote | None,
    calendar: TradingCalendar,
    account_id: int = 1,
    preview: bool = False,
    now: datetime | None = None,
) -> OrderResult:
    """檢查並送出委託。盤中且五檔可成交 → 立即成交；否則掛單。preview=True 只試算、不寫入。"""
    acct = _ensure_account(conn, account_id, now=now)
    problem = _validate_ticket(ticket, book)
    if problem or book is None:
        return OrderResult(False, "REJECTED", [problem or "查無報價"])

    session = calendar.session(now)
    trade_date = str(session["trade_date"])
    matching = session["state"] == "OPEN" and book.trade_date == session["today"]
    est = _estimate(ticket, book, matching=matching, trade_date=trade_date, acct=acct)

    def reject(*reasons: str) -> OrderResult:
        return OrderResult(False, "REJECTED", list(reasons), estimate=est)

    if ticket.limit_price is not None and est["limit_up"] is not None:
        if not est["limit_down"] <= ticket.limit_price <= est["limit_up"]:
            return reject(f"限價必須介於跌停 {_fmt(est['limit_down'])} 與漲停 {_fmt(est['limit_up'])} 元之間")

    notes: list[str] = []
    if ticket.side == "BUY":
        if ticket.stop_loss_price is not None and ticket.stop_loss_price >= est["est_price"]:
            return reject(f"停損價必須低於預估買進價 {_fmt(est['est_price'])} 元")
        if ticket.take_profit_price is not None and ticket.take_profit_price <= est["est_price"]:
            return reject(f"停利價必須高於預估買進價 {_fmt(est['est_price'])} 元")
        available = float(acct["cash_balance"]) - _reserved_cash(conn, account_id)
        if est["cash_needed"] > available:
            hint = "" if est["immediate"] or ticket.limit_price else "；市價掛單以漲停價圈存，可改用限價單降低圈存金額"
            return reject(f"可用現金不足：需要 {est['cash_needed']:,.0f} 元，可用 {available:,.0f} 元{hint}")
    else:
        pos = conn.execute(
            "SELECT quantity FROM positions WHERE account_id = ? AND symbol = ?;", (account_id, ticket.symbol)
        ).fetchone()
        pending = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) AS q FROM orders WHERE account_id = ? AND symbol = ? AND side = 'SELL' AND status = 'PENDING';",
            (account_id, ticket.symbol),
        ).fetchone()["q"]
        held = int(pos["quantity"]) if pos else 0
        if ticket.quantity > held - int(pending):
            tail = f"（另有 {pending} 股已掛賣單）" if pending else ""
            return reject(f"可賣股數不足：持有 {held} 股{tail}")
        bought_today = sum(
            int(r["quantity"]) for r in conn.execute(
                "SELECT quantity, filled_at FROM orders WHERE account_id = ? AND symbol = ? AND side = 'BUY' AND status = 'FILLED';",
                (account_id, ticket.symbol),
            ).fetchall() if taipei_date_of(r["filled_at"]) == trade_date
        )
        if ticket.quantity > held - bought_today:
            notes.append("這筆包含今天才買進的股票，屬於當日沖銷；真實帳戶須先開通當沖資格，零股則不能當沖")

    portfolio = get_portfolio(conn, account_id=account_id, now=now)
    exposure = sum(p["market_value"] for p in portfolio["positions"] if p["symbol"] == ticket.symbol)
    exposure += sum(
        float(o["reserved_cash"]) for o in portfolio["recent_orders"]
        if o["symbol"] == ticket.symbol and o["status"] == "PENDING" and o["side"] == "BUY"
    )
    request = OrderRequest(ticket.symbol, ticket.side, ticket.quantity, est["est_price"], ticket.stop_loss_price, True)
    check: RiskCheckResult = RiskGuard().evaluate_order(
        conn, request,
        total_equity=portfolio["total_equity"], current_symbol_value=exposure,
        daily_realized_pnl=portfolio["daily_realized_pnl"], account_id=account_id, now=now, dry_run=preview,
    )
    if not check.allowed:
        if not preview:
            _insert_order(conn, account_id, ticket, est, status="LOCKED" if check.locked_until else "REJECTED",
                          reason="；".join(check.reasons), now=now)
        return OrderResult(False, "REJECTED", check.reasons, locked_until=check.locked_until, estimate=est)
    notes = check.reasons + notes

    if est["immediate"]:
        notes.append(f"目前盤中，將依證交所五檔以約 {_fmt(est['est_price'])} 元立即成交")
    elif matching:
        notes.append(
            "限價尚未碰到對手價，會先掛單等待，今天收盤前沒成交就自動失效" if ticket.limit_price
            else f"五檔合計只有 {est['book_shares']:,} 股可成交，數量不足會先掛單等待；建議減少股數"
        )
    elif session["state"] == "AUCTION":
        notes.append("目前是收盤集合競價，委託會在 13:30 以收盤價撮合")
    else:
        notes.append(f"目前{session['label']}，委託會預約到 {trade_date} 開盤後撮合，實際成交價以當時五檔為準")
    if est["immediate"] and ticket.quantity < 1000:
        notes.append("零股以整股五檔近似撮合，真實盤中零股價格可能略有差異")
    if not ticket.confirmed or preview:
        return OrderResult(False, "PREVIEW", notes, requires_confirmation=True, estimate=est)

    with _transaction(conn):
        order_id = _insert_order(conn, account_id, ticket, est, status="PENDING", now=now)
        if est["immediate"]:
            failure = _fill_order(conn, order_id, float(est["est_price"]), now=now)
            if failure:
                raise RuntimeError(failure)
    if est["immediate"]:
        record_equity_snapshot(conn, account_id, now=now)
    order = _format_order_row(conn.execute("SELECT * FROM orders WHERE id = ?;", (order_id,)).fetchone())
    return OrderResult(True, order["status"], notes, estimate=est, order=order)


def _insert_order(
    conn: sqlite3.Connection, account_id: int, ticket: OrderTicket, est: dict[str, Any], *,
    status: str, reason: str | None = None, now: datetime | None = None,
) -> int:
    with _transaction(conn):
        cash_needed = est["cash_needed"] if status == "PENDING" else 0.0
        if status == "PENDING" and ticket.side == "BUY":
            # 取得寫入鎖後再確認一次餘額，避免兩筆同時送出的委託都通過檢查
            cash = float(conn.execute("SELECT cash_balance FROM accounts WHERE id = ?;", (account_id,)).fetchone()[0])
            if cash_needed > cash - _reserved_cash(conn, account_id):
                raise ValueError("可用現金不足（剛有其他委託先占用），請重新試算")
        cur = conn.execute(
            """
            INSERT INTO orders (account_id, symbol, side, order_type, price_type, limit_price, quantity,
                                max_loss_estimate, confirmed_by_user, status, reject_reason, reserved_cash,
                                stop_loss_price, take_profit_price, trade_date, mindset_tags, journal_note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                account_id, ticket.symbol, ticket.side, ticket.order_type, ticket.price_type, ticket.limit_price,
                ticket.quantity, est["max_loss"], status, reason, cash_needed, ticket.stop_loss_price,
                ticket.take_profit_price, est["trade_date"], _encode_tags(ticket.mindset_tags),
                (ticket.journal_note or "").strip()[:500], iso_utc(now),
            ),
        )
    return int(cur.lastrowid)


def _close_order(conn: sqlite3.Connection, order_id: int, status: str, reason: str) -> None:
    conn.execute(
        "UPDATE orders SET status = ?, reject_reason = ?, reserved_cash = 0 WHERE id = ? AND status = 'PENDING';",
        (status, reason, order_id),
    )


def _fill_order(conn: sqlite3.Connection, order_id: int, price: float, *, now: datetime | None = None) -> str | None:
    """把 PENDING 委託成交（呼叫端必須已開啟交易）。無法成交時改為 REJECTED 並回傳原因。"""
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND status = 'PENDING';", (order_id,)).fetchone()
    if order is None:
        return "委託已不在掛單狀態"
    account_id, symbol, side, qty = int(order["account_id"]), order["symbol"], order["side"], int(order["quantity"])
    acct = _ensure_account(conn, account_id, now=now)
    pos = conn.execute("SELECT * FROM positions WHERE account_id = ? AND symbol = ?;", (account_id, symbol)).fetchone()
    costs = calculate_tw_trade_costs(
        symbol, side, qty, price,
        fee_discount=float(acct["fee_discount"]), min_fee_lot=int(acct["min_fee_lot"]), min_fee_odd=int(acct["min_fee_odd"]),
    )
    notional, fee, tax = float(costs["notional"]), float(costs["fee"]), float(costs["tax"])
    cash, stamp, tags = float(acct["cash_balance"]), iso_utc(now), _decode_tags(order["mindset_tags"])
    realized: float | None = None

    if side == "BUY":
        if notional + fee > cash - _reserved_cash(conn, account_id, exclude_order=order_id) + 0.005:
            _close_order(conn, order_id, "REJECTED", "成交時可用現金不足")
            return "成交時可用現金不足"
        old_qty, old_cost = (int(pos["quantity"]), float(pos["avg_cost"])) if pos else (0, 0.0)
        new_qty = old_qty + qty
        merged = _encode_tags((_decode_tags(pos["entry_mindset_tags"]) if pos else []) + tags)
        conn.execute(
            """
            INSERT INTO positions (account_id, symbol, quantity, avg_cost, stop_loss_price, take_profit_price,
                                   entry_mindset_tags, first_bought_date, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, symbol) DO UPDATE SET
                quantity = excluded.quantity, avg_cost = excluded.avg_cost,
                stop_loss_price = COALESCE(excluded.stop_loss_price, positions.stop_loss_price),
                take_profit_price = COALESCE(excluded.take_profit_price, positions.take_profit_price),
                entry_mindset_tags = excluded.entry_mindset_tags, updated_at = excluded.updated_at;
            """,
            (account_id, symbol, new_qty, round((old_qty * old_cost + notional + fee) / new_qty, 6),
             order["stop_loss_price"], order["take_profit_price"], merged, _taipei_date(now), stamp),
        )
        cash_after = cash - notional - fee
    else:
        held = int(pos["quantity"]) if pos else 0
        if held < qty:
            _close_order(conn, order_id, "REJECTED", f"成交時持股不足（剩 {held} 股）")
            return "成交時持股不足"
        realized = round((price - float(pos["avg_cost"])) * qty - fee - tax, 2)
        cash_after = cash + notional - fee - tax
        tags = tags or _decode_tags(pos["entry_mindset_tags"])
        if held == qty:
            conn.execute("DELETE FROM positions WHERE account_id = ? AND symbol = ?;", (account_id, symbol))
        else:
            conn.execute(
                "UPDATE positions SET quantity = ?, updated_at = ? WHERE account_id = ? AND symbol = ?;",
                (held - qty, stamp, account_id, symbol),
            )
    conn.execute(
        "UPDATE accounts SET cash_balance = ?, daily_realized_pnl = daily_realized_pnl + ?, updated_at = ? WHERE id = ?;",
        (round(cash_after, 2), realized or 0.0, stamp, account_id),
    )
    conn.execute(
        """UPDATE orders SET status = 'FILLED', price = ?, fee = ?, tax = ?, realized_pnl = ?, reserved_cash = 0,
                  mindset_tags = ?, filled_at = ? WHERE id = ?;""",
        (price, fee, tax, realized, ",".join(tags), stamp, order_id),
    )
    return None


def cancel_order(conn: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    with _transaction(conn):
        row = conn.execute("SELECT * FROM orders WHERE id = ?;", (order_id,)).fetchone()
        if row is None:
            raise KeyError(f"找不到委託：{order_id}")
        if row["status"] != "PENDING":
            raise ValueError("只有尚未成交的掛單可以取消")
        _close_order(conn, order_id, "CANCELLED", "使用者取消")
    return _format_order_row(conn.execute("SELECT * FROM orders WHERE id = ?;", (order_id,)).fetchone())


def update_position_exits(
    conn: sqlite3.Connection, account_id: int, symbol: str,
    *, stop_loss_price: float | None, take_profit_price: float | None, now: datetime | None = None,
) -> None:
    """修改持股的停損／停利價；傳 None 代表取消該條件。"""
    price = get_latest_prices(conn).get(symbol)
    for value in (stop_loss_price, take_profit_price):
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError("停損與停利價必須是大於 0 的數字")
    if price is not None:
        if stop_loss_price is not None and stop_loss_price >= price:
            raise ValueError(f"停損價必須低於現價 {_fmt(price)} 元，否則會立刻賣出")
        if take_profit_price is not None and take_profit_price <= price:
            raise ValueError(f"停利價必須高於現價 {_fmt(price)} 元，否則會立刻賣出")
    with _transaction(conn):
        cur = conn.execute(
            "UPDATE positions SET stop_loss_price = ?, take_profit_price = ?, updated_at = ? WHERE account_id = ? AND symbol = ?;",
            (stop_loss_price, take_profit_price, iso_utc(now), account_id, symbol),
        )
        if cur.rowcount == 0:
            raise KeyError(f"沒有持有 {symbol}")


def process_market(
    conn: sqlite3.Connection,
    books: dict[str, BookQuote],
    calendar: TradingCalendar,
    *,
    blocked: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """背景撮合：成交掛單、觸發停損停利、讓過期委託失效。

    blocked 是疑似剛除權／分割、價格基準尚未對齊的標的，這些標的一律暫停撮合。
    """
    blocked = blocked or {}
    session, clock = calendar.session(now), to_taipei(now).time()
    today, is_open = str(session["today"]), session["state"] == "OPEN"
    closing_pass = session["state"] == "CLOSED" and CLOSE_TIME <= clock <= CLOSING_PASS_END
    filled: list[int] = []

    for row in conn.execute("SELECT * FROM orders WHERE status = 'PENDING' ORDER BY id;").fetchall():
        book = books.get(row["symbol"])
        usable = book is not None and book.trade_date == today and row["trade_date"] == today and row["symbol"] not in blocked
        price: float | None = None
        if usable and book.limit_up is not None and row["limit_price"] is not None:
            if not book.limit_down <= row["limit_price"] <= book.limit_up:
                with _transaction(conn):
                    _close_order(conn, row["id"], "REJECTED", "限價超出當日漲跌停範圍")
                continue
        if usable and is_open:
            levels = book.asks if row["side"] == "BUY" else book.bids
            price, _ = walk_book(levels, int(row["quantity"]), side=row["side"], limit_price=row["limit_price"])
        elif usable and closing_pass and book.price is not None and row["quantity"] <= book.volume and to_taipei(
            datetime.fromisoformat(book.trade_time.replace("Z", "+00:00"))
        ).time() >= CLOSE_TIME:
            limit = row["limit_price"]
            if limit is None or (book.price <= limit if row["side"] == "BUY" else book.price >= limit):
                price = book.price
        if price is not None:
            with _transaction(conn):
                if _fill_order(conn, row["id"], price, now=now) is None:
                    filled.append(int(row["id"]))
            continue
        ended = row["trade_date"] < today or (row["trade_date"] == today and clock > CLOSING_PASS_END)
        if ended:
            with _transaction(conn):
                _close_order(conn, row["id"], "EXPIRED", "交易時段內未成交，委託自動失效（撮合需要程式保持開啟）")

    triggered: list[int] = []
    if is_open:
        for pos in conn.execute("SELECT * FROM positions WHERE quantity > 0;").fetchall():
            book = books.get(pos["symbol"])
            if book is None or book.trade_date != today or book.price is None or pos["symbol"] in blocked:
                continue
            stop, target = pos["stop_loss_price"], pos["take_profit_price"]
            kind = "STOP_LOSS" if stop is not None and book.price <= stop else (
                "TAKE_PROFIT" if target is not None and book.price >= target else None
            )
            if kind is None:
                continue
            qty = int(pos["quantity"])
            price, available = walk_book(book.bids, qty, side="SELL")
            if price is None:  # 買盤不足：先賣吃得下的股數，剩下的下一輪再賣
                qty = available
                price, _ = walk_book(book.bids, qty, side="SELL") if qty else (None, 0)
            if price is None:
                continue  # 跌停鎖死：和真實市場一樣賣不掉
            ticket = OrderTicket(pos["symbol"], "SELL", qty, order_type=kind, confirmed=True)
            est = {"cash_needed": 0.0, "max_loss": 0.0, "trade_date": today}
            with _transaction(conn):
                conn.execute(
                    "UPDATE orders SET status = 'CANCELLED', reject_reason = '停損／停利已先觸發', reserved_cash = 0 "
                    "WHERE account_id = ? AND symbol = ? AND side = 'SELL' AND status = 'PENDING';",
                    (pos["account_id"], pos["symbol"]),
                )
                order_id = _insert_order(conn, int(pos["account_id"]), ticket, est, status="PENDING", now=now)
                if _fill_order(conn, order_id, price, now=now) is None:
                    triggered.append(order_id)

    def rows(ids: list[int]) -> list[dict[str, Any]]:
        return [_format_order_row(conn.execute("SELECT * FROM orders WHERE id = ?;", (i,)).fetchone()) for i in ids]

    return {"filled": rows(filled), "triggered": rows(triggered)}


def update_order_journal(
    conn: sqlite3.Connection,
    order_id: int,
    *,
    mindset_tags: list[str] | str | None = None,
    journal_note: str | None = None,
) -> dict[str, Any]:
    """事後更新委託紀錄的心態標籤與復盤心得筆記。"""
    row = conn.execute("SELECT * FROM orders WHERE id = ?;", (order_id,)).fetchone()
    if row is None:
        raise KeyError(f"找不到委託紀錄：{order_id}")

    new_tags = _encode_tags(mindset_tags) if mindset_tags is not None else str(row["mindset_tags"] or "")
    new_note = (journal_note or "").strip()[:500] if journal_note is not None else str(row["journal_note"] or "")
    with conn:
        conn.execute(
            "UPDATE orders SET mindset_tags = ?, journal_note = ? WHERE id = ?;",
            (new_tags, new_note, order_id),
        )
    updated = conn.execute("SELECT * FROM orders WHERE id = ?;", (order_id,)).fetchone()
    assert updated is not None
    return _format_order_row(updated)


# ---------------------------------------------------------------- 除權息


def save_corporate_actions(conn: sqlite3.Connection, actions: list[dict[str, Any]], now: datetime | None = None) -> int:
    rows = []
    for act in actions:
        amount = act.get("amount")
        if act.get("action_type") in ("DIVIDEND", "SPLIT") and isinstance(amount, (int, float)) and math.isfinite(amount) and amount > 0:
            rows.append((act["symbol"], act["ex_date"], act["action_type"], float(amount), act.get("ratio_text"), iso_utc(now)))
    with _transaction(conn):
        conn.executemany(
            """INSERT INTO corporate_actions (symbol, ex_date, action_type, amount, ratio_text, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol, ex_date, action_type) DO UPDATE SET
                   amount = excluded.amount, ratio_text = excluded.ratio_text, updated_at = excluded.updated_at;""",
            rows,
        )
    return len(rows)


def _shares_before(conn: sqlite3.Connection, account_id: int, symbol: str, ex_date: str) -> int:
    """重播成交紀錄，算出除權息日「前一天收盤」持有幾股。"""
    events: list[tuple[str, int]] = []
    for o in conn.execute(
        "SELECT side, quantity, filled_at FROM orders WHERE account_id = ? AND symbol = ? AND status = 'FILLED';",
        (account_id, symbol),
    ).fetchall():
        events.append((taipei_date_of(o["filled_at"]), int(o["quantity"]) if o["side"] == "BUY" else -int(o["quantity"])))
    for s in conn.execute(
        "SELECT ex_date, shares_delta FROM split_logs WHERE account_id = ? AND symbol = ?;", (account_id, symbol)
    ).fetchall():
        events.append((s["ex_date"], int(s["shares_delta"])))
    return max(0, sum(delta for day, delta in events if day < ex_date))


def apply_corporate_actions(conn: sqlite3.Connection, account_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    """對已到除權息日的持股調整股數並入帳現金股利。可重複執行，不會重複入帳。"""
    _ensure_account(conn, account_id, now=now)
    today, stamp = _taipei_date(now), iso_utc(now)
    credited: list[dict[str, Any]] = []
    splits: list[dict[str, Any]] = []
    with _transaction(conn):
        symbols = [r["symbol"] for r in conn.execute(
            "SELECT DISTINCT symbol FROM orders WHERE account_id = ? AND status = 'FILLED';", (account_id,)).fetchall()]
        for symbol in symbols:
            actions = conn.execute(
                "SELECT * FROM corporate_actions WHERE symbol = ? AND ex_date <= ? ORDER BY ex_date, action_type;",
                (symbol, today),
            ).fetchall()
            for act in actions:
                table = "split_logs" if act["action_type"] == "SPLIT" else "dividend_logs"
                if conn.execute(
                    f"SELECT 1 FROM {table} WHERE account_id = ? AND symbol = ? AND ex_date = ?;",
                    (account_id, symbol, act["ex_date"]),
                ).fetchone():
                    continue
                shares = _shares_before(conn, account_id, symbol, act["ex_date"])
                if shares <= 0:
                    continue
                if act["action_type"] == "SPLIT":
                    ratio = float(act["amount"])
                    delta = math.floor(shares * ratio + 1e-9) - shares
                    pos = conn.execute(
                        "SELECT * FROM positions WHERE account_id = ? AND symbol = ?;", (account_id, symbol)).fetchone()
                    if pos is None or int(pos["quantity"]) + delta <= 0:
                        continue
                    qty = int(pos["quantity"])
                    scaled = [round(pos[k] / ratio, 2) if pos[k] is not None else None for k in ("stop_loss_price", "take_profit_price")]
                    conn.execute(
                        """UPDATE positions SET quantity = ?, avg_cost = ?, stop_loss_price = ?, take_profit_price = ?, updated_at = ?
                           WHERE account_id = ? AND symbol = ?;""",
                        (qty + delta, round(float(pos["avg_cost"]) * qty / (qty + delta), 6), *scaled, stamp, account_id, symbol),
                    )
                    conn.execute("INSERT INTO split_logs VALUES (?, ?, ?, ?, ?, ?, ?);",
                                 (account_id, symbol, act["ex_date"], ratio, shares, delta, stamp))
                    conn.execute(
                        "UPDATE orders SET status = 'CANCELLED', reject_reason = '股票分割／配股，原委託價已失效', reserved_cash = 0 "
                        "WHERE account_id = ? AND symbol = ? AND status = 'PENDING';", (account_id, symbol))
                    splits.append({"symbol": symbol, "ex_date": act["ex_date"], "ratio": ratio, "shares_delta": delta})
                else:
                    # Yahoo 的歷史股利會隨之後的分割往回調整，入帳時要還原成當時的每股金額
                    later = 1.0
                    for s in actions:
                        if s["action_type"] == "SPLIT" and s["ex_date"] > act["ex_date"]:
                            later *= float(s["amount"])
                    per_share = round(float(act["amount"]) * later, 6)
                    total = float(math.floor(shares * per_share + 1e-9))  # 台股現金股利發放至元為止
                    if total <= 0:
                        continue
                    conn.execute(
                        """INSERT INTO dividend_logs (account_id, symbol, ex_date, shares, cash_per_share, total_cash, credited_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?);""",
                        (account_id, symbol, act["ex_date"], shares, per_share, total, stamp))
                    conn.execute("UPDATE accounts SET cash_balance = cash_balance + ?, updated_at = ? WHERE id = ?;",
                                 (total, stamp, account_id))
                    credited.append({"symbol": symbol, "ex_date": act["ex_date"], "shares": shares,
                                     "cash_per_share": per_share, "total_cash": total})
    return {"account_id": account_id, "newly_credited": credited,
            "credited_total_cash": round(sum(c["total_cash"] for c in credited), 2), "splits_applied": splits}


# ---------------------------------------------------------------- 績效


def record_equity_snapshot(conn: sqlite3.Connection, account_id: int = 1, *, now: datetime | None = None) -> None:
    acct = _account_summary_dict(conn, _ensure_account(conn, account_id, now=now), get_latest_prices(conn))
    with _transaction(conn):
        conn.execute(
            """INSERT OR REPLACE INTO equity_snapshots
                   (account_id, snapshot_date, total_equity, cash_balance, positions_value, cumulative_dividends, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?);""",
            (account_id, _taipei_date(now), acct["total_equity"], acct["cash_balance"], acct["positions_value"],
             acct["cumulative_dividends"], iso_utc(now)),
        )


def benchmark_index(conn: sqlite3.Connection, symbol: str = BENCHMARK_SYMBOL) -> dict[str, float]:
    """基準的含息還原指數（股利於除息日再投入），日期 → 指數值。

    每次由日線重算，分割後不會像存死的收盤價那樣出現斷層。
    """
    dividends = {r["ex_date"]: float(r["amount"]) for r in conn.execute(
        "SELECT ex_date, amount FROM corporate_actions WHERE symbol = ? AND action_type = 'DIVIDEND';", (symbol,)).fetchall()}
    index: dict[str, float] = {}
    units, value = 1.0, 0.0
    for r in conn.execute(
        "SELECT quote_time, close FROM market_quotes WHERE symbol = ? AND source = ? ORDER BY quote_time;", (symbol, PRICE_SOURCE)
    ).fetchall():
        day, close = taipei_date_of(r["quote_time"]), float(r["close"])
        units *= 1.0 + dividends.get(day, 0.0) / close
        value = units * close
        index[day] = value
    return index


def get_performance(conn: sqlite3.Connection, account_id: int = 1, *, now: datetime | None = None) -> dict[str, Any]:
    acct = _ensure_account(conn, account_id, now=now)
    initial = float(acct["initial_cash"])
    index = benchmark_index(conn)
    days = sorted(index)

    def benchmark_on(day: str) -> float | None:
        past = [d for d in days if d <= day]
        return index[past[-1]] if past else None

    base: float | None = None
    snapshots: list[dict[str, Any]] = []
    for r in conn.execute("SELECT * FROM equity_snapshots WHERE account_id = ? ORDER BY snapshot_date;", (account_id,)).fetchall():
        value = benchmark_on(r["snapshot_date"])
        base = base if base is not None else value
        snapshots.append({
            "snapshot_date": r["snapshot_date"],
            "total_equity": round(float(r["total_equity"]), 2),
            "cumulative_dividends": round(float(r["cumulative_dividends"]), 2),
            "my_return_pct": round((float(r["total_equity"]) - initial) / initial * 100.0, 2),
            "benchmark_return_pct": round((value / base - 1.0) * 100.0, 2) if value and base else None,
        })
    dividends = [dict(r) for r in conn.execute(
        "SELECT * FROM dividend_logs WHERE account_id = ? ORDER BY ex_date DESC, id DESC;", (account_id,)).fetchall()]
    splits = [dict(r) for r in conn.execute(
        "SELECT * FROM split_logs WHERE account_id = ? ORDER BY ex_date DESC;", (account_id,)).fetchall()]
    closed = [_format_order_row(r) for r in conn.execute(
        "SELECT * FROM orders WHERE account_id = ? AND side = 'SELL' AND status = 'FILLED' ORDER BY id DESC;", (account_id,)).fetchall()]
    mindset = summarize_mindset_performance(closed)
    return {
        "account_id": account_id,
        "account_name": str(acct["name"]),
        "benchmark_symbol": BENCHMARK_SYMBOL,
        "snapshots": snapshots,
        "dividends": dividends,
        "splits": splits,
        "cumulative_dividends": round(sum(float(d["total_cash"]) for d in dividends), 2),
        "mindset_stats": mindset["stats"],
        "journal_insight": mindset["insight"],
        "mindset_tag_labels": dict(MINDSET_TAGS),
    }
