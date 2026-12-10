"""新手友善多因子統計引擎、四選一白話策略建議、盤後日報與非對稱條件預測模擬。

演算法核心依據 30 篇投資學／量化金融與經濟學／行為金融文獻重構：
- 波動度標準化動能與短期反轉：Moskowitz et al. (2012), Jegadeesh & Titman (1993), Novy-Marx (2012), Jegadeesh (1990)
- 市場體制轉換與動能崩盤門控：Hamilton (1989), Minsky (1992), Daniel & Moskowitz (2016)
- 波動度管理、分數凱利與低波異常：Moreira & Muir (2017), Kelly (1956), Markowitz (1952), Ang et al. (2006), Frazzini & Pedersen (2014)
- 微結構非流動性與檸檬市場防護：Amihud (2002), Kyle (1985), Akerlof (1970)
- 行為偏誤與停損紀律：Kahneman & Tversky (1979), Shefrin & Statman (1985), Barber & Odean (2000, 2008), Kumar (2009), Kaminski & Lo (2014)
- 非對稱流動性螺旋與過度反應預測：Brunnermeier & Pedersen (2009), Baker & Wurgler (2006), De Bondt & Thaler (1985), Shiller (1981), Sharpe (1964)
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from datetime import datetime, timezone
from typing import Any

ACTION_LABELS: dict[str, str] = {
    "HEAVY_BUY": "重壓",
    "ADD": "補倉",
    "SELL": "拋出",
    "HOLD": "繼續蹲",
}

REGIME_LABELS: dict[str, str] = {
    "CALM_TREND": "平靜趨勢",
    "NORMAL": "正常震盪",
    "HIGH_VOL": "高波動警戒",
    "PANIC": "恐慌急殺",
}

# Moreira & Muir (2017) 波動度管理目標年化波動基準與風險Guard單標硬上限
_TARGET_ANNUAL_VOL_PCT = 18.0
_MAX_POSITION_PCT = 20.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _extract_optional_positive_float(row: sqlite3.Row | dict[str, Any], key: str) -> float | None:
    if isinstance(row, dict):
        val = row.get(key)
    else:
        val = row[key] if key in row.keys() else None
    if val is None:
        return None
    try:
        num = float(val)
        return num if num > 0 and math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _compute_rsi14(closes: list[float]) -> float:
    """計算 14 日 Wilder RSI（樣本不足時以可用天數計算，範圍 0~100）。"""
    if len(closes) < 2:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    period = min(14, len(deltas))
    avg_gain = sum(max(d, 0.0) for d in deltas[:period]) / period
    avg_loss = sum(max(-d, 0.0) for d in deltas[:period]) / period
    for delta in deltas[period:]:
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period

    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    if avg_gain == 0.0:
        return 0.0
    rs = avg_gain / avg_loss
    return _clamp(100.0 - (100.0 / (1.0 + rs)), 0.0, 100.0)


def _classify_rsi(rsi14: float) -> str:
    """將 RSI 數值轉譯為新手易懂的白話體溫標籤。"""
    if rsi14 > 70.0:
        return "過熱(>70)"
    if rsi14 >= 55.0:
        return "偏強(55~70)"
    if rsi14 >= 45.0:
        return "中性(45~55)"
    if rsi14 >= 30.0:
        return "偏弱(30~45)"
    return "超賣(<30)"


def _compute_atr14_pct(
    quotes: list[sqlite3.Row | dict[str, Any]],
    closes: list[float],
    latest_close: float,
) -> float:
    """計算近 14 日平均真實／收盤振幅百分比（%），衡量個股日常波動度。"""
    if latest_close <= 0 or not closes:
        return 0.0
    true_ranges: list[float] = []
    for i, q in enumerate(quotes):
        high = _extract_optional_positive_float(q, "high")
        low = _extract_optional_positive_float(q, "low")
        if high is not None and low is not None and high >= low:
            if i > 0:
                prev_c = closes[i - 1]
                tr = max(high - low, abs(high - prev_c), abs(low - prev_c))
            else:
                tr = high - low
            true_ranges.append(tr)
        elif i > 0:
            true_ranges.append(abs(closes[i] - closes[i - 1]))
    if not true_ranges:
        return 0.0
    window = true_ranges[-14:]
    atr14 = sum(window) / len(window)
    return max(0.0, atr14 / latest_close * 100.0)


def _compute_support_resistance(
    quotes: list[sqlite3.Row | dict[str, Any]],
    closes: list[float],
) -> tuple[float, float]:
    """計算近 20 日支撐與壓力參考價（有高低價優先參考高低點，否則以收盤價區間估算）。"""
    recent_quotes = quotes[-20:]
    recent_closes = closes[-20:]
    lows: list[float] = []
    highs: list[float] = []
    for q, c in zip(recent_quotes, recent_closes):
        low = _extract_optional_positive_float(q, "low")
        high = _extract_optional_positive_float(q, "high")
        lows.append(min(low, c) if low is not None else c)
        highs.append(max(high, c) if high is not None else c)
    return min(lows), max(highs)


def _compute_return_stats(closes: list[float]) -> dict[str, float]:
    """計算近 20 日與近 5 日報酬波動率、偏態（Kumar 2009）與波段回撤（Hamilton/Minsky）。"""
    returns = [
        (closes[i] - closes[i - 1]) / closes[i - 1]
        for i in range(1, len(closes))
        if closes[i - 1] > 0
    ]
    recent_20 = returns[-20:]
    recent_5 = returns[-5:]

    if len(recent_20) >= 2:
        daily_vol_20 = statistics.pstdev(recent_20)
    elif len(recent_20) == 1:
        daily_vol_20 = abs(recent_20[0])
    else:
        daily_vol_20 = 0.015

    daily_vol_5 = statistics.pstdev(recent_5) if len(recent_5) >= 2 else daily_vol_20
    annualized_vol_pct = daily_vol_20 * math.sqrt(252.0) * 100.0
    vol_ratio_5_20 = (daily_vol_5 / daily_vol_20) if daily_vol_20 > 1e-4 else 1.0

    # Kumar (2009)：樂透型股票特徵為極端右偏（高正偏態）
    skewness_20 = 0.0
    if len(recent_20) >= 5 and daily_vol_20 > 1e-4:
        mean_r = sum(recent_20) / len(recent_20)
        skewness_20 = sum(((r - mean_r) / daily_vol_20) ** 3 for r in recent_20) / len(recent_20)

    peak_20 = max(closes[-20:])
    latest = closes[-1]
    drawdown_20_pct = ((latest - peak_20) / peak_20 * 100.0) if peak_20 > 0 else 0.0

    return {
        "daily_vol_20": daily_vol_20,
        "daily_vol_5": daily_vol_5,
        "annualized_vol_pct": annualized_vol_pct,
        "vol_ratio_5_20": vol_ratio_5_20,
        "skewness_20": skewness_20,
        "drawdown_20_pct": drawdown_20_pct,
    }


def _compute_tsmom_and_reversal(
    closes: list[float],
    daily_vol_20: float,
) -> tuple[float, float, float]:
    """計算波動標準化時間序列動能 (Moskowitz 2012)、跳過近端雜訊動能 (Novy-Marx 2012) 與短期反轉 Z (Jegadeesh 1990)。"""
    if len(closes) < 2:
        return 0.0, 0.0, 0.0

    sigma_floor = max(daily_vol_20, 0.008)
    win_long = min(len(closes) - 1, 20)
    base_long = closes[-1 - win_long]
    ret_long = (closes[-1] - base_long) / base_long if base_long > 0 else 0.0
    tsmom_z = _clamp(ret_long / (sigma_floor * math.sqrt(win_long)), -4.0, 4.0)

    # Novy-Marx (2012)：若有 >= 10 天資料，排除最近 3 天短期雜訊評估中段趨勢斜率
    if len(closes) >= 10:
        skip_end = closes[-4]
        skip_start = closes[max(0, len(closes) - 21)]
        skip_momentum_pct = ((skip_end - skip_start) / skip_start * 100.0) if skip_start > 0 else 0.0
    else:
        skip_momentum_pct = ret_long * 100.0

    # Jegadeesh (1990)：近 5 日短期急漲急跌 Z 分數
    win_short = min(len(closes) - 1, 5)
    base_short = closes[-1 - win_short]
    ret_short = (closes[-1] - base_short) / base_short if base_short > 0 else 0.0
    short_term_rev_z = _clamp(ret_short / (sigma_floor * math.sqrt(win_short)), -4.0, 4.0)

    return tsmom_z, skip_momentum_pct, short_term_rev_z


def _classify_regime(
    annualized_vol_pct: float,
    vol_ratio_5_20: float,
    drawdown_20_pct: float,
    tsmom_z: float,
) -> tuple[str, str]:
    """依據 Hamilton (1989)、Minsky (1992) 與 Daniel & Moskowitz (2016) 辨識四種市場體制。"""
    if (
        drawdown_20_pct <= -12.0
        or (annualized_vol_pct >= 55.0 and tsmom_z < 0.0)
        or (vol_ratio_5_20 >= 1.9 and drawdown_20_pct <= -6.0)
    ):
        regime = "PANIC"
    elif annualized_vol_pct >= 40.0 or vol_ratio_5_20 >= 1.55:
        regime = "HIGH_VOL"
    elif annualized_vol_pct <= 28.0 and vol_ratio_5_20 <= 1.25 and tsmom_z >= 0.45:
        regime = "CALM_TREND"
    else:
        regime = "NORMAL"
    return regime, REGIME_LABELS[regime]


def _compute_amihud_illiquidity(closes: list[float], volumes: list[int]) -> tuple[float, bool]:
    """Amihud (2002) 非流動性代理指標 + Akerlof (1970)／Kyle (1985) 冷門低量保護。"""
    if len(closes) < 3:
        return 0.0, False

    recent_closes = closes[-21:]
    recent_vols = volumes[-21:]
    dollar_vols = [c * v for c, v in zip(recent_closes, recent_vols) if c > 0 and v > 0]
    if not dollar_vols:
        return 1.0, True

    avg_dollar_vol = sum(dollar_vols) / len(dollar_vols)
    ratios: list[float] = []
    for i in range(1, len(recent_closes)):
        prev_c = recent_closes[i - 1]
        curr_c = recent_closes[i]
        vol = recent_vols[i]
        if prev_c > 0 and curr_c > 0 and vol > 0:
            daily_abs_ret = abs(curr_c - prev_c) / prev_c
            d_vol = curr_c * vol
            ratios.append((daily_abs_ret / d_vol) * 1_000_000.0)

    amihud_illiq = (sum(ratios) / len(ratios)) if ratios else 0.0
    # shortcut: 以單日均成交額 < 50 萬或每百萬資金推升漲跌幅 > 0.25% 作為新手防呆流動性警示
    liquidity_warning = (avg_dollar_vol < 500_000.0) or (amihud_illiq > 0.25)
    return amihud_illiq, liquidity_warning


def _compute_suggested_position_pct(
    *,
    annualized_vol_pct: float,
    action: str,
    regime: str,
    win_rate_nd: float,
    liquidity_warning: bool,
    lottery_risk: bool,
    attention_trap: bool,
) -> float:
    """結合 Moreira & Muir (2017) 波動度反比縮放與 Kelly (1956) 四分之一凱利計算單標上限(%)。"""
    if action == "SELL":
        return 0.0

    # Moreira & Muir (2017)：波動加倍時部位折半；設下限 10% 避免極平靜樣本過度放大
    vol_scale = _clamp(_TARGET_ANNUAL_VOL_PCT / max(annualized_vol_pct, 10.0), 0.25, 1.25)

    # Kelly (1956) 四分之一凱利：保守假設風報比 1.8，避免估算誤差造成過度下注
    win_prob = _clamp(win_rate_nd / 100.0, 0.30, 0.72)
    reward_risk = 1.8
    full_kelly = max(0.0, (reward_risk * win_prob - (1.0 - win_prob)) / reward_risk)
    quarter_kelly_pct = full_kelly * 25.0

    if action == "HEAVY_BUY":
        base_pct = min(18.0 * vol_scale, max(8.0, quarter_kelly_pct * 1.15 + 6.0 * vol_scale))
        cap_pct = _MAX_POSITION_PCT
    elif action == "ADD":
        base_pct = 11.0 * vol_scale
        cap_pct = 12.0
    else:  # HOLD
        base_pct = 7.0 * vol_scale
        cap_pct = 10.0

    if regime in ("HIGH_VOL", "PANIC"):
        base_pct *= 0.5
    if liquidity_warning or lottery_risk or attention_trap:
        base_pct *= 0.5

    return round(_clamp(base_pct, 1.0, cap_pct), 1)


def analyze_quotes(symbol: str, display_name: str, quotes: list[sqlite3.Row | dict[str, Any]]) -> dict[str, Any]:
    """將原始 K 線轉為結合 30 篇財經論文架構的健康度評分（0~100）與四選一白話操作建議。"""
    if not quotes:
        raise ValueError(f"標的 {symbol} 尚無報價資料可分析")

    closes = [float(q["close"]) for q in quotes]
    volumes = [int(q["volume"]) for q in quotes]
    latest_close = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else latest_close
    change_pct = ((latest_close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0

    ma5 = sum(closes[-5:]) / min(len(closes), 5)
    ma20 = sum(closes[-20:]) / min(len(closes), 20)
    bias_pct = ((latest_close - ma20) / ma20 * 100.0) if ma20 > 0 else 0.0

    avg_vol = (sum(volumes[-20:]) / min(len(volumes), 20)) or 1.0
    volume_ratio = volumes[-1] / avg_vol

    # 近 N 日（最多 10 日）上漲天數比例作為白話勝率參考
    recent = closes[-11:]
    if len(recent) >= 2:
        up_days = sum(1 for i in range(1, len(recent)) if recent[i] > recent[i - 1])
        win_rate_nd = up_days / (len(recent) - 1) * 100.0
    else:
        win_rate_nd = 50.0

    # 基礎量化指標
    rsi14 = round(_compute_rsi14(closes), 2)
    rsi_label = _classify_rsi(rsi14)
    atr14_pct = round(_compute_atr14_pct(quotes, closes, latest_close), 2)
    raw_support, raw_resistance = _compute_support_resistance(quotes, closes)
    support_price = round(raw_support, 2)
    resistance_price = round(raw_resistance, 2)

    # 學術多因子特徵計算
    ret_stats = _compute_return_stats(closes)
    annualized_vol_pct = ret_stats["annualized_vol_pct"]
    tsmom_z, skip_momentum_pct, short_term_rev_z = _compute_tsmom_and_reversal(
        closes, ret_stats["daily_vol_20"]
    )
    regime, regime_label = _classify_regime(
        annualized_vol_pct,
        ret_stats["vol_ratio_5_20"],
        ret_stats["drawdown_20_pct"],
        tsmom_z,
    )
    amihud_illiq, liquidity_warning = _compute_amihud_illiquidity(closes, volumes)

    # 行為金融雙陷阱偵測：樂透型投機股 (Kumar 2009) 與注意力追高 (Barber & Odean 2008)
    lottery_risk = (
        len(closes) >= 10
        and annualized_vol_pct >= 45.0
        and ret_stats["skewness_20"] >= 0.75
    )
    attention_trap = (
        (change_pct >= 5.0 and volume_ratio >= 2.2 and rsi14 >= 68.0)
        or (short_term_rev_z >= 2.3 and volume_ratio >= 2.0 and bias_pct > 4.0)
    )

    # Kaminski & Lo (2014) 體制感知停損 + Shefrin & Statman (1985) 防處置效應最小風報比
    latest_close_rounded = round(latest_close, 2)
    vol_pct = max(atr14_pct, 1.5)
    regime_atr_mult = {"CALM_TREND": 1.8, "NORMAL": 2.0, "HIGH_VOL": 2.3, "PANIC": 2.3}[regime]
    stop_dist_pct = _clamp(vol_pct * regime_atr_mult, 3.0, 11.5)
    atr_stop = latest_close * (1.0 - stop_dist_pct / 100.0)
    support_stop = raw_support * 0.99
    candidate_stop = min(atr_stop, support_stop) if support_stop >= latest_close * 0.88 else atr_stop
    raw_stop = _clamp(candidate_stop, latest_close * 0.88, latest_close * 0.97)
    suggested_stop_loss = round(raw_stop, 2)
    if suggested_stop_loss >= latest_close_rounded:
        suggested_stop_loss = round(max(0.01, latest_close_rounded - 0.01), 2)

    risk_amount = max(latest_close - suggested_stop_loss, latest_close * 0.03)
    tp_rr_mult = 2.1 if regime == "CALM_TREND" else 1.8
    rr_target = latest_close + risk_amount * tp_rr_mult
    if latest_close * 1.04 <= raw_resistance <= latest_close * 1.25:
        raw_tp = max(rr_target, raw_resistance)
    else:
        raw_tp = rr_target
    raw_tp = _clamp(raw_tp, latest_close * 1.04, latest_close * 1.30)
    suggested_take_profit = round(raw_tp, 2)
    if suggested_take_profit <= latest_close_rounded:
        suggested_take_profit = round(latest_close_rounded + 0.01, 2)

    # Fama-French (2015) 多因子健康度評分（0~100）
    score = 50.0
    score += _clamp(tsmom_z * 6.0, -14.0, 14.0)
    score += 8.0 if latest_close >= ma20 else -8.0
    score += 6.0 if ma5 >= ma20 else -6.0
    if -4.0 <= bias_pct <= 5.5:
        score += 6.0
    elif bias_pct > 8.0 or bias_pct < -8.0:
        score -= 10.0
    if short_term_rev_z > 2.2:
        score -= 5.0
    if skip_momentum_pct > 2.0 and latest_close >= ma20:
        score += 3.0

    # Ang et al. (2006) & Frazzini & Pedersen (2014)：低波動穩健趨勢加分、高特異波動扣分
    if annualized_vol_pct <= 25.0 and tsmom_z > 0.0:
        score += 6.0
    elif annualized_vol_pct >= 45.0:
        score -= 10.0
    if regime == "PANIC":
        score -= 12.0
    elif regime == "HIGH_VOL":
        score -= 5.0

    score += (win_rate_nd - 50.0) * 0.18
    if rsi14 > 70.0:
        score -= 2.0 if regime == "CALM_TREND" else 5.0
    elif rsi14 >= 55.0:
        score += 4.0
    elif rsi14 < 30.0:
        score -= 4.0

    dist_support_pct = ((latest_close - raw_support) / latest_close * 100.0) if latest_close > 0 else 0.0
    dist_resistance_pct = ((raw_resistance - latest_close) / latest_close * 100.0) if latest_close > 0 else 0.0
    if latest_close >= ma20 and dist_support_pct <= 3.0:
        score += 3.0
    if dist_resistance_pct <= 1.5 and rsi14 > 65.0:
        score -= 3.0

    if liquidity_warning:
        score -= 10.0
    if lottery_risk:
        score -= 8.0
    if attention_trap:
        score -= 10.0

    health_score = int(round(_clamp(score, 0.0, 100.0)))

    # 四選一決策（納入 Daniel & Moskowitz 體制門控、反追高與流動性防線）
    trend_bull_ready = (
        latest_close > ma20
        and ma5 >= ma20
        and 0.0 <= bias_pct <= (6.0 if regime == "CALM_TREND" else 4.8)
        and volume_ratio >= 1.1
        and tsmom_z >= 0.4
        and short_term_rev_z <= 1.85
    )
    add_ready = (
        latest_close >= ma20 * 0.98
        and bias_pct < 0.0
        and ma5 >= ma20 * 0.99
        and tsmom_z >= -0.3
    )

    if (
        bias_pct > 8.0
        or (bias_pct > 6.5 and short_term_rev_z >= 2.2 and annualized_vol_pct >= 28.0)
        or (latest_close < ma20 * 0.96 and ma5 < ma20)
        or (regime == "PANIC" and tsmom_z <= -1.2)
    ):
        action = "SELL"
        if bias_pct > 8.0 or (bias_pct > 6.5 and short_term_rev_z >= 2.2):
            ma_trend = "短線漲多過熱"
            plain_reason = (
                f"短期跑得太快，已經偏離月線 {bias_pct:+.1f}%，容易出現過度反應後的獲利回吐，"
                "建議分批拋出把獲利放進口袋，不要戀戰。"
            )
        elif regime == "PANIC":
            ma_trend = "恐慌急殺轉弱"
            plain_reason = (
                f"目前陷入「{regime_label}」（近 20 日波動急升、年化波動約 {annualized_vol_pct:.0f}%），"
                "順勢資金正在撤出，建議優先減碼退守現金，等待市場冷卻。"
            )
        else:
            ma_trend = "跌破月線轉弱"
            plain_reason = (
                f"股價跌破近 20 日支撐（乖離 {bias_pct:+.1f}%）且短期均線向下，"
                "建議依停損紀律先減碼撤退，避免越套越深。"
            )
    elif (
        trend_bull_ready
        and regime in ("CALM_TREND", "NORMAL")
        and not attention_trap
        and not liquidity_warning
        and not lottery_risk
    ):
        action = "HEAVY_BUY"
        ma_trend = "平靜順勢轉強" if regime == "CALM_TREND" else "站穩月線且短線轉強"
        plain_reason = (
            f"股價站上近 20 日平均價（乖離 {bias_pct:+.1f}%）且波動度處於「{regime_label}」，"
            f"成交量放大至平時 {volume_ratio:.1f} 倍且未見追高失真，屬於風險較可控的順勢點。"
        )
    elif (
        add_ready
        and regime != "PANIC"
        and not liquidity_warning
        and not attention_trap
    ):
        action = "ADD"
        ma_trend = "多頭格局小幅回檔"
        plain_reason = (
            f"中期方向還沒走壞，只是短線小幅拉回整理（偏離月線 {bias_pct:+.1f}%），"
            "適合以小額分批方式補倉，切勿一次把子彈打完。"
        )
    else:
        action = "HOLD"
        if liquidity_warning:
            ma_trend = "冷門低量警戒"
            plain_reason = (
                "這檔近期成交金額偏低，買賣價差與滑價風險較大（一旦急跌可能賣不掉），"
                "建議先繼續蹲著觀望，不輕易重金介入。"
            )
        elif attention_trap:
            ma_trend = "爆量急衝防追高"
            plain_reason = (
                f"單日急衝 {change_pct:+.1f}% 搭配 {volume_ratio:.1f} 倍爆量與高熱度，最容易讓新手因新聞衝動追在高點，"
                "先繼續蹲著等回檔冷卻再看。"
            )
        elif lottery_risk:
            ma_trend = "高波動樂透格局"
            plain_reason = (
                f"股價波動過於劇烈（年化波動約 {annualized_vol_pct:.0f}%）且走勢呈大起大落特性，"
                "較接近博弈型走法而非穩健趨勢，建議先觀望。"
            )
        elif trend_bull_ready and regime in ("HIGH_VOL", "PANIC"):
            ma_trend = "震盪升溫先觀望"
            plain_reason = (
                f"雖然價格暫時偏強，但近期整體波動明顯升溫（{regime_label}），歷史經驗顯示此時追強容易反轉重挫，"
                "先降低倉位、繼續蹲著觀察為宜。"
            )
        else:
            if abs(bias_pct) <= 3.5:
                ma_trend = "區間盤整觀望"
            elif volume_ratio < 1.0:
                ma_trend = "跌破月線但量縮"
            else:
                ma_trend = "震盪方向未明"
            plain_reason = (
                f"目前多空方向尚不明朗（近 10 日上漲機率 {win_rate_nd:.0f}%、成交量為平時 "
                f"{volume_ratio:.1f} 倍），多數時候不動就是最好的策略，先繼續蹲著觀察。"
            )

    suggested_position_pct = _compute_suggested_position_pct(
        annualized_vol_pct=annualized_vol_pct,
        action=action,
        regime=regime,
        win_rate_nd=win_rate_nd,
        liquidity_warning=liquidity_warning,
        lottery_risk=lottery_risk,
        attention_trap=attention_trap,
    )

    if rsi14 > 70.0:
        quant_note = (
            f" 目前 RSI 達 {rsi14:.1f}（過熱），短線追高風險偏大，"
            f"參考壓力價 {resistance_price:,.2f} 元、防守支撐 {support_price:,.2f} 元。"
        )
    elif rsi14 < 30.0:
        quant_note = (
            f" 目前 RSI 僅 {rsi14:.1f}（超賣），雖有機會醞釀短線反彈但趨勢仍弱，"
            f"先觀察近 20 日支撐 {support_price:,.2f} 元是否守穩。"
        )
    else:
        quant_note = (
            f" 目前 RSI 為 {rsi14:.1f}（{rsi_label}），"
            f"近 20 日參考支撐 {support_price:,.2f} 元、壓力 {resistance_price:,.2f} 元。"
        )

    pos_note = (
        f" 目前市場體制為「{regime_label}」（年化波動 {annualized_vol_pct:.1f}%），"
        + (f"建議單筆投入上限不超過總資金 {suggested_position_pct:.1f}%。" if action != "SELL" else "建議先清空或減碼保留現金。")
    )
    plain_reason = f"{plain_reason}{quant_note}{pos_note}"

    return {
        "symbol": symbol,
        "name": display_name,
        "latest_close": latest_close_rounded,
        "change_pct": round(change_pct, 2),
        "ma5": round(ma5, 2),
        "ma20": round(ma20, 2),
        "bias_pct": round(bias_pct, 2),
        "volume_ratio": round(volume_ratio, 2),
        "win_rate_nd": round(win_rate_nd, 1),
        "rsi14": rsi14,
        "rsi_label": rsi_label,
        "atr14_pct": atr14_pct,
        "support_price": support_price,
        "resistance_price": resistance_price,
        "suggested_stop_loss": suggested_stop_loss,
        "suggested_take_profit": suggested_take_profit,
        "health_score": health_score,
        "action": action,
        "action_label": ACTION_LABELS[action],
        "ma_trend": ma_trend,
        "plain_reason": plain_reason,
        "sparkline": [round(c, 2) for c in closes[-20:]],
        # 新增 30 篇學術架構量化與微結構欄位（100% 向下相容）
        "tsmom_z": round(tsmom_z, 2),
        "short_term_rev_z": round(short_term_rev_z, 2),
        "annualized_vol_pct": round(annualized_vol_pct, 1),
        "regime": regime,
        "regime_label": regime_label,
        "amihud_illiq": round(amihud_illiq, 4),
        "liquidity_warning": liquidity_warning,
        "lottery_risk": lottery_risk,
        "attention_trap": attention_trap,
        "suggested_position_pct": suggested_position_pct,
        "model_framework": "academic_30p_v2",
    }


def run_strategy_and_save(
    conn: sqlite3.Connection,
    symbol_names: dict[str, str],
    *,
    source: str | None = None,
) -> int:
    """重新計算所有追蹤標的的指標與建議，並寫入 strategy_signals 資料表。"""
    signal_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    processed = 0

    with conn:
        for symbol, name in symbol_names.items():
            if source:
                rows = conn.execute(
                    """
                    SELECT quote_time, high, low, close, volume
                    FROM market_quotes
                    WHERE symbol = ? AND source = ?
                    ORDER BY quote_time ASC;
                    """,
                    (symbol, source),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT quote_time, high, low, close, volume
                    FROM market_quotes
                    WHERE symbol = ?
                    ORDER BY quote_time ASC;
                    """,
                    (symbol,),
                ).fetchall()
            if not rows:
                continue

            analysis = analyze_quotes(symbol, name, rows)
            conn.execute(
                """
                INSERT INTO strategy_signals
                    (symbol, signal_date, action, health_score, ma_trend,
                     bias_pct, volume_ratio, win_rate_nd, plain_reason, model_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'v1')
                ON CONFLICT(symbol, signal_date, model_version) DO UPDATE SET
                    action = excluded.action,
                    health_score = excluded.health_score,
                    ma_trend = excluded.ma_trend,
                    bias_pct = excluded.bias_pct,
                    volume_ratio = excluded.volume_ratio,
                    win_rate_nd = excluded.win_rate_nd,
                    plain_reason = excluded.plain_reason;
                """,
                (
                    symbol,
                    signal_date,
                    analysis["action"],
                    analysis["health_score"],
                    analysis["ma_trend"],
                    analysis["bias_pct"],
                    analysis["volume_ratio"],
                    analysis["win_rate_nd"],
                    analysis["plain_reason"],
                ),
            )
            processed += 1
    return processed


def build_daily_report(analyses: list[dict[str, Any]]) -> dict[str, Any]:
    """根據目前各標的解析結果，組合小白看得懂的盤後白話日報。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not analyses:
        return {
            "report_date": today,
            "avg_health_score": 0,
            "counts": {k: 0 for k in ACTION_LABELS},
            "headline": "目前尚無市場資料，請先點選更新模擬行情。",
            "summary": "系統準備完成後，將在此自動整理每日白話重點。",
        }

    avg_score = round(sum(a["health_score"] for a in analyses) / len(analyses))
    counts = {k: sum(1 for a in analyses if a["action"] == k) for k in ACTION_LABELS}
    best = max(analyses, key=lambda a: a["health_score"])
    risky = [a for a in analyses if a["action"] == "SELL"]
    caution_flags = [
        a["name"]
        for a in analyses
        if a.get("liquidity_warning") or a.get("attention_trap") or a.get("lottery_risk")
    ]

    if avg_score >= 68:
        mood = "整體偏多健康，可依紀律尋找順勢機會"
    elif avg_score >= 48:
        mood = "整體盤整震盪，保持耐心與分批節奏"
    else:
        mood = "整體氣溫偏冷，守住現金、嚴設停損最優先"

    risk_text = (
        f"需留意「{'、'.join(r['name'] for r in risky)}」出現過熱或轉弱訊號，記得檢視停利停損。"
        if risky
        else "目前追蹤標的皆無急迫撤退訊號，持續觀察量能與波動體制變化即可。"
    )
    trap_text = (
        f" 另有「{'、'.join(caution_flags)}」觸發爆量追高或低流動性防呆警訊，請勿盲目重壓。"
        if caution_flags
        else ""
    )
    summary = (
        f"今日市場平均健康度 {avg_score} 分（{mood}）。"
        f"表現最穩健的是 {best['name']}（{best['symbol']}，健康度 {best['health_score']} 分，建議「{best['action_label']}」）。"
        f"{risk_text}{trap_text}"
    )

    return {
        "report_date": today,
        "avg_health_score": avg_score,
        "counts": counts,
        "headline": f"今日健康度 {avg_score} 分 · {mood}",
        "summary": summary,
    }


def simulate_conditional_forecast(
    latest_close: float,
    ma20: float,
    recent_closes: list[float],
    *,
    market_change_pct: float,
    volume_multiplier: float,
    news_sentiment: str = "neutral",
) -> dict[str, Any]:
    """條件式預測模擬器：納入動態 Beta、情緒×波動放大與下跌非對稱流動性螺旋估算未來 5 日區間。"""
    # shortcut: 以無母數波動率 + 文獻敏感度參數估算條件區間，未接入即時大盤指數回歸係數
    if latest_close <= 0:
        raise ValueError("目前股價必須大於 0")

    mkt = _clamp(market_change_pct, -15.0, 15.0)
    vol_mult = _clamp(volume_multiplier, 0.2, 5.0)
    sentiment = news_sentiment if news_sentiment in ("positive", "neutral", "negative") else "neutral"

    if len(recent_closes) >= 3:
        returns = [
            (recent_closes[i] - recent_closes[i - 1]) / recent_closes[i - 1]
            for i in range(1, len(recent_closes))
            if recent_closes[i - 1] > 0
        ]
        daily_vol = statistics.pstdev(returns) if len(returns) >= 2 else 0.018
    else:
        daily_vol = 0.018
    daily_vol = _clamp(daily_vol, 0.008, 0.06)

    # Sharpe (1964) / Shiller (1981)：高波動個股對大盤波動的傳導敏感度更高
    effective_beta = _clamp(0.65 + (daily_vol / 0.02) * 0.35, 0.65, 1.45)

    # Baker & Wurgler (2006)：高波動標的受情緒面（利多／利空）衝擊更顯著；利空略重於利多
    sentiment_vol_mult = _clamp(daily_vol / 0.018, 0.75, 1.85)
    base_shift = {"positive": 0.022, "neutral": 0.0, "negative": -0.028}[sentiment]
    sentiment_shift = base_shift * sentiment_vol_mult

    # De Bondt & Thaler (1985) / Jegadeesh (1990)：偏離月線過遠時的均值回歸引力修正
    ma_anchor_pull = _clamp(((ma20 - latest_close) / latest_close) * 0.18, -0.04, 0.04) if ma20 > 0 else 0.0

    # Kyle (1985)：量能放大強化價格推升與衝擊彈性
    volume_amplifier = 1.0 + max(0.0, vol_mult - 1.0) * 0.12
    expected_return = ((mkt / 100.0) * effective_beta + sentiment_shift + ma_anchor_pull) * volume_amplifier
    expected_return = _clamp(expected_return, -0.25, 0.25)

    # Brunnermeier & Pedersen (2009)：下跌或利空搭配放量時產生非對稱「流動性螺旋」，下檔寬度明顯大於上檔
    base_half_width = daily_vol * math.sqrt(5.0) * (0.85 + 0.22 * vol_mult)
    downside_spiral = 1.0
    if mkt < 0.0 or sentiment == "negative":
        downside_spiral += (
            max(0.0, -mkt / 10.0) * 0.45
            + (0.18 if sentiment == "negative" else 0.0)
            + max(0.0, vol_mult - 1.0) * (0.15 if mkt < 0.0 else 0.05)
        )
    upside_mult = 1.0 + max(0.0, vol_mult - 1.0) * (0.04 if mkt > 0.0 else 0.0)

    downside_band_pct = _clamp(base_half_width * downside_spiral, 0.01, 0.38)
    upside_band_pct = _clamp(base_half_width * upside_mult, 0.01, 0.30)

    expected_price = round(latest_close * (1.0 + expected_return), 2)
    low_price = max(0.5, round(expected_price * (1.0 - downside_band_pct), 2))
    high_price = round(expected_price * (1.0 + upside_band_pct), 2)
    if low_price > expected_price:
        low_price = expected_price
    if high_price < expected_price:
        high_price = expected_price

    if downside_band_pct >= 0.085 or expected_return <= -0.05:
        risk_level = "高"
    elif downside_band_pct >= 0.048 or abs(expected_return) >= 0.03:
        risk_level = "中"
    else:
        risk_level = "低"

    sentiment_zh = {"positive": "利多消息", "neutral": "消息平穩", "negative": "利空消息"}[sentiment]
    spiral_note = (
        " 下跌與放量同時發生時容易觸發連鎖停損與流動性緊縮，下檔風險區間會比上檔更寬。"
        if downside_spiral > 1.15
        else ""
    )
    plain_explanation = (
        f"在「大盤 {mkt:+.1f}%、成交量 {vol_mult:.1f} 倍、{sentiment_zh}」情境下，"
        f"未來 5 個交易日預估可能落在 {low_price:,.2f} ~ {high_price:,.2f} 元之間"
        f"（中位推估 {expected_price:,.2f} 元，{expected_return * 100:+.1f}%）。"
        f"目前情境波動風險等級為「{risk_level}」，請依此預留安全空間。{spiral_note}"
    )

    return {
        "latest_close": round(latest_close, 2),
        "expected_price": expected_price,
        "low_price": low_price,
        "high_price": high_price,
        "expected_return_pct": round(expected_return * 100.0, 2),
        "risk_level": risk_level,
        "plain_explanation": plain_explanation,
        "downside_band_pct": round(downside_band_pct * 100.0, 2),
        "upside_band_pct": round(upside_band_pct * 100.0, 2),
        "effective_beta": round(effective_beta, 2),
    }
