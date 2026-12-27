import json
import math
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from stockmate import engine, study
from stockmate.forecast import FEATURES, HORIZONS, estimate, features, past_moves, realised, share_above, worst_drop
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

    def test_loss_at_the_stop_is_at_most_one_percent_of_all_money(self):
        for noise in (0.001, 0.012, 0.04):
            s = Series(inputs(b=bars(400, noise=noise)))
            for i in range(MIN_BARS, 400, 7):
                c, stop, pct = s.close[i], s.stop_price(i), s.max_position_pct(i)
                self.assertTrue(0 < stop < c and 0 < pct <= 10)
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
        flat = [(d, 50.0, 50.0, 50.0, 50.0, 1) for d in weekdays(30)]
        got = past_moves(Series(inputs(b=b, market=flat[:-1])))  # 大盤晚一天到
        self.assertEqual((got["5"], got["60"], got["up_days20"], got["down_days20"], got["worst_drop_pct"]), (4.0, None, 20, 0, 0.0))
        self.assertAlmostEqual(got["vs_market20"], (128 / 108 - 1) * 100, places=1)
        self.assertEqual(worst_drop([1, 2, 1, 3, 2.4], list("abcde")), {"pct": 50.0, "from": "b", "to": "c"})

    def test_answers_count_dividends(self):
        b = [(d, 100.0, 100.0, 100.0, 100.0 if i < 5 else 95.0, 1) for i, d in enumerate(weekdays(12))]
        s = Series(inputs(b=b, dividends={b[5][0]: 5.0}))
        self.assertAlmostEqual(realised(s, b[2][0], 5), 0.0)
        self.assertIsNone(realised(s, b[8][0], 5))
        self.assertIsNone(realised(s, "2026-12-12", 5))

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

    def test_each_year_is_estimated_without_later_data(self):
        sampled = {d for d in weekdays(2400)[::5]}
        s = Series(inputs(b=bars(2400), market=bars(2400, seed=2)))
        rows = [r for k in range(5) for r in study.samples(s, sampled, {y: {s.symbol} for y in range(2017, 2027)}, END.isoformat())[5]]
        funds = rows[: len(rows) // 5]
        early, _ = study.walk_forward([r for r in rows if r["day"] < "2022"], funds, 5)
        spoiled = [r if r["known"] < "2021" else r | {"move": 0.4, "actual": 50.0} for r in rows]
        late, _ = study.walk_forward(spoiled, funds, 5)
        pick = lambda ps: [(p["day"], p["est_pct"], p["low_pct"]) for p in ps if p["day"] < "2022"]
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

    def test_rules_must_beat_the_etf(self):
        etf = {"return_pct": 100.0, "drawdown_pct": 30.0}
        for t, rules, ok in ((2.5, (120, 40), True), (1.0, (120, 40), False), (2.5, (80, 28), False), (2.5, (90, 15), True), (2.5, (-5, 1), False)):
            self.assertEqual(study.rules_pass(t, dict(zip(("return_pct", "drawdown_pct"), rules)), etf, 5), ok, rules)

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
        self.assertEqual(set(got), {"to", "from", "stocks", "delisted", "model", "forecast_test", "rules", "replay", "etf"})
        self.assertEqual((got["stocks"], got["delisted"], got["to"]), (12, 1, MARKET[-1][0]))
        self.assertLessEqual(len(got["replay"]["curve"]), 200)
        self.assertEqual(got["replay"]["curve"][-1][0], MARKET[-1][0])
        self.assertEqual(len(estimate(self.series["2301.TW"], got["model"])), 3)
        self.assertEqual(got["replay"]["stocks_used"], got["rules"]["passed"])


if __name__ == "__main__":
    unittest.main()
