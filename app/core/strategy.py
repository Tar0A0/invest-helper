"""趨勢狀態分類、盤後摘要與大盤情境估算。

這裡的門檻（乖離、量比、波動等）是人工設定的描述性規則，參考了動能、波動度與流動性研究的概念，
但並未證明能預測漲跌。實際歷史表現請看 reality_check.py 的回測，介面也必須把兩者放在一起呈現。
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from datetime import datetime, timezone
from typing import Any

from app.core.market_calendar import taipei_date_of
from app.core.trading_rules import round_to_tick

# 代碼沿用舊版（資料庫有 CHECK 約束）；文字只描述狀態，不構成買賣指示
ACTION_LABELS: dict[str, str] = {
    "HEAVY_BUY": "趨勢偏多",
    "ADD": "多頭拉回",
    "SELL": "過熱或轉弱",
    "HOLD": "方向不明",
}

# 分析固定使用最近 60 根「已收盤」日線，回測也用同一視窗，兩邊才可比
ANALYSIS_WINDOW = 60

REGIME_LABELS: dict[str, str] = {
    "CALM_TREND": "平靜趨勢",
    "NORMAL": "正常震盪",
    "HIGH_VOL": "高波動警戒",
    "PANIC": "恐慌急殺",
}

# 單筆交易觸及停損時，最多損失總資金的比例
_RISK_PER_TRADE_PCT = 1.0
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
    # 以日均成交額 < 1,000 萬元或每百萬資金推升漲跌幅 > 0.25% 作為新手防呆流動性警示
    liquidity_warning = (avg_dollar_vol < 10_000_000.0) or (amihud_illiq > 0.25)
    return amihud_illiq, liquidity_warning


def _compute_suggested_position_pct(*, stop_dist_pct: float, action: str, regime: str, flagged: bool) -> float:
    """固定風險法：觸及停損時最多賠總資金 1%，再受單一標的 20% 上限約束。"""
    if action == "SELL" or stop_dist_pct <= 0:
        return 0.0
    pct = _RISK_PER_TRADE_PCT / stop_dist_pct * 100.0
    if regime in ("HIGH_VOL", "PANIC") or flagged:
        pct *= 0.5
    return round(min(pct, _MAX_POSITION_PCT), 1)


def analyze_quotes(symbol: str, display_name: str, quotes: list[sqlite3.Row | dict[str, Any]]) -> dict[str, Any]:
    """將原始 K 線轉為趨勢分數（0~100）與四種趨勢狀態。"""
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
    suggested_stop_loss = round_to_tick(symbol, raw_stop)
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
    suggested_take_profit = round_to_tick(symbol, raw_tp, up=True)
    if suggested_take_profit <= latest_close_rounded:
        suggested_take_profit = round(latest_close_rounded + 0.01, 2)

    # Fama-French (2015) 多因子趨勢分數（0~100）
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
                "此時追價的風險報酬比較差。"
            )
        elif regime == "PANIC":
            ma_trend = "恐慌急殺轉弱"
            plain_reason = (
                f"目前陷入「{regime_label}」（近 20 日波動急升、年化波動約 {annualized_vol_pct:.0f}%），"
                "短期跌勢與波動都偏大，持有者應先確認停損價是否仍合理。"
            )
        else:
            ma_trend = "跌破月線轉弱"
            plain_reason = (
                f"股價跌破近 20 日支撐（乖離 {bias_pct:+.1f}%）且短期均線向下，"
                "代表近一個月買進的人多數虧損，持有者應檢查停損設定。"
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
            f"成交量放大至平時 {volume_ratio:.1f} 倍，屬於順勢上漲格局。"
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
            "若繼續跌離月線，這個格局就不成立。"
        )
    else:
        action = "HOLD"
        if liquidity_warning:
            ma_trend = "冷門低量警戒"
            plain_reason = (
                "這檔近期成交金額偏低，買賣價差與滑價風險較大（一旦急跌可能賣不掉），"
                "下單前請先看五檔掛單量。"
            )
        elif attention_trap:
            ma_trend = "爆量急衝防追高"
            plain_reason = (
                f"單日急衝 {change_pct:+.1f}% 搭配 {volume_ratio:.1f} 倍爆量與高熱度，最容易讓新手因新聞衝動追在高點，"
                "等量能與漲幅降溫後會更容易判斷。"
            )
        elif lottery_risk:
            ma_trend = "高波動樂透格局"
            plain_reason = (
                f"股價波動過於劇烈（年化波動約 {annualized_vol_pct:.0f}%）且走勢呈大起大落特性，"
                "較接近博弈型走法而非穩健趨勢。"
            )
        elif trend_bull_ready and regime in ("HIGH_VOL", "PANIC"):
            ma_trend = "震盪升溫先觀望"
            plain_reason = (
                f"雖然價格暫時偏強，但近期整體波動明顯升溫（{regime_label}），"
                "同樣的停損距離更容易被正常震盪掃到。"
            )
        else:
            if abs(bias_pct) <= 3.5:
                ma_trend = "區間盤整觀望"
            elif volume_ratio < 1.0:
                ma_trend = "跌破月線但量縮"
            else:
                ma_trend = "震盪方向未明"
            plain_reason = (
                f"目前多空方向尚不明朗（近 10 日有 {win_rate_nd:.0f}% 是上漲日、成交量為平時 "
                f"{volume_ratio:.1f} 倍），均線與量能沒有一致訊號。"
            )

    suggested_position_pct = _compute_suggested_position_pct(
        stop_dist_pct=(latest_close - suggested_stop_loss) / latest_close * 100.0,
        action=action,
        regime=regime,
        flagged=liquidity_warning or lottery_risk or attention_trap,
    )

    if rsi14 > 70.0:
        quant_note = (
            f" 目前 RSI 達 {rsi14:.1f}（過熱），短線追高風險偏大，"
            f"參考壓力價 {resistance_price:,.2f} 元、防守支撐 {support_price:,.2f} 元。"
        )
    elif rsi14 < 30.0:
        quant_note = (
            f" 目前 RSI 僅 {rsi14:.1f}（超賣），雖有機會醞釀短線反彈但趨勢仍弱，"
            f"可留意近 20 日支撐 {support_price:,.2f} 元是否守穩。"
        )
    else:
        quant_note = (
            f" 目前 RSI 為 {rsi14:.1f}（{rsi_label}），"
            f"近 20 日參考支撐 {support_price:,.2f} 元、壓力 {resistance_price:,.2f} 元。"
        )

    pos_note = (
        f" 目前市場體制為「{regime_label}」（年化波動 {annualized_vol_pct:.1f}%），"
        + (f"若要把單筆風險控制在總資金 1% 內，投入上限約 {suggested_position_pct:.1f}%。" if action != "SELL" else "此狀態下不建議新增部位。")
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
    }


def load_bars(conn: sqlite3.Connection, symbol: str, *, before: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """讀取日線（舊到新）。before 為台北日期，只取該日以前「已收盤」的 K 棒。"""
    rows = conn.execute(
        """SELECT quote_time, open, high, low, close, volume FROM market_quotes
           WHERE symbol = ? AND source = 'yahoo' ORDER BY quote_time DESC LIMIT ?;""",
        (symbol, limit + 5 if limit else -1),
    ).fetchall()
    bars = [{**dict(r), "date": taipei_date_of(r["quote_time"])} for r in reversed(rows)]
    if before is not None:
        bars = [b for b in bars if b["date"] < before]
    return bars[-limit:] if limit else bars


def run_strategy_and_save(conn: sqlite3.Connection, symbol_names: dict[str, str], *, before: str) -> int:
    """以最近一根已收盤日線計算狀態並存檔，累積成日後可以核對的實際紀錄。"""
    processed = 0
    with conn:
        for symbol, name in symbol_names.items():
            bars = load_bars(conn, symbol, before=before, limit=ANALYSIS_WINDOW)
            if len(bars) < 20:
                continue
            a = analyze_quotes(symbol, name, bars)
            conn.execute(
                """INSERT OR REPLACE INTO strategy_signals
                       (symbol, signal_date, action, health_score, ma_trend, bias_pct, volume_ratio, win_rate_nd,
                        plain_reason, model_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'v2');""",
                (symbol, bars[-1]["date"], a["action"], a["health_score"], a["ma_trend"], a["bias_pct"],
                 a["volume_ratio"], a["win_rate_nd"], a["plain_reason"]),
            )
            processed += 1
    return processed


def build_daily_report(analyses: list[dict[str, Any]], as_of: str | None = None) -> dict[str, Any]:
    """整理自選清單的盤後摘要；只陳述數字，不預測明天。"""
    counts = {k: sum(1 for a in analyses if a["action"] == k) for k in ACTION_LABELS}
    if not analyses:
        return {"report_date": as_of, "avg_health_score": None, "counts": counts,
                "headline": "還沒有可分析的股票", "summary": "請先新增自選股，或等待歷史日線下載完成。"}

    avg_score = round(sum(a["health_score"] for a in analyses) / len(analyses))
    ups = sum(1 for a in analyses if a["change_pct"] > 0)
    downs = sum(1 for a in analyses if a["change_pct"] < 0)
    above = sum(1 for a in analyses if a["latest_close"] >= a["ma20"])
    top = max(analyses, key=lambda a: a["change_pct"])
    low = min(analyses, key=lambda a: a["change_pct"])
    parts = [
        f"自選 {len(analyses)} 檔中 {above} 檔站上月線。"
        f"漲跌幅最高 {top['name']} {top['change_pct']:+.2f}%，最低 {low['name']} {low['change_pct']:+.2f}%。"
    ]
    weak = [a["name"] for a in analyses if a["action"] == "SELL"]
    if weak:
        parts.append(f"「{'、'.join(weak)}」處於過熱或轉弱狀態，若有持股請確認停損價。")
    flagged = [a["name"] for a in analyses if a["liquidity_warning"] or a["attention_trap"] or a["lottery_risk"]]
    if flagged:
        parts.append(f"「{'、'.join(flagged)}」有爆量急漲、低流動性或劇烈波動的警示。")
    return {
        "report_date": as_of,
        "avg_health_score": avg_score,
        "counts": counts,
        "headline": f"{as_of or ''} 收盤：{ups} 檔上漲、{downs} 檔下跌，平均趨勢分數 {avg_score}",
        "summary": "".join(parts),
    }


def _quantile(sorted_vals: list[float], q: float) -> float:
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def market_scenario(
    stock_bars: list[dict[str, Any]], market_bars: list[dict[str, Any]], *,
    market_change_pct: float, price: float, horizon: int = 5, lookback: int = 500,
) -> dict[str, Any]:
    """若大盤未來 5 日漲跌 X%，這檔股票「過去的連動」對應到哪個價格區間。

    用最近約兩年的 5 日報酬對加權指數做最小平方迴歸，區間取殘差的 10%～90% 分位數，沒有任何人工係數。
    """
    market = {b["date"]: b["close"] for b in market_bars}
    pairs = [(market[b["date"]], b["close"]) for b in stock_bars if b["date"] in market][-(lookback + horizon):]
    xs = [pairs[i + horizon][0] / pairs[i][0] - 1.0 for i in range(len(pairs) - horizon)]
    ys = [pairs[i + horizon][1] / pairs[i][1] - 1.0 for i in range(len(pairs) - horizon)]
    if len(xs) < 60:
        raise ValueError("與大盤重疊的歷史資料不足 60 日，無法估算連動程度")
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    beta = sxy / sxx if sxx > 0 else 0.0
    r_squared = sxy * sxy / (sxx * syy) if sxx > 0 and syy > 0 else 0.0
    residuals = sorted((y - my) - beta * (x - mx) for x, y in zip(xs, ys))
    # 不把歷史平均漲幅算進中位數，避免把過去多頭當成未來預測
    center = beta * market_change_pct / 100.0
    low, high = center + _quantile(residuals, 0.10), center + _quantile(residuals, 0.90)
    worst = max(abs(x) for x in xs) * 100.0
    return {
        "price": round(price, 2),
        "expected_price": round(price * (1 + center), 2),
        "low_price": round(price * max(0.0, 1 + low), 2),
        "high_price": round(price * (1 + high), 2),
        "expected_return_pct": round(center * 100, 2),
        "low_return_pct": round(low * 100, 2),
        "high_return_pct": round(high * 100, 2),
        "beta": round(beta, 2),
        "r_squared": round(r_squared, 2),
        "samples": len(xs),
        "horizon_days": horizon,
        "extrapolated": abs(market_change_pct) > worst,
        "max_seen_market_move_pct": round(worst, 1),
    }
