import json
import math
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from stockmate import coach, engine, rules, study
from stockmate.forecast import FEATURES, HORIZONS, INDEX_DROPS, after_drops, confidence, estimate, features, outlook, past_moves, realised, share_above, worst_drop, worst_year
from stockmate.market import INDEX
from stockmate.rules import AVOID, CONDITIONS, ENTER, MIN_BARS, Series
from stockmate.sources import History
from stockmate.store import Inputs, Store

END = date(2026, 12, 24)


def weekdays(n):
    days, day = [], END
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    return days[::-1]


def bars(n, drift=0.001, seed=1, volume=5_000_000, noise=0.012):
    rng, price, out = random.Random(seed), 100.0, []
    for d in weekdays(n):
        old, price = price, price * math.exp(drift + rng.gauss(0, noise))
        out.append((d, old, max(old, price) * 1.004, min(old, price) * 0.996, price, volume))
    return out


MARKET = bars(700, seed=2)


def inputs(symbol="2330.TW", b=None, market=MARKET, **more):
    """條件都會達到的基本資料；要測哪一項就換掉哪一項。"""
    b = bars(700) if b is None else b
    days = [x[0] for x in b]
    base = {"dividends": {}, "splits": {}, "chips": {d: (200_000, 50_000) for d in days}, "margin": {d: 9000 - i for i, d in enumerate(days)},
            "valuation": {d: (15.0, 2.0, 4.0) for d in days},
            "revenue": [(f"{y}-{m:02}-11", 12.0) for y in range(2024, 2027) for m in range(1, 13)], "earnings": []}
    return Inputs(symbol, b, market=market, **(base | more))


def model(**more):
    n = len(FEATURES)
    one = {"mean": [0.0] * n, "sd": [1.0] * n, "coef": [0.05] * n, "intercept": 0.003, "resid": [(q - 50) / 40 for q in range(101)], "passed": False}
    return {str(h): one | {"etf": {"intercept": 0.003, "resid": one["resid"], "passed": False}} | more for h in HORIZONS}


class RulesTest(unittest.TestCase):
    def test_the_past_never_changes_when_new_days_arrive(self):
        full, last = Series(inputs()), len(bars(700)) - 1
        for n in (MIN_BARS, 300, 555):
            cut = Series(inputs(b=bars(700)[:n], market=MARKET[:n]))
            self.assertEqual([cut.verdict(i) for i in range(n)], [full.verdict(i) for i in range(n)])
            self.assertEqual(features(cut, n - 1), features(full, n - 1))
            self.assertEqual((cut.stop_price(n - 1), cut.checks(n - 1)), (full.stop_price(n - 1), full.checks(n - 1)))
        self.assertIn(ENTER, {full.verdict(i) for i in range(last)})
        self.assertIsNone(full.verdict(MIN_BARS - 2))

    def test_downtrend_and_thin_trading_are_avoided(self):
        self.assertEqual(Series(inputs(b=bars(400, drift=-0.004))).verdict(399), AVOID)
        thin = Series(inputs(b=bars(400, volume=1000)))
        self.assertEqual({thin.verdict(i) for i in range(MIN_BARS, 400)}, {AVOID})

    def test_late_index_does_not_look_like_a_falling_market(self):
        rising = [(d, 100 + i, 100 + i, 100 + i, 100 + i, 1) for i, d in enumerate(weekdays(700))]
        late = Series(inputs(market=rising[:-1]))
        self.assertTrue(late.flags(699)["market"])
        self.assertEqual(late.verdict(699), Series(inputs(market=rising)).verdict(699))
        missing = Series(inputs(market=[]))
        check = next(c for c in missing.checks(699) if c["key"] == "market")
        self.assertFalse(check["ok"])
        self.assertIn("沒有這項資料", check["detail"])
        self.assertNotEqual(missing.verdict(699), ENTER)

    def test_dividend_day_is_not_a_loss(self):
        flat = [(d, 100.0, 101.0, 99.0, 100.0, 5_000_000) for d in weekdays(300)]
        after = [b if i < 290 else (b[0], 90.0, 91.0, 89.0, 90.0, b[5]) for i, b in enumerate(flat)]
        saturday = "2026-12-12"  # 除息日剛好沒有交易，算在下一個交易日
        k = next(i for i, b in enumerate(after) if b[0] > saturday)
        moved = [b if i < k else (b[0], 90.0, 91.0, 89.0, 90.0, b[5]) for i, b in enumerate(flat)]
        for b, day in ((after, after[290][0]), (moved, saturday)):
            s = Series(inputs(b=b, dividends={day: 10.0}))
            self.assertAlmostEqual(s.total[-1], 1.0)
            self.assertAlmostEqual(s.total[-1], s.half[-1])
            self.assertAlmostEqual(s.stop_price(299), 84.0)  # 震盪沒有把除息的缺口算進去
            self.assertEqual(past_moves(s)["20"], 0.0)

    def test_old_chips_are_converted_to_split_shares(self):
        b = bars(300)
        early, late = ({d: v for i, (d, *_) in enumerate(b) for v in [(v1 if i < 290 else v2, 0)]} for v1, v2 in ((50_000, 200_000), (200_000, 200_000)))
        split = Series(inputs(b=b, chips=early, splits={b[290][0]: 4.0}))
        self.assertAlmostEqual(split.flow(299, 0), Series(inputs(b=b, chips=late)).flow(299, 0))

    def test_old_margin_is_converted_to_split_shares(self):
        b = bars(300)
        early = {d: 1000 if i < 290 else 4000 for i, (d, *_) in enumerate(b)}
        self.assertAlmostEqual(Series(inputs(b=b, margin=early, splits={b[290][0]: 4.0})).margin(299), 0.0)

    def test_margin_that_starts_from_zero_is_not_called_no_change(self):
        days = weekdays(700)
        for now, words in ((3000, "本來沒有人借錢買，現在有 3,000 張"), (0, "現在沒有人借錢買")):
            s = Series(inputs(margin=dict.fromkeys(days[:-5], 0) | dict.fromkeys(days[-5:], now)))
            self.assertIn(words, s._text("margin", now == 0, 699)[1])

    def test_old_data_expires(self):
        days = weekdays(700)
        for late, known in ((5, True), (6, False)):
            keep = days[:-late]
            s = Series(inputs(valuation=dict.fromkeys(keep, (15.0, 2.0, 4.0)), margin=dict.fromkeys(keep, 100)))
            self.assertEqual((s.valuation[699] is not None, s.margin(699) is not None), (known, known))
        chips = lambda late: Series(inputs(chips=dict.fromkeys(days[:-late], (1, 1)))).flow(699, 0)
        self.assertIsNotNone(chips(5))
        self.assertIsNone(chips(6))
        rows = [(f"2026-{m:02}-11", 10.0) for m in range(5, 10)]  # 最後一筆是 9 月公布的
        s = Series(inputs(revenue=rows))
        at = {d: i for i, d in enumerate(s.days)}
        self.assertEqual((s.yoy(at["2026-11-20"]), s.yoy(at["2026-11-23"])), (10.0, None))

    def test_missing_data_is_said_and_never_passes(self):
        empty = Series(inputs(chips={}, margin={}, valuation={}, revenue=[]))
        got = {k: empty.condition(k, 699) for k in CONDITIONS}
        self.assertEqual({k for k, v in got.items() if v is None}, set(CONDITIONS) - {"trend"})
        etf = Series(inputs("0050.TW", chips={}, margin={}, valuation={}, revenue=[]))
        self.assertLessEqual(set(etf.flags(699)), {"trend", "cool", "market", "liquid"})
        self.assertNotIn("liquid", Series(inputs(INDEX, b=MARKET)).flags(699))

    def test_revenue_is_not_known_before_it_is_published(self):
        rows = [("2026-09-11", 10.0), ("2026-10-11", 10.0), ("2026-11-11", 10.0), ("2026-12-11", -70.0)]
        s = Series(inputs(revenue=rows))
        at = {d: i for i, d in enumerate(s.days)}
        self.assertEqual([s.yoy(at[d]) for d in ("2026-11-10", "2026-12-10", "2026-12-11")], [None, 10.0, (10 + 10 - 70) / 3])

    def test_finds_only_facts_of_that_day(self):
        b, last = bars(400), 399
        days = [x[0] for x in b]
        quiet = {d: (100_000, -100_000) for d in days}  # 外資買、投信賣，剛好抵銷：不能說大機構在買
        put = lambda i, close, volume=5_000_000: [*b[:i], (days[i], close, close, close, close, volume), *b[i + 1:]]
        look = lambda b, **more: Series(inputs(b=b, **({"chips": quiet} | more))).finds(last)
        top, bottom = max(x[4] for x in b), min(x[4] for x in b)
        self.assertEqual(look(put(last, (top + bottom) / 2)), {})
        self.assertEqual(look(put(last, (top + bottom) / 2, 12_400_000)), {})
        self.assertEqual(look(put(last, (top + bottom) / 2, 12_500_000)), {"volume": 2.5})  # 剛好 2.5 倍就算
        self.assertEqual(look(put(last, top * 1.1)), {"high": True})
        self.assertEqual(look(put(last, bottom * 0.5)), {"low": True})
        paid = put(last, max(x[4] for x in b[:last]) * 0.99)
        self.assertEqual(look(paid, dividends={days[last]: top * 0.1}), {"high": True})  # 除息那天股價變低，含股利其實是新高
        peak = max(range(150, last), key=lambda k: b[k][4])
        same = Series(inputs(b=put(last, b[peak][4]), chips=quiet))
        for off in (1 - 1e-13, 1, 1 + 1e-13):  # 和前高同價，不能因為小數誤差有時算、有時不算
            same.total[last] = max(same.total[150:last]) * off
            self.assertEqual(same.finds(last), {"high": True})
        middle = put(last, (top + bottom) / 2)
        for n, foreign, expected in ((5, 600_000, {"buying": [5, 10]}), (4, 600_000, {}), (5, 500_000, {}), (6, -1_100_000, {"selling": [6, 24]})):
            self.assertEqual(look(middle, chips=quiet | {d: (foreign, -100_000) for d in days[-n:]}), expected)
        self.assertEqual(look(middle, chips={d: (600_000, 0) for d in days[:-1]}), {})  # 當天的還沒公布
        self.assertEqual(Series(inputs(b=bars(10))).finds(9), {})  # 剛上市、買得不多，不會當掉也不亂說

    def test_loss_at_the_stop_is_at_most_one_percent_of_all_money(self):
        for noise in (0.001, 0.012, 0.04, 0.09):
            s = Series(inputs(b=bars(400, noise=noise)))
            for i in range(MIN_BARS, 400, 7):
                c, stop, pct = s.close[i], s.stop_price(i), s.max_position_pct(i)
                self.assertTrue(0 < stop < c and 0 < pct <= 10)
                self.assertTrue(0.84 <= stop / c <= 0.95)  # 最遠 15%（加上一格升降單位），最近 5%
                self.assertLessEqual(pct * ((c - stop) / c + 0.0058), 1.0)

    def test_checks_explain_everything_in_words(self):
        s = Series(inputs())
        checks = s.checks(699)
        self.assertEqual([c["key"] for c in checks], list(s.flags(699)))
        for c in checks:
            self.assertTrue(all(isinstance(c[k], str) and c[k] for k in ("title", "detail", "need", "why")), c)
        json.dumps(checks, allow_nan=False)


class ForecastTest(unittest.TestCase):
    def test_estimate_is_consistent(self):
        s = Series(inputs())
        for r in estimate(s, model()):
            self.assertTrue(r["low_pct"] < r["est_pct"] < r["high_pct"])
            self.assertTrue(r["low"] < s.close[-1] < r["high"])
            self.assertEqual(r["est_pct"] > 0, r["up_pct"] > 50)
            self.assertTrue(1 <= len(r["reasons"]) <= 3 and not r["trusted"])
        fund = {"intercept": -0.2, "resid": model()["5"]["resid"], "passed": True}  # ETF 有自己的誤差分布與準確度
        self.assertTrue(all(r["est_pct"] < 0 and r["trusted"] for r in estimate(Series(inputs("0050.TW")), model(etf=fund))))
        self.assertEqual(estimate(s, model(etf=fund)), estimate(s, model()))
        self.assertTrue(all(r["trusted"] for r in estimate(s, model(passed=True))))
        falling = estimate(s, model(intercept=-0.5, coef=[0.0] * len(FEATURES)))
        self.assertTrue(all(r["est_pct"] < 0 and r["up_pct"] < 50 for r in falling))

    def test_etf_new_listing_and_short_histories(self):
        days = weekdays(500)
        short = {"chips": {d: (1000, 0) for d in days[-25:]}, "margin": {d: 100 for d in days[-25:]}, "valuation": {}, "revenue": []}
        s = Series(inputs("0050.TW", b=bars(500), **short))
        x = dict(zip((k for k, _ in FEATURES), features(s, 499)))
        self.assertIsNotNone(x["foreign"])
        self.assertIsNotNone(x["margin"])
        self.assertIsNone(x["yoy"])
        self.assertEqual(len(estimate(s, model())), 3)
        self.assertEqual(estimate(Series(inputs(b=bars(40))), model()), [])
        self.assertEqual(len(estimate(Series(inputs(b=bars(70), chips={}, market=[])), model())), 3)

    def test_flat_or_halted_price_does_not_crash(self):
        for tail in (0, 650):
            b = [x if i < tail else (x[0], 10, 10, 10, 10, 0) for i, x in enumerate(bars(700))]
            s = Series(inputs(b=b))
            json.dumps([estimate(s, model()), past_moves(s), s.checks(699), s.stop_price(699), s.max_position_pct(699)], allow_nan=False)

    def test_past_moves(self):
        b = [(d, 100.0 + i, 101.0 + i, 99.0 + i, 100.0 + i, 1) for i, d in enumerate(weekdays(30))]
        index = [(d, *[50.0 + i] * 4, 1) for i, d in enumerate(weekdays(30))]
        got = past_moves(Series(inputs(b=b, market=index[:-1])))  # 大盤晚一天到
        self.assertEqual((got["5"], got["60"], got["up_days20"], got["down_days20"], got["worst_drop_pct"]), (4.0, None, 20, 0, 0.0))
        self.assertAlmostEqual(got["vs_market20"], (128 / 108 - 78 / 58) * 100, places=1)
        self.assertEqual(worst_drop([1, 2, 1, 3, 2.4], list("abcde")), {"pct": 50.0, "from": "b", "to": "c"})

    def test_answers_count_dividends(self):
        b = [(d, 100.0, 100.0, 100.0, 100.0 if i < 5 else 95.0, 1) for i, d in enumerate(weekdays(12))]
        s = Series(inputs(b=b, dividends={b[5][0]: 5.0}))
        self.assertAlmostEqual(realised(s, b[2][0], 5), 0.0)
        self.assertIsNone(realised(s, b[8][0], 5))
        self.assertIsNone(realised(s, "2026-12-12", 5))

    def test_confidence_guesses_only_what_the_test_supports(self):
        s = Series(inputs("0050.TW"))
        ups = [{"days": h, "est_pct": 1.0} for h in HORIZONS]
        guess = lambda right, always, estimates=ups: [c["guess"] for c in confidence(s, estimates, {str(h): {"direction_pct": right, "always_up_pct": always} for h in HORIZONS})]
        self.assertEqual(guess(66.8, 66.8), [True] * 3)
        self.assertEqual(guess(60, 60), [True] * 3)
        self.assertEqual(guess(59.9, 50), [False] * 3)
        self.assertEqual(guess(65, 66), [False] * 3)  # 輸給每次都猜漲
        self.assertEqual(guess(70, 70, [e | {"est_pct": -1.0} for e in ups]), [False] * 3)
        self.assertEqual(confidence(s, [], {}), [])

    def test_worst_year(self):
        price, b = 100.0, []
        for d in weekdays(700):
            price *= 0.99 if d < "2026" and d >= "2025" else 1.01
            b.append((d, price, price, price, price, 1))
        self.assertEqual(worst_year(Series(inputs(b=b)), 5), ("2025", 1))  # 年底最後 3 天的結果落在隔年的上漲
        self.assertIsNone(worst_year(Series(inputs(b=b[:100])), 5))

    def test_after_drops_counts_each_fall_once_and_waits_for_the_result(self):
        price = [100.0] * 300 + [89.0] * 5 + [79.0] * 50 + [120.0] * 315 + [100.0] * 30
        series = lambda p: Series(inputs("0050.TW", b=[(d, v, v, v, v, 1) for d, v in zip(weekdays(700), p)]))
        got = after_drops(series(price))
        for h in ("60", "250"):
            self.assertEqual(got["drops"]["10"][h], {"times": 1, "up": 1, "median_pct": 34.8, "worst_pct": 34.8, "deeper_pct": -11.2})  # 隔天用 89 元買，中間跌到 79
            self.assertEqual(got["drops"]["20"][h], {"times": 1, "up": 1, "median_pct": 51.9, "worst_pct": 51.9, "deeper_pct": 0.0})
        self.assertEqual(got["now_pct"], -16.7)  # 最後這次還沒到期，不算進次數
        every = [price[i + 250] / price[i] - 1 for i in range(450)]
        self.assertEqual(got["any"]["250"]["up_pct"], round(sum(r > 0 for r in every) / 450 * 100))
        later = after_drops(series(price[:670] + [300.0] * 30))
        self.assertEqual(later["drops"], got["drops"])  # 後來怎麼走，不改變已經算出的結果

    def test_after_drops_without_any_fall(self):
        rising = [(d, *[100.0 + i] * 4, 1) for i, d in enumerate(weekdays(400))]
        for b in ([], rising[:1], rising[:40], rising):
            got = after_drops(Series(inputs("0050.TW", b=b)))
            self.assertEqual([x["times"] for d in got["drops"].values() for x in d.values()], [0] * 4)
            text = json.dumps([got, coach.drops_text({"etf": got, "index": INDEX_DROPS})], ensure_ascii=False, allow_nan=False)
            self.assertNotIn("None", text)
            self.assertEqual(len(coach.against([], [], {"etf": got, "index": INDEX_DROPS})), 1)

    def test_against_matches_how_far_it_fell(self):
        said = lambda now: "".join(coach.against([], [], {"etf": {"now_pct": now}, "index": INDEX_DROPS}))
        self.assertNotIn("最高點", said(-9.9))
        self.assertIn("跌 10% 後買進、放一年，18 次有 9 次沒有漲，最差的一次又跌 49%", said(-10.0))
        self.assertIn("低 21.5%", said(-21.5))
        self.assertIn("跌 20% 後買進、放一年，11 次有 5 次沒有漲，最差的一次又跌 43%", said(-21.5))

    def test_range_leaves_the_asked_share_outside(self):
        m = model()["5"] | {"intercept": 0.0, "coef": [0.0] * len(FEATURES), "resid": [(q - 50) / 10 for q in range(101)]}
        got = lambda **more: [round(math.log(1 + outlook([None] * len(FEATURES), 0.1, m | more)[k] / 100), 6) for k in ("low_pct", "high_pct")]
        self.assertEqual((got(), got(outside=0.1)), ([-0.4, 0.4], [-0.45, 0.45]))

    def test_share_above(self):
        self.assertEqual([share_above([0, 1, 2], v) for v in (-1, 0, 0.5, 1, 3)], [1, 1, 0.75, 0.5, 0])


def order(side="buy", shares=100, limit=None, symbol="2330.TW", **more):
    return {"symbol": symbol, "side": side, "shares": shares, "limit_price": limit, "reason": "", **more}


class EngineTest(unittest.TestCase):
    def test_fee_and_tax(self):
        self.assertEqual((engine.fee(500, 1000), engine.tax("2330.TW", 500, 1000), engine.tax("0050.TW", 100, 1000)), (712, 1500, 100))
        self.assertEqual(engine.fee(10, 1), 1)

    def test_limit_orders(self):
        bar = ("2026-12-24", 100, 105, 95, 102, 1000)
        for o, price in ((order(), 100), (order(limit=98), 98), (order(limit=103), 100), (order(limit=94), None),
                         (order("sell", limit=104), 104), (order("sell", limit=99), 100), (order("sell", limit=106), None)):
            self.assertEqual(engine.fill(o, bar), price, o)
        locked, halted = ("2026-12-24", 110, 110, 110, 110, 1000), ("2026-12-24", 100, 101, 99, 100, 0)
        self.assertEqual([engine.fill(order(), b) for b in (locked, halted)], [None, None])

    def test_live_quotes_fill_at_the_current_price(self):
        q = SimpleNamespace(price=98, open=100, high=105, low=95, prev_close=100)
        self.assertEqual([engine.fill(order(limit=x), q) for x in (96, 99, None)], [None, 98, 100])
        self.assertIsNone(engine.fill(order(limit=120), SimpleNamespace(price=110, open=110, high=110, low=110, prev_close=100)))  # 漲停買不到
        falling = SimpleNamespace(price=90, open=95, high=95, low=90, prev_close=100)
        self.assertIsNone(engine.fill(order("sell", limit=80), falling))  # 跌停賣不掉
        self.assertEqual(engine.fill(order(limit=95), falling), 90)
        self.assertEqual(engine.fill(order("sell", limit=80, symbol="00646.TW"), falling), 90)  # 買國外股票的 ETF 沒有 10% 限制
        self.assertIsNone(engine.fill(order("sell", limit=80, symbol="0050.TW"), falling))
        self.assertEqual(engine.fill(order(limit=95), SimpleNamespace(price=90, open=95, high=95, low=90, prev_close=None)), 90)  # 剛上市沒有昨天的價格
        self.assertIsNone(engine.fill(order(limit=120), SimpleNamespace(price=None, open=None, high=None, low=None, prev_close=100)))

    def test_order_is_cut_to_the_money_that_is_left(self):
        s = engine.state([])
        t = engine.settle(s, order(shares=5000), 101.0, "2026-12-24")
        engine.apply_trade(s, t)
        self.assertTrue(0 <= s["cash"] < 102)
        self.assertIsNone(engine.settle(s, order(), 101.0, "2026-12-24"))
        self.assertIsNone(engine.settle(s, order("sell", symbol="2317.TW"), 50, "2026-12-24"))

    def test_broken_ledger_is_refused(self):
        t = {"day": "2026-01-02", "symbol": "2330.TW", "side": "buy", "shares": 1000, "price": 500, "fee": 712, "tax": 0}
        for bad in (t, t | {"side": "sell"}, t | {"shares": 0}):
            with self.assertRaises(ValueError):
                engine.state([bad])
        # 資料來源事後把股利改小幾元，帳戶還是要打得開
        t = {"day": "2026-01-02", "symbol": "0050.TW", "side": "buy", "shares": 1000, "price": 50, "fee": 71, "tax": 0}
        again = t | {"day": "2026-02-02", "shares": 1018}
        for dividend, cash in ((1.1, 58), (1.0, 0)):
            self.assertEqual(engine.state([t, again], [("2026-01-15", "0050.TW", "cash", dividend)])["cash"], cash)

    def test_split_and_dividends_of_the_past_are_paid_as_they_really_were(self):
        trades = [{"day": "2025-01-02", "symbol": "0050.TW", "side": "buy", "shares": 100, "price": 200, "fee": 28, "tax": 0, "stop": 180}]
        # 分割後資料來源把 2025-01-17 的股利 2.7 元改寫成 0.675 元
        events = engine.events("0050.TW", {"2024-07-16": 0.25, "2025-01-17": 0.675, "2025-07-21": 0.36}, {"2025-06-18": 4.0})
        before = engine.state(trades, [e for e in events if e[0] < "2025-06-18"])
        self.assertEqual((before["cash"], before["positions"]["0050.TW"]["stop"]), (100_000 - 20_028 + 270, 177.3))
        s = engine.state(trades, events)
        p = s["positions"]["0050.TW"]
        self.assertEqual((s["cash"], p["shares"], p["cost"], round(p["avg"], 3)), (100_000 - 20_028 + 270 + 144, 400, 20_028, 50.07))
        self.assertAlmostEqual(p["stop"], 177.3 / 4 - 0.36, places=1)
        self.assertEqual(engine.state(trades, [("2025-01-02", "0050.TW", "cash", 9.0)])["cash"], 100_000 - 20_028)  # 除息當天才買的沒有股利
        # 減資：每 10 股換 4 股，每股新股退 15 元，等於每股舊股退 6 元
        cut = engine.state(trades, engine.events("0050.TW", {"2025-03-03": 15.0}, {"2025-03-03": 0.4}))
        self.assertEqual((cut["cash"], cut["positions"]["0050.TW"]["shares"]), (100_000 - 20_028 + 600, 40))

    def test_order_follows_the_dividend_and_split_of_the_day_it_fills(self):
        day, s = "2026-01-05", engine.state([])
        for event, price, stop, shares in ((("cash", 8.0), 92, 82, 100), (("split", 2.0), 50, 45, 200)):
            t = engine.settle(s, order(stop=90.0), price, day, [(day, "2330.TW", *event), (day, "2317.TW", "cash", 50.0)])
            self.assertEqual((t["stop"], t["shares"]), (stop, shares))
        typed = engine.settle(s, order(limit=60, stop=90.0), 50, day, [(day, "2330.TW", "split", 2.0)])
        self.assertEqual((typed["shares"], typed["stop"]), (100, 45))  # 自己填的股數不改
        self.assertIsNone(engine.settle(s, order(), 50, day, [(day, "2330.TW", "split", 2.0)])["stop"])

    def test_buying_more_without_a_stop_keeps_the_old_one(self):
        t = {"day": "2026-01-02", "symbol": "2330.TW", "side": "buy", "shares": 10, "price": 100, "fee": 1, "tax": 0, "stop": 90.0}
        self.assertEqual([engine.state([t, t | {"stop": x}])["positions"]["2330.TW"]["stop"] for x in (None, 95.0)], [90.0, 95.0])

    def test_small_correction_of_a_stock_dividend_keeps_the_account_open(self):
        buy = {"day": "2026-01-02", "symbol": "2330.TW", "side": "buy", "shares": 1000, "price": 50, "fee": 71, "tax": 0}
        sell = buy | {"day": "2026-03-02", "side": "sell", "shares": 1050}
        for ratio, ok in ((1.05, True), (1.0496, True), (1.0, False)):
            split = [("2026-02-02", "2330.TW", "split", ratio)]
            if ok:
                self.assertEqual(engine.state([buy, sell], split)["positions"], {})
            else:
                with self.assertRaises(ValueError):
                    engine.state([buy, sell], split)

    def test_cash_never_goes_below_zero_when_the_fee_is_bigger_than_the_sale(self):
        s = {"cash": 0, "positions": {"2330.TW": {"shares": 1, "cost": 5, "avg": 5.0, "stop": None, "since": "", "last": ""}}}
        engine.apply_trade(s, engine.settle(s, order("sell", 1), 0.5, "2026-01-05"))
        self.assertEqual(s, {"cash": 0, "positions": {}})

    def test_random_trading_always_balances(self):
        for seed in range(20):
            rng = random.Random(seed)
            days, symbols = weekdays(120), ["2330.TW", "0050.TW", "2317.TW"]
            s, trades, events, price, free = engine.state([]), [], [], dict.fromkeys(symbols, 80.0), engine.START_CASH
            for day in days:
                for symbol in symbols:
                    price[symbol] = round(price[symbol] * math.exp(rng.gauss(0, 0.02)), 2)
                    if rng.random() < 0.05 and price[symbol] > 20:
                        kind, value = rng.choice([("cash", 1.5), ("split", 1.05), ("split", 0.5), ("split", 4.0)])
                        price[symbol] = round(price[symbol] - value if kind == "cash" else price[symbol] / value, 2)
                        events.append((day, symbol, kind, value))
                        engine.apply_event(s, events[-1])
                o = order(rng.choice(["buy", "buy", "sell"]), rng.randrange(1, 900), symbol=rng.choice(symbols), stop=50.0)
                before = engine.total(s, price)
                if t := engine.settle(s, o, price[o["symbol"]], day):
                    trades.append(t)
                    engine.apply_trade(s, t)
                    self.assertAlmostEqual(engine.total(s, price), before - t["fee"] - t["tax"], delta=1.01)
                    self.assertLess(engine.total(s, price), before)  # 每一筆買賣都會被費用吃掉一點
                self.assertGreaterEqual(s["cash"], 0)
                self.assertTrue(all(p["shares"] > 0 and p["cost"] >= 0 for p in s["positions"].values()))
            self.assertEqual(engine.state(trades, events), s)  # 只靠帳本就能重建

    def test_demo_account_buys_the_etf_once_a_month_and_no_stocks_when_the_rules_failed(self):
        s, price = engine.state([]), {"0050.TW": 100.0, "2330.TW": 500.0}
        good = [{"symbol": "2330.TW", "verdict": "enter", "stop": 450.0, "max_position_pct": 9.0}]
        first = engine.demo_orders(s, "2026-01-02", price, 60, good, False)
        self.assertEqual([(o["symbol"], o["side"], o["shares"]) for o in first], [("0050.TW", "buy", 50)])
        engine.apply_trade(s, engine.settle(s, first[0], 100.0, "2026-01-05"))
        self.assertEqual(engine.demo_orders(s, "2026-01-30", price, 60, good, False), [])
        self.assertEqual(len(engine.demo_orders(s, "2026-02-02", price, 60, good, False)), 1)
        self.assertEqual(engine.demo_orders(engine.state([]), "2026-01-02", price, 0, good, True), [])

    def test_demo_account_keeps_stocks_small_and_sells_by_plan(self):
        s, names = engine.state([]), [f"{n}.TW" for n in (2330, 2317, 2454)]
        price = {"0050.TW": 100.0} | dict.fromkeys(names, 50.0)
        good = [{"symbol": n, "verdict": "enter", "stop": 45.0, "max_position_pct": 10} for n in names]
        orders = engine.demo_orders(s, "2026-01-02", price, 100, good, True)
        stocks = [o for o in orders if o["symbol"] != "0050.TW"]
        self.assertEqual([(o["symbol"], o["shares"], o["stop"]) for o in stocks], [("2330.TW", 200, 45.0), ("2317.TW", 200, 45.0)])
        for o in orders:
            engine.apply_trade(s, engine.settle(s, o, price[o["symbol"]], "2026-01-05"))
        self.assertEqual(engine.demo_orders(s, "2026-01-06", price, 100, good, True), [])
        small = {"cash": 12_000, "positions": {"0050.TW": {"shares": 880, "cost": 88_000, "avg": 100.0, "stop": None, "since": "", "last": "2026-01-05"}}}
        self.assertEqual([o["shares"] for o in engine.demo_orders(small, "2026-01-06", price, 100, good, True)], [200, 40])  # 第二檔只能用剩下的錢
        held = {"cash": 85_000, "positions": {"2330.TW": {"shares": 300, "cost": 15_000, "avg": 50.0, "stop": 45.0, "since": "", "last": ""}}}
        bought = [o["shares"] for o in engine.demo_orders(held, "2026-01-06", price, 100, good, True, max_stocks=3) if o["symbol"] != "0050.TW"]
        self.assertEqual(bought, [100])  # 個股已經占 15%，合計不能超過兩成
        price["2330.TW"] = 44.9
        sells = engine.demo_orders(s, "2026-01-06", price, 100, [{"symbol": "2317.TW", "verdict": "avoid"}], False)  # 規則沒通過也要能賣
        self.assertEqual([(o["symbol"], o["side"]) for o in sells], [("2330.TW", "sell"), ("2317.TW", "sell")])


class StudyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.names = [f"{2300 + n}.TW" for n in range(12)]
        cls.data = {n: inputs(n, b=bars(700, seed=k + 10)) for k, n in enumerate(cls.names)}
        cls.data["2300.TW"] = inputs("2300.TW", b=bars(700, seed=10)[:600])  # 後來下市
        cls.data |= {"0050.TW": inputs("0050.TW", b=bars(700, seed=5), dividends={weekdays(700)[k]: 1.0 for k in (300, 500)}), INDEX: inputs(INDEX, b=MARKET)}
        cls.series = {k: Series(v) for k, v in cls.data.items()}
        cls.universe = {y: set(cls.names) for y in range(2024, 2027)}
        cls.start = MARKET[MIN_BARS][0]

    def replay(self, series, end, **plan):
        return study.replay(series, self.universe, self.start, end, **(study.RULES_ONLY | plan))

    def test_replay_equals_its_ledger_and_never_uses_the_future(self):
        full = self.replay(self.series, MARKET[-1][0])
        self.assertGreater(len(full["trades"]), 5)
        self.assertEqual(engine.state(full["trades"], full["events"]), full["state"])
        for n in (400, 590):
            cut = {k: Series(inputs(k, b=v.bars[:n], market=MARKET[:n], dividends=v.dividends)) for k, v in self.data.items()}
            part = self.replay(cut, MARKET[n - 1][0])
            self.assertEqual(part["curve"], full["curve"][: len(part["curve"])])
            self.assertEqual(part["trades"], full["trades"][: len(part["trades"])])

    def test_costs_reduce_the_result(self):
        paid = self.replay(self.series, MARKET[-1][0])
        with patch.object(engine, "fee", return_value=0), patch.object(engine, "tax", return_value=0):
            free = self.replay(self.series, MARKET[-1][0])
        self.assertLess(paid["return_pct"], free["return_pct"])

    def test_orders_fill_at_the_next_open(self):
        etf = self.replay(self.series, MARKET[-1][0], **study.ETF_ONLY)
        i = MIN_BARS + 1
        self.assertEqual((etf["trades"][0]["day"], etf["trades"][0]["price"]), (MARKET[i][0], self.data["0050.TW"].bars[i][1]))

    def test_delisted_stock_ends_at_its_last_price(self):
        s, end = self.series["2300.TW"], MARKET[-1][0]
        self.assertEqual([study.outcome(s, i, 20, end) for i in (500, 590, 599)], [520, 599, None])
        self.assertIsNone(study.outcome(self.series["2301.TW"], 690, 20, end))
        with patch.object(Series, "verdict", return_value=ENTER):
            last = study.replay(self.series, {y: {"2300.TW"} for y in range(2024, 2027)}, self.start, end, **study.RULES_ONLY)["trades"][-1]
        self.assertEqual((last["side"], last["price"]), ("sell", s.close[-1]))

    def test_replay_moves_the_stop_when_an_order_fills_on_the_dividend_day(self):
        k = 401
        b = [x if i < k else (x[0], *(p - 8 for p in x[1:5]), x[5]) for i, x in enumerate(bars(700, seed=10))]
        s = Series(inputs("2300.TW", b=b, dividends={b[k][0]: 8.0}))
        with patch.object(Series, "verdict", lambda self, i: ENTER if i == k - 1 else "wait"):
            got = study.replay(self.series | {"2300.TW": s}, {2026: {"2300.TW"}, 2025: {"2300.TW"}}, b[k - 2][0], b[k][0], **study.RULES_ONLY)
        self.assertEqual([t["stop"] for t in got["trades"]], [round(s.stop_price(k - 1) - 8, 2)])

    def test_stock_halted_at_the_end_is_not_delisted(self):
        with patch.object(Series, "verdict", return_value=ENTER):
            for last, sold in ((690, False), (650, True)):
                s = Series(inputs("2300.TW", b=bars(700, seed=10)[:last]))
                got = study.replay({k: v for k, v in self.series.items() if k in (INDEX, "0050.TW")} | {"2300.TW": s}, {2026: {"2300.TW"}}, "2026-06-01", MARKET[-1][0], **study.RULES_ONLY)
                self.assertEqual("下市" in got["trades"][-1]["reason"], sold)
                self.assertEqual("2300.TW" in got["state"]["positions"], not sold)

    def test_rule_returns_start_at_the_next_open_and_pay_costs(self):
        s = Series(inputs("2301.TW", b=[(d, o * 1.01, h * 1.02, l, c, v) for d, o, h, l, c, v in bars(700, seed=11)]))  # 開盤比前一天收盤高
        day, i = s.days[300], 300
        row = study.rule_rows(s, {day}, self.universe, MARKET[-1][0])[0]
        self.assertAlmostEqual(row["ret"], (s.close[i + 20] / s.bars[i + 1][1] - 1) * 100 - 0.6)
        self.assertEqual(row["known"], s.days[320])

    def test_forecast_passes_only_with_all_conditions(self):
        def scored(pairs):
            return study.score([{"day": f"{k:04}", "est_pct": e, "actual": a, "average": 0.0, "low_pct": -2, "high_pct": 0.5} for k, (e, a) in enumerate(pairs)], 5)
        good = scored([(0.5, 1), (-0.5, -1)] * 50)
        self.assertEqual((good["passed"], good["direction_pct"], good["always_up_pct"], good["hit_pct"]), (True, 100, 50, 50))
        far = scored([(5, 1), (-5, -1)] * 50)  # 方向全對，但差距比猜 0% 還大
        self.assertEqual((far["passed"], far["direction_pct"], far["t"] >= 2), (False, 100, True))
        lucky = scored([(0.01, 1)] * 60 + [(0.01, -1)] * 39 + [(-0.01, -1)])  # 只多猜對一天，可能是運氣
        self.assertTrue(not lucky["passed"] and lucky["mae_pct"] <= 1 and lucky["direction_pct"] > lucky["always_up_pct"] and lucky["t"] < 2)

    def test_overlapping_periods_count_as_less_evidence(self):
        rng = random.Random(4)
        x = [v for v in (rng.gauss(0.5, 1) for _ in range(40)) for _ in range(4)]
        days = {f"{k:04}": [v] for k, v in enumerate(x)}
        naive = sum(x) / len(x) / (math.sqrt(sum((v - sum(x) / len(x)) ** 2 for v in x)) / len(x))
        self.assertLess(study.clustered(days, 20)[1], naive * 0.7)
        rows = [{"day": d, "ret": r, "good": g} for d, (v,) in days.items() for r, g in ((v, True), (-v, False))]
        self.assertAlmostEqual(study.excess(rows, lambda r: r["good"])[1], study.clustered(days, 20)[1])

    def test_etf_has_its_own_errors_and_its_own_average(self):
        def rows(seed, noise, up):
            rng = random.Random(seed)
            return [{"day": d, "known": d, "x": [rng.gauss(0, 1)] * len(FEATURES), "sigma": 0.1, "move": m, "actual": m * 100}
                    for d in weekdays(1000)[::5] for m in [rng.gauss(up, noise)]]
        with patch.object(study, "TEST_YEAR", 2026):
            (stocks, _), (etf, _) = study.walk_forward(rows(1, 0.1, 0.0), funds := rows(2, 0.01, 0.05), 5)
        width = lambda ps: sum(p["high_pct"] - p["low_pct"] for p in ps) / len(ps)
        self.assertLess(width(etf) * 3, width(stocks))
        past = [r["actual"] for r in funds if r["known"] < "2026"]
        self.assertAlmostEqual(etf[0]["average"], sum(past) / len(past))

    def test_range_learns_only_from_known_outcomes(self):
        days, m = weekdays(400), model()["5"] | {"intercept": 0.0, "coef": [0.0] * len(FEATURES), "average": 0.0}
        def rows(until, wild):  # 20 天後才知道結果
            return [{"day": d, "known": days[min(i + 20, 399)], "x": [None] * len(FEATURES), "sigma": 0.1, "actual": 900.0 if wild else 0.0} for i, d in enumerate(days[:until])]
        years = dict.fromkeys(range(2024, 2027), m)
        wild, outside = study.follow(rows(300, True), years)
        calm, narrow = study.follow(rows(300, False), years)
        self.assertEqual((outside, narrow), (0.02, 0.4))  # 一直猜錯就放寬到底，一直猜對就收窄，但有上下限
        self.assertEqual({p["high_pct"] for p in wild[:21]}, {p["high_pct"] for p in calm[:20]} | {wild[20]["high_pct"]})
        self.assertEqual(wild[19]["high_pct"], calm[19]["high_pct"])
        self.assertGreater(wild[20]["high_pct"], calm[20]["high_pct"])
        part, _ = study.follow(rows(150, True), years)
        self.assertEqual([p["low_pct"] for p in part], [p["low_pct"] for p in wild[:150]])

    def test_one_etf_does_not_count_the_same_move_many_times(self):
        days, m = weekdays(400), model()["5"] | {"intercept": 0.0, "coef": [0.0] * len(FEATURES), "average": 0.0}
        rows = [{"day": d, "known": d, "x": [None] * len(FEATURES), "sigma": 0.1, "actual": 900.0} for d in days[:4]]
        left = lambda *more: study.follow(rows, dict.fromkeys(range(2024, 2027), m), *more)[1]
        self.assertAlmostEqual(left(), 0.04)  # 4 天都落在外面，每次修正 0.05 × 0.8
        self.assertAlmostEqual(left(4), 0.16)  # 4 筆互相重疊，合起來只算一次
        self.assertEqual([round(study.few(0.2, n), 3) for n in (8, 40, 1e9)], [0.02, 0.155, 0.2])  # 獨立的段數越少，範圍越寬

    def test_each_year_is_estimated_without_later_data(self):
        sampled = {d for d in weekdays(2400)[::5]}
        s = Series(inputs(b=bars(2400), market=bars(2400, seed=2)))
        rows = [r for k in range(5) for r in study.samples(s, sampled, {y: {s.symbol} for y in range(2017, 2027)}, END.isoformat())[5]]
        funds = rows[: len(rows) // 5]
        (early, _), _ = study.walk_forward([r for r in rows if r["day"] < "2022"], funds, 5)
        spoiled = [r if r["known"] < "2021" else r | {"move": 0.4, "actual": 50.0} for r in rows]
        (late, _), _ = study.walk_forward(spoiled, funds, 5)
        pick = lambda ps: [(p["day"], p["est_pct"], p["day"] > "2021" or p["low_pct"]) for p in ps if p["day"] < "2022"]  # 範圍在 2021 年當中會繼續修正
        self.assertEqual(pick(early), pick(late))
        self.assertGreater(len(early), 100)

    def test_model_finds_a_real_signal_and_ignores_missing_values(self):
        rng, rows = random.Random(3), []
        for d in weekdays(400):
            for _ in range(10):
                x = [rng.gauss(5, 2) if k < 2 else None for k in range(len(FEATURES))]
                rows.append({"day": d, "x": x, "sigma": 0.1, "move": 0.01 + 0.05 * (x[0] - 5) / 2 + rng.gauss(0, 0.1)})
        m = study.fit(rows, 5)
        self.assertAlmostEqual(m["coef"][0], 0.5 / (1 + 80 * 5 / 2000), delta=0.05)  # 往 0 壓縮過
        self.assertAlmostEqual(m["intercept"], 0.01, delta=0.005)
        self.assertLess(max(map(abs, m["coef"][1:])), 0.05)

    def test_solve(self):
        got = study.solve([[0.0, 2.0], [4.0, 1.0]], [6.0, 11.0])
        self.assertTrue(all(math.isclose(a, b) for a, b in zip(got, [2.0, 3.0])))

    def test_t_value_needs_many_independent_days(self):
        rng = random.Random(1)
        days = {f"{k:04}": [rng.gauss(0.5, 1)] * 60 for k in range(100)}  # 同一天 60 檔一起漲跌只算一筆
        self.assertAlmostEqual(study.clustered(days, 1)[1], 5, delta=2)
        slow = {f"{k:04}": [rng_] for k, rng_ in enumerate(v for v in (rng.gauss(0.3, 1) for _ in range(10)) for _ in range(12))}
        self.assertLess(abs(study.clustered(slow, 60)[1]), 5)

    def test_rules_must_earn_more_than_the_etf(self):
        for t, rules_pct, etf_pct, ok in ((2.5, 120, 100, True), (1.9, 120, 100, False), (2.5, 15, 178, False), (2.5, -5, -20, False)):
            self.assertEqual(study.rules_pass(t, {"return_pct": rules_pct, "drawdown_pct": 1.0}, {"return_pct": etf_pct, "drawdown_pct": 34.0}), ok)

    def test_weekly_run_never_changes_the_decision_about_the_rules(self):
        for luck in (True, False):
            with patch.multiple(study, TEST_YEAR=2026, VERIFY="2026-01-01", rules_pass=lambda *a: luck), patch("sys.stderr"):
                got = study.study(self.series, self.universe)
            self.assertEqual((got["rules"]["passed"], got["rules"]["decided"], got["replay"]["stocks_used"]), (rules.PASSED, rules.DECIDED, rules.PASSED))
            self.assertEqual(tuple(c["key"] for c in got["rules"]["conditions"] if c["used"]), rules.USED)

    def test_what_happens_after_a_find_is_measured_without_the_future(self):
        s = self.series["2305.TW"]
        i, universe = 400, {int(s.days[400][:4]): {"2305.TW"}}
        with patch.object(Series, "finds", lambda self, k: {"volume": 3.0} if k == i else {}):
            rows = study.find_rows(s, universe, s.days[-1])
        event = next(r for r in rows[20] if r["finds"])
        self.assertEqual((event["day"], event["known"]), (s.days[i], s.days[i + 20]))
        paid = s.bars[i + 1][1]  # 隔天開盤才買得到，發生當天和隔天開盤前的漲跌不算
        self.assertAlmostEqual(event["ret"], (s.close[i + 20] / paid - 1) * 100)
        self.assertEqual({r["day"][:4] for r in rows[5]}, {s.days[i][:4]})
        self.assertLessEqual(max(r["known"] for r in rows[60]), s.days[-1])

    def test_find_verdict_finds_a_real_effect_and_ignores_luck(self):
        days, rng = [d for d in weekdays(2400) if d >= "2018"], random.Random(4)

        def rows(effect):
            out = []
            for k, d in enumerate(days[:-20]):
                market = rng.gauss(0, 3)
                for n in range(12):
                    hit = n == k % 12
                    out.append({"day": d, "known": days[k + 20], "finds": {"volume"} if hit else {"low"} if d < study.VERIFY and n == 0 else set(), "ret": market + rng.gauss(effect if hit else 0, 4)})
            return out
        for effect, real in ((2, True), (-2, True), (0, False)):
            sample = rows(effect)
            with patch("sys.stderr"):
                got = study.find_study({20: sample}, days)
            month = got["volume"]["20"]
            self.assertEqual(study.really(month["design"], month["verify"]), real, effect)
            self.assertFalse(got["volume"]["real"])  # 只決定一次，之後的數字不會改變結論
            self.assertAlmostEqual(got["volume"]["20"]["all"]["excess_pct"], effect, delta=0.4)
            self.assertFalse(got["low"]["real"])  # 只在前一段發生過，不算數
            self.assertEqual((got["high"]["20"]["all"]["times"], got["high"]["real"]), (0, False))
        self.assertFalse(study.really({"t": 3.0, "days": 99}, {"t": -3.0, "days": 99}))
        self.assertTrue(study.really({"t": -2.0, "days": 30}, {"t": -2.1, "days": 30}))
        self.assertFalse(study.really({"t": 1.98, "days": 99}, {"t": 2.5, "days": 99}))  # 四捨五入會變 2.0，但沒有達到
        self.assertNotIn(study.aftermath(rows(0), "volume", 20, days)["t"], (0.0, round(study.aftermath(rows(0), "volume", 20, days)["t"], 2)))
        self.assertFalse(study.really({"t": -2.0, "days": 29}, {"t": -2.1, "days": 30}))

    def test_t_value_knows_the_real_distance_between_days(self):
        days, rng = weekdays(1000), random.Random(6)
        values = {d: [rng.gauss(0.1, 1)] for d in days[::50]}  # 隔 50 天，20 天的報酬不會重疊：就是一般的 t 值
        x = [v[0] for v in values.values()]
        mean = sum(x) / len(x)
        self.assertAlmostEqual(study.clustered(values, 20, days)[1], mean / math.sqrt(sum((v - mean) ** 2 for v in x)) * len(x))
        every = {d: [rng.gauss(0.1, 1)] for d in days}
        with patch.object(study, "STEP", 1):  # 天天都有時，和固定間隔的算法一樣
            self.assertAlmostEqual(study.clustered(every, 20, days)[1], study.clustered(every, 20)[1])

    def test_weekly_run_continues_with_old_data_when_the_download_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(SystemExit):
                study.main(folder)  # 沒有研究資料：說清楚就好，不要自己開始下載好幾個小時
            store = Store(folder / "research.db")
            for symbol in (INDEX, "0050.TW"):
                store.save_history(symbol, History(bars(50), {}, {}), "")
            (folder / "study.json").write_text("上次的結果", encoding="utf-8")
            with patch.object(study.research, "main", side_effect=SystemExit("斷線")) as update, patch("sys.stderr"), self.assertRaises(SystemExit) as stop:
                study.main(folder)
            update.assert_called_once_with(folder)
            self.assertIn("不完整", str(stop.exception))
            self.assertEqual((folder / "study.json").read_text(encoding="utf-8"), "上次的結果")
            with patch.object(study.research, "main", side_effect=OSError), patch.object(study, "load", return_value=({INDEX: 1, "0050.TW": 1} | dict.fromkeys(range(60)), {})), \
                    patch.object(study, "study", return_value={"to": "今天"}), patch("sys.stderr"):
                study.main(folder)
            self.assertEqual(json.loads((folder / "study.json").read_text(encoding="utf-8")), {"to": "今天"})

    def test_whole_study_has_the_promised_shape(self):
        with patch.multiple(study, TEST_YEAR=2026, VERIFY="2026-01-01"), patch("sys.stderr"):
            got = study.study(self.series, self.universe)
        json.dumps(got, allow_nan=False)
        self.assertEqual(set(got), {"to", "from", "stocks", "delisted", "model", "forecast_test", "finds", "rules", "replay", "etf"})
        self.assertEqual(set(got["finds"]), {"volume", "high", "low", "buying", "selling"})
        self.assertEqual((got["stocks"], got["delisted"], got["to"]), (12, 1, MARKET[-1][0]))
        self.assertLessEqual(len(got["replay"]["curve"]), 200)
        self.assertEqual(got["replay"]["curve"][-1][0], MARKET[-1][0])
        self.assertEqual(len(estimate(self.series["2301.TW"], got["model"])), 3)
        self.assertEqual(got["replay"]["stocks_used"], got["rules"]["passed"])
        first = next(i for i, b in enumerate(MARKET) if b[0] >= "2026-01-01")
        self.assertLess(got["rules"]["design"]["to"], MARKET[first - 20][0])  # 挑條件時不可以用到驗證期的結果
        self.assertGreaterEqual(got["rules"]["verify"]["from"], "2026-01-01")
        self.assertGreater(got["rules"]["design"]["all"]["stock_days"], 0)


if __name__ == "__main__":
    unittest.main()
