"""買賣判斷（純計算，不碰網路與資料庫）。第 i 天的判斷只用第 i 天收盤前後已經公布的資料。

六個條件在看結果以前就寫定；留下哪幾個（USED）只看 2017 到 2021 年，由 study.py 檢驗。
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from datetime import date
from typing import Any

from stockmate.market import INDEX, is_etf, round_down_to_tick

ENTER, WAIT, AVOID = "enter", "wait", "avoid"
MIN_BARS = 140  # 半年平均價，加上它 20 天前的值
MIN_TURNOVER = 30_000_000
MAX_POSITION_PCT = 10
COST_PCT = 0.6  # 買進手續費、賣出手續費與證交稅
CONDITIONS = {"trend": "長期在上漲", "revenue": "公司生意在成長", "inst": "大機構在買",
              "margin": "借錢買的人沒有變多", "value": "價格不算太貴", "yield": "每年發的現金不少"}
USED = ("trend",)
FINDS = {"volume": 2.5, "year": 250, "days": 5, "share": 0.1, "tie": 1e-9}  # 自動找特別的事：平常成交量的幾倍、一年幾個交易日、大機構連續幾天、占成交量多少、和前高一樣時容許的小數誤差。改了會自動重算
PASSED, DECIDED = False, "2026-12-27"  # 規則有沒有通過 2022 年以後的檢驗、哪一天決定的。只決定一次，每週重做只更新數字；理由寫在 study.py 開頭


def sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    total = 0.0
    for i, v in enumerate(values):
        total += v - (values[i - n] if i >= n else 0.0)
        out.append(total / n if i >= n - 1 else None)
    return out


def variances(closes: list[float]) -> tuple[list[float | None], list[float | None]]:
    """每日漲跌的變異數：（越近的日子權重越高, 最近一年平均）。長期停牌時設下限，避免除以零。"""
    fast: list[float | None] = [None] * len(closes)
    slow: list[float | None] = [None] * len(closes)
    squares = [0.0] + [math.log(b / a) ** 2 for a, b in zip(closes, closes[1:])]
    total, recent = 0.0, 0.0
    for i, sq in enumerate(squares):
        total += sq - (squares[i - 250] if i >= 250 else 0.0)
        recent = total / i if 0 < i <= 20 else 0.94 * recent + 0.06 * sq
        if i >= 20:
            fast[i], slow[i] = max(recent, 1e-8), max(total / min(i, 250), 1e-8)
    return fast, slow


def as_of(days: list[str], keys: list[str]) -> list[int]:
    """每一天當時最新一筆資料的位置，還沒有資料時是 -1。"""
    return [bisect_right(keys, d) - 1 for d in days]


def money(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def more(pct: float, up: str = "多", down: str = "少") -> str:
    return f"{up if pct >= 0 else down} {abs(pct):.1f}%"


class Series:
    """一檔股票每天的指標與判斷。股價已還原分割；走勢用含息價格算，除息那天不會被當成下跌。"""

    def __init__(self, inputs) -> None:
        self.symbol, self.bars = inputs.symbol, inputs.bars
        self.days = days = [b[0] for b in self.bars]
        self.close = close = [b[4] for b in self.bars]
        n = len(days)
        self.cash = [0.0] * n  # 除息日的股利；那天沒有交易就算在下一個交易日
        for day, amount in inputs.dividends.items():
            i = bisect_right(days, day)
            i -= i > 0 and days[i - 1] == day
            if 0 < i < n:
                self.cash[i] += amount
        self.total = [1.0] if n else []  # 含息報酬
        for i in range(1, n):
            self.total.append(self.total[-1] * (close[i] + self.cash[i]) / close[i - 1])
        self.ma20, self.ma60 = sma(close, 20), sma(close, 60)  # 畫 K 線用，不含息
        self.month, self.half = sma(self.total, 20), sma(self.total, 120)
        self.fast, self.slow = variances(self.total)
        self.turnover = sma([b[4] * b[5] for b in self.bars], 20)

        index = inputs.market if self.symbol != INDEX else self.bars
        self.index = [b[4] for b in index]
        self.index_days = [b[0] for b in index]
        self.index_ma60 = sma(self.index, 60)
        self.index_fast, _ = variances(self.index)
        self.at_index = as_of(days, self.index_days)  # 大盤資料晚到時沿用前一天

        # 法人與融資是當時公布的股數，換算成分割後的股數才能和成交量比
        scale = [1.0] * n
        for day, ratio in inputs.splits.items():
            for i in range(bisect_right(days, day) - (day in days)):
                scale[i] *= ratio
        self._flow = [[0.0] * 4]  # 累計：外資、投信、有資料那幾天的成交量、天數
        for i, b in enumerate(self.bars):
            row = inputs.chips.get(b[0])
            last = self._flow[-1]
            self._flow.append(last if row is None else
                              [last[0] + row[0] * scale[i], last[1] + row[1] * scale[i], last[2] + b[5], last[3] + 1])
        self._volume = [0.0]
        for b in self.bars:
            self._volume.append(self._volume[-1] + b[5])
        self._margin = self._recent(inputs.margin)
        self._margin = [None if v is None else v * 1000 * scale[i] for i, v in enumerate(self._margin)]
        self.valuation = self._recent(inputs.valuation)

        self._yoy = [max(-100.0, min(100.0, y)) for _, y in inputs.revenue]  # 建設公司常一次入帳，成長率要設上限
        self._yoy_days = [d for d, _ in inputs.revenue]
        self._at_revenue = as_of(days, self._yoy_days)

    def _recent(self, rows: dict) -> list:
        """每一天當時最新的一筆，超過 5 個交易日沒更新就當作沒有。"""
        keys = sorted(rows)
        at = as_of(self.days, keys)
        return [rows[keys[k]] if k >= 0 and keys[k] >= self.days[max(0, i - 5)] else None for i, k in enumerate(at)]

    # ------------------------------------------------------------ 指標（資料不夠時是 None）

    def ret(self, i: int, n: int) -> float | None:
        """最近 n 天含息漲跌（對數）。"""
        return math.log(self.total[i] / self.total[i - n]) if i >= n else None

    def sigma(self, i: int, h: int) -> float:
        """h 天漲跌幅度的一般大小：近期波動會慢慢回到一年平均，天數越長越看一年平均。"""
        w = (1 - 0.97**h) / (h * 0.03)
        return math.sqrt((w * self.fast[i] + (1 - w) * self.slow[i]) * h)

    def flow(self, i: int, who: int) -> float | None:
        """外資（0）或投信（1）最近 20 天淨買進，占成交量的比例。"""
        now, before = self._flow[i + 1], self._flow[max(0, i - 19)]
        volume = now[2] - before[2]
        return (now[who] - before[who]) / volume if now[3] - before[3] >= 15 and volume > 0 else None

    def margin(self, i: int) -> float | None:
        """融資餘額 20 天的增減，占這段時間成交量的比例。"""
        if i < 20 or self._margin[i] is None or self._margin[i - 20] is None:
            return None
        volume = self._volume[i + 1] - self._volume[i - 19]
        return (self._margin[i] - self._margin[i - 20]) / volume if volume > 0 else None

    def yoy(self, i: int, back: int = 0) -> float | None:
        """最近 3 個月營收年增率的平均；back=3 是再往前 3 個月。"""
        k = self._at_revenue[i]
        if k - back < 2 or (date.fromisoformat(self.days[i]) - date.fromisoformat(self._yoy_days[k])).days > 70:
            return None
        return statistics.fmean(self._yoy[k - back - 2 : k - back + 1])

    def finds(self, i: int) -> dict[str, Any]:
        """這一天發生了哪些特別的事。只列已經發生的事實，不猜漲跌。"""
        out: dict[str, Any] = {}
        usual = (self._volume[i] - self._volume[i - 20]) / 20 if i >= 20 else 0
        if usual and self.bars[i][5] >= usual * FINDS["volume"]:
            out["volume"] = round(self.bars[i][5] / usual, 1)
        year = self.total[i - FINDS["year"] + 1 : i + 1] if i >= FINDS["year"] - 1 else [0.0]
        top, bottom, tie = max(year), min(year), 1 + FINDS["tie"]  # 一路乘上來的小數會差一點點，收在和前高一樣的價錢也要算
        if top > bottom * tie:
            if self.total[i] * tie >= top:
                out["high"] = True
            if self.total[i] <= bottom * tie:
                out["low"] = True
        # 外資和投信要合起來看：指數換股時常是一邊賣、另一邊接走，只看一邊會誤會
        first, side = i + 1, 0
        while first > 0 and self._flow[first][3] > self._flow[first - 1][3]:
            net = sum(self._flow[first][:2]) - sum(self._flow[first - 1][:2])
            if not net or side and (net > 0) != (side > 0):
                break
            first, side = first - 1, net
        volume, net = self._flow[i + 1][2] - self._flow[first][2], sum(self._flow[i + 1][:2]) - sum(self._flow[first][:2])
        if i + 1 - first >= FINDS["days"] and volume and abs(net) / volume >= FINDS["share"]:
            out["buying" if net > 0 else "selling"] = [i + 1 - first, round(abs(net) / volume * 100)]
        return out

    # ------------------------------------------------------------ 判斷

    def condition(self, key: str, i: int) -> bool | None:
        """六個條件；沒有資料時是 None。"""
        if key == "trend":
            return self.total[i] > self.half[i] > self.half[i - 20]
        if key == "revenue":
            return None if (v := self.yoy(i)) is None else v > 0
        if key == "inst":
            return None if (f := self.flow(i, 0)) is None else f + self.flow(i, 1) > 0
        if key == "margin":
            return None if (v := self.margin(i)) is None else v <= 0
        if (row := self.valuation[i]) is None:
            return None
        return 0 < (row[0] or 0) <= 20 if key == "value" else (row[2] or 0) >= 3

    def flags(self, i: int) -> dict[str, bool | None]:
        keys = [k for k in USED if k == "trend" or not (is_etf(self.symbol) or self.symbol == INDEX)]
        out = {k: self.condition(k, i) for k in keys} | {"cool": self.total[i] / self.month[i] < 1.08}
        if self.symbol != INDEX:
            k = self.at_index[i]
            out["market"] = self.index[k] >= self.index_ma60[k] if k >= 59 else None
            out["liquid"] = self.turnover[i] >= MIN_TURNOVER
        return out

    def verdict(self, i: int) -> str | None:
        if i < MIN_BARS - 1:
            return None
        flags = self.flags(i)
        if self.total[i] < self.half[i] < self.half[i - 20] or flags.get("liquid") is False:
            return AVOID
        return ENTER if all(flags.values()) else WAIT

    def checks(self, i: int) -> list[dict]:
        if i < MIN_BARS - 1:
            return []
        return [{"key": k, "ok": bool(ok)} | dict(zip(("title", "detail", "need", "why"), self._text(k, ok, i))) for k, ok in self.flags(i).items()]

    def _text(self, key: str, ok: bool | None, i: int) -> tuple[str, str, str, str]:
        c, row = self.close[i], self.valuation[i] or (None, None, None)
        half, month = (c * m[i] / self.total[i] for m in (self.half, self.month))
        yoy, net = self.yoy(i), self._flow[i + 1][0] + self._flow[i + 1][1] - sum(self._flow[max(0, i - 19)][:2])
        owed, before = self._margin[i], self._margin[i - 20]
        if owed and before:
            margin = f"向證券公司借錢買、還沒還的張數，比 20 個交易日前{more((owed / before - 1) * 100)}"
        else:
            margin = f"本來沒有人借錢買，現在有 {money(owed // 1000)} 張" if owed else "現在沒有人借錢買"
        title, detail, need, why = {
            "trend": (CONDITIONS["trend"], f"股價 {money(c)} 元，半年平均價 {money(half)} 元，股價比它{more((c / half - 1) * 100, '高', '低')}，平均價{'上升' if self.half[i] > self.half[i - 20] else '下降'}中",
                      "股價高於半年平均價，而且平均價在上升", "半年平均價是最近 120 個交易日收盤價的平均（已把配息加回去），常叫「半年線」。股價在它上面、它也在上升，代表這半年買的人大多賺錢。"),
            "revenue": (CONDITIONS["revenue"], "" if yoy is None else f"最近 3 個月的營收，平均比去年同期{more(yoy)}", "最近 3 個月的營收平均比去年同期多",
                        "營收就是公司賣東西收到的錢，每個月 10 日前公布上個月的數字。生意越做越大，股價比較撐得住。"),
            "inst": (CONDITIONS["inst"], f"外資和投信最近 20 個交易日合計{'買進' if net >= 0 else '賣出'}比{'賣出' if net >= 0 else '買進'}多 {money(abs(net) // 1000)} 張", "外資和投信買的比賣的多",
                     "外資是國外的投資機構，投信是國內的基金公司，買賣金額很大。1 張是 1,000 股。"),
            "margin": (CONDITIONS["margin"], margin, "借錢買的張數減少或持平",
                       "向證券公司借錢買股票叫「融資」。這種人一賠錢就可能被迫賣出，人太多時，股價一跌會跌得更急。"),
            "value": (CONDITIONS["value"], f"股價是公司每股一年獲利的 {row[0]:.1f} 倍" if row[0] else "公司最近一年沒有賺錢，算不出來", "股價是每股一年獲利的 20 倍以下",
                      "這個倍數叫「本益比」：20 倍代表照現在的獲利，要 20 年才賺回股價。倍數越高，買得越貴。"),
            "yield": (CONDITIONS["yield"], f"照最近一年的配息，每 100 元股票一年約發 {row[2] or 0:.1f} 元現金", "每 100 元股票一年至少發 3 元現金",
                      "這個比率叫「殖利率」。公司把賺到的錢發給股東，叫「股利」。發現金的當天股價會跟著扣掉，不是白拿的。"),
            "cool": ("沒有漲太急", f"一個月平均價 {money(month)} 元，股價比它{more((c / month - 1) * 100, '高', '低')}", "股價比一個月平均價高不到 8%",
                     "一個月平均價是最近 20 個交易日收盤價的平均，常叫「月線」。漲太急時追著買，容易買在最高的地方。"),
            "market": ("整體股市沒有在跌", f"加權指數在三個月平均{'之上' if ok else '之下'}", "加權指數回到三個月平均之上",
                       "加權指數代表全部上市股票的漲跌，三個月平均是最近 60 個交易日的平均，常叫「季線」。整體在跌時，好公司的股票也常跟著跌。"),
            "liquid": ("想賣賣得掉", f"最近 20 個交易日，平均每天成交 {self.turnover[i] / 1e8:,.2f} 億元", "平均每天至少成交 3,000 萬元",
                       "買賣的人太少時，急著賣不一定有人接手，只好賣得更便宜。"),
        }[key]
        return title, detail if ok is not None else "目前沒有這項資料，先當作沒有達到", need, why

    # ------------------------------------------------------------ 賠多少就停

    def stop_price(self, i: int) -> float:
        """停損價：最近 14 天平均每天震盪的 3 倍，至少 5%、最多 15%。"""
        ranges = [max(self.bars[k][2], p) - min(self.bars[k][3], p) for k in range(max(1, i - 13), i + 1) if (p := self.close[k - 1] - self.cash[k])]
        c = self.close[i]
        gap = 3 * statistics.fmean(ranges) if ranges else 0
        return round_down_to_tick(self.symbol, c - min(max(gap, c * 0.05), c * 0.15))

    def max_position_pct(self, i: int) -> float:
        """最多放總資金的幾 %：跌到停損價賣出時，連同費用最多賠總資金 1%。"""
        risk = (1 - self.stop_price(i) / self.close[i]) * 100 + COST_PCT
        return min(MAX_POSITION_PCT, math.floor(1000 / risk) / 10)
