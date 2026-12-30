"""漲跌百分比：過去漲跌了多少，以及一週、一個月、三個月後估計漲跌多少（純計算）。

估計 = 平常的漲跌（intercept）＋ 每項資料的影響（係數 × 標準化後的資料 × 那檔股票平常的震盪幅度）。
所有漲跌都含息；用震盪幅度縮放，大型股、小型股和 ETF 才能共用一個模型。係數由 study.py 訓練，存在 study.json。
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_left

from stockmate.market import INDEX, is_etf
from stockmate.rules import Series

HORIZONS = (5, 20, 60)
MISS = 0.2  # 目標：8 成落在範圍裡
SURE = 60  # 把握程度：測試時 100 次至少要對幾次才猜方向
MIN_DAYS = 60  # 上市太短，連平常的震盪幅度都估不準
# 加權指數 1997-07-02 到 2026-12-30 的 after_drops，用 Yahoo 的 ^TWII 算，不含股利。股伴只存 10 年股價，看不到 2000 和 2008 年，所以寫成固定數字
INDEX_DROPS = {
    "from": "1997",
    "drops": {"10": {"60": {"times": 20, "up": 12, "median_pct": 1.5, "worst_pct": -11.6, "deeper_pct": -22.5}, "250": {"times": 18, "up": 9, "median_pct": -0.1, "worst_pct": -49.0, "deeper_pct": -50.0}},
              "20": {"60": {"times": 11, "up": 5, "median_pct": -0.4, "worst_pct": -18.3, "deeper_pct": -20.0}, "250": {"times": 11, "up": 6, "median_pct": 5.9, "worst_pct": -43.0, "deeper_pct": -47.6}}},
    "any": {"60": {"up_pct": 61, "median_pct": 2.4}, "250": {"up_pct": 67, "median_pct": 8.9}},
}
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


def worst_year(s: Series, h: int) -> tuple[str, int] | None:
    """每天都猜漲時，哪一年對得最少（年, 100 次對幾次）。只看至少 200 個交易日已經知道結果的年份。"""
    years: dict[str, list[bool]] = {}
    for i in range(len(s.days) - h):
        years.setdefault(s.days[i][:4], []).append(s.total[i + h] > s.total[i])
    return min(((year, round(sum(up) / len(up) * 100)) for year, up in years.items() if len(up) >= 200), key=lambda x: x[1], default=None)


def confidence(s: Series, estimates: list[dict], tests: dict[str, dict]) -> list[dict]:
    """把握程度，只給 0050 用。看的是每個期間測試時的成績，不是今天算出來的上漲機會：

    2019 年以後的 0050 只用股價重算過，一個月的上漲機會估得越高反而越不準（60 到 65% 時真的漲 68%，65 到 70% 時只有 42%）。
    猜漲的條件：測試時至少對 SURE 次、不輸給每次都猜漲、這次的估計也是漲。測試裡一個月和三個月從來沒有猜過跌，所以不猜跌。
    """
    out = []
    for e in estimates:
        t = tests[str(e["days"])]
        worst = worst_year(s, e["days"])
        out.append({"days": e["days"], "guess": t["direction_pct"] >= max(SURE, t["always_up_pct"]) and e["est_pct"] > 0,
                    "right_pct": t["direction_pct"], "always_up_pct": t["always_up_pct"], "worst": worst and {"year": worst[0], "pct": worst[1]}})
    return out


def after_drops(s: Series) -> dict:
    """比最近一年（250 個交易日）的最高點跌 10%、20% 以後，隔天收盤買進，60 和 250 個交易日後怎麼了。

    同一次大跌只算一次，創一年新高以後才重新算；還沒到期的不算。any 是任何一天買的結果，沒有它就看不出跌了再買有沒有比較好。
    """
    t, n = s.total, len(s.total)
    tops = [max(t[max(0, i - 249):i + 1]) for i in range(n)]
    out: dict = {"now_pct": round((t[-1] / tops[-1] - 1) * 100, 1) if n else None, "from": s.days[0][:4] if n else None, "drops": {}, "any": {}}
    middle = lambda v: round(statistics.median(v), 1) if v else None
    for h in (60, 250):
        every = [(t[i + h] / t[i] - 1) * 100 for i in range(n - h)]
        out["any"][str(h)] = {"up_pct": round(sum(r > 0 for r in every) / len(every) * 100) if every else None, "median_pct": middle(every)}
    for drop in (10, 20):
        ready, found = True, []
        for i in range(n):
            if t[i] >= tops[i]:
                ready = True
            elif ready and t[i] <= tops[i] * (1 - drop / 100):
                ready = False
                found.append(i + 1)
        out["drops"][str(drop)] = {}
        for h in (60, 250):
            done = [i for i in found if i + h < n]
            gains = [(t[i + h] / t[i] - 1) * 100 for i in done]
            out["drops"][str(drop)][str(h)] = {
                "times": len(done), "up": sum(r > 0 for r in gains), "median_pct": middle(gains), "worst_pct": round(min(gains), 1) if gains else None,
                "deeper_pct": round(min((min(t[i:i + h + 1]) / t[i] - 1) * 100 for i in done), 1) if done else None}  # 買進以後，中間最多再跌多少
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
