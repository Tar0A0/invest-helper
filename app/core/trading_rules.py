"""台股真實交易規則模組：手續費折扣／低消、證交稅（個股／ETF）、整張與零股成本、心態標籤復盤統計。"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

TW_BASE_FEE_RATE = 0.001425
TW_STOCK_TAX_RATE = 0.003
TW_ETF_TAX_RATE = 0.001

MINDSET_TAGS: dict[str, str] = {
    "system_signal": "看系統趨勢狀態",
    "value_hold": "存股價值",
    "pullback_add": "回檔分批",
    "social_tip": "聽社群報牌",
    "fomo_chase": "怕錯過追高",
    "panic_sell": "恐慌殺低",
}


def is_etf_symbol(symbol: str) -> bool:
    """判斷是否為台股 ETF（代碼小數點前以 '00' 開頭，如 0050.TW、0056.TW）。"""
    code = (symbol or "").strip().upper().split(".", 1)[0]
    return code.startswith("00")


def securities_tax_rate(symbol: str, on: date | None = None) -> float:
    """賣出證交稅率：個股 0.3%、ETF 0.1%、債券 ETF 停徵至 2036-12-31（主動式債券 ETF 自 2027 年起適用）。"""
    if not is_etf_symbol(symbol):
        return TW_STOCK_TAX_RATE
    code = symbol.strip().upper().split(".", 1)[0]
    day = on or date.today()
    if day <= date(2036, 12, 31) and (code.endswith("B") or (code.endswith("D") and day >= date(2027, 1, 1))):
        return 0.0
    return TW_ETF_TAX_RATE


def tick_size(symbol: str, price: float) -> Decimal:
    """台股升降單位（檔位）。"""
    if is_etf_symbol(symbol):
        return Decimal("0.01") if price < 50 else Decimal("0.05")
    for ceiling, tick in ((10, "0.01"), (50, "0.05"), (100, "0.1"), (500, "0.5"), (1000, "1")):
        if price < ceiling:
            return Decimal(tick)
    return Decimal("5")


def round_to_tick(symbol: str, price: float, *, up: bool = False) -> float:
    tick = tick_size(symbol, price)
    steps = (Decimal(str(price)) / tick).to_integral_value(ROUND_CEILING if up else ROUND_FLOOR)
    return float(max(steps, Decimal(1)) * tick)


def is_valid_tick(symbol: str, price: float) -> bool:
    return Decimal(str(price)) % tick_size(symbol, price) == 0


def price_limit_range(symbol: str, reference: float) -> tuple[float, float]:
    """以參考價推算次一交易日的（跌停價, 漲停價），±10% 並向內取檔位。"""
    ref = Decimal(str(reference))
    return (
        round_to_tick(symbol, float(ref * Decimal("0.9")), up=True),
        round_to_tick(symbol, float(ref * Decimal("1.1"))),
    )


def walk_book(
    levels: list[tuple[float, int]], quantity: int, *, side: str, limit_price: float | None = None
) -> tuple[float | None, int]:
    """從最佳檔開始逐檔吃單，回傳（成交均價, 可成交股數）；五檔量不足時均價為 None。"""
    remaining, cost = quantity, 0.0
    for price, size in levels:
        if limit_price is not None and (price > limit_price if side == "BUY" else price < limit_price):
            break
        take = min(remaining, size)
        cost += take * price
        remaining -= take
        if remaining == 0:
            return round(cost / quantity, 4), quantity
    return None, quantity - remaining


def calculate_tw_trade_costs(
    symbol: str,
    side: str,
    quantity: int,
    price: float,
    *,
    fee_discount: float = 0.28,
    min_fee_lot: int = 20,
    min_fee_odd: int = 1,
) -> dict[str, Any]:
    """計算台股單筆交易之成交金額、券商手續費（無條件捨去 + 低消）與賣出證交稅。"""
    side_upper = (side or "").strip().upper()
    qty = max(0, int(quantity))
    px = float(price) if (isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(price) and price > 0) else 0.0
    notional = round(qty * px, 2) if qty > 0 and px > 0 else 0.0
    is_odd_lot = qty % 1000 != 0

    discount = max(0.0, float(fee_discount))
    min_lot = max(0, int(min_fee_lot))
    min_odd = max(0, int(min_fee_odd))

    if notional <= 0.0:
        fee = 0
    else:
        min_fee = min_odd if is_odd_lot else min_lot
        fee = max(min_fee, int(notional * TW_BASE_FEE_RATE * discount))

    if side_upper == "SELL":
        tax_rate = securities_tax_rate(symbol)
        tax = int(notional * tax_rate) if notional > 0.0 else 0
    else:
        tax_rate = 0.0
        tax = 0

    total_cost = fee + tax
    if side_upper == "BUY":
        net_cash_delta = round(-(notional + fee), 2)
    elif side_upper == "SELL":
        net_cash_delta = round(notional - fee - tax, 2)
    else:
        net_cash_delta = 0.0

    return {
        "notional": notional,
        "is_odd_lot": is_odd_lot,
        "fee": fee,
        "tax": tax,
        "tax_rate": tax_rate,
        "total_cost": total_cost,
        "net_cash_delta": net_cash_delta,
    }


def estimate_roundtrip_max_loss(
    symbol: str,
    quantity: int,
    price: float,
    stop_loss_price: float | None,
    *,
    fee_discount: float = 0.28,
    min_fee_lot: int = 20,
    min_fee_odd: int = 1,
) -> dict[str, Any]:
    """估算買進並於停損價（或歸零）出場之含費稅真實最大可能虧損。"""
    buy_costs = calculate_tw_trade_costs(
        symbol,
        "BUY",
        quantity,
        price,
        fee_discount=fee_discount,
        min_fee_lot=min_fee_lot,
        min_fee_odd=min_fee_odd,
    )
    notional = float(buy_costs["notional"])
    buy_fee = int(buy_costs["fee"])

    has_valid_sl = (
        stop_loss_price is not None
        and not isinstance(stop_loss_price, bool)
        and isinstance(stop_loss_price, (int, float))
        and math.isfinite(stop_loss_price)
        and 0 < float(stop_loss_price) < float(price)
        and notional > 0.0
    )

    if has_valid_sl:
        sl_price = float(stop_loss_price)  # type: ignore[arg-type]
        price_loss = round((float(price) - sl_price) * max(0, int(quantity)), 2)
        sell_costs = calculate_tw_trade_costs(
            symbol,
            "SELL",
            quantity,
            sl_price,
            fee_discount=fee_discount,
            min_fee_lot=min_fee_lot,
            min_fee_odd=min_fee_odd,
        )
        est_sell_fee = int(sell_costs["fee"])
        est_sell_tax = int(sell_costs["tax"])
        net_max_loss = round(price_loss + buy_fee + est_sell_fee + est_sell_tax, 2)
    else:
        price_loss = notional
        est_sell_fee = 0
        est_sell_tax = 0
        net_max_loss = round(notional + buy_fee, 2)

    return {
        "price_loss": price_loss,
        "buy_fee": buy_fee,
        "est_sell_fee": est_sell_fee,
        "est_sell_tax": est_sell_tax,
        "net_max_loss": net_max_loss,
    }


def normalize_mindset_tags(tags: list[str] | str | None) -> list[str]:
    """過濾並保留合法 MINDSET_TAGS 鍵值且去重（維持原始順序）。"""
    if tags is None:
        return []

    raw_items: list[Any]
    if isinstance(tags, str):
        text = tags.strip()
        if not text:
            return []
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
                raw_items = parsed if isinstance(parsed, list) else [text]
            except json.JSONDecodeError:
                raw_items = text.replace("、", ",").split(",")
        else:
            raw_items = text.replace("、", ",").split(",")
    elif isinstance(tags, (list, tuple, set)):
        raw_items = list(tags)
    else:
        return []

    seen: set[str] = set()
    normalized: list[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            continue
        key = item.strip()
        if key in MINDSET_TAGS and key not in seen:
            seen.add(key)
            normalized.append(key)
    return normalized


def _get_field(order: sqlite3.Row | dict[str, Any], key: str) -> Any:
    if isinstance(order, dict):
        return order.get(key)
    return order[key] if key in order.keys() else None


def summarize_mindset_performance(closed_orders: list[sqlite3.Row | dict[str, Any]]) -> dict[str, Any]:
    """依心態標籤統計已平倉交易之勝率與淨損益，並產出白話行為復盤診斷。"""
    buckets: dict[str, dict[str, Any]] = {}
    total_tagged_trades = 0

    for order in closed_orders:
        raw_pnl = _get_field(order, "realized_pnl")
        if raw_pnl is None or isinstance(raw_pnl, bool):
            continue
        try:
            pnl = float(raw_pnl)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(pnl):
            continue

        tags = normalize_mindset_tags(_get_field(order, "mindset_tags"))
        if not tags:
            continue
        total_tagged_trades += 1

        for tag in tags:
            bucket = buckets.setdefault(tag, {"trades": 0, "wins": 0, "total_pnl": 0.0})
            bucket["trades"] += 1
            if pnl > 0.0:
                bucket["wins"] += 1
            bucket["total_pnl"] += pnl

    stats: list[dict[str, Any]] = []
    for tag, data in buckets.items():
        trades = int(data["trades"])
        wins = int(data["wins"])
        total_pnl = round(float(data["total_pnl"]), 2)
        avg_pnl = round(total_pnl / trades, 2)
        win_rate_pct = round(wins / trades * 100.0, 1)
        stats.append(
            {
                "tag": tag,
                "label": MINDSET_TAGS[tag],
                "trades": trades,
                "wins": wins,
                "win_rate_pct": win_rate_pct,
                "total_pnl": total_pnl,
                "avg_pnl": avg_pnl,
            }
        )

    stats.sort(key=lambda item: (item["total_pnl"], item["win_rate_pct"], item["trades"]), reverse=True)
    by_tag = {item["tag"]: item for item in stats}

    if not stats:
        insight = "目前尚無附帶心態標籤的已平倉紀錄，下單時記錄進場心態可幫你揪出最容易賠錢的衝動習慣。"
    else:
        best = stats[0]
        worst = min(stats, key=lambda item: (item["total_pnl"], item["win_rate_pct"]))
        if worst["total_pnl"] < 0.0:
            if best["tag"] != worst["tag"] and best["total_pnl"] > 0.0:
                insight = (
                    f"復盤警示：「{worst['label']}」心態下交易 {worst['trades']} 筆，勝率僅 {worst['win_rate_pct']:.1f}%、"
                    f"累計虧損 {abs(worst['total_pnl']):,.0f} 元，是目前最容易賠錢的模式；"
                    f"反觀「{best['label']}」勝率達 {best['win_rate_pct']:.1f}%（累計 +{best['total_pnl']:,.0f} 元），"
                    "建議優先維持紀律做法。"
                )
            else:
                insight = (
                    f"復盤警示：「{worst['label']}」心態虧損最明顯（{worst['trades']} 筆、勝率 {worst['win_rate_pct']:.1f}%、"
                    f"累計 {worst['total_pnl']:+,.0f} 元），建議放慢出手節奏並嚴守停損紀律。"
                )
        else:
            insight = (
                f"復盤表現穩健：「{best['label']}」心態表現最佳（{best['trades']} 筆、勝率 {best['win_rate_pct']:.1f}%、"
                f"累計 {best['total_pnl']:+,.0f} 元），目前未見明顯情緒追殺虧損，請繼續保持紀律。"
            )

    return {
        "stats": stats,
        "by_tag": by_tag,
        "total_tagged_trades": total_tagged_trades,
        "insight": insight,
    }
