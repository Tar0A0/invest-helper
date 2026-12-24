"""歷史驗證：這套趨勢規則過去到底有沒有用？

- 訊號在 t 日收盤才知道，因此一律假設 t+1 日開盤才進出場（不偷看未來）。
- 每筆交易扣手續費與證交稅，並和「什麼都不做、一直抱著」比較，兩邊都計入現金股利。
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from typing import Any

from app.core.strategy import ACTION_LABELS, ANALYSIS_WINDOW, analyze_quotes, load_bars
from app.core.trading_rules import TW_BASE_FEE_RATE, securities_tax_rate

HORIZON = 5
MIN_BARS = ANALYSIS_WINDOW + 60


def _max_drawdown_pct(equity: list[float]) -> float:
    peak, worst = 0.0, 0.0
    for value in equity:
        peak = max(peak, value)
        worst = max(worst, (peak - value) / peak)
    return round(worst * 100.0, 1)


def _state_stats(samples: list[tuple[str, float]], cost_pct: float) -> list[dict[str, Any]]:
    """每種狀態出現後 5 日的平均報酬，與「任意一天買進」的差距。"""
    if not samples:
        return []
    base = statistics.fmean(r for _, r in samples)
    out = []
    for action, label in ACTION_LABELS.items():
        rets = [r for a, r in samples if a == action]
        row: dict[str, Any] = {"action": action, "label": label, "samples": len(rets)}
        if len(rets) >= 2:
            mean, sd = statistics.fmean(rets), statistics.stdev(rets)
            # 相鄰日的 5 日報酬高度重疊，有效樣本約為 1/5
            effective = max(1.0, len(rets) / HORIZON)
            t_stat = (mean - base) / (sd / math.sqrt(effective)) if sd > 0 else 0.0
            row |= {
                "avg_return_pct": round(mean, 2),
                "excess_pct": round(mean - base, 2),
                "net_return_pct": round(mean - cost_pct, 2),
                "up_ratio_pct": round(sum(r > 0 for r in rets) / len(rets) * 100.0, 1),
                "significant": len(rets) >= 100 and abs(t_stat) >= 2.0,
            }
        out.append(row)
    return out


def backtest_symbol(
    symbol: str, name: str, bars: list[dict[str, Any]], dividends: dict[str, float], *, fee_discount: float = 0.28
) -> dict[str, Any] | None:
    """規則：狀態轉為「趨勢偏多」→ 隔日開盤全數買進；「過熱或轉弱」或收盤跌破停損 → 隔日開盤賣出。"""
    if len(bars) < MIN_BARS:
        return None
    fee = TW_BASE_FEE_RATE * fee_discount
    sell_cost = fee + securities_tax_rate(symbol)
    start = ANALYSIS_WINDOW
    samples: list[tuple[str, float]] = []
    cash, shares, entry_cost, stop = 1.0, 0.0, 0.0, 0.0
    trades: list[float] = []
    held_days = 0
    pending: str | None = None
    first_open = float(bars[start]["open"])
    hold_shares, hold_cash = (1.0 - fee) / first_open, 0.0
    curve: list[dict[str, Any]] = []

    signal = analyze_quotes(symbol, name, bars[:start])
    pending = "BUY" if signal["action"] == "HEAVY_BUY" else None
    stop_next = signal["suggested_stop_loss"]
    for i in range(start, len(bars)):
        bar = bars[i]
        dividend = dividends.get(bar["date"], 0.0)
        cash += shares * dividend  # 除息日開盤前就持有才領得到
        if i > start:
            hold_cash += hold_shares * dividend
        if pending == "BUY":
            entry_cost, stop = cash, stop_next
            shares, cash = cash * (1.0 - fee) / float(bar["open"]), 0.0
        elif pending == "SELL":
            cash += shares * float(bar["open"]) * (1.0 - sell_cost)
            trades.append((cash / entry_cost - 1.0) * 100.0)
            shares = 0.0
        pending = None
        close = float(bar["close"])
        held_days += shares > 0
        curve.append({"date": bar["date"], "strategy": cash + shares * close, "hold": hold_cash + hold_shares * close})

        signal = analyze_quotes(symbol, name, bars[i + 1 - ANALYSIS_WINDOW : i + 1])
        if shares > 0 and (signal["action"] == "SELL" or close <= stop):
            pending = "SELL"
        elif shares == 0 and signal["action"] == "HEAVY_BUY":
            pending, stop_next = "BUY", signal["suggested_stop_loss"]
        if i + 1 + HORIZON < len(bars):
            samples.append((signal["action"], (float(bars[i + 1 + HORIZON]["open"]) / float(bars[i + 1]["open"]) - 1.0) * 100.0))

    strategy, hold = [c["strategy"] for c in curve], [c["hold"] for c in curve]
    step = max(1, len(curve) // 160)
    points = curve[::step] + ([curve[-1]] if (len(curve) - 1) % step else [])
    return {
        "symbol": symbol,
        "name": name,
        "from": bars[start]["date"],
        "to": bars[-1]["date"],
        "strategy_return_pct": round((strategy[-1] - 1.0) * 100.0, 1),
        "hold_return_pct": round((hold[-1] - 1.0) * 100.0, 1),
        "strategy_mdd_pct": _max_drawdown_pct(strategy),
        "hold_mdd_pct": _max_drawdown_pct(hold),
        "trades": len(trades),
        "win_rate_pct": round(sum(t > 0 for t in trades) / len(trades) * 100.0, 1) if trades else None,
        "exposure_pct": round(held_days / len(curve) * 100.0, 1),
        "round_trip_cost_pct": round((fee + sell_cost) * 100.0, 2),
        "states": _state_stats(samples, (fee + sell_cost) * 100.0),
        "curve": [
            {"date": c["date"], "strategy": round((c["strategy"] - 1) * 100, 1), "hold": round((c["hold"] - 1) * 100, 1)}
            for c in points
        ],
        "_samples": samples,
    }


def run_backtest(conn: sqlite3.Connection, symbol: str, name: str, *, before: str) -> dict[str, Any] | None:
    dividends = {
        r["ex_date"]: float(r["amount"])
        for r in conn.execute(
            "SELECT ex_date, amount FROM corporate_actions WHERE symbol = ? AND action_type = 'DIVIDEND';", (symbol,)
        ).fetchall()
    }
    return backtest_symbol(symbol, name, load_bars(conn, symbol, before=before), dividends)


def summarize_backtests(results: list[dict[str, Any]]) -> dict[str, Any]:
    """合併多檔結果並給出白話結論。"""
    if not results:
        return {"per_symbol": [], "states": [], "verdict": "歷史日線不足（至少需要 120 個交易日），暫時無法回測。"}
    samples = [s for r in results for s in r["_samples"]]
    cost = statistics.fmean(r["round_trip_cost_pct"] for r in results)
    states = _state_stats(samples, cost)
    beat = sum(r["strategy_return_pct"] > r["hold_return_pct"] for r in results)
    bull = next(s for s in states if s["action"] == "HEAVY_BUY")
    verdict = f"{len(results)} 檔中只有 {beat} 檔照規則進出贏過直接抱著。" if beat * 2 < len(results) else (
        f"{len(results)} 檔中有 {beat} 檔照規則進出贏過直接抱著。"
    )
    if bull["samples"] < 100:
        verdict += "「趨勢偏多」樣本太少，無法判斷是否有效。"
    elif bull["significant"] and bull["excess_pct"] > cost:
        verdict += f"「趨勢偏多」之後 5 日比平常多 {bull['excess_pct']:+.2f}%，高於交易成本，但過去有效不代表未來有效。"
    else:
        verdict += (
            f"「趨勢偏多」之後 5 日和任意一天買進相差 {bull['excess_pct']:+.2f}%，"
            f"{'低於' if bull['excess_pct'] <= cost else '統計上不足以勝過'}約 {cost:.2f}% 的來回成本，不能當作買進訊號。"
        )
    return {
        "per_symbol": [{k: v for k, v in r.items() if k != "_samples"} for r in results],
        "states": states,
        "horizon_days": HORIZON,
        "round_trip_cost_pct": round(cost, 2),
        "verdict": verdict,
    }
