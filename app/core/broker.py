"""模擬撮合與多帳戶帳務模組：台股費稅試算、純市價防作弊撮合、股利自動入帳、績效快照與復盤紀錄。"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.risk_guard import OrderRequest, RiskCheckResult, RiskGuard
from app.core.trading_rules import (
    MINDSET_TAGS,
    calculate_tw_trade_costs,
    estimate_roundtrip_max_loss,
    normalize_mindset_tags,
    summarize_mindset_performance,
)

TAIPEI_TZ = timezone(timedelta(hours=8))
BENCHMARK_SYMBOL = "0050.TW"


def _to_utc(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso_now(now: datetime | None = None) -> str:
    return _to_utc(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def _taipei_date(now: datetime | None = None) -> str:
    return _to_utc(now).astimezone(TAIPEI_TZ).strftime("%Y-%m-%d")


def _encode_tags(tags: list[str] | str | None) -> str:
    return ",".join(normalize_mindset_tags(tags))


def _decode_tags(raw: str | list[str] | None) -> list[str]:
    return normalize_mindset_tags(raw)


def _sync_legacy_account_state(
    conn: sqlite3.Connection,
    *,
    initial_cash: float,
    cash_balance: float,
    daily_realized_pnl: float,
    now_iso: str,
) -> None:
    """保持舊版單例 account_state(id=1) 與 accounts(id=1) 同步，確保既有查詢相容。"""
    conn.execute(
        """
        INSERT INTO account_state (id, initial_cash, cash_balance, daily_realized_pnl, updated_at)
        VALUES (1, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            initial_cash = excluded.initial_cash,
            cash_balance = excluded.cash_balance,
            daily_realized_pnl = excluded.daily_realized_pnl,
            updated_at = excluded.updated_at;
        """,
        (round(initial_cash, 2), round(cash_balance, 2), round(daily_realized_pnl, 2), now_iso),
    )


def _ensure_account(
    conn: sqlite3.Connection,
    account_id: int = 1,
    *,
    now: datetime | None = None,
) -> sqlite3.Row:
    """取得指定帳戶並在台北跨日時自動歸零 daily_realized_pnl。"""
    row = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
    if row is None:
        raise KeyError(f"找不到模擬帳戶：{account_id}")

    today_tpe = _taipei_date(now)
    current_pnl_date = str(row["pnl_date"] or "")
    if current_pnl_date != today_tpe:
        now_iso = _iso_now(now)
        # 僅在已有舊日期且跨日時歸零當日已實現損益；若為空日期則補上今日日期
        new_daily_pnl = 0.0 if current_pnl_date else float(row["daily_realized_pnl"])
        with conn:
            conn.execute(
                "UPDATE accounts SET daily_realized_pnl = ?, pnl_date = ?, updated_at = ? WHERE id = ?;",
                (new_daily_pnl, today_tpe, now_iso, account_id),
            )
            if account_id == 1:
                _sync_legacy_account_state(
                    conn,
                    initial_cash=float(row["initial_cash"]),
                    cash_balance=float(row["cash_balance"]),
                    daily_realized_pnl=new_daily_pnl,
                    now_iso=now_iso,
                )
        row = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
        assert row is not None
    return row


def _evaluate_risk_with_account(
    guard: RiskGuard,
    conn: sqlite3.Connection,
    order: OrderRequest,
    *,
    total_equity: float,
    current_symbol_value: float,
    daily_realized_pnl: float,
    account_id: int = 1,
    now: datetime | None = None,
) -> RiskCheckResult:
    try:
        return guard.evaluate_order(
            conn,
            order,
            total_equity=total_equity,
            current_symbol_value=current_symbol_value,
            daily_realized_pnl=daily_realized_pnl,
            account_id=account_id,
            now=now,
        )
    except TypeError:
        return guard.evaluate_order(
            conn,
            order,
            total_equity=total_equity,
            current_symbol_value=current_symbol_value,
            daily_realized_pnl=daily_realized_pnl,
            now=now,
        )


def _record_rejected_order(
    guard: RiskGuard,
    conn: sqlite3.Connection,
    order: OrderRequest,
    *,
    status: str,
    order_type: str,
    max_loss_estimate: float,
    reject_reason: str,
    account_id: int = 1,
    now: datetime | None = None,
) -> int:
    try:
        return guard.record_order(
            conn,
            order,
            status=status,
            order_type=order_type,
            max_loss_estimate=max_loss_estimate,
            reject_reason=reject_reason,
            account_id=account_id,
            now=now,
        )
    except TypeError:
        return guard.record_order(
            conn,
            order,
            status=status,
            order_type=order_type,
            max_loss_estimate=max_loss_estimate,
            reject_reason=reject_reason,
            now=now,
        )


def get_latest_prices(conn: sqlite3.Connection, *, source: str | None = None) -> dict[str, float]:
    """讀取每檔標的最新一筆已驗證收盤價（指定 source 時僅讀取該資料源）。"""
    if source:
        rows = conn.execute(
            """
            SELECT q.symbol, q.close
            FROM market_quotes q
            INNER JOIN (
                SELECT symbol, MAX(quote_time) AS max_time
                FROM market_quotes
                WHERE source = ?
                GROUP BY symbol
            ) latest
            ON q.symbol = latest.symbol AND q.quote_time = latest.max_time AND q.source = ?;
            """,
            (source, source),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT q.symbol, q.close
            FROM market_quotes q
            INNER JOIN (
                SELECT symbol, MAX(quote_time) AS max_time
                FROM market_quotes
                GROUP BY symbol
            ) latest
            ON q.symbol = latest.symbol AND q.quote_time = latest.max_time;
            """
        ).fetchall()
    prices = {r["symbol"]: float(r["close"]) for r in rows}
    # 補齊來自台股全類別下單、尚未寫入 market_quotes 的持倉現價
    cat_rows = conn.execute(
        """
        SELECT symbol, price
        FROM yahoo_category_quotes
        WHERE price IS NOT NULL
        ORDER BY updated_at ASC;
        """
    ).fetchall()
    for r in cat_rows:
        prices.setdefault(r["symbol"], float(r["price"]))
    return prices


def _split_notice_for_position(
    conn: sqlite3.Connection,
    symbol: str,
    first_bought_date: str | None,
) -> dict[str, Any] | None:
    """查詢持倉標的近期除權／分割事件，回傳白話提醒（不自動異動股數）。"""
    if first_bought_date:
        row = conn.execute(
            """
            SELECT symbol, ex_date, amount, ratio_text
            FROM corporate_actions
            WHERE symbol = ? AND action_type = 'SPLIT' AND ex_date >= ?
            ORDER BY ex_date DESC
            LIMIT 1;
            """,
            (symbol, first_bought_date),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT symbol, ex_date, amount, ratio_text
            FROM corporate_actions
            WHERE symbol = ? AND action_type = 'SPLIT'
            ORDER BY ex_date DESC
            LIMIT 1;
            """,
            (symbol,),
        ).fetchone()
    if row is None:
        return None
    ratio = str(row["ratio_text"] or row["amount"])
    return {
        "symbol": str(row["symbol"]),
        "ex_date": str(row["ex_date"]),
        "amount": float(row["amount"]),
        "ratio_text": ratio,
        "message": f"於 {row['ex_date']} 發生除權／分割（{ratio}），模擬倉位股數不自動調整，請留意均價差異",
    }


def _account_summary_dict(
    conn: sqlite3.Connection,
    acct_row: sqlite3.Row,
    latest_prices: dict[str, float],
) -> dict[str, Any]:
    acct_id = int(acct_row["id"])
    pos_rows = conn.execute(
        "SELECT symbol, quantity, avg_cost FROM positions WHERE account_id = ? AND quantity > 0;",
        (acct_id,),
    ).fetchall()
    positions_value = 0.0
    for pr in pos_rows:
        cur_p = latest_prices.get(pr["symbol"], float(pr["avg_cost"]))
        positions_value += int(pr["quantity"]) * cur_p
    positions_value = round(positions_value, 2)

    div_row = conn.execute(
        "SELECT COALESCE(SUM(total_cash), 0.0) AS total_div FROM dividend_logs WHERE account_id = ?;",
        (acct_id,),
    ).fetchone()
    cumulative_dividends = round(float(div_row["total_div"]) if div_row else 0.0, 2)

    initial_cash = round(float(acct_row["initial_cash"]), 2)
    cash_balance = round(float(acct_row["cash_balance"]), 2)
    total_equity = round(cash_balance + positions_value, 2)
    total_return_with_div_pct = round(
        ((total_equity - initial_cash) / initial_cash * 100.0) if initial_cash > 0 else 0.0, 2
    )
    price_return_pct = round(
        ((total_equity - cumulative_dividends - initial_cash) / initial_cash * 100.0) if initial_cash > 0 else 0.0, 2
    )
    return {
        "id": acct_id,
        "name": str(acct_row["name"]),
        "initial_cash": initial_cash,
        "cash_balance": cash_balance,
        "positions_value": positions_value,
        "total_equity": total_equity,
        "daily_realized_pnl": round(float(acct_row["daily_realized_pnl"]), 2),
        "pnl_date": str(acct_row["pnl_date"] or ""),
        "fee_discount": float(acct_row["fee_discount"]),
        "min_fee_lot": int(acct_row["min_fee_lot"]),
        "min_fee_odd": int(acct_row["min_fee_odd"]),
        "cumulative_dividends": cumulative_dividends,
        "price_return_pct": price_return_pct,
        "total_return_with_div_pct": total_return_with_div_pct,
        "created_at": str(acct_row["created_at"]),
        "updated_at": str(acct_row["updated_at"]),
    }


def list_accounts(
    conn: sqlite3.Connection,
    *,
    source: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """列出所有模擬交易帳戶與最新資產／報酬摘要。"""
    rows = conn.execute("SELECT id FROM accounts ORDER BY id ASC;").fetchall()
    latest_prices = get_latest_prices(conn, source=source)
    out: list[dict[str, Any]] = []
    for r in rows:
        acct = _ensure_account(conn, int(r["id"]), now=now)
        out.append(_account_summary_dict(conn, acct, latest_prices))
    return out


def create_account(
    conn: sqlite3.Connection,
    name: str,
    initial_cash: float = 1_000_000.0,
    *,
    fee_discount: float = 0.28,
    min_fee_lot: int = 20,
    min_fee_odd: int = 1,
    source: str | None = None,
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
    now_iso = _iso_now(now)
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

    record_equity_snapshot(conn, new_id, source=source, now=now)
    acct = _ensure_account(conn, new_id, now=now)
    return _account_summary_dict(conn, acct, get_latest_prices(conn, source=source))


def update_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    name: str | None = None,
    fee_discount: float | None = None,
    min_fee_lot: int | None = None,
    min_fee_odd: int | None = None,
    source: str | None = None,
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
        now_iso = _iso_now(now)
        updates.append("updated_at = ?")
        params.extend([now_iso, account_id])
        with conn:
            conn.execute(f"UPDATE accounts SET {', '.join(updates)} WHERE id = ?;", params)

    acct = _ensure_account(conn, account_id, now=now)
    return _account_summary_dict(conn, acct, get_latest_prices(conn, source=source))


def reset_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    initial_cash: float | None = None,
    source: str | None = None,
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

    now_iso = _iso_now(now)
    today_tpe = _taipei_date(now)
    with conn:
        conn.execute("DELETE FROM positions WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM orders WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM risk_lockouts WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM dividend_logs WHERE account_id = ?;", (account_id,))
        conn.execute("DELETE FROM equity_snapshots WHERE account_id = ?;", (account_id,))
        conn.execute(
            """
            UPDATE accounts
            SET initial_cash = ?, cash_balance = ?, daily_realized_pnl = 0.0, pnl_date = ?, updated_at = ?
            WHERE id = ?;
            """,
            (new_init, new_init, today_tpe, now_iso, account_id),
        )
        if account_id == 1:
            _sync_legacy_account_state(
                conn,
                initial_cash=new_init,
                cash_balance=new_init,
                daily_realized_pnl=0.0,
                now_iso=now_iso,
            )

    record_equity_snapshot(conn, account_id, source=source, now=now)
    refreshed = _ensure_account(conn, account_id, now=now)
    return _account_summary_dict(conn, refreshed, get_latest_prices(conn, source=source))


def _format_order_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["account_id"] = int(d.get("account_id") or 1)
    d["fee"] = round(float(d.get("fee") or 0.0), 2)
    d["tax"] = round(float(d.get("tax") or 0.0), 2)
    d["realized_pnl"] = round(float(d["realized_pnl"]), 2) if d.get("realized_pnl") is not None else None
    d["mindset_tags"] = _decode_tags(d.get("mindset_tags"))
    d["journal_note"] = str(d.get("journal_note") or "")
    return d


def get_portfolio(
    conn: sqlite3.Connection,
    symbol_names: dict[str, str] | None = None,
    *,
    source: str | None = None,
    account_id: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    """彙整指定帳戶總資產、現金、含息／價差報酬、持倉浮動損益、除權提醒、冷靜鎖與最近交易紀錄。"""
    names = symbol_names or {}
    acct = _ensure_account(conn, account_id, now=now)
    latest_prices = get_latest_prices(conn, source=source)
    pos_rows = conn.execute(
        "SELECT * FROM positions WHERE account_id = ? AND quantity > 0 ORDER BY symbol ASC;",
        (account_id,),
    ).fetchall()

    positions: list[dict[str, Any]] = []
    positions_value = 0.0
    for row in pos_rows:
        symbol = row["symbol"]
        qty = int(row["quantity"])
        avg_cost = float(row["avg_cost"])
        current_price = latest_prices.get(symbol, avg_cost)
        market_value = round(qty * current_price, 2)
        unrealized_pnl = round((current_price - avg_cost) * qty, 2)
        unrealized_pct = round(((current_price - avg_cost) / avg_cost * 100.0) if avg_cost > 0 else 0.0, 2)
        positions_value += market_value
        display_name = names.get(symbol)
        if not display_name:
            name_row = conn.execute(
                "SELECT symbol_name FROM yahoo_category_quotes WHERE symbol = ? LIMIT 1;",
                (symbol,),
            ).fetchone()
            display_name = str(name_row["symbol_name"]) if name_row else symbol

        first_bought = row["first_bought_date"] if "first_bought_date" in row.keys() else None
        entry_tags = _decode_tags(row["entry_mindset_tags"] if "entry_mindset_tags" in row.keys() else "")
        positions.append(
            {
                "symbol": symbol,
                "name": display_name,
                "quantity": qty,
                "avg_cost": round(avg_cost, 2),
                "current_price": round(current_price, 2),
                "market_value": market_value,
                "unrealized_pnl": unrealized_pnl,
                "unrealized_pct": unrealized_pct,
                "stop_loss_price": row["stop_loss_price"],
                "take_profit_price": row["take_profit_price"],
                "entry_mindset_tags": entry_tags,
                "first_bought_date": first_bought,
                "split_notice": _split_notice_for_position(conn, symbol, first_bought),
            }
        )

    div_row = conn.execute(
        "SELECT COALESCE(SUM(total_cash), 0.0) AS total_div FROM dividend_logs WHERE account_id = ?;",
        (account_id,),
    ).fetchone()
    cumulative_dividends = round(float(div_row["total_div"]) if div_row else 0.0, 2)

    cash_balance = round(float(acct["cash_balance"]), 2)
    positions_value = round(positions_value, 2)
    total_equity = round(cash_balance + positions_value, 2)
    initial_cash = round(float(acct["initial_cash"]), 2)
    total_return_with_div_pct = round(
        ((total_equity - initial_cash) / initial_cash * 100.0) if initial_cash > 0 else 0.0, 2
    )
    price_return_pct = round(
        ((total_equity - cumulative_dividends - initial_cash) / initial_cash * 100.0) if initial_cash > 0 else 0.0, 2
    )

    now_iso = _iso_now(now)
    lock_row = conn.execute(
        """
        SELECT reason, unlock_at FROM risk_lockouts
        WHERE account_id = ? AND unlock_at > ?
        ORDER BY unlock_at DESC
        LIMIT 1;
        """,
        (account_id, now_iso),
    ).fetchone()
    risk_row = conn.execute("SELECT * FROM risk_settings WHERE id = 1;").fetchone()
    order_rows = conn.execute(
        "SELECT * FROM orders WHERE account_id = ? ORDER BY id DESC LIMIT 30;",
        (account_id,),
    ).fetchall()

    return {
        "account_id": int(acct["id"]),
        "account_name": str(acct["name"]),
        "fee_discount": float(acct["fee_discount"]),
        "min_fee_lot": int(acct["min_fee_lot"]),
        "min_fee_odd": int(acct["min_fee_odd"]),
        "initial_cash": initial_cash,
        "cash_balance": cash_balance,
        "positions_value": positions_value,
        "total_equity": total_equity,
        "cumulative_dividends": cumulative_dividends,
        "price_return_pct": price_return_pct,
        "total_return_with_div_pct": total_return_with_div_pct,
        "total_return_pct": total_return_with_div_pct,
        "daily_realized_pnl": round(float(acct["daily_realized_pnl"]), 2),
        "active_lockout": dict(lock_row) if lock_row else None,
        "risk_settings": dict(risk_row) if risk_row else {},
        "positions": positions,
        "recent_orders": [_format_order_row(r) for r in order_rows],
    }


def _account_metrics_for_symbol(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    source: str | None = None,
    account_id: int = 1,
    now: datetime | None = None,
) -> tuple[float, float, float, float]:
    """取得總資產、可用現金、該標的目前市值、當日已實現損益。"""
    portfolio = get_portfolio(conn, source=source, account_id=account_id, now=now)
    symbol_value = 0.0
    for p in portfolio["positions"]:
        if p["symbol"] == symbol:
            symbol_value = float(p["market_value"])
            break
    return (
        float(portfolio["total_equity"]),
        float(portfolio["cash_balance"]),
        symbol_value,
        float(portfolio["daily_realized_pnl"]),
    )


def _build_cost_breakdown(
    symbol: str,
    side: str,
    quantity: int,
    market_price: float,
    stop_loss_price: float | None,
    acct: sqlite3.Row,
) -> dict[str, Any]:
    fee_discount = float(acct["fee_discount"])
    min_fee_lot = int(acct["min_fee_lot"])
    min_fee_odd = int(acct["min_fee_odd"])
    costs = calculate_tw_trade_costs(
        symbol,
        side,
        quantity,
        market_price,
        fee_discount=fee_discount,
        min_fee_lot=min_fee_lot,
        min_fee_odd=min_fee_odd,
    )
    if side == "BUY" and quantity > 0 and market_price > 0:
        loss = estimate_roundtrip_max_loss(
            symbol,
            quantity,
            market_price,
            stop_loss_price,
            fee_discount=fee_discount,
            min_fee_lot=min_fee_lot,
            min_fee_odd=min_fee_odd,
        )
    else:
        loss = {"price_loss": 0.0, "buy_fee": 0.0, "est_sell_fee": 0.0, "est_sell_tax": 0.0, "net_max_loss": 0.0}

    return {
        "market_price": round(market_price, 4),
        "notional": costs["notional"],
        "is_odd_lot": bool(costs["is_odd_lot"]),
        "fee": float(costs["fee"]),
        "tax": float(costs["tax"]),
        "tax_rate": float(costs["tax_rate"]),
        "total_cost": float(costs["total_cost"]),
        "net_cash_delta": float(costs["net_cash_delta"]),
        "price_loss": float(loss["price_loss"]),
        "buy_fee": float(loss["buy_fee"]),
        "est_sell_fee": float(loss["est_sell_fee"]),
        "est_sell_tax": float(loss["est_sell_tax"]),
        "net_max_loss_estimate": float(loss["net_max_loss"]),
        "fee_discount": fee_discount,
        "min_fee_lot": min_fee_lot,
        "min_fee_odd": min_fee_odd,
    }


def _resolve_market_price(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    source: str | None = None,
) -> float | None:
    prices = get_latest_prices(conn, source=source)
    p = prices.get(symbol)
    if p is None or not math.isfinite(p) or p <= 0:
        return None
    return round(float(p), 4)


def preview_order_with_costs(
    conn: sqlite3.Connection,
    order: OrderRequest,
    *,
    source: str | None = None,
    account_id: int = 1,
    now: datetime | None = None,
) -> tuple[RiskCheckResult, dict[str, Any] | None]:
    """下單前預覽（含台股費稅與純市價防作弊）：回傳風控檢核結果與 cost_breakdown。"""
    acct = _ensure_account(conn, account_id, now=now)
    side = (order.side or "").upper()
    if side not in ("BUY", "SELL"):
        return (RiskCheckResult(allowed=False, reasons=["交易方向必須為 BUY（買進）或 SELL（賣出）"]), None)
    if order.quantity <= 0:
        return (RiskCheckResult(allowed=False, reasons=["下單數量必須大於 0"]), None)

    market_price = _resolve_market_price(conn, order.symbol, source=source)
    if market_price is None:
        return (
            RiskCheckResult(allowed=False, reasons=[f"查無 {order.symbol} 的最新市價報價，無法以市價撮合"]),
            None,
        )

    cost_breakdown = _build_cost_breakdown(order.symbol, side, order.quantity, market_price, order.stop_loss_price, acct)
    total_equity, cash_balance, symbol_value, daily_pnl = _account_metrics_for_symbol(
        conn, order.symbol, source=source, account_id=account_id, now=now
    )

    if side == "BUY":
        needed_cash = round(cost_breakdown["notional"] + cost_breakdown["fee"], 2)
        if needed_cash > cash_balance:
            return (
                RiskCheckResult(
                    allowed=False,
                    reasons=[
                        f"可用模擬現金不足（含手續費共需 {needed_cash:,.0f} 元，僅剩 {cash_balance:,.0f} 元）"
                    ],
                ),
                cost_breakdown,
            )

    preview_req = OrderRequest(
        symbol=order.symbol,
        side=side,
        quantity=order.quantity,
        price=market_price,
        stop_loss_price=order.stop_loss_price,
        confirmed_by_user=False,
    )
    check = _evaluate_risk_with_account(
        RiskGuard(),
        conn,
        preview_req,
        total_equity=total_equity,
        current_symbol_value=symbol_value,
        daily_realized_pnl=daily_pnl,
        account_id=account_id,
        now=now,
    )
    return check, cost_breakdown


def preview_order(
    conn: sqlite3.Connection,
    order: OrderRequest,
    *,
    source: str | None = None,
    account_id: int = 1,
    now: datetime | None = None,
) -> RiskCheckResult:
    """下單前預覽（相容舊介面）：回傳 RiskCheckResult。"""
    check, _ = preview_order_with_costs(conn, order, source=source, account_id=account_id, now=now)
    return check


def execute_order(
    conn: sqlite3.Connection,
    order: OrderRequest,
    *,
    order_type: str = "MANUAL",
    take_profit_price: float | None = None,
    source: str | None = None,
    account_id: int = 1,
    mindset_tags: list[str] | str | None = None,
    journal_note: str = "",
    now: datetime | None = None,
) -> tuple[bool, RiskCheckResult, dict[str, Any] | None]:
    """執行模擬下單（純市價防作弊 + 台股手續費／證交稅 + 多帳戶隔離 + 心態復盤紀錄）。"""
    guard = RiskGuard()
    acct = _ensure_account(conn, account_id, now=now)
    side = (order.side or "").upper()
    if side not in ("BUY", "SELL"):
        return (False, RiskCheckResult(allowed=False, reasons=["交易方向必須為 BUY（買進）或 SELL（賣出）"]), None)
    if order.quantity <= 0:
        return (False, RiskCheckResult(allowed=False, reasons=["下單數量必須大於 0"]), None)

    market_price = _resolve_market_price(conn, order.symbol, source=source)
    if market_price is None:
        return (
            False,
            RiskCheckResult(allowed=False, reasons=[f"查無 {order.symbol} 的最新市價報價，無法以市價撮合"]),
            None,
        )

    if side == "BUY" and take_profit_price is not None and (
        not math.isfinite(take_profit_price) or take_profit_price <= market_price
    ):
        return (False, RiskCheckResult(allowed=False, reasons=["停利目標價必須高於最新市價"]), None)

    market_order = OrderRequest(
        symbol=order.symbol,
        side=side,
        quantity=order.quantity,
        price=market_price,
        stop_loss_price=order.stop_loss_price,
        confirmed_by_user=order.confirmed_by_user,
    )
    cost_breakdown = _build_cost_breakdown(
        order.symbol, side, order.quantity, market_price, order.stop_loss_price, acct
    )

    total_equity, cash_balance, symbol_value, daily_pnl = _account_metrics_for_symbol(
        conn, order.symbol, source=source, account_id=account_id, now=now
    )
    check = _evaluate_risk_with_account(
        guard,
        conn,
        market_order,
        total_equity=total_equity,
        current_symbol_value=symbol_value,
        daily_realized_pnl=daily_pnl,
        account_id=account_id,
        now=now,
    )
    if not check.allowed:
        if check.locked_until:
            _record_rejected_order(
                guard,
                conn,
                market_order,
                status="LOCKED",
                order_type=order_type,
                max_loss_estimate=check.max_loss_estimate,
                reject_reason="；".join(check.reasons),
                account_id=account_id,
                now=now,
            )
        elif not check.requires_confirmation:
            _record_rejected_order(
                guard,
                conn,
                market_order,
                status="REJECTED",
                order_type=order_type,
                max_loss_estimate=check.max_loss_estimate,
                reject_reason="；".join(check.reasons),
                account_id=account_id,
                now=now,
            )
        return (False, check, None)

    now_iso = _iso_now(now)
    today_tpe = _taipei_date(now)
    notional = float(cost_breakdown["notional"])
    fee = float(cost_breakdown["fee"])
    tax = float(cost_breakdown["tax"])
    norm_tags = normalize_mindset_tags(mindset_tags)
    clean_note = (journal_note or "").strip()[:500]
    realized_pnl: float | None = None
    saved_tags_list: list[str] = list(norm_tags)

    with conn:
        fresh_acct = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
        if fresh_acct is None:
            raise KeyError(f"找不到模擬帳戶：{account_id}")
        cash_balance = round(float(fresh_acct["cash_balance"]), 2)
        daily_pnl = round(float(fresh_acct["daily_realized_pnl"]), 2)
        init_cash = round(float(fresh_acct["initial_cash"]), 2)

        pos = conn.execute(
            "SELECT * FROM positions WHERE account_id = ? AND symbol = ?;",
            (account_id, order.symbol),
        ).fetchone()

        if side == "BUY":
            needed_cash = round(notional + fee, 2)
            if needed_cash > cash_balance:
                return (
                    False,
                    RiskCheckResult(
                        allowed=False,
                        reasons=[f"可用模擬現金不足（含手續費尚缺 {needed_cash - cash_balance:,.0f} 元）"],
                    ),
                    None,
                )
            new_cash = round(cash_balance - needed_cash, 2)
            old_qty = int(pos["quantity"]) if pos else 0
            old_cost = float(pos["avg_cost"]) if pos else 0.0
            new_qty = old_qty + order.quantity
            # 買進手續費併入平均持股成本，與台股券商損益表一致
            new_avg = round(((old_qty * old_cost) + notional + fee) / new_qty, 4)
            sl_price = (
                order.stop_loss_price
                if order.stop_loss_price is not None
                else (pos["stop_loss_price"] if pos else None)
            )
            tp_price = (
                take_profit_price
                if take_profit_price is not None
                else (pos["take_profit_price"] if pos else None)
            )
            existing_tags = _decode_tags(pos["entry_mindset_tags"]) if pos else []
            merged_pos_tags = normalize_mindset_tags(existing_tags + norm_tags) if norm_tags else existing_tags
            first_bought = (pos["first_bought_date"] if pos and pos["first_bought_date"] else today_tpe)

            conn.execute(
                """
                INSERT INTO positions
                    (account_id, symbol, quantity, avg_cost, stop_loss_price, take_profit_price,
                     entry_mindset_tags, first_bought_date, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, symbol) DO UPDATE SET
                    quantity = excluded.quantity,
                    avg_cost = excluded.avg_cost,
                    stop_loss_price = excluded.stop_loss_price,
                    take_profit_price = excluded.take_profit_price,
                    entry_mindset_tags = excluded.entry_mindset_tags,
                    first_bought_date = COALESCE(positions.first_bought_date, excluded.first_bought_date),
                    updated_at = excluded.updated_at;
                """,
                (
                    account_id,
                    order.symbol,
                    new_qty,
                    new_avg,
                    sl_price,
                    tp_price,
                    ",".join(merged_pos_tags),
                    first_bought,
                    now_iso,
                ),
            )
            conn.execute(
                "UPDATE accounts SET cash_balance = ?, pnl_date = ?, updated_at = ? WHERE id = ?;",
                (new_cash, today_tpe, now_iso, account_id),
            )
            if account_id == 1:
                _sync_legacy_account_state(
                    conn,
                    initial_cash=init_cash,
                    cash_balance=new_cash,
                    daily_realized_pnl=daily_pnl,
                    now_iso=now_iso,
                )
        else:
            if pos is None or int(pos["quantity"]) < order.quantity:
                held = int(pos["quantity"]) if pos else 0
                return (
                    False,
                    RiskCheckResult(allowed=False, reasons=[f"目前僅持有 {held} 股，不足賣出 {order.quantity} 股"]),
                    None,
                )
            avg_cost = float(pos["avg_cost"])
            # 賣出已實現淨損益：avg_cost 已含買進手續費，再扣賣出手續費與證交稅
            realized_pnl = round((market_price - avg_cost) * order.quantity - fee - tax, 2)
            new_cash = round(cash_balance + notional - fee - tax, 2)
            new_daily_pnl = round(daily_pnl + realized_pnl, 2)
            # 賣出若未填心態標籤，自動繼承進場標籤便於心態勝率復盤統計
            if not saved_tags_list:
                saved_tags_list = _decode_tags(pos["entry_mindset_tags"])

            remaining = int(pos["quantity"]) - order.quantity
            if remaining == 0:
                conn.execute(
                    "DELETE FROM positions WHERE account_id = ? AND symbol = ?;",
                    (account_id, order.symbol),
                )
            else:
                conn.execute(
                    "UPDATE positions SET quantity = ?, updated_at = ? WHERE account_id = ? AND symbol = ?;",
                    (remaining, now_iso, account_id, order.symbol),
                )
            conn.execute(
                """
                UPDATE accounts
                SET cash_balance = ?, daily_realized_pnl = ?, pnl_date = ?, updated_at = ?
                WHERE id = ?;
                """,
                (new_cash, new_daily_pnl, today_tpe, now_iso, account_id),
            )
            if account_id == 1:
                _sync_legacy_account_state(
                    conn,
                    initial_cash=init_cash,
                    cash_balance=new_cash,
                    daily_realized_pnl=new_daily_pnl,
                    now_iso=now_iso,
                )

        cur = conn.execute(
            """
            INSERT INTO orders
                (account_id, symbol, side, order_type, quantity, price, fee, tax, realized_pnl,
                 max_loss_estimate, confirmed_by_user, status, reject_reason,
                 mindset_tags, journal_note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'FILLED', NULL, ?, ?, ?);
            """,
            (
                account_id,
                order.symbol,
                side,
                order_type,
                order.quantity,
                market_price,
                fee,
                tax,
                realized_pnl,
                check.max_loss_estimate,
                ",".join(saved_tags_list),
                clean_note,
                now_iso,
            ),
        )
        order_id = int(cur.lastrowid)

    record_equity_snapshot(conn, account_id, source=source, now=now)

    return (
        True,
        check,
        {
            "order_id": order_id,
            "account_id": account_id,
            "symbol": order.symbol,
            "side": side,
            "order_type": order_type,
            "quantity": order.quantity,
            "price": market_price,
            "market_price": market_price,
            "fee": fee,
            "tax": tax,
            "realized_pnl": realized_pnl,
            "mindset_tags": saved_tags_list,
            "journal_note": clean_note,
            "cost_breakdown": cost_breakdown,
        },
    )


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


def sync_and_credit_dividends(
    conn: sqlite3.Connection,
    account_id: int,
    actions: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """寫入除權息事件，並針對符合條件之持倉（first_bought_date < ex_date）自動將現金股利入帳。"""
    acct = _ensure_account(conn, account_id, now=now)
    now_iso = _iso_now(now)
    saved_actions = 0

    with conn:
        for act in actions:
            sym = str(act.get("symbol") or "").strip().upper()
            ex_date = str(act.get("ex_date") or "").strip()
            act_type = str(act.get("action_type") or "").strip().upper()
            raw_amt = act.get("amount")
            if not sym or not ex_date or act_type not in ("DIVIDEND", "SPLIT"):
                continue
            if raw_amt is None or isinstance(raw_amt, bool) or not isinstance(raw_amt, (int, float)):
                continue
            amt = float(raw_amt)
            if not math.isfinite(amt) or amt <= 0:
                continue
            ratio_text = str(act["ratio_text"]) if act.get("ratio_text") is not None else None
            conn.execute(
                """
                INSERT INTO corporate_actions (symbol, ex_date, action_type, amount, ratio_text, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, ex_date, action_type) DO UPDATE SET
                    amount = excluded.amount,
                    ratio_text = excluded.ratio_text,
                    updated_at = excluded.updated_at;
                """,
                (sym, ex_date, act_type, amt, ratio_text, now_iso),
            )
            saved_actions += 1

    pos_rows = conn.execute(
        "SELECT symbol, quantity, first_bought_date FROM positions WHERE account_id = ? AND quantity > 0;",
        (account_id,),
    ).fetchall()

    newly_credited: list[dict[str, Any]] = []
    credited_total = 0.0
    split_notices: list[dict[str, Any]] = []

    with conn:
        fresh_acct = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
        assert fresh_acct is not None
        cash_balance = round(float(fresh_acct["cash_balance"]), 2)
        init_cash = round(float(fresh_acct["initial_cash"]), 2)
        daily_pnl = round(float(fresh_acct["daily_realized_pnl"]), 2)

        for pos in pos_rows:
            sym = str(pos["symbol"])
            qty = int(pos["quantity"])
            first_bought = str(pos["first_bought_date"] or "")

            notice = _split_notice_for_position(conn, sym, first_bought or None)
            if notice is not None:
                split_notices.append(notice)

            if not first_bought:
                continue

            div_actions = conn.execute(
                """
                SELECT ex_date, amount
                FROM corporate_actions
                WHERE symbol = ? AND action_type = 'DIVIDEND' AND amount > 0 AND ex_date > ?
                ORDER BY ex_date ASC;
                """,
                (sym, first_bought),
            ).fetchall()

            for d_act in div_actions:
                ex_date = str(d_act["ex_date"])
                cash_per_share = round(float(d_act["amount"]), 4)
                total_cash = round(qty * cash_per_share, 2)
                if total_cash <= 0:
                    continue
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO dividend_logs
                        (account_id, symbol, ex_date, shares, cash_per_share, total_cash, credited_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?);
                    """,
                    (account_id, sym, ex_date, qty, cash_per_share, total_cash, now_iso),
                )
                if cur.rowcount == 1:
                    cash_balance = round(cash_balance + total_cash, 2)
                    credited_total = round(credited_total + total_cash, 2)
                    newly_credited.append(
                        {
                            "account_id": account_id,
                            "symbol": sym,
                            "ex_date": ex_date,
                            "shares": qty,
                            "cash_per_share": cash_per_share,
                            "total_cash": total_cash,
                            "credited_at": now_iso,
                        }
                    )

        if credited_total > 0:
            conn.execute(
                "UPDATE accounts SET cash_balance = ?, updated_at = ? WHERE id = ?;",
                (cash_balance, now_iso, account_id),
            )
            if account_id == 1:
                _sync_legacy_account_state(
                    conn,
                    initial_cash=init_cash,
                    cash_balance=cash_balance,
                    daily_realized_pnl=daily_pnl,
                    now_iso=now_iso,
                )

    return {
        "account_id": int(acct["id"]),
        "actions_saved": saved_actions,
        "newly_credited": newly_credited,
        "credited_total_cash": round(credited_total, 2),
        "split_notices": split_notices,
    }


def record_equity_snapshot(
    conn: sqlite3.Connection,
    account_id: int = 1,
    *,
    source: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """寫入指定帳戶今日台北日期之資產快照（含 0050.TW 收盤價作為大盤基準）。"""
    portfolio = get_portfolio(conn, source=source, account_id=account_id, now=now)
    latest_prices = get_latest_prices(conn, source=source)
    benchmark_close = latest_prices.get(BENCHMARK_SYMBOL)
    snap_date = _taipei_date(now)
    now_iso = _iso_now(now)

    with conn:
        conn.execute(
            """
            INSERT INTO equity_snapshots
                (account_id, snapshot_date, total_equity, cash_balance, positions_value,
                 cumulative_dividends, benchmark_close, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, snapshot_date) DO UPDATE SET
                total_equity = excluded.total_equity,
                cash_balance = excluded.cash_balance,
                positions_value = excluded.positions_value,
                cumulative_dividends = excluded.cumulative_dividends,
                benchmark_close = COALESCE(excluded.benchmark_close, equity_snapshots.benchmark_close),
                updated_at = excluded.updated_at;
            """,
            (
                account_id,
                snap_date,
                portfolio["total_equity"],
                portfolio["cash_balance"],
                portfolio["positions_value"],
                portfolio["cumulative_dividends"],
                round(float(benchmark_close), 2) if benchmark_close is not None else None,
                now_iso,
            ),
        )

    return {
        "account_id": account_id,
        "snapshot_date": snap_date,
        "total_equity": portfolio["total_equity"],
        "cash_balance": portfolio["cash_balance"],
        "positions_value": portfolio["positions_value"],
        "cumulative_dividends": portfolio["cumulative_dividends"],
        "benchmark_close": round(float(benchmark_close), 2) if benchmark_close is not None else None,
        "updated_at": now_iso,
    }


def get_performance(
    conn: sqlite3.Connection,
    account_id: int = 1,
    *,
    source: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """回傳帳戶績效曲線（含 0050.TW 基準比較）、現金股利明細、除權提醒與心態勝率復盤統計。"""
    acct = _ensure_account(conn, account_id, now=now)
    record_equity_snapshot(conn, account_id, source=source, now=now)
    initial_cash = float(acct["initial_cash"])

    snap_rows = conn.execute(
        "SELECT * FROM equity_snapshots WHERE account_id = ? ORDER BY snapshot_date ASC;",
        (account_id,),
    ).fetchall()

    base_benchmark: float | None = None
    for sr in snap_rows:
        bc = sr["benchmark_close"]
        if bc is not None and float(bc) > 0:
            base_benchmark = float(bc)
            break

    snapshots: list[dict[str, Any]] = []
    for sr in snap_rows:
        eq = float(sr["total_equity"])
        cum_div = float(sr["cumulative_dividends"])
        bc = float(sr["benchmark_close"]) if sr["benchmark_close"] is not None else None
        my_ret = round(((eq - initial_cash) / initial_cash * 100.0) if initial_cash > 0 else 0.0, 2)
        price_ret = round(((eq - cum_div - initial_cash) / initial_cash * 100.0) if initial_cash > 0 else 0.0, 2)
        bench_ret = (
            round(((bc - base_benchmark) / base_benchmark * 100.0), 2)
            if (bc is not None and base_benchmark is not None and base_benchmark > 0)
            else None
        )
        snapshots.append(
            {
                "snapshot_date": str(sr["snapshot_date"]),
                "total_equity": round(eq, 2),
                "cash_balance": round(float(sr["cash_balance"]), 2),
                "positions_value": round(float(sr["positions_value"]), 2),
                "cumulative_dividends": round(cum_div, 2),
                "benchmark_close": round(bc, 2) if bc is not None else None,
                "my_return_pct": my_ret,
                "price_return_pct": price_ret,
                "benchmark_return_pct": bench_ret,
            }
        )

    div_rows = conn.execute(
        """
        SELECT id, account_id, symbol, ex_date, shares, cash_per_share, total_cash, credited_at
        FROM dividend_logs
        WHERE account_id = ?
        ORDER BY ex_date DESC, id DESC;
        """,
        (account_id,),
    ).fetchall()
    dividends = [dict(r) for r in div_rows]

    pos_rows = conn.execute(
        "SELECT symbol, first_bought_date FROM positions WHERE account_id = ? AND quantity > 0;",
        (account_id,),
    ).fetchall()
    split_notices: list[dict[str, Any]] = []
    for pr in pos_rows:
        notice = _split_notice_for_position(conn, str(pr["symbol"]), pr["first_bought_date"])
        if notice is not None:
            split_notices.append(notice)

    closed_rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE account_id = ? AND side = 'SELL' AND status = 'FILLED'
        ORDER BY id DESC;
        """,
        (account_id,),
    ).fetchall()
    closed_orders = [_format_order_row(r) for r in closed_rows]
    mindset_summary = summarize_mindset_performance(closed_orders)
    if isinstance(mindset_summary, dict):
        mindset_stats = mindset_summary.get("stats") or mindset_summary.get("mindset_stats") or mindset_summary.get("tags") or []
        journal_insight = str(mindset_summary.get("insight") or mindset_summary.get("journal_insight") or "")
    else:
        mindset_stats = []
        journal_insight = ""

    return {
        "account_id": account_id,
        "account_name": str(acct["name"]),
        "benchmark_symbol": BENCHMARK_SYMBOL,
        "snapshots": snapshots,
        "dividends": dividends,
        "cumulative_dividends": round(sum(float(d["total_cash"]) for d in dividends), 2),
        "split_notices": split_notices,
        "mindset_stats": mindset_stats,
        "journal_insight": journal_insight,
        "mindset_tag_labels": dict(MINDSET_TAGS),
    }


def check_stop_triggers(
    conn: sqlite3.Connection,
    *,
    source: str | None = None,
    account_id: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """掃描指定帳戶（或全部帳戶）持倉是否觸發自動停損或停利條件，觸發時以最新市價自動賣出。"""
    latest_prices = get_latest_prices(conn, source=source)
    if account_id is not None:
        pos_rows = conn.execute(
            "SELECT * FROM positions WHERE account_id = ? AND quantity > 0;",
            (account_id,),
        ).fetchall()
    else:
        pos_rows = conn.execute("SELECT * FROM positions WHERE quantity > 0;").fetchall()

    triggered: list[dict[str, Any]] = []
    for row in pos_rows:
        acct_id = int(row["account_id"])
        symbol = row["symbol"]
        price = latest_prices.get(symbol)
        if price is None:
            continue

        sl = row["stop_loss_price"]
        tp = row["take_profit_price"]
        trigger_type: str | None = None
        if sl is not None and price <= float(sl):
            trigger_type = "STOP_LOSS"
        elif tp is not None and price >= float(tp):
            trigger_type = "TAKE_PROFIT"

        if trigger_type is None:
            continue

        req = OrderRequest(
            symbol=symbol,
            side="SELL",
            quantity=int(row["quantity"]),
            price=float(price),
            confirmed_by_user=True,
        )
        ok, _, filled = execute_order(
            conn,
            req,
            order_type=trigger_type,
            source=source,
            account_id=acct_id,
            now=now,
        )
        if ok and filled:
            triggered.append(filled)

    return triggered
