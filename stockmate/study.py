"""用多檔股票的 10 年歷史檢驗判斷規則與未來區間，結果寫進 study.json。程式每週會自動重做一次；改了 analysis.py 的規則就要手動重跑：

    python -m stockmate.study
"""

from __future__ import annotations

import json
import math
import statistics
from collections import defaultdict
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from stockmate.analysis import AVOID, ENTER, WAIT, Series, market_trend, summarize_outcomes
from stockmate.market import INDEX
from stockmate.sources import fetch_history

CODES = """0050 0056 2330 2317 2454 2308 2382 2412 2881 2882 2891 2886 2884 2885 2890 2892 5880 2801 1301 1303 1326 6505
2002 1216 2207 2303 3711 2357 2395 3008 3045 4904 2912 1101 1102 2105 2603 2609 2615 2618 2610 2409 3481 2344 2408 2337
3037 2327 2379 3034 9910 9904 1402 1605 2353 2356 2324 2301 2474 4938""".split()
SYMBOLS = [f"{c}.TW" for c in CODES] + [f"{c}.TWO" for c in "5483 6488 8069 3105".split()]
RESULT = Path(__file__).with_name("study.json")
HORIZON = 20


def history(symbol: str) -> tuple:
    try:
        return fetch_history(symbol)
    except (OSError, ValueError) as exc:  # 可能已下市或暫時抓不到
        print(f"略過 {symbol}：{exc}", file=sys.stderr)
        return [], {}


def main(path: Path = RESULT) -> None:
    market = market_trend(fetch_history(INDEX)[0])
    with ThreadPoolExecutor(4) as pool:
        histories = list(pool.map(history, SYMBOLS))
    series = [Series(symbol, bars, dividends, market) for symbol, (bars, dividends) in zip(SYMBOLS, histories) if bars]
    if len(series) < 50:
        raise RuntimeError(f"只抓到 {len(series)} 檔，太少，保留上次的結果")
    outcomes = [o for s in series for o in s.outcomes(HORIZON)]
    summary = summarize_outcomes(outcomes)

    # 同一天的股票會一起漲跌，所以和「同一天其他股票」比，再以不重疊的 20 日區塊算 t 值
    by_day: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for day, verdict, ret in outcomes:
        by_day[day][verdict].append(ret)
    for verdict in (ENTER, WAIT, AVOID):
        excess = [statistics.fmean(g[verdict]) - statistics.fmean(r for rs in g.values() for r in rs)
                  for _, g in sorted(by_day.items()) if verdict in g]
        blocks = [statistics.fmean(excess[i : i + HORIZON]) for i in range(0, len(excess), HORIZON)]
        summary[verdict] |= {"excess_pct": round(statistics.fmean(blocks), 2),
                             "t": round(statistics.fmean(blocks) / (statistics.stdev(blocks) / math.sqrt(len(blocks))), 1)}

    tests = [b for s in series if (b := s.backtest())]
    hits = {h: [miss for s in series for miss in s.calibrate(h)[1]] for h in (5, 20, 60)}
    result = {
        "from": min(d for d in by_day), "to": max(s.bars[-1][0] for s in series), "stocks": len(series), "outcomes": summary,
        "forecast_hit_pct": {h: round((1 - statistics.fmean(m)) * 100, 1) for h, m in hits.items()},
        "beat_hold": sum(b["rule"]["return_pct"] > b["hold"]["return_pct"] for b in tests),
        "rule_drawdown_pct": round(statistics.median(b["rule"]["drawdown_pct"] for b in tests)),
        "hold_drawdown_pct": round(statistics.median(b["hold"]["drawdown_pct"] for b in tests)),
    }
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    temp = path.with_suffix(".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)  # 中途關掉也不會留下寫到一半的檔案
    print(text)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
