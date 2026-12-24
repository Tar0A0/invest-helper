"""進場判斷、未來區間與歷史檢驗（純計算，不碰網路與資料庫）。

規則先寫定、再用 stockmate/study.py 以 64 檔股票 10 年資料檢驗；結果存在 study.json，畫面會一起顯示。
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_left, insort
from typing import Any

from stockmate.market import INDEX, round_down_to_tick, sell_tax_rate
from stockmate.sources import Bar

ENTER, WAIT, AVOID = "enter", "wait", "avoid"
MIN_BARS = 141  # 半年線加上 20 天前的半年線
HORIZONS = (1, 5, 10, 20, 40, 60)
LOOKBACK = 1250  # 未來區間參考最近約 5 年
OUTSIDE = 0.2  # 目標：8 成落在區間內，2 成落在區間外
LEARNING_RATE = 0.05  # 只用 2022 年以前的資料挑選，之後的年份拿來驗證
BUY_FEE = 0.0004  # 手續費 0.1425% 打 2.8 折
MIN_TURNOVER = 30_000_000


def quantile(ordered: list[float], p: float) -> float:
    k = (len(ordered) - 1) * p
    i = int(k)
    return ordered[i] + (ordered[min(i + 1, len(ordered) - 1)] - ordered[i]) * (k - i)


def _sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    total = 0.0
    for i, v in enumerate(values):
        total += v - (values[i - n] if i >= n else 0.0)
        out.append(total / n if i >= n - 1 else None)
    return out


def _rsi(closes: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    gain = loss = 0.0
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        up, down = max(change, 0.0), max(-change, 0.0)
        if i <= n:
            gain, loss = gain + up / n, loss + down / n
        else:
            gain, loss = (gain * (n - 1) + up) / n, (loss * (n - 1) + down) / n
        if i >= n:
            out[i] = 100 * gain / (gain + loss) if gain + loss else 50.0
    return out


def _volatility(closes: list[float], decay: float = 0.94) -> list[float | None]:
    """日波動（越近的日子權重越高）。"""
    out: list[float | None] = [None] * len(closes)
    var: float | None = None
    for i in range(1, len(closes)):
        sq = math.log(closes[i] / closes[i - 1]) ** 2
        var = sq if var is None else decay * var + (1 - decay) * sq
        if i >= 20:
            out[i] = max(math.sqrt(var), 1e-4)  # 長期停牌的股票波動為 0，避免除以零
    return out


def market_trend(index_bars: list[Bar]) -> dict[str, bool]:
    """每一天大盤是否站上季線。"""
    closes = [b[4] for b in index_bars]
    return {b[0]: c > m for b, c, m in zip(index_bars, closes, _sma(closes, 60)) if m is not None}


class Series:
    """一檔股票的指標與每天的判斷。每一天都只用到當天以前的資料。"""

    def __init__(self, symbol: str, bars: list[Bar], dividends: dict[str, float], market: dict[str, bool]) -> None:
        self.symbol, self.bars = symbol, bars
        self.close = c = [b[4] for b in bars]
        self.ma20, self.ma60, self.ma120 = _sma(c, 20), _sma(c, 60), _sma(c, 120)
        self.rsi, self.vol = _rsi(c), _volatility(c)
        self.turnover = _sma([b[4] * b[5] for b in bars], 20)
        self.market = market
        self.total = [1.0] if bars else []  # 含息報酬指數
        for i in range(1, len(c)):
            self.total.append(self.total[-1] * (c[i] + dividends.get(bars[i][0], 0.0)) / c[i - 1])
        self.vol_cap: list[float | None] = [None] * len(c)  # 過去一年波動的第 90 百分位
        window: list[float] = []
        for i in range(20, len(c)):
            if len(window) >= 60:
                self.vol_cap[i] = window[int(len(window) * 0.9)]
            insort(window, self.vol[i])  # type: ignore[arg-type]
            if len(window) > 250:
                window.pop(bisect_left(window, self.vol[i - 250]))  # type: ignore[arg-type]
        self.verdicts = [None] * min(len(c), MIN_BARS - 1) + [self.verdict(i) for i in range(MIN_BARS - 1, len(c))]

    def checks(self, i: int) -> dict[str, bool]:
        c, bar = self.close[i], self.bars[i]
        checks = {
            "long": c > self.ma120[i] and self.ma120[i] > self.ma120[i - 20],
            "short": c > self.ma20[i],
            "cool": self.rsi[i] < 70 and c / self.ma20[i] < 1.08,
            "calm": self.vol[i] <= (self.vol_cap[i] or math.inf),
        }
        if self.symbol != INDEX:
            checks |= {"market": self.market.get(bar[0], False), "liquid": self.turnover[i] >= MIN_TURNOVER}
        return checks

    def verdict(self, i: int) -> str:
        checks = self.checks(i)
        falling = self.close[i] < self.ma120[i] and self.ma120[i] < self.ma120[i - 20]
        if falling or not checks.get("liquid", True):
            return AVOID
        return ENTER if all(checks.values()) else WAIT

    # ------------------------------------------------------------ 未來區間

    def standardized_moves(self, h: int) -> list[float | None]:
        """過去每一天往後 h 日的漲跌，除以當時的波動。"""
        return [math.log(self.close[i + h] / self.close[i]) / (v * math.sqrt(h)) if (v := self.vol[i]) else None
                for i in range(len(self.close) - h)]

    def calibrate(self, h: int) -> tuple[float, list[bool]]:
        """站在過去每個時點預測一次，等結果出來再修正：太常落在區間外就放寬，太少就收窄。

        回傳（目前該用的落空機率, 每次預測是否落空）。每一步都只用當時已經知道的結果。
        """
        moves, outside = self.standardized_moves(h), OUTSIDE
        pending: list[tuple[int, bool]] = []
        misses: list[bool] = []

        def learn(today: int) -> None:
            nonlocal outside
            while pending and pending[0][0] + h <= today:
                outside = min(0.4, max(0.02, outside + LEARNING_RATE * (OUTSIDE - pending.pop(0)[1])))

        for i in range(500, len(moves), max(5, h // 2)):
            learn(i)
            past = sorted(z for z in moves[max(0, i - h - LOOKBACK) : i - h] if z is not None)
            if moves[i] is not None and len(past) >= 120:
                missed = not quantile(past, outside / 2) <= moves[i] <= quantile(past, 1 - outside / 2)
                pending.append((i, missed))
                misses.append(missed)
        learn(len(self.close) - 1)
        return outside, misses

    def forecast(self) -> list[dict[str, float]]:
        """未來 h 個交易日的價格區間：過去的漲跌分布，按目前波動放大或縮小，再依過去命中率校正。"""
        out = []
        for h in HORIZONS:
            past = sorted(z for z in self.standardized_moves(h)[-LOOKBACK:] if z is not None)
            if len(past) < 120:
                return []
            outside, misses = self.calibrate(h)
            scale = self.vol[-1] * math.sqrt(h)  # type: ignore[operator]
            low, q25, q75, high = (round(self.close[-1] * math.exp(quantile(past, p) * scale), 2) for p in (outside / 2, 0.25, 0.75, 1 - outside / 2))
            rises, falls = [z for z in past if z > 0], [z for z in past if z < 0]
            typical = [round((math.exp(statistics.median(side) * scale) - 1) * 100, 1) if side else None for side in (rises, falls)]
            out.append({"days": h, "low": low, "q25": q25, "q75": q75, "high": high,
                        "rise_pct": typical[0], "fall_pct": typical[1],  # 如果漲（跌），通常漲（跌）多少
                        "up_pct": round(sum(z > 0 for z in past) / len(past) * 100),
                        "hit_pct": round((1 - sum(misses) / len(misses)) * 100) if len(misses) >= 30 else None})
        return out

    # ------------------------------------------------------------ 歷史檢驗

    def outcomes(self, h: int = 20) -> list[tuple[str, str, float]]:
        """（日期, 判斷, 隔天收盤買進後 h 日的含息報酬 %）"""
        return [(self.bars[i][0], v, (self.total[i + 1 + h] / self.total[i + 1] - 1) * 100)
                for i, v in enumerate(self.verdicts) if v and i + 1 + h < len(self.total)]

    def backtest(self) -> dict[str, Any] | None:
        """「條件具備」隔天收盤買進、「先不要」隔天收盤賣出，和一直抱著比較（含息、扣成本）。"""
        start = MIN_BARS
        if len(self.close) < start + 60:
            return None
        sell_cost = BUY_FEE + sell_tax_rate(self.symbol)
        value, holding, trades, days_in = 1.0, False, 0, 0
        rule, hold = [], []
        for i in range(start, len(self.close)):
            if holding and i > start:
                value *= self.total[i] / self.total[i - 1]
                days_in += 1
            signal = self.verdicts[i - 1]
            if not holding and signal == ENTER:
                value, holding, trades = value * (1 - BUY_FEE), True, trades + 1
            elif holding and signal == AVOID:
                value, holding = value * (1 - sell_cost), False
            rule.append(value)
            hold.append(self.total[i] / self.total[start])
        step = max(1, len(rule) // 200)
        picks = list(range(0, len(rule), step))
        if picks[-1] != len(rule) - 1:
            picks.append(len(rule) - 1)
        return {
            "from": self.bars[start][0], "to": self.bars[-1][0], "trades": trades,
            "in_market_pct": round(days_in / len(rule) * 100),
            "rule": {"return_pct": round((rule[-1] - 1) * 100, 1), "drawdown_pct": max_drawdown(rule)},
            "hold": {"return_pct": round((hold[-1] - 1) * 100, 1), "drawdown_pct": max_drawdown(hold)},
            "curve": [[self.bars[start + i][0], round((rule[i] - 1) * 100, 1), round((hold[i] - 1) * 100, 1)] for i in picks],
        }


def max_drawdown(values: list[float]) -> float:
    peak = worst = 0.0
    for v in values:
        peak = max(peak, v)
        worst = max(worst, 1 - v / peak)
    return round(worst * 100, 1)


def summarize_outcomes(outcomes: list[tuple[str, str, float]]) -> dict[str, dict[str, Any]]:
    """各判斷出現之後的平均報酬；all 是「任何一天買進」的對照。"""
    out = {}
    for key in ("all", ENTER, WAIT, AVOID):
        returns = [r for _, v, r in outcomes if key in ("all", v)]
        out[key] = {"days": len(returns)}
        if returns:
            out[key] |= {"mean_pct": round(statistics.fmean(returns), 1), "up_pct": round(sum(r > 0 for r in returns) / len(returns) * 100)}
    return out


def _money(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def report(s: Series) -> dict[str, Any]:
    """畫面與 AI 共用的分析結果。"""
    recent = [[*b, s.ma20[i], s.ma60[i]] for i, b in enumerate(s.bars)][-250:]
    base = {"symbol": s.symbol, "as_of": s.bars[-1][0] if s.bars else None, "bars": recent}
    if len(s.bars) < MIN_BARS:
        return base | {"verdict": None, "reason": f"只有 {len(s.bars)} 天的歷史，至少要 {MIN_BARS} 天（約 7 個月）才能判斷。"}

    i = len(s.bars) - 1
    c, ma20, ma120 = s.close[i], s.ma20[i], s.ma120[i]
    checks = s.checks(i)
    trend = "上升" if ma120 > s.ma120[i - 20] else "下降"
    bias20, bias120 = (c / ma20 - 1) * 100, (c / ma120 - 1) * 100
    def gap(pct: float) -> str:
        return f"股價比它{'高' if pct >= 0 else '低'} {abs(pct):.1f}%"

    texts = {
        "long": ("長期在上漲", f"股價 {_money(c)}，半年平均價 {_money(ma120)}，{gap(bias120)}，平均價{trend}中",
                 f"股價漲回半年平均價 {_money(ma120)} 以上" if c <= ma120 else "半年平均價開始上升",
                 "半年平均價就是最近 120 個交易日收盤價的平均，常叫「半年線」。股價在它上面、它也在上升，代表這半年買的人大多賺錢，趨勢向上。"),
        "short": ("最近沒有轉弱", f"一個月平均價 {_money(ma20)}，{gap(bias20)}", f"股價漲回一個月平均價 {_money(ma20)} 以上",
                  "一個月平均價是最近 20 個交易日的平均，常叫「月線」。股價跌到它下面，表示最近賣的人比較積極，先不急著買。"),
        "cool": ("沒有漲太急", f"熱度 {s.rsi[i]:.0f}（滿分 100，70 以上算過熱）", "等漲勢緩下來，現在買容易買在高點",
                 "熱度就是「RSI」指標，看最近 14 個交易日漲得多還是跌得多。漲太急時容易突然拉回，所以熱度要低於 70，股價也不能比一個月平均價高出 8% 以上。"),
        "calm": ("漲跌幅度正常", f"最近每天大約漲跌 {s.vol[i] * 100:.1f}%" + (f"，超過 {s.vol_cap[i] * 100:.1f}% 就算太晃" if s.vol_cap[i] else ""), "等每天的漲跌幅度變小",
                 "每天漲跌越大，越容易在短時間內賠很多。這裡拿它和自己過去一年比，現在晃得特別厲害就先等。"),
        "market": ("整體股市在上漲", "加權指數在三個月平均之上" if checks.get("market") else "加權指數在三個月平均之下", "加權指數漲回三個月平均之上",
                   "加權指數代表全體上市股票的漲跌，三個月平均是最近 60 個交易日的平均，常叫「季線」。整體在跌時，好公司的股票也常跟著跌。"),
        "liquid": ("想賣賣得掉", f"最近平均每天有 {(s.turnover[i] or 0) / 1e8:,.2f} 億元的買賣", "買賣的人太少，急跌時可能賣不掉",
                   "買賣的人太少時，想賣不一定有人接手。這裡要求最近 20 個交易日平均每天至少成交 3,000 萬元。"),
    }
    items = [dict(zip(("key", "ok", "title", "detail", "need", "why"), (k, ok, *texts[k]))) for k, ok in checks.items()]

    ranges = [max(b[2], p[4]) - min(b[3], p[4]) for p, b in zip(s.bars[-15:-1], s.bars[-14:])]
    stop = round_down_to_tick(s.symbol, max(c - 2 * statistics.fmean(ranges), c * 0.8))
    risk_pct = (c - stop) / c * 100
    return base | {
        "verdict": s.verdicts[i], "checks": items,
        "since": next((s.bars[k + 1][0] for k in range(i, MIN_BARS - 2, -1) if s.verdicts[k] != s.verdicts[i]), s.bars[MIN_BARS - 1][0]),
        "close": c, "stop": stop, "stop_pct": round(-risk_pct, 1),
        "max_position_pct": min(20, round(100 / risk_pct)) if risk_pct > 0 else 20,  # 跌到停損時，最多賠總資金 1%
        "forecast": s.forecast(),
        "history": summarize_outcomes(s.outcomes()),
    }
