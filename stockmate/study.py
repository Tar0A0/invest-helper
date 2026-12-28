"""10 年檢驗：訓練漲跌幅模型、檢查買賣規則，並用買賣引擎回推示範帳戶。結果寫進 study.json。

    python -X utf8 -m stockmate.study [資料夾]      不給資料夾：讀 data/research.db，寫 stockmate/study.json；
                                                    給資料夾：先補上新資料，再寫進那個資料夾

以下作法在看結果以前就寫定：
- 每年的股票名單是前一年 12 月成交最多的 60 檔（含後來下市的）。只用股票在名單裡的那幾年，不挑事後的贏家。
- 收盤後決定，隔天開盤成交，費用與稅都算。下市的股票算到最後一個交易日。
- 漲跌模型：每年只用「當年以前就知道結果」的資料訓練，2019 年起計分，每 5 個交易日取樣一次。
  壓縮強度 = 80 × 天數 ÷ 訓練天數：假設單一資料和未來漲跌的相關約 0.05，而且股票大多一起漲跌，獨立的樣本很少。
  通過 = 平均差距比「猜 0%」和「猜過去平均」都小，而且方向猜對率高於「一律猜漲」，t ≥ 2。
- 規則：六個條件各看「符合的股票」比「同一天全部股票」之後 20 天多賺多少，2017 到 2021 年多賺而且 t ≥ 1 才留下（都沒有就只留走勢）。
  通過 = 2022 年起「進場」的股票平均贏過同一天全部股票（t ≥ 2，排除運氣），而且只照規則買股票的帳戶扣掉費用後
  總報酬贏過只買 0050。原本還允許「賺得比較少但跌得更少」也算通過；看到任何最後數字以前就改嚴，
  因為賺 15% 對上 0050 的 178% 不該推薦給新手。
  留下哪幾個條件、有沒有通過，只決定一次（rules.USED、PASSED、DECIDED），每週重做只更新數字，不會翻來翻去。
- 2026-12-27 的決定（看到結果以後才加嚴）：六個條件都沒達到 t ≥ 1，只留走勢。2022 年起照上面的標準是通過（t = 2.8，賺 205%，
  0050 賺 178%），但仍當作沒通過，因為換個算法就不成立：拿掉賺最多的 1 檔剩 154%；最多買 5、7、15 檔時賺 122%、163%、175%；
  從 2022-07、2023-01、2023-07 開始都輸；2017 到 2021 年賺 100%，0050 賺 138%。
- 例外：漲跌模型在第一次試算後改過結構（誤差分布改用當時的全部訓練資料、平常的漲跌不隨波動放大、0050 的誤差
  分開算），原因是 2019 年只靠 2018 一年的誤差會整批偏低。之後 0050 的「8 成範圍」實際只中 7 成，又加上一條先寫定的
  作法：範圍照以前的命中率放寬或收窄（目標落空 20%、每次修正 0.05，都沿用舊版），個股和 0050 都更接近 8 成才採用。
- 2026-12-28 修正 ETF 的範圍（60 天只中 72%，下限還比 20 天的高）：0050 只有一檔，60 天的結果有 12 筆互相重疊，同一次漲跌
  被當成 12 次新證據，範圍忽寬忽窄。改成每次修正的幅度除以重疊筆數，並照真正獨立的段數放寬（few）。看修正後的結果以前先寫定：
  20 和 60 天都更接近 8 成、5 天仍在 77% 到 83%、區間分數（Winkler）沒有變差 5% 以上才採用。結果 5、20、60 天命中
  80.1%、78.9%、80.5%（原本 80.1%、78.6%、72.3%）；2023 年以後的 60 天是 76%，仍偏低。個股一天有 60 檔可平均，原本就接近 8 成，不改。
- 自動找到的事（rules.Series.finds，2026-12-28 看結果以前寫定）：成交量變大、一年新高、一年新低、大機構連續買、連續賣，共 5 種。
  門檻就是畫面上用的，不為了成績調整。每年的 60 檔、每個交易日都看；當天收盤後（法人是晚上）知道，隔天開盤買，5、20、60 個
  交易日後收盤賣，和同一天買「沒有發生這件事」的其他股票的平均比。兩邊都不扣費用，因為要看的是差別。
  真的有差別 = 20 個交易日後，2017 到 2021 年和 2022 年以後兩段都同方向，而且兩段都 |t| ≥ 2、都至少有 30 天發生過。5 和 60 天只列出來，不拿來下結論。
  看結果以前照 Antigravity 的審查改了兩處：比較對象不含發生這件事的股票自己；事件不是天天有，t 值照真正相隔的交易日算。
  注意與處置股票沒有 10 年的名單，不檢驗。不論結果好壞都照樣顯示，也不會因此改變示範帳戶的買賣。
  2026-12-28 的結果：5 種都沒通過（FOUND_REAL 是空的）。最接近的是一年新高：平均多 2.1%，兩段的 t 是 1.97 和 2.10，
  差一點點；拿掉貢獻最多的 3 檔就剩 1.3%。第一次跑時程式拿四捨五入的 t（1.98 變 2.0）去比，誤判成通過，改成用原始的 t 比。
  和規則一樣只決定一次，每週重做只更新數字，不會在門檻邊緣翻來翻去。
- t 值以日期為單位（同一天的股票一起漲跌，只算一筆），重疊的期間用 Newey-West 修正，範圍取天數的兩倍。
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import date
from itertools import groupby
from pathlib import Path

from stockmate import engine, research
from stockmate.forecast import HORIZONS, MISS, features, outlook, quantile, standardise, worst_drop
from stockmate.market import INDEX
from stockmate.rules import AVOID, CONDITIONS, COST_PCT, DECIDED, ENTER, PASSED, USED, Series
from stockmate.store import Store

DATA = Path(__file__).resolve().parent.parent / "data"
RESULT = Path(__file__).with_name("study.json")
STEP, TOP = 5, 60
TEST_YEAR, VERIFY = 2019, "2022-01-01"
LEARNING_RATE = 0.05
FOUND_REAL: tuple[str, ...] = ()  # 自動找到的事，哪幾種通過檢驗。2026-12-28 決定


# ------------------------------------------------------------ 統計


def clustered(by_day: dict[str, list[float]], h: int, calendar: list[str] | None = None) -> tuple[float, float]:
    """（每天平均值的平均, t 值）。每 STEP 天取樣一次；不是固定間隔的，要給 calendar（全部交易日），才知道兩筆真正隔幾天。"""
    x = [statistics.fmean(v) for _, v in sorted(by_day.items())]
    if len(x) < 10:
        return (statistics.fmean(x) if x else 0.0), 0.0
    mean, n, lags = statistics.fmean(x), len(x), 2 * h // (1 if calendar else STEP)
    d = [v - mean for v in x]
    if calendar:
        gaps = dict(zip(sorted(by_day), d))
        d = [gaps.get(day, 0.0) for day in calendar]
    var = math.sumprod(d, d) + 2 * sum((1 - k / (lags + 1)) * math.sumprod(d[k:], d[:-k]) for k in range(1, min(lags, len(d) - 1) + 1))
    return mean, mean / math.sqrt(var) * n if var > 1e-12 else 0.0


def quantiles(values: list[float], n: int = 100) -> list[float]:
    ordered = sorted(values)
    return [quantile(ordered, q / n) for q in range(n + 1)]


def solve(a: list[list[float]], b: list[float]) -> list[float]:
    """解線性方程組（高斯消去）。"""
    m = [row + [v] for row, v in zip(a, b)]
    n = len(m)
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(i + 1, n):
            f = m[r][i] / m[i][i]
            m[r] = [x - f * y for x, y in zip(m[r], m[i])]
    out = [0.0] * n
    for i in reversed(range(n)):
        out[i] = (m[i][n] - sum(m[i][k] * out[k] for k in range(i + 1, n))) / m[i][i]
    return out


# ------------------------------------------------------------ 漲跌模型


def delisted(s: Series, end: str) -> bool:
    """超過 20 天沒有股價才算下市，暫停交易幾天的不算。"""
    return (date.fromisoformat(end) - date.fromisoformat(s.days[-1])).days > 20


def outcome(s: Series, i: int, h: int, end: str) -> int | None:
    """h 天後的位置；已下市就用最後一個交易日，還沒到期是 None。"""
    if i + h < len(s.days):
        return i + h
    last = len(s.days) - 1
    return last if i < last and delisted(s, end) else None


def samples(s: Series, sampled: set[str], universe: dict[int, set[str]], end: str) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {h: [] for h in HORIZONS}
    for i, day in enumerate(s.days):
        if i < 60 or day not in sampled or s.symbol not in universe.get(int(day[:4]), ()):
            continue
        x = features(s, i)
        for h in HORIZONS:
            j = outcome(s, i, h, end)
            if j is not None:
                move = s.total[j] / s.total[i]
                out[h].append({"day": day, "symbol": s.symbol, "x": x, "sigma": s.sigma(i, h), "actual": (move - 1) * 100,
                               "move": math.log(move), "known": s.days[j]})
    return out


def drift(rows: list[dict]) -> float:
    """平常的漲跌（對數）。用波動加權：震盪大的時候雜訊多，參考價值比較低。"""
    weight = [r["sigma"] ** -2 for r in rows]
    return math.sumprod(weight, [r["move"] for r in rows]) / sum(weight)


def fit(rows: list[dict], h: int) -> dict:
    """嶺迴歸：係數往 0 壓縮，訓練資料越少壓得越多。"""
    mean, sd = [], []
    for column in zip(*(r["x"] for r in rows)):
        known = [v for v in column if v is not None]
        mean.append(statistics.fmean(known) if known else 0.0)
        spread = math.sqrt(sum((v - mean[-1]) ** 2 for v in known) / max(len(known), 1))
        sd.append(spread if spread > 1e-9 else 1.0)  # 全部一樣的資料沒有參考價值，不能拿來當除數
    base = drift(rows)
    y = [max(-4.0, min(4.0, (r["move"] - base) / r["sigma"])) for r in rows]
    design = [[1.0] * len(rows)] + [list(c) for c in zip(*(standardise(r["x"], mean, sd) for r in rows))]
    gram = [[math.sumprod(a, b) for b in design] for a in design]
    penalty = 80 * h / (len({r["day"] for r in rows}) * STEP) * len(rows)
    for k in range(1, len(design)):
        gram[k][k] += penalty
    return {"mean": mean, "sd": sd, "coef": solve(gram, [math.sumprod(c, y) for c in design])[1:], "intercept": base}


def train(rows: list[dict], funds: list[dict], h: int) -> dict:
    """係數只用個股訓練；平常的漲跌和誤差的分布分成個股與 ETF（0050）兩組，因為一籃子股票比單一股票平穩。"""
    model = fit(rows, h)

    def group(part: list[dict]) -> dict:
        base = drift(part)
        return {"intercept": base, "resid": quantiles([(r["move"] - base) / r["sigma"] - math.sumprod(model["coef"], standardise(r["x"], model["mean"], model["sd"]))
                                                       for r in part])}

    periods = len({r["day"] for r in funds}) * STEP / h  # 每 STEP 天取樣一次，扣掉重疊後真正獨立的段數
    return model | group(rows) | {"etf": group(funds) | {"periods": periods}}


def few(outside: float, periods: float) -> float:
    """樣本少的時候，看過的最大漲跌通常不夠大，範圍要放寬（conformal prediction 的有限樣本修正）。"""
    return max(0.02, outside - (2 - outside) / periods)


def follow(rows: list[dict], models: dict[int, dict], overlap: float = 1) -> tuple[list[dict], float]:
    """一天一天估計，等結果出來再修正範圍：太常落在外面就放寬，太少就收窄。每一步只用那天已經知道的結果。

    overlap：前後幾筆結果互相重疊。只有一檔時，重疊的幾筆其實是同一次漲跌，每筆只能修正幾分之一。
    回傳（每筆估計, 目前該留在範圍外的比例）。
    """
    out: list[dict] = []
    waiting: list[tuple[str, float]] = []  # （哪天知道結果, 落在範圍外的比例）；同一天的股票一起漲跌，只算一次
    outside = MISS

    def learn(today: str) -> None:
        nonlocal outside
        while waiting and waiting[0][0] <= today:
            outside = min(0.4, max(0.02, outside + LEARNING_RATE / overlap * (MISS - waiting.pop(0)[1])))

    for day, group in groupby(sorted(rows, key=lambda r: r["day"]), key=lambda r: r["day"]):
        if model := models.get(int(day[:4])):
            learn(day)
            left_out = few(outside, model["periods"]) if "periods" in model else outside
            guesses = [r | outlook(r["x"], r["sigma"], model | {"outside": left_out}) | {"average": model["average"]} for r in group]
            waiting.append((max(g["known"] for g in guesses), sum(not inside(g) for g in guesses) / len(guesses)))
            out += guesses
    learn("9999")
    return out, outside


def walk_forward(rows: list[dict], funds: list[dict], h: int) -> tuple[tuple[list[dict], float], tuple[list[dict], float]]:
    """每年用以前就知道結果的資料訓練，估計當年。回傳個股和 0050 各自的（每筆估計, 範圍外的比例）。"""
    stocks, etf = {}, {}
    for year in range(TEST_YEAR, int(max(r["day"] for r in rows)[:4]) + 1):
        past, past_funds = ([r for r in part if r["known"] < f"{year}-01-01"] for part in (rows, funds))
        model, average = train(past, past_funds, h), lambda part: {"average": statistics.fmean(r["actual"] for r in part)}
        stocks[year], etf[year] = model | average(past), model | model["etf"] | average(past_funds)
    return follow(rows, stocks), follow(funds, etf, h / STEP)


def inside(p: dict) -> bool:
    return p["low_pct"] <= p["actual"] <= p["high_pct"]


def score(predicted: list[dict], h: int) -> dict:
    n = len(predicted)
    share = lambda test: sum(map(test, predicted)) / n * 100
    error = lambda guess: statistics.fmean(abs(p["actual"] - guess(p)) for p in predicted)
    right = lambda p: (p["est_pct"] > 0) == (p["actual"] > 0)
    better = defaultdict(list)
    for p in predicted:
        better[p["day"]].append(right(p) - (p["actual"] > 0))
    out = {"from": predicted[0]["day"], "to": predicted[-1]["day"], "n": n, "direction_pct": share(right), "always_up_pct": share(lambda p: p["actual"] > 0),
           "mae_pct": error(lambda p: p["est_pct"]), "zero_mae_pct": error(lambda p: 0.0), "mean_mae_pct": error(lambda p: p["average"]),
           "hit_pct": share(inside), "t": clustered(better, h)[1]}
    out["passed"] = out["mae_pct"] < min(out["zero_mae_pct"], out["mean_mae_pct"]) and out["direction_pct"] > out["always_up_pct"] and out["t"] >= 2
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in out.items()}


# ------------------------------------------------------------ 買賣規則


def rule_rows(s: Series, sampled: set[str], universe: dict[int, set[str]], end: str) -> list[dict]:
    """每個取樣日的判斷，和隔天開盤買進、20 天後收盤賣出的報酬 %（已扣費用與稅）。"""
    out = []
    for i, day in enumerate(s.days):
        if day not in sampled or s.symbol not in universe.get(int(day[:4]), ()) or not (verdict := s.verdict(i)):
            continue
        j = outcome(s, i, 20, end)
        if j is not None and j > i + 1:
            gain = s.total[j] / s.total[i + 1] * s.close[i + 1] / s.bars[i + 1][1]
            out.append({"day": day, "known": s.days[j], "verdict": verdict, "ret": (gain - 1) * 100 - COST_PCT} | {k: s.condition(k, i) for k in CONDITIONS})
    return out


def excess(rows: list[dict], chosen, among=lambda r: True) -> tuple[float, float]:
    """符合條件的股票，比同一天全部股票多賺幾 %（平均, t 值）。"""
    days: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))
    for r in rows:
        if among(r):
            days[r["day"]][0].append(r["ret"])
            if chosen(r):
                days[r["day"]][1].append(r["ret"])
    return clustered({d: [statistics.fmean(some) - statistics.fmean(every)] for d, (every, some) in days.items() if some}, 20)


def rule_period(rows: list[dict]) -> dict:
    out: dict = {"from": min(r["day"] for r in rows), "to": max(r["day"] for r in rows)}
    for key, picked in (("enter", [r for r in rows if r["verdict"] == ENTER]), ("avoid", [r for r in rows if r["verdict"] == AVOID]), ("all", rows)):
        out[key] = {"stock_days": len(picked)}  # 一檔股票一天算一筆
        if picked:
            out[key] |= {"mean_pct": round(statistics.fmean(r["ret"] for r in picked), 2), "up_pct": round(sum(r["ret"] > 0 for r in picked) / len(picked) * 100)}
        if key != "all":
            mean, t = excess(rows, lambda r: r["verdict"] == key)
            out[key] |= {"excess_pct": round(mean, 2), "t": round(t, 1)}
    return out


# ------------------------------------------------------------ 自動找到的事，之後怎麼了


def find_rows(s: Series, universe: dict[int, set[str]], end: str) -> dict[int, list[dict]]:
    """每個交易日發生了哪些事，和隔天開盤買進、h 天後收盤賣出的漲跌 %。"""
    out: dict[int, list[dict]] = {h: [] for h in HORIZONS}
    for i, day in enumerate(s.days[:-1]):
        if s.symbol not in universe.get(int(day[:4]), ()):
            continue
        found, first = set(s.finds(i)), s.total[i + 1] * s.bars[i + 1][1] / s.close[i + 1]
        for h in HORIZONS:
            j = outcome(s, i, h, end)
            if j is not None and j > i + 1:
                out[h].append({"day": day, "known": s.days[j], "finds": found, "ret": (s.total[j] / first - 1) * 100})
    return out


def aftermath(rows: list[dict], key: str, h: int, calendar: list[str]) -> dict:
    """發生這件事的股票，和同一天沒有發生的股票比。一天算一筆，不讓很多檔同時發生的日子占太多。"""
    days = defaultdict(list)
    for r in rows:
        days[r["day"]].append(r)
    pairs, times = {}, 0
    for day, every in days.items():
        some, others = ([r["ret"] for r in every if (key in r["finds"]) == found] for found in (True, False))
        if some and others:
            times += len(some)
            pairs[day] = [f(v) for v in (some, others) for f in (statistics.fmean, lambda v: sum(x > 0 for x in v) / len(v) * 100)]
    if not pairs:
        return {"times": 0, "days": 0, "mean_pct": None, "up_pct": None, "other_pct": None, "other_up_pct": None, "excess_pct": None, "t": 0.0}
    mean, up, other, other_up = (statistics.fmean(c) for c in zip(*pairs.values()))
    gap, t = clustered({d: [p[0] - p[2]] for d, p in pairs.items()}, h, calendar)
    return {"times": times, "days": len(pairs), "mean_pct": round(mean, 2), "up_pct": round(up), "other_pct": round(other, 2), "other_up_pct": round(other_up), "excess_pct": round(gap, 2), "t": t}  # t 要拿來比門檻，存檔前才四捨五入


def really(design: dict, verify: dict) -> bool:
    return min(design["days"], verify["days"]) >= 30 and min(abs(design["t"]), abs(verify["t"])) >= 2 and (design["t"] > 0) == (verify["t"] > 0)


def find_study(rows: dict[int, list[dict]], calendar: list[str]) -> dict[str, dict]:
    out = {}
    for key in ("volume", "high", "low", "buying", "selling"):
        spans = {str(h): {"all": aftermath(r, key, h, calendar), "design": aftermath([x for x in r if x["known"] < VERIFY], key, h, calendar), "verify": aftermath([x for x in r if x["day"] >= VERIFY], key, h, calendar)}
                 for h, r in rows.items()}
        if (now := really(spans["20"]["design"], spans["20"]["verify"])) != (key in FOUND_REAL):
            print(f"注意：照這次的數字，{key} {'有' if now else '沒有'}差別，和 study.FOUND_REAL 不一樣", file=sys.stderr)
        out[key] = {h: {span: x | {"t": round(x["t"], 2)} for span, x in one.items()} for h, one in spans.items()} | {"real": key in FOUND_REAL}
    return out


# ------------------------------------------------------------ 回推帳戶


def replay(series: dict[str, Series], universe: dict[int, set[str]], start: str, end: str, **plan) -> dict:
    """一天一天跑：昨天收盤後決定的單在今天開盤成交，收盤後再決定明天的單。和示範帳戶用同一套程式。"""
    calendar = [d for d in series[INDEX].days if start <= d <= end]
    at = {symbol: {d: i for i, d in enumerate(s.days)} for symbol, s in series.items()}
    state, trades, orders, curve = engine.state([]), [], [], []
    prices: dict[str, float] = {}
    paid: list[tuple] = []

    def trade(order: dict, price: float, day: str, events: list[tuple] = ()) -> None:
        if t := engine.settle(state, order, price, day, events):
            engine.apply_trade(state, t)
            trades.append(t)

    for day in calendar:
        for symbol in list(state["positions"]):
            i = at[symbol].get(day)
            if i is not None and series[symbol].cash[i]:
                paid.append((day, symbol, "cash", series[symbol].cash[i]))
                engine.apply_event(state, paid[-1])
        for order in orders:
            s = series[order["symbol"]]
            i = at[s.symbol].get(day)
            if i is not None and (price := engine.fill(order, s.bars[i])):
                trade(order, price, day, [(day, s.symbol, "cash", s.cash[i])] if s.cash[i] else [])
        candidates = []
        for symbol in (universe.get(int(day[:4]), set()) if plan["rules_passed"] else set()) | set(state["positions"]) | {engine.ETF}:
            s, i = series.get(symbol), at.get(symbol, {}).get(day)
            if s is None:
                continue
            if i is None:
                if s.days[-1] < day and symbol in state["positions"] and delisted(s, end):  # 下市：用最後的價格結清
                    trade({"symbol": symbol, "side": "sell", "shares": state["positions"][symbol]["shares"], "reason": "股票下市，用最後成交價結清"}, s.close[-1], day)
                continue
            prices[symbol] = s.close[i]
            if symbol != engine.ETF and (verdict := s.verdict(i)):
                candidates.append({"symbol": symbol, "verdict": verdict, "turnover": s.turnover[i]}
                                  | ({"stop": s.stop_price(i), "max_position_pct": s.max_position_pct(i)} if verdict == ENTER else {}))
        candidates.sort(key=lambda c: (-c["turnover"], c["symbol"]))  # 條件都符合的，先選成交最多的
        orders = engine.demo_orders(state, day, prices, candidates=candidates, **plan)
        curve.append((day, engine.total(state, prices)))
    values = [engine.START_CASH] + [v for _, v in curve]
    return {"return_pct": round((values[-1] / values[0] - 1) * 100, 1), "drawdown_pct": worst_drop(values, [start, *calendar])["pct"],
            "trades": trades, "events": paid, "curve": curve, "state": state}


ETF_ONLY = {"plan_share": 100, "rules_passed": False, "etf_months": 1}  # 第一天全部買 0050，股利也再買進
RULES_ONLY = {"plan_share": 100, "rules_passed": True, "stocks_max_pct": 100, "max_stocks": 10}


def rules_pass(t: float, rules: dict, etf: dict) -> bool:
    return t >= 2 and rules["return_pct"] > max(etf["return_pct"], 0)


# ------------------------------------------------------------ 主程式


def study(series: dict[str, Series], universe: dict[int, set[str]]) -> dict:
    index, etf = series[INDEX], series[engine.ETF]
    end, sampled = index.days[-1], set(index.days[::STEP])
    start = f"{min(universe)}-01-01"
    picked = [s for symbol, s in series.items() if any(symbol in u for u in universe.values())]

    model, tests = {}, {}
    by_stock = [samples(s, sampled, universe, end) for s in picked]
    funds = samples(etf, sampled, dict.fromkeys(universe, {engine.ETF}), end)
    short = lambda values: [float(f"{v:.6g}") for v in values]
    for h in HORIZONS:
        rows = sorted((r for one in by_stock for r in one[h]), key=lambda r: (r["day"], r["symbol"]))
        (stocks, outside), (fund, fund_outside) = walk_forward(rows, funds[h], h)
        stock_score, etf_score = score(stocks, h), score(fund, h)
        final = train(rows, funds[h], h)
        tests[str(h)] = stock_score | {"etf": etf_score}
        model[str(h)] = {k: short(final[k]) for k in ("mean", "sd", "coef", "resid")} | {
            "intercept": final["intercept"], "passed": stock_score["passed"], "outside": outside,
            "etf": {"outside": few(fund_outside, final["etf"]["periods"]), "intercept": final["etf"]["intercept"], "resid": short(final["etf"]["resid"]), "passed": etf_score["passed"]}}

    rows = [r for s in picked for r in rule_rows(s, sampled, universe, end)]
    design, verify = [r for r in rows if r["known"] < VERIFY], [r for r in rows if r["day"] >= VERIFY]
    conditions = []
    for key, title in CONDITIONS.items():
        (a, ta), (b, tb) = (excess(part, lambda r: r[key], lambda r: r[key] is not None) for part in (design, verify))
        conditions.append({"key": key, "title": title, "design_excess_pct": round(a, 2), "design_t": round(ta, 1),
                           "verify_excess_pct": round(b, 2), "verify_t": round(tb, 1), "used": key in USED})
    keep = tuple(c["key"] for c in conditions if c["design_excess_pct"] > 0 and c["design_t"] >= 1) or ("trend",)
    if keep != USED:
        print(f"注意：照 2017 到 2021 年的結果應該留下 {keep}，但 rules.USED 是 {USED}", file=sys.stderr)
    before, after = rule_period(design), rule_period(verify)
    rules_new, etf_new = (replay(series, universe, VERIFY, end, **plan) for plan in (RULES_ONLY, ETF_ONLY))
    if (now := rules_pass(after["enter"]["t"], rules_new, etf_new)) != PASSED:
        print(f"注意：照這次的數字，規則{'通過' if now else '沒通過'}，但 rules.PASSED 是 {PASSED}（{DECIDED or '還沒'}決定）", file=sys.stderr)

    demo, only, rules = (replay(series, universe, start, end, **plan) for plan in ({"plan_share": 100, "rules_passed": PASSED}, ETF_ONLY, RULES_ONLY))
    gain = lambda v: round((v / engine.START_CASH - 1) * 100, 1)
    curve = [[a[0], gain(a[1]), gain(b[1]), gain(c[1])] for a, b, c in zip(demo["curve"], only["curve"], rules["curve"])]
    brief = lambda r: {"return_pct": r["return_pct"], "drawdown_pct": r["drawdown_pct"], "trades": len(r["trades"])}
    found = [find_rows(s, universe, end) for s in picked]
    first = bisect_left(etf.days, start)
    drop = worst_drop(etf.total[first:], etf.days[first:])
    span = (date.fromisoformat(etf.days[-1]) - date.fromisoformat(etf.days[first])).days / 365.25
    return {
        "to": end, "from": curve[0][0], "stocks": len(picked), "delisted": sum(delisted(s, end) for s in picked),
        "model": model, "forecast_test": tests, "finds": find_study({h: [r for one in found for r in one[h]] for h in HORIZONS}, index.days),
        "rules": {"conditions": conditions, "design": before, "verify": after | {"rules": brief(rules_new), "etf": brief(etf_new)}, "passed": PASSED, "decided": DECIDED},
        "replay": {"from": curve[0][0], "to": end, "stocks_used": PASSED, "demo": brief(demo), "etf": brief(only), "rules": brief(rules),
                   "curve": curve[:: math.ceil(len(curve) / 199)] + ([curve[-1]] if (len(curve) - 1) % math.ceil(len(curve) / 199) else [])},
        "etf": {"worst_drop_pct": drop["pct"], "worst_from": drop["from"], "worst_to": drop["to"], "years": round(span),
                "avg_year_pct": round(((etf.total[-1] / etf.total[first]) ** (1 / span) - 1) * 100, 1)},
    }


def load(store: Store) -> tuple[dict[str, Series], dict[int, set[str]]]:
    universe: dict[int, set[str]] = defaultdict(set)
    for r in store.rows("SELECT year, symbol FROM universe"):
        universe[r["year"]].add(r["symbol"])
    symbols = {INDEX, engine.ETF}.union(*universe.values())
    series = {symbol: Series(store.inputs(symbol)) for symbol in sorted(symbols)}
    return {symbol: s for symbol, s in series.items() if s.days}, dict(universe)


def main(data: Path | None = None) -> None:
    source = (data or DATA) / "research.db"
    if not source.exists():
        sys.exit(f"找不到 {source}，請先執行 python -X utf8 -m stockmate.research 下載 10 年資料")
    if data:  # 程式每週自動重做：先補上新的交易日
        try:
            research.main(data)
        except (OSError, RuntimeError, ValueError, SystemExit) as e:
            print(f"沒有補到新資料，先用上次的：{e}", file=sys.stderr)
    series, universe = load(Store(source))
    if INDEX not in series or engine.ETF not in series or len(series) < 50:
        sys.exit(f"{source} 的資料還不完整（只有 {len(series)} 檔），保留上次的結果")
    result = json.dumps(study(series, universe), ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    path = data / "study.json" if data else RESULT
    temp = path.with_suffix(".tmp")
    temp.write_text(result, encoding="utf-8")
    temp.replace(path)  # 中途關掉也不會留下寫到一半的檔案


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:2]))
