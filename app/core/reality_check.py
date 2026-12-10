"""真實市場對比回測模組（Reality Check）：驗證歷史策略建議與後續實際走勢之吻合度。

依據實證文獻強化風險與統計顯著性檢定：
- Barber, Lee, Liu & Odean (2009)：計入台股來回手續費與證交稅摩擦成本（TW_ROUND_TRIP_COST_PCT = 0.38%）
- Sharpe (1964)：輸出年化 Sharpe Ratio 與下行風險 Sortino Ratio
- Bailey & López de Prado (2014)：考量樣本數、偏態與峰態之機率夏普檢定 Probabilistic Sharpe Ratio（PSR）
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from typing import Any

from app.core.strategy import analyze_quotes

# Barber et al. (2009) 台股來回摩擦成本：雙邊手續費 (0.1425%*2*0.28折≈0.08%) + 賣出證交稅 0.30%
TW_ROUND_TRIP_COST_PCT = 0.38


def _norm_cdf(x: float) -> float:
    """標準常態累積分布函數 Phi(x)。"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _compute_max_drawdown_pct(returns_pct: list[float]) -> float:
    """計算訊號報酬序列的累計最大回撤（%）。"""
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for ret_pct in returns_pct:
        equity *= max(0.0, 1.0 + ret_pct / 100.0)
        if equity > peak:
            peak = equity
        if peak > 0.0:
            dd = (peak - equity) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
    return round(max_dd, 2)


def _compute_risk_adjusted_metrics(returns_pct: list[float], horizon_days: int) -> dict[str, Any]:
    """計算扣成本淨期望報酬、年化 Sharpe/Sortino 與 Bailey & López de Prado (2014) PSR。"""
    n = len(returns_pct)
    if n == 0:
        return {
            "net_avg_signal_return_pct": 0.0,
            "sharpe_ratio": None,
            "sortino_ratio": None,
            "probabilistic_sharpe_pct": None,
        }

    mean_r = sum(returns_pct) / n
    net_avg = round(mean_r - TW_ROUND_TRIP_COST_PCT, 2)
    if n < 2:
        return {
            "net_avg_signal_return_pct": net_avg,
            "sharpe_ratio": None,
            "sortino_ratio": None,
            "probabilistic_sharpe_pct": None,
        }

    std_r = statistics.stdev(returns_pct)
    ann_factor = math.sqrt(252.0 / max(1, horizon_days))

    if std_r <= 1e-6:
        sharpe_ratio = None
        psr_pct = None
    else:
        sr_period = mean_r / std_r
        sharpe_ratio = round(sr_period * ann_factor, 2)
        if n >= 3:
            gamma3 = max(-5.0, min(5.0, sum(((r - mean_r) / std_r) ** 3 for r in returns_pct) / n))
            excess_gamma4 = max(
                -2.0, min(12.0, sum(((r - mean_r) / std_r) ** 4 for r in returns_pct) / n - 3.0)
            )
            # Bailey & López de Prado (2014) Eq. 5：以偏態與全峰態 (excess_gamma4 + 3 - 1) 修正推估誤差
            denom_sq = max(1e-4, 1.0 - gamma3 * sr_period + ((excess_gamma4 + 2.0) / 4.0) * (sr_period ** 2))
            z_psr = (sr_period * math.sqrt(n - 1)) / math.sqrt(denom_sq)
            psr_pct = round(_norm_cdf(z_psr) * 100.0, 1)
        else:
            psr_pct = None

    downside_sq = [min(0.0, r) ** 2 for r in returns_pct]
    down_dev = math.sqrt(sum(downside_sq) / n)
    sortino_ratio = round((mean_r / down_dev) * ann_factor, 2) if down_dev > 1e-6 else None

    return {
        "net_avg_signal_return_pct": net_avg,
        "sharpe_ratio": sharpe_ratio,
        "sortino_ratio": sortino_ratio,
        "probabilistic_sharpe_pct": psr_pct,
    }


def evaluate_strategy_accuracy(
    conn: sqlite3.Connection,
    symbol_names: dict[str, str],
    *,
    source: str = "yahoo",
    horizon_days: int = 5,
) -> dict[str, Any]:
    """用歷史滾動視窗對比策略訊號與未來 N 日真實漲跌，輸出準確率、淨報酬與統計檢定建議。"""
    if horizon_days < 1:
        raise ValueError("horizon_days 必須大於 0")

    per_symbol: list[dict[str, Any]] = []
    total_samples = 0
    directional_signals = 0
    directional_hits = 0
    signal_returns: list[float] = []
    abs_moves: list[float] = []

    for symbol, name in symbol_names.items():
        rows = conn.execute(
            """
            SELECT quote_time, high, low, close, volume
            FROM market_quotes
            WHERE symbol = ? AND source = ?
            ORDER BY quote_time ASC;
            """,
            (symbol, source),
        ).fetchall()

        if len(rows) <= 20 + horizon_days:
            continue

        sym_dir = 0
        sym_hits = 0
        sym_rets: list[float] = []

        for idx in range(20, len(rows) - horizon_days):
            curr_close = float(rows[idx]["close"])
            fut_close = float(rows[idx + horizon_days]["close"])
            if curr_close <= 0:
                continue

            fwd_ret_pct = (fut_close - curr_close) / curr_close * 100.0
            abs_moves.append(abs(fwd_ret_pct))
            total_samples += 1

            sig = analyze_quotes(symbol, name, rows[: idx + 1])
            action = sig["action"]
            if action in ("HEAVY_BUY", "ADD"):
                directional_signals += 1
                sym_dir += 1
                signal_returns.append(fwd_ret_pct)
                sym_rets.append(fwd_ret_pct)
                if fwd_ret_pct > 0:
                    directional_hits += 1
                    sym_hits += 1
            elif action == "SELL":
                directional_signals += 1
                sym_dir += 1
                aligned_ret = -fwd_ret_pct
                signal_returns.append(aligned_ret)
                sym_rets.append(aligned_ret)
                if fwd_ret_pct < 0:
                    directional_hits += 1
                    sym_hits += 1

        sym_acc = round((sym_hits / sym_dir * 100.0), 1) if sym_dir > 0 else None
        sym_avg_ret = round((sum(sym_rets) / len(sym_rets)), 2) if sym_rets else None
        per_symbol.append(
            {
                "symbol": symbol,
                "name": name,
                "directional_signals": sym_dir,
                "accuracy_pct": sym_acc,
                "avg_signal_return_pct": sym_avg_ret,
            }
        )

    accuracy_pct = round((directional_hits / directional_signals * 100.0), 1) if directional_signals > 0 else 0.0
    avg_signal_return_pct = round((sum(signal_returns) / len(signal_returns)), 2) if signal_returns else 0.0
    mae_pct = round((sum(abs_moves) / len(abs_moves)), 2) if abs_moves else 0.0
    max_drawdown_pct = _compute_max_drawdown_pct(signal_returns)
    risk_metrics = _compute_risk_adjusted_metrics(signal_returns, horizon_days)
    net_avg_signal_return_pct = risk_metrics["net_avg_signal_return_pct"]
    psr_pct = risk_metrics["probabilistic_sharpe_pct"]
    sample_warning = directional_signals < 20

    wins = [r for r in signal_returns if r > 0]
    losses = [abs(r) for r in signal_returns if r < 0]
    gross_profit = sum(wins)
    gross_loss = sum(losses)
    profit_factor: float | None = round(gross_profit / gross_loss, 2) if gross_loss > 0 else None
    if wins and losses:
        win_loss_ratio: float | None = round((gross_profit / len(wins)) / (gross_loss / len(losses)), 2)
    elif losses:
        win_loss_ratio = 0.0
    else:
        win_loss_ratio = None

    wl_fragment = f"、盈虧比 {win_loss_ratio:.2f}" if win_loss_ratio is not None else ""
    pf_fragment = f"（獲利因子 {profit_factor:.2f}）" if profit_factor is not None else ""

    if directional_signals == 0:
        calibration_hint = "近期歷史資料多為「繼續蹲」觀望訊號，方向性樣本尚不足，建議先維持保守門檻。"
    elif accuracy_pct >= 60.0 and avg_signal_return_pct > 0:
        if win_loss_ratio is not None and win_loss_ratio < 0.8:
            calibration_hint = (
                f"命中率雖達 {accuracy_pct}%，但盈虧比僅 {win_loss_ratio:.2f}（容易賺小賠大，最大回撤 {max_drawdown_pct:.1f}%），"
                "建議收緊停損並拉大停利空間，避免單次重挫吃掉多次小賺。"
            )
        else:
            calibration_hint = (
                f"近 {horizon_days} 日方向命中率 {accuracy_pct}%{wl_fragment}{pf_fragment}，"
                f"最大回撤 {max_drawdown_pct:.1f}% 且平均訊號正報酬，目前均線與波動門檻表現穩健。"
            )
    elif win_loss_ratio is not None and win_loss_ratio >= 1.5 and avg_signal_return_pct > 0:
        calibration_hint = (
            f"命中率 {accuracy_pct}% 雖不算高，但盈虧比達 {win_loss_ratio:.2f}{pf_fragment}，屬於「小賠大賺」順勢型態；"
            f"只要嚴守停損並承受最大回撤 {max_drawdown_pct:.1f}%，策略仍具正期望值。"
        )
    elif accuracy_pct >= 55.0 and win_loss_ratio is not None and win_loss_ratio < 0.8:
        calibration_hint = (
            f"命中率達 {accuracy_pct}% 但盈虧比僅 {win_loss_ratio:.2f}（最大回撤 {max_drawdown_pct:.1f}%），"
            "屬「賺小錢、賠大錢」結構，建議縮緊停損距離並嚴格控管單筆資金。"
        )
    elif accuracy_pct >= 45.0:
        calibration_hint = (
            f"命中率 {accuracy_pct}%{wl_fragment}接近震盪盤水準（最大回撤 {max_drawdown_pct:.1f}%），"
            "建議提高動能與量能篩選門檻，過濾假突破雜訊。"
        )
    else:
        calibration_hint = (
            f"命中率僅 {accuracy_pct}%{wl_fragment}（平均波動 {mae_pct}%、最大回撤 {max_drawdown_pct:.1f}%），"
            "近期市場反覆洗盤，建議縮小單筆投入比例並嚴格設停損。"
        )

    extra_notes: list[str] = []
    if directional_signals > 0 and avg_signal_return_pct > 0 and net_avg_signal_return_pct <= 0:
        extra_notes.append(
            f"扣除台股來回手續費與證交稅（約 {TW_ROUND_TRIP_COST_PCT:.2f}%）後淨期望報酬轉為 {net_avg_signal_return_pct:+.2f}%，切忌頻繁短線換手"
        )
    if directional_signals > 0 and sample_warning:
        extra_notes.append(f"目前有效樣本僅 {directional_signals} 筆（少於 20 筆），統計信心尚不足，勿過度迷信短期勝率")
    if psr_pct is not None:
        extra_notes.append(f"正期望統計信心（PSR）約 {psr_pct:.0f}%")
    if extra_notes:
        calibration_hint = f"{calibration_hint}（{'；'.join(extra_notes)}）。"

    return {
        "source": source,
        "horizon_days": horizon_days,
        "total_samples": total_samples,
        "directional_signals": directional_signals,
        "accuracy_pct": accuracy_pct,
        "avg_signal_return_pct": avg_signal_return_pct,
        "mae_pct": mae_pct,
        "max_drawdown_pct": max_drawdown_pct,
        "profit_factor": profit_factor,
        "win_loss_ratio": win_loss_ratio,
        "calibration_hint": calibration_hint,
        "per_symbol": per_symbol,
        # 新增台股交易成本、風險調整報酬與統計顯著性檢定欄位
        "round_trip_cost_pct": TW_ROUND_TRIP_COST_PCT,
        "net_avg_signal_return_pct": net_avg_signal_return_pct,
        "sharpe_ratio": risk_metrics["sharpe_ratio"],
        "sortino_ratio": risk_metrics["sortino_ratio"],
        "probabilistic_sharpe_pct": psr_pct,
        "sample_warning": sample_warning,
    }
