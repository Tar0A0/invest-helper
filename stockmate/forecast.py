"""漲跌百分比：過去漲跌了多少，以及一週、一個月、三個月後估計漲跌多少（純計算）。

估計 = 平常的漲跌（intercept）＋ 每項資料的影響（係數 × 標準化後的資料 × 那檔股票平常的震盪幅度）。
所有漲跌都含息；用震盪幅度縮放，大型股、小型股和 ETF 才能共用一個模型。係數由 study.py 訓練，存在 study.json。
"""

from __future__ import annotations

import math
from bisect import bisect_left

from stockmate.market import INDEX, is_etf
from stockmate.rules import Series

HORIZONS = (5, 20, 60)
MISS = 0.2  # 目標：8 成落在範圍裡
MIN_DAYS = 60  # 上市太短，連平常的震盪幅度都估不準
FEATURES = [  # 看結果以前就寫定
    ("ret5", "走勢"), ("ret20", "走勢"), ("ret60", "走勢"), ("ret250", "走勢"), ("gap120", "走勢"),
    ("wild", "震盪"), ("foreign", "法人"), ("trust", "法人"), ("margin", "融資"),
    ("yoy", "營收"), ("yoy_change", "營收"), ("earn", "本益比"), ("yield", "殖利率"),
    ("market60", "大盤"), ("market_wild", "大盤"),
]


def features(s: Series, i: int) -> list[float | None]:
    """第 i 天看得到的資料；缺的是 None，標準化時當成一般水準。"""
    def moved(n: int) -> float | None:
        r = s.ret(i, n)
        return None if r is None else max(-3.0, min(3.0, r / s.sigma(i, n)))

    half, row, k = s.half[i], s.valuation[i], s.at_index[i]
    recent, before = s.yoy(i), s.yoy(i, 3)
    return [
        moved(5), moved(20), moved(60), moved(250),
        None if half is None else max(-3.0, min(3.0, math.log(s.total[i] / half) / s.sigma(i, 60))),
        math.log(s.sigma(i, 20)),
        s.flow(i, 0), s.flow(i, 1), s.margin(i),
        recent, None if recent is None or before is None else recent - before,
        None if row is None else min(0.2, 1 / row[0]) if row[0] and row[0] > 0 else 0.0,  # 賠錢的公司沒有本益比
        None if row is None or row[2] is None else min(row[2], 15.0),
        math.log(s.index[k] / s.index[k - 60]) if k >= 60 else None,
        math.log(s.index_fast[k]) / 2 if k >= 20 else None,
    ]


def standardise(x: list[float | None], mean: list[float], sd: list[float]) -> list[float]:
    return [0.0 if v is None else max(-3.0, min(3.0, (v - m) / d)) for v, m, d in zip(x, mean, sd)]


def quantile(ordered: list[float], p: float) -> float:
    k = (len(ordered) - 1) * p
    i = int(k)
    return ordered[i] + (ordered[min(i + 1, len(ordered) - 1)] - ordered[i]) * (k - i)


def share_above(ordered: list[float], v: float) -> float:
    """分位數表裡大於 v 的比例。"""
    k = bisect_left(ordered, v)
    if k in (0, len(ordered)):
        return float(k == 0)
    a, b = ordered[k - 1], ordered[k]
    return 1 - (k - 1 + (v - a) / (b - a)) / (len(ordered) - 1)


def outlook(x: list[float | None], sigma: float, m: dict) -> dict:
    """單一天數的估計。est 取中間值（一半機會更高、一半更低），所以正負號一定和上漲機會一致。

    範圍留在外面的比例（outside）會照以前的命中率放寬或收窄，由 study.follow 算出。
    """
    parts = [c * v for c, v in zip(m["coef"], standardise(x, m["mean"], m["sd"]))]
    resid, center = m["resid"], m["intercept"] / sigma + sum(parts)
    outside = m.get("outside", MISS)
    est, low, high = ((math.exp((center + quantile(resid, q)) * sigma) - 1) * 100 for q in (0.5, outside / 2, 1 - outside / 2))
    return {"est_pct": est, "up_pct": share_above(resid, -center) * 100, "low_pct": low, "high_pct": high,
            "parts": parts, "base": m["intercept"] / sigma + quantile(resid, 0.5)}


def realised(s: Series, day: str, days: int) -> float | None:
    """從 day 收盤到之後第 days 個交易日的含息漲跌 %，還沒到期時是 None。對答案要用這個，除息和分割才不會算錯。"""
    i = bisect_left(s.days, day)
    if i >= len(s.days) or s.days[i] != day or i + days >= len(s.days):
        return None
    return (s.total[i + days] / s.total[i] - 1) * 100


def estimate(s: Series, model: dict, i: int | None = None) -> list[dict]:
    i = len(s.days) - 1 if i is None else i
    if i < MIN_DAYS:
        return []
    x, close = features(s, i), s.close[i]
    texts = _texts(s, i, x)
    out = []
    for h in HORIZONS:
        m, sigma = model[str(h)], s.sigma(i, h)
        if is_etf(s.symbol) or s.symbol == INDEX:
            m = m | m["etf"]  # 一籃子股票的誤差分布和單一股票不同
        o = outlook(x, sigma, m)
        effects = {"平均": o["base"]}
        for (_, group), part in zip(FEATURES, o["parts"]):
            effects[group] = effects.get(group, 0.0) + part
        top = sorted(effects, key=lambda g: -abs(effects[g]))[:3]
        out.append({
            "days": h, "est_pct": round(o["est_pct"], 2), "up_pct": round(o["up_pct"]),
            "low": round(close * (1 + o["low_pct"] / 100), 2), "high": round(close * (1 + o["high_pct"] / 100), 2),
            "low_pct": round(o["low_pct"], 1), "high_pct": round(o["high_pct"], 1),
            "reasons": [{"label": texts[g], "pct": round(effects[g] * sigma * 100, 1)} for g in top if abs(effects[g] * sigma) >= 0.0005],
            "trusted": bool(m.get("passed")),
        })
    return out


def _texts(s: Series, i: int, x: list[float | None]) -> dict[str, str]:
    """每一組資料用一句話說現在的狀況。"""
    v = dict(zip((k for k, _ in FEATURES), x))
    past = lambda n: (s.total[i] / s.total[i - n] - 1) * 100
    many = lambda pct, up, down: f"{up if pct >= 0 else down} {abs(pct):.1f}%"
    net = (v["foreign"] or 0) + (v["trust"] or 0)
    day_move = s.sigma(i, 20) / math.sqrt(20) * 100
    k = s.at_index[i]
    return {
        "平均": "同類股票過去的平均漲跌",
        "走勢": f"最近三個月{many(past(60), '漲', '跌')}，最近一個月{many(past(20), '漲', '跌')}",
        "震盪": f"每天大約漲跌 {day_move:.1f}%，{'震盪比較大' if day_move > 2 else '震盪不大'}",
        "法人": f"外資和投信（大型投資機構）最近一個月{'買的比賣的多' if net >= 0 else '賣的比買的多'}",
        "融資": f"借錢買這檔股票的人最近一個月{'變多' if (v['margin'] or 0) > 0 else '變少'}",
        "營收": f"最近三個月營收比去年{many(v['yoy'] or 0, '多', '少')}",
        "本益比": f"股價是一年獲利的 {s.valuation[i][0]:.0f} 倍" if s.valuation[i] and s.valuation[i][0] else "公司最近一年沒有賺錢",
        "殖利率": f"每 100 元股票一年約發 {v['yield'] or 0:.1f} 元現金",
        "大盤": f"整體股市最近三個月{many((s.index[k] / s.index[k - 60] - 1) * 100, '漲', '跌')}，每天大約漲跌 {math.sqrt(s.index_fast[k]) * 100:.1f}%" if k >= 60 else "整體股市的狀況",
    }


def past_moves(s: Series) -> dict:
    """過去實際漲跌幾 %（含息）。"""
    last = len(s.days) - 1
    out = {str(n): round((s.total[last] / s.total[last - n] - 1) * 100, 1) if last >= n else None for n in (5, 20, 60, 250)}
    changes = [s.total[i] - s.total[i - 1] for i in range(max(1, last - 19), last + 1)]
    out |= {"up_days20": sum(c > 0 for c in changes), "down_days20": sum(c < 0 for c in changes), "vs_market20": None}
    at = {d: k for k, d in enumerate(s.index_days)}
    end = next((i for i in range(last, 19, -1) if s.days[i] in at and s.days[i - 20] in at), None)  # 大盤資料晚到時比到前一天
    if end is not None and end >= last - 5:
        a, b = at[s.days[end - 20]], at[s.days[end]]
        out["vs_market20"] = round((s.total[end] / s.total[end - 20] - s.index[b] / s.index[a]) * 100, 1)
    out["worst_drop_pct"] = worst_drop(s.total, s.days)["pct"] if s.days else None
    return out


def worst_drop(values: list[float], days: list[str]) -> dict:
    """從最高點到之後最低點，最多跌過幾 %。"""
    peak, worst = 0, (0.0, 0, 0)
    for i, v in enumerate(values):
        if v > values[peak]:
            peak = i
        worst = max(worst, (1 - v / values[peak], peak, i))
    return {"pct": round(worst[0] * 100, 1), "from": days[worst[1]], "to": days[worst[2]]}
