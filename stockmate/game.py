"""時光機：用真實的歷史股價玩兩年。這裡只負責抽哪一檔、哪一段；買賣在瀏覽器裡算（static/game.js）。

時段一律隨機抽。公司只從「那一年的前一年成交最多的 60 檔」裡抽，和 10 年檢驗同一份名單，包含後來下市的，不挑事後的贏家。
重做資料：python -X utf8 -m stockmate.game（要先有 data/research.db）
"""

from __future__ import annotations

import json
import random
from bisect import bisect_right
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from stockmate.engine import ETF
from stockmate.market import INDEX

FILE = Path(__file__).with_name("game.json")
BEFORE, TURNS, STEP = 26, 26, 4  # 先看半年走勢，再玩 26 回合，一回合 4 週
LENGTH = BEFORE + TURNS * STEP
BIG_FALL = 15  # 從最高點跌超過幾 % 算大跌，和 static/game.js 的 BIG_FALL 一樣
GONE = {"1704.TW": "榮化", "2311.TW": "日月光", "2448.TW": "晶電", "2456.TW": "奇力新", "2823.TW": "中壽", "2888.TW": "新光金", "3454.TW": "晶睿",
        "3698.TW": "隆達", "4947.TWO": "昂寶-KY", "6238.TWO": "勝麗", "6452.TW": "康友-KY"}  # 現在的公司名單裡已經沒有的


@lru_cache(1)
def load() -> dict[str, Any]:
    return json.loads(FILE.read_text(encoding="utf-8"))


def starts(data: dict[str, Any], symbol: str) -> list[int]:
    """這一檔可以從哪幾週開始看。遊戲開始的那一年要在名單裡；0050 都可以。"""
    s = data["stocks"][symbol]
    return [i for i in range(s["from"], s["from"] + len(s["prices"]) - LENGTH) if symbol == ETF or int(data["weeks"][i + BEFORE][:4]) in s["years"]]


def piece(data: dict[str, Any], symbol: str, start: int) -> list[float]:
    """那一段的股價（含股利），開始玩的那一週當作 100。"""
    s = data["stocks"][symbol]
    prices = s["prices"][start - s["from"]:start - s["from"] + LENGTH + 1]
    return [round(p / prices[BEFORE] * 100, 2) for p in prices]


def deal(kind: Any, rng: Any = random) -> dict[str, Any]:
    if kind not in ("etf", "mystery"):
        raise ValueError("沒有這一關。")
    data = load()
    symbol, start = rng.choice([(ETF, i) for i in starts(data, ETF)] if kind == "etf" else [(s, i) for s in data["stocks"] if s != ETF for i in starts(data, s)])
    return {"kind": kind, "symbol": symbol, "name": data["stocks"][symbol]["name"], "weeks": data["weeks"][start:start + LENGTH + 1],
            "prices": piece(data, symbol, start), "etf": piece(data, ETF, start), "before": BEFORE, "step": STEP, "stats": data["stats"]}


# ------------------------------------------------------------ 產生 game.json


def weekly(days: list[str], total: list[float], weeks: list[str]) -> tuple[int, list[float]]:
    """每週最後一個價格（含股利與分割）。整週沒交易就沿用前一週；最後一個交易日之後不補。"""
    first = next(i for i, w in enumerate(weeks) if w >= days[0])
    last = next((i for i, w in enumerate(weeks) if w >= days[-1]), len(weeks) - 1)
    values = [total[bisect_right(days, w) - 1] for w in weeks[first:last + 1]]
    return first, [float(f"{v / values[0] * 100:.5g}") for v in values]


def measure(data: dict[str, Any]) -> dict[str, float]:
    """把每一個抽得到的時段都算一遍：不扣費用，從頭放到尾。"""
    def share(flags: list[bool]) -> int:
        return round(sum(flags) / len(flags) * 100)
    etf = [piece(data, ETF, i) for i in starts(data, ETF)]
    pairs = [(piece(data, s, i)[-1], piece(data, ETF, i)[-1]) for s in data["stocks"] if s != ETF for i in starts(data, s)]
    return {"etf_rise": share([p[-1] > 100 for p in etf]), "etf_fall": share([any(p[i] < max(p[:i]) * (1 - BIG_FALL / 100) for i in range(BEFORE, len(p))) for p in etf]),
            "beat": share([a > b for a, b in pairs]), "lose": share([a < 100 for a, _ in pairs])}


def build(series: dict[str, Any], universe: dict[int, set[str]], names: dict[str, str]) -> dict[str, Any]:
    weeks = list({date.fromisoformat(d).isocalendar()[:2]: d for d in series[INDEX].days}.values())
    stocks = {}
    for symbol, s in series.items():
        if symbol != INDEX:
            first, prices = weekly(s.days, s.total, weeks)
            stocks[symbol] = {"name": names[symbol], "from": first, "years": sorted(y for y, u in universe.items() if symbol in u), "prices": prices}
    data = {"weeks": weeks, "stocks": stocks}
    return data | {"stats": measure(data)}


def main() -> None:
    from stockmate import sources, study
    from stockmate.store import Store

    series, universe = study.load(Store(study.DATA / "research.db"))
    data = build(series, universe, GONE | {symbol: name for symbol, name, *_ in sources.fetch_companies()})
    FILE.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{len(data['stocks'])} 檔，{data['weeks'][0]} 到 {data['weeks'][-1]}：{data['stats']}")


if __name__ == "__main__":
    main()
