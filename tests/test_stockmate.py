import json
import math
import random
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from stockmate import llm, sources
from stockmate.analysis import AVOID, ENTER, MIN_BARS, Series, market_trend, report
from stockmate.market import INDEX, TAIPEI, last_settled_day, round_down_to_tick, sell_tax_rate, session
from stockmate.__main__ import autostart
from stockmate.service import UPDATED, Service, load_study
from stockmate.store import Store
from stockmate.web import Server, make_handler


def bars(n, drift=0.001, seed=1, end=date(2026, 12, 24), volume=5_000_000):
    rng, price, out, day = random.Random(seed), 100.0, [], end
    days = []
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    for d in reversed(days):
        old, price = price, price * math.exp(drift + rng.gauss(0, 0.012))
        out.append((d, old, max(old, price) * 1.004, min(old, price) * 0.996, price, volume))
    return out


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TAIPEI)


class MarketTest(unittest.TestCase):
    def test_session(self):
        holidays = {"2026-12-25": "行憲紀念日"}
        for when, index_day, state in [
            ("2026-12-24T08:59", None, "closed"), ("2026-12-24T09:00", None, "open"), ("2026-12-24T13:29", "2026-12-24", "open"),
            ("2026-12-24T13:30", "2026-12-24", "closed"), ("2026-12-25T10:00", None, "closed"), ("2026-12-26T10:00", None, "closed"),
            ("2026-12-24T09:30", "2026-12-23", "closed"),  # 颱風假：大盤沒有今天的報價
        ]:
            self.assertEqual(session(at(when), holidays, index_day)["state"], state, when)

    def test_last_settled_day(self):
        holidays = {"2026-12-25": "行憲紀念日"}
        self.assertEqual(last_settled_day(at("2026-12-24T14:04"), holidays), date(2026, 12, 23))
        self.assertEqual(last_settled_day(at("2026-12-24T14:05"), holidays), date(2026, 12, 24))
        self.assertEqual(last_settled_day(at("2026-12-28T10:00"), holidays), date(2026, 12, 24))

    def test_tick_and_tax(self):
        self.assertEqual([round_down_to_tick("2330.TW", p) for p in (9.999, 49.99, 99.99, 499.9, 999.9, 1003)], [9.99, 49.95, 99.9, 499.5, 999, 1000])
        self.assertEqual(round_down_to_tick("0050.TW", 89.27), 89.25)
        self.assertEqual([sell_tax_rate(s) for s in ("2330.TW", "0050.TW", "00679B.TWO", INDEX)], [0.003, 0.001, 0, 0])


class SourcesTest(unittest.TestCase):
    def test_quote_between_trades_uses_last_trade(self):
        item = {"c": "2330", "n": "台積電", "ex": "tse", "d": "20261224", "tlong": "1798093800000", "z": "-", "trade": {"z": "2120.0"}, "y": "2065", "o": "2100", "h": "2140", "l": "2095", "v": "13512"}
        q = sources.parse_quote(item)
        self.assertEqual((q.symbol, q.day, q.price, q.volume), ("2330.TW", "2026-12-24", 2120, 13_512_000))
        self.assertIsNone(sources.parse_quote(item | {"trade": None}).price)
        self.assertIsNone(sources.parse_quote({"c": "2330", "ex": "tse", "d": ""}))

    def test_holidays_skip_trading_days(self):
        rows = [["2026-01-01", "開國紀念日", ""], ["2026-01-02", "國曆新年開始交易日", ""], ["2026-02-11", "農曆春節前最後交易日", ""]]
        self.assertEqual(sources.parse_holidays({"data": rows}), {"2026-01-01": "開國紀念日"})

    def test_history_merges_latest_price_and_skips_empty_days(self):
        t = [int(at(f"2026-12-{d}T09:00").timestamp()) for d in (22, 23)]
        payload = {"chart": {"result": [{"timestamp": t, "indicators": {"quote": [{"open": [10, None], "high": [11, None], "low": [9, None], "close": [10.5, None], "volume": [100, None]}]},
                   "meta": {"regularMarketTime": int(at("2026-12-24T13:30").timestamp()), "regularMarketPrice": 12, "regularMarketDayHigh": 12.5, "regularMarketDayLow": 11, "regularMarketVolume": 7},
                   "events": {"dividends": {"x": {"date": t[0], "amount": 0.5}}}}]}}
        got, dividends = sources.parse_history(payload)
        self.assertEqual(got, [("2026-12-22", 10, 11, 9, 10.5, 100), ("2026-12-24", 12, 12.5, 11, 12, 7)])
        self.assertEqual(dividends, {"2026-12-22": 0.5})
        with self.assertRaises(ValueError):
            sources.parse_history({"chart": {"error": {"description": "Not Found"}}})

    def test_official_month(self):
        twse = {"data": [["115/12/24", "14,447,000", "1", "2,100.00", "2,140.00", "2,095.00", "2,120.00", "+55", "9"], ["115/12/23", "0", "0", "--", "--", "--", "--", "0", "0"]]}
        self.assertEqual(sources.parse_official_month("2330.TW", twse), [("2026-12-24", 2100, 2140, 2095, 2120, 14_447_000)])
        self.assertEqual(sources.parse_official_month(INDEX, {"data": [["115/12/24", "1", "4", "1", "3"]]}), [("2026-12-24", 1, 4, 1, 3, 0)])

    def test_sectors(self):
        html = '<a href="/class-quote?sectorId=1&amp;exchange=TAI">水泥</a><a href="/class-quote?sectorId=2&amp;exchange=TAI">認購</a><a href="/class-quote?category=AI&amp;categoryLabel=概念股"><b>AI</b></a>'
        self.assertEqual([(s["grp"], s["name"]) for s in sources.parse_sectors(html)], [("上市", "水泥"), ("概念股", "AI")])
        page = json.dumps({"list": [{"symbol": "1101.TW", "symbolName": "台泥", "price": {"raw": "24.25"}, "changePercent": "-3.41%", "turnoverM": "215.5"}], "pagination": {"nextOffset": None}})
        with patch.object(sources, "fetch", return_value=page):
            self.assertEqual(sources.fetch_sector_stocks(";sectorId=1"), [("1101.TW", "台泥", 24.25, -3.41, 215.5)])


    def test_warnings(self):
        twse = {"data": [[1, "115/12/17", "1795", "美時", 1, "連續三次", "115/12/18～115/12/24", "第一次處置", "處置原因\n處置期間", ""]]}
        self.assertEqual(sources.parse_warnings("TWSE", "punish", twse), [("1795.TW", "punish", "2026-12-18", "2026-12-24", "處置原因 處置期間")])
        notice = {"data": [[1, "2412", "中華電", "1", "累積漲幅達35%", "115.12.24", "0.51", "-"]]}
        self.assertEqual(sources.parse_warnings("TWSE", "notice", notice), [("2412.TW", "notice", "2026-12-24", "2026-12-24", "累積漲幅達35%")])
        tpex = [{"Date": "1151223", "SecuritiesCompanyCode": "3259", "DispositionPeriod": "1151224~1151231", "DisposalCondition": "x"}]
        self.assertEqual(sources.parse_warnings("TPEX", "punish", tpex), [("3259.TWO", "punish", "2026-12-24", "2026-12-31", "x")])
        self.assertEqual(sources.parse_warnings("TWSE", "notice", {"stat": "OK"}), [])

    def test_exdates(self):
        twse = {"data": [["116年01月07日", "0056", "高股息", "息", "0", "0", "0", "<p>待公告</p>"], ["115年12月28日", "2412", "中華電", "權息", "0", "0", "0", "1.50000000"]]}
        self.assertEqual(sources.parse_exdates("TWSE", twse), [("0056.TW", "2027-01-07", "息", None), ("2412.TW", "2026-12-28", "權息", 1.5)])
        tpex = [{"ExRrightsExDividendDate": "1151215", "SecuritiesCompanyCode": "00942B", "ExRrightsExDividend": "除息", "CashDividend": "0.06200000"}]
        self.assertEqual(sources.parse_exdates("TPEX", tpex), [("00942B.TWO", "2026-12-15", "息", 0.062)])


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        self.bars = bars(700)
        self.market = market_trend(bars(700, seed=2))

    def test_past_verdicts_never_change_when_new_days_arrive(self):
        full = Series("2330.TW", self.bars, {}, self.market)
        for n in (MIN_BARS, 300, 555):
            self.assertEqual(Series("2330.TW", self.bars[:n], {}, self.market).verdicts, full.verdicts[:n])
        self.assertIn(ENTER, full.verdicts)

    def test_downtrend_and_thin_trading_are_avoided(self):
        self.assertEqual(Series("2330.TW", bars(400, drift=-0.004), {}, self.market).verdicts[-1], AVOID)
        self.assertEqual(set(Series("2330.TW", bars(400, volume=1000), {}, self.market).verdicts[MIN_BARS:]), {AVOID})

    def test_report(self):
        r = report(Series("2330.TW", self.bars, {}, self.market))
        self.assertLess(r["stop"], r["close"])
        self.assertTrue(all(c["why"] and c["need"] for c in r["checks"]))
        self.assertLessEqual(r["max_position_pct"] * -r["stop_pct"], 110)  # 跌到停損約賠總資金 1%
        for f in r["forecast"]:
            self.assertTrue(f["low"] < f["q25"] < f["q75"] < f["high"])
            self.assertTrue(f["fall_pct"] < 0 < f["rise_pct"] < (f["high"] / r["close"] - 1) * 100)
        self.assertIsNone(report(Series("2330.TW", self.bars[:MIN_BARS - 1], {}, self.market))["verdict"])
        self.assertIsNone(report(Series("2330.TW", [], {}, {}))["as_of"])
        json.dumps(r, allow_nan=False)

    def test_range_calibration_learns_only_from_known_outcomes(self):
        calm, wild = bars(900), bars(1500, seed=3)
        price, mixed = calm[-1][4], list(calm)
        for i, b in enumerate(wild[900:]):  # 後段波動突然忽大忽小
            price *= math.exp((b[4] / b[1] - 1) * (4 if i // 40 % 2 else 1))
            mixed.append((f"x{i:04}", price, price, price, price, 5_000_000))
        full = Series("2330.TW", mixed, {}, {})
        outside, misses = full.calibrate(5)
        self.assertAlmostEqual(sum(misses) / len(misses), 0.2, delta=0.04)
        self.assertNotEqual(outside, 0.2)
        early = Series("2330.TW", mixed[:1100], {}, {}).calibrate(5)[1]
        self.assertEqual(early, misses[: len(early)])  # 之後的股價不影響以前的預測

    def test_flat_price_does_not_crash(self):
        json.dumps(report(Series("2330.TW", [(b[0], 10, 10, 10, 10, 0) for b in self.bars], {}, self.market)), allow_nan=False)

    def test_backtest_trades_the_day_after_the_signal(self):
        s = Series(INDEX, self.bars[: MIN_BARS + 61], {}, {})
        n = len(s.close)
        s.verdicts = [None] * n
        s.verdicts[150], s.verdicts[160] = ENTER, AVOID  # 151 收盤買、161 收盤賣
        got = s.backtest()["rule"]["return_pct"]
        self.assertAlmostEqual(got, ((s.close[161] / s.close[151]) * (1 - 0.0004) ** 2 - 1) * 100, delta=0.06)

    def test_dividends_count_as_return(self):
        with_dividend = Series("2330.TW", self.bars, {self.bars[-1][0]: 5}, self.market)
        self.assertGreater(with_dividend.total[-1], Series("2330.TW", self.bars, {}, self.market).total[-1])


class LLMTest(unittest.TestCase):
    def test_unknown_numbers(self):
        self.assertEqual(llm.unknown_numbers("站回 2,341 元，約 9.4%，等 3 天，目標 2500", "半年線 2341.12，-9.4%"), ["2500"])

    def test_facts_do_the_arithmetic_for_the_model(self):
        market = market_trend(bars(700, seed=2))
        r = report(Series("2330.TW", bars(700), {}, market)) | {"max_position_pct": 17}
        r["history"][r["verdict"]] = {"days": 9, "mean_pct": -0.5, "up_pct": 46}
        text = llm.facts("台積電", r, None, "股價 500 元，我有 20 萬元能買多少？")
        self.assertIn("總資金是 20 萬，這檔最多放 34,000 元（3.4 萬元）", text)
        self.assertNotIn("總資金是 500", text)
        self.assertIn("平均賠 0.5%", text)
        missing = [c["title"] for c in r["checks"] if not c["ok"]]
        self.assertIn(f"還沒達到的條件共 {len(missing)} 個" if missing else "所有條件都達到了", text)

    def test_facts_use_the_users_own_buy_price(self):
        r = report(Series("2330.TW", bars(700), {}, market_trend(bars(700, seed=2)))) | {"close": 95, "stop": 77}
        held = {"price": 100, "stop": 90, "rights": None}
        for change, expected in (({}, "還沒跌到，照原本的計畫先不用賣"), ({"stop": 95}, "已經跌到停損價，照原本的計畫該考慮賣出")):
            text = llm.facts("台積電", r | {"held": held | change}, None)
            self.assertIn("買進價 100，現在 95，賠 5.0%", text)
            self.assertIn(expected, text)
            self.assertNotIn("77", text.replace("177", ""))  # 不可以同時出現新買進的人的停損價
        text = llm.facts("台積電", r | {"held": held | {"stop": 0, "rights": "2026-12-28"}}, None)
        self.assertIn("重新記一次", text)
        self.assertNotIn("賠 5.0%", text)  # 除權後舊的買進價不能拿來算賺賠
        self.assertIn("停損價（跌到這裡就先賣掉）：77", llm.facts("台積電", r | {"held": None}, None))

    @unittest.skipUnless(os.name == "nt", "用 Windows 內建的簡轉繁")
    def test_simplified_characters_are_converted(self):
        self.assertEqual(llm.traditional("落在这个範圍，有风险，台積電 80%"), "落在這個範圍，有風險，台積電 80%")

    def test_only_local_address(self):
        with patch.object(llm, "DOTENV", Path("missing")):
            for url in ("http://example.com:11434", "https://127.0.0.1", "http://127.0.0.1@example.com"):
                with patch.dict("os.environ", {"LOCAL_LLM_URL": url}), self.assertRaises(llm.LLMError):
                    llm.settings()


class AppTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now = at("2026-12-24T15:00")
        for p in (patch("stockmate.service.now", lambda: self.now), patch.object(sources, "fetch_quotes", return_value={}), patch("stockmate.service.notify"), patch.object(llm, "stream", side_effect=llm.LLMError("沒開")), patch.object(sources, "fetch_warnings", return_value=[]), patch.object(sources, "fetch_exdates", return_value=[]),
                  patch.object(sources, "fetch_official_month", return_value=[]), patch.object(sources, "fetch_history", side_effect=lambda s, years=10: (bars(300), {}))):
            p.start()
            self.addCleanup(p.stop)
        self.service = Service(Store(self.dir / "market.db"))

    def serve(self):
        server = Server(("127.0.0.1", 0), make_handler(self.service))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, port, method, path, body=None, headers={}):
        c = HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, body, headers)
        res = c.getresponse()
        out = res.status, res.read().decode()
        c.close()
        return out

    def test_old_watchlist_is_imported_without_touching_the_old_file(self):
        old = self.dir / "stockmate.db"
        c = sqlite3.connect(old)
        c.execute("CREATE TABLE watchlist (symbol TEXT, name TEXT, added_at TEXT)")
        c.execute("INSERT INTO watchlist VALUES ('4571.TW', '鈞興-KY', '2026')")
        c.commit()
        c.close()
        before = old.read_bytes()
        store = Store(self.dir / "new.db", legacy=old)
        self.assertEqual([r["symbol"] for r in store.rows("SELECT symbol FROM watchlist")], ["4571.TW"])
        self.assertEqual(old.read_bytes(), before)
        store.rows("DELETE FROM watchlist")
        self.assertEqual(Store(self.dir / "new.db", legacy=old).rows("SELECT * FROM watchlist"), [])  # 只帶入一次

    def test_unfinished_day_is_not_analysed_until_settled(self):
        self.now = at("2026-12-24T11:00")
        self.assertEqual(self.service.stock("2330.TW")["as_of"], "2026-12-23")
        self.now = at("2026-12-24T14:10")
        self.assertEqual(self.service.stock("2330.TW")["as_of"], "2026-12-24")

    def test_missing_day_is_filled_from_official_source(self):
        gap = [b for b in bars(300) if b[0] != "2026-12-23"]
        with patch.object(sources, "fetch_history", return_value=(gap, {})), patch.object(sources, "fetch_official_month", return_value=[b for b in bars(300) if b[0][:7] == "2026-12"]):
            self.service.stock("2330.TW")
        self.assertEqual(self.service.store.history("2330.TW")[0][-3:], bars(300)[-3:])

    def test_source_failure_keeps_old_history(self):
        self.now = at("2026-12-23T15:00")
        self.service.stock("2330.TW")
        self.now = at("2026-12-24T15:00")
        self.service._tried.clear()
        with patch.object(sources, "fetch_history", side_effect=OSError("down")) as fetch:
            self.assertEqual(self.service.stock("2330.TW")["as_of"], "2026-12-23")
            self.service.stock("2330.TW")
            self.assertEqual(fetch.call_count, 2)  # 個股與大盤各一次，30 分鐘內不再重試
            with self.assertRaises(OSError):
                self.service.stock("2317.TW")

    def test_failed_sector_update_keeps_old_data(self):
        sector = {"key": "a", "grp": "上市", "name": "水泥"}
        good = [(1, sector, [("1101.TW", "台泥", 24.0, 1.0, 5.0), ("1102.TW", "亞泥", 30.0, -3.0, 5.0)])]
        for result in (good, [(1, sector, None)]):
            with patch.object(sources, "fetch_all_sectors", return_value=iter(result)):
                self.service._load_sectors()
            self.assertEqual([(s["avg_pct"], s["up"], s["down"]) for s in self.service.sectors()], [(-1.0, 1, 1)])
        self.assertTrue(self.service.sector_job["error"])
        self.assertFalse(self.service.sector_job["running"])
        self.assertEqual(self.service.search("台")[0]["symbol"], "1101.TW")

    def test_study_is_redone_weekly_only_when_market_is_closed(self):
        self.service.study = self.service.study | {"to": "2026-12-17"}
        with patch("stockmate.service.run_python") as run:
            for when, calls in (("2026-12-24T10:00", 0), ("2026-12-23T20:00", 0), ("2026-12-24T20:00", 1), ("2026-12-24T20:01", 1)):
                self.now = at(when)
                self.service._update_study()
                self.assertEqual(run.call_count, calls, when)

    def test_broken_or_older_study_file_is_ignored(self):
        path = self.dir / "study.json"
        shipped = load_study(path)
        for text, to in (("{", shipped["to"]), ("{}", shipped["to"]), (json.dumps(shipped | {"to": "2000-01-01"}), shipped["to"]), (json.dumps(shipped | {"to": "2999-01-01"}), "2999-01-01")):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(load_study(path)["to"], to)

    def test_new_code_restarts_only_when_safe(self):
        self.service.code = {"old.py": 0.0}
        with patch("stockmate.service.os._exit") as leave, patch("stockmate.service.run_python") as check, patch("stockmate.service.code_files", return_value={"web.py": 1.0}):
            self.service._apply_new_code()  # 沒有人看著，不可以結束
            self.service.supervised = True
            self.service.answering.add(1)
            self.service._apply_new_code()  # AI 還在回答
            self.service.answering.clear()
            check.side_effect = subprocess.CalledProcessError(1, "python")
            with self.assertRaises(subprocess.CalledProcessError):
                self.service._apply_new_code()  # 新程式有錯
            leave.assert_not_called()
            check.side_effect = None
            self.service._apply_new_code()
            leave.assert_called_once_with(UPDATED)

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_autostart_and_single_instance(self):
        autostart(True, self.dir)
        self.assertIn("-m stockmate", (self.dir / "StockMate.cmd").read_text(encoding="mbcs"))
        autostart(False, self.dir)
        self.assertFalse((self.dir / "StockMate.cmd").exists())
        with self.assertRaises(OSError):
            Server(("127.0.0.1", self.serve()), make_handler(self.service))

    def quote(self, symbol, price, day="2026-12-24"):
        return sources.Quote(symbol, symbol, day, f"{day}T10:00:00+08:00", price, 100, 100, 100, 100, 1)

    def test_stop_alert_fires_once_a_day_at_the_fixed_stop(self):
        self.service.buy("2412.TW", 100)
        stop = self.service.holdings()["2412.TW"]["stop"]
        self.assertTrue(80 <= stop < 100)
        self.assertIn("2412.TW", [w["symbol"] for w in self.service.watchlist()])
        with patch("stockmate.service.notify") as sent:
            for price, day, today, total in ((stop + 0.1, "24", "24", 0), (None, "24", "24", 0), (stop - 5, "23", "24", 0), (stop, "24", "24", 1), (stop - 5, "24", "24", 1), (stop, "28", "28", 2)):
                self.now = at(f"2026-12-{today}T10:00")
                self.service.quotes = {"2412.TW": self.quote("2412.TW", price, f"2026-12-{day}")}
                self.service._check_stops()
                self.assertEqual(sent.call_count, total, (price, day))
            self.service.sold("2412.TW")
            self.now = at("2026-12-29T10:00")
            self.service.quotes = {"2412.TW": self.quote("2412.TW", 1, "2026-12-29")}
            self.service._check_stops()
            self.assertEqual(sent.call_count, 2)
        with patch("stockmate.service.notify") as sent:  # 買進價填錯再改，當天要能重新通知
            self.now = at("2026-12-30T10:00")
            self.service.quotes = {"2412.TW": self.quote("2412.TW", 150, "2026-12-30")}
            self.service.buy("2412.TW", 200)
            self.service._check_stops()
            self.service.buy("2412.TW", 100)
            self.service.quotes = {"2412.TW": self.quote("2412.TW", 70, "2026-12-30")}
            self.service._check_stops()
            self.assertEqual(sent.call_count, 2)
        for bad in (0, -1, None, "100", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.service.buy("2412.TW", bad)

    def test_predictions_are_fixed_and_checked_when_due(self):
        self.service.watch("2412.TW")
        self.now = at("2026-12-10T15:00")
        past = [b for b in bars(300) if b[0] <= "2026-12-10"]
        with patch.object(sources, "fetch_history", return_value=(past, {})):
            self.service.stock("2412.TW")
            self.service._track_predictions()
        made = self.service.store.rows("SELECT * FROM predictions WHERE symbol = '2412.TW' ORDER BY days")
        self.assertEqual([(p["day"], p["days"], p["due"]) for p in made], [("2026-12-10", d, None) for d in (5, 20, 60)])
        self.service.unwatch("2412.TW")

        self.now = at("2026-12-24T15:00")
        self.service._track_predictions()  # 資料還停在 12-10，不可以補記
        self.assertEqual(len(self.service.store.rows("SELECT DISTINCT day FROM predictions")), 1)
        self.service._tried.clear()
        split = [(d, *(x / 2 for x in prices), v) for d, *prices, v in bars(300)]  # 期間內一股分割成兩股
        with patch.object(sources, "fetch_history", return_value=(split, {})):
            self.service._update_history()
        self.service._track_predictions()
        with patch.object(self.service.store, "rows", wraps=self.service.store.rows) as query:
            self.service._track_predictions()
            self.assertFalse([c for c in query.call_args_list if "FROM bars" in c.args[0]])  # 沒有新股價就不重查
        done = self.service.store.rows("SELECT * FROM predictions WHERE symbol = '2412.TW' ORDER BY days")
        expected = {b[0]: b[4] for b in bars(300)}
        self.assertEqual((done[0]["due"], done[0]["low"], done[1]["due"]), ("2026-12-17", made[0]["low"], None))
        self.assertAlmostEqual(done[0]["actual"], expected["2026-12-17"], places=2)
        span = self.service.track_record()["spans"][5]
        self.assertEqual(span["checked"], sum(1 for p in self.service.store.rows("SELECT * FROM predictions WHERE days = 5 AND due IS NOT NULL")))

    def test_warnings_expire(self):
        rows = [("2330.TW", "notice", "2026-12-24", "2026-12-24", "a"), ("2330.TW", "punish", "2026-12-24", "2026-12-29", "b"), ("2412.TW", "notice", "2026-12-23", "2026-12-23", "c")]
        with patch.object(sources, "WARNING_URLS", {("TWSE", "notice"): ""}), patch.object(sources, "fetch_warnings", return_value=rows):
            self.service._update_warnings()
        for when, expected in (("2026-12-24T20:00", {"2330.TW": "punish"}), ("2026-12-29T20:00", {"2330.TW": "punish"}), ("2026-12-30T20:00", {})):
            self.now = at(when)
            self.assertEqual({s: w["kind"] for s, w in self.service.warnings().items()}, expected, when)

    def test_notice_stays_until_that_market_publishes_a_new_list(self):
        def add(*rows):
            with self.service.store.db() as c:
                c.executemany("INSERT INTO warnings VALUES (?, 'notice', ?, ?, '')", [(s, d, d) for s, d in rows])
        add(("2412.TW", "2026-12-23"), ("5483.TWO", "2026-12-23"))
        self.now = at("2026-12-24T14:30")  # 收盤了，今天的名單還沒公布
        self.assertEqual(set(self.service.warnings()), {"2412.TW", "5483.TWO"})
        add(("2330.TW", "2026-12-24"))  # 上市的先公布
        self.assertEqual(set(self.service.warnings()), {"2330.TW", "5483.TWO"})
        with self.service.store.db() as c:
            c.executemany("INSERT INTO picks VALUES (?, '', 1, 1, 1, 1)", [("2330.TW",), ("2412.TW",)])
        self.assertEqual([p["symbol"] for p in self.service.today()["picks"]], ["2412.TW"])  # 選股後才公布的也要拿掉

    def test_exdate_notice_and_stop_adjustment(self):
        self.service.holidays = {"2026-12-25": "行憲紀念日"}
        self.service.buy("2412.TW", 100)
        stop = self.service.holdings()["2412.TW"]["stop"]
        rows = [("2412.TW", "2026-12-28", "息", 4.0), ("9999.TW", "2026-12-28", "息", 1.0)]
        with patch.object(sources, "fetch_exdates", return_value=rows), patch("stockmate.service.notify") as sent:
            self.service._update_exdates()
            self.service._update_exdates()
            self.assertEqual(sent.call_count, 1)  # 12-28 是下一個交易日；沒有自選的不通知
            self.assertEqual(self.service.holdings()["2412.TW"]["stop"], stop)
            self.now = at("2026-12-28T10:00")
            self.assertEqual(self.service.holdings()["2412.TW"]["stop"], round(stop - 4, 2))
            self.service.quotes = {"2412.TW": self.quote("2412.TW", stop - 1, "2026-12-28")}
            self.service._check_stops()
            self.assertEqual(sent.call_count, 1)  # 只是扣掉股利，不算跌破
            with self.service.store.db() as c:
                c.execute("INSERT INTO dividends VALUES ('2412.TW', '2026-12-28', 4.0)")
            self.assertEqual(self.service.holdings()["2412.TW"]["dividends"], 4)  # 兩個來源都有時不重複扣

    def test_stock_dividend_asks_for_a_new_price_instead_of_a_stop_alert(self):
        self.service.buy("2412.TW", 100)
        with self.service.store.db() as c:
            c.execute("INSERT INTO exdates VALUES ('2412.TW', '2026-12-28', '權息', 1)")
        with patch("stockmate.service.notify") as sent:
            for day in ("28", "29"):  # 隔天股價仍是除權後的價格，也不能誤報
                self.now = at(f"2026-12-{day}T10:00")
                self.service.quotes = {"2412.TW": self.quote("2412.TW", 60, f"2026-12-{day}")}
                self.service._check_stops()
            self.assertEqual([c.args[0] for c in sent.call_args_list], ["2412.TW 除權，請重新記買進價"])
            self.service.buy("2412.TW", 70)
            self.service._check_stops()
            self.assertEqual(sent.call_args.args[0], "2412.TW 跌到停損價")

    def test_scan_lists_only_matching_stocks_once_a_day(self):
        names = ["1001.TW", "1002.TW", "1003.TW", "1004.TW", "0050.TW"]
        with patch.object(sources, "fetch_all_sectors", return_value=iter([(1, {"key": "a", "grp": "上市", "name": "x"}, [(s, s, 1.0, 1.0, 9.0) for s in names])])):
            self.service._load_sectors()
        with self.service.store.db() as c:
            c.execute("INSERT INTO warnings VALUES ('1003.TW', 'notice', '2026-12-24', '2026-12-24', '')")
        good = {"long": True, "short": True, "cool": True, "calm": True, "liquid": True}
        for market, ready in ((False, 0), (True, 1)):
            def checks(series, i, market=market):
                return good | {"market": market, "short": series.symbol != "1002.TW"}
            with patch("stockmate.service.Series.checks", checks), patch.object(sources, "fetch_history", side_effect=lambda s, years=10: (bars(300), {})) as fetch:
                self.service.analysis(INDEX)
                self.service._scan()
                calls = fetch.call_count
                self.service._tried.clear()
                self.service._scan()
                self.assertEqual(fetch.call_count, calls)  # 同一天不重抓
            self.assertEqual([(p["symbol"], p["ready"]) for p in self.service.today()["picks"]], [("1001.TW", ready), ("1004.TW", ready)])
            with self.service.store.db() as c:
                c.execute("DELETE FROM scans")
        with patch.object(sources, "fetch_history", side_effect=OSError("down")), self.assertRaises(RuntimeError):
            self.service._scan()
        self.assertEqual(len(self.service.today()["picks"]), 2)  # 抓不到時保留上次的結果

    def test_failure_stays_visible_until_the_step_really_succeeds(self):
        with patch.object(sources, "WARNING_URLS", {("TWSE", "notice"): ""}), patch.object(sources, "fetch_exdates", side_effect=OSError("down")), \
                patch.object(sources, "fetch_warnings", side_effect=OSError("down")), patch.object(sources, "fetch_all_sectors", return_value=iter([])):
            steps = (("警示", self.service._update_warnings), ("除權息", self.service._update_exdates))
            self.service._run(*steps)
            self.service._run(*steps)  # 還沒到重試時間，只是跳過
            self.assertEqual(set(self.service.errors), {"警示", "除權息"})
        self.service._tried.clear()
        self.service._run(*steps)
        self.assertEqual(self.service.errors, {})

    def test_changed_verdicts_are_sent_in_one_notice_per_day(self):
        for symbol in (INDEX, "2330.TW", "2317.TW"):
            series, result = self.service.analysis(symbol) and self.service._cache[symbol][1:]
            result["verdict"], series.verdicts[-2] = (AVOID, ENTER) if symbol != "2317.TW" else (ENTER, ENTER)
        with patch("stockmate.service.notify") as sent:
            self.service._notify_changes()
            self.service._notify_changes()
        self.assertEqual(sent.call_count, 1)
        self.assertIn("台積電：「可以考慮買」變成「先不要買」", sent.call_args.args[1])
        self.assertNotIn("鴻海", sent.call_args.args[1])

    def test_late_index_does_not_look_like_a_falling_market(self):
        late = {"on": True}
        def fetch(symbol, years=10):
            return ([b for b in bars(300, drift=0.004) if symbol != INDEX or not late["on"] or b[0] < "2026-12-24"], {})
        with self.service.store.db() as c:
            c.execute("INSERT INTO sectors VALUES ('a', '上市', 'x', 1, 1, 1, 0, '2026-12-24T14:40:00+08:00')")
            c.execute("INSERT INTO sector_stocks VALUES ('a', '1001.TW', 'x', 1, 1, 9)")
        with patch.object(sources, "fetch_history", side_effect=fetch):
            market = {c["key"]: c["ok"] for c in self.service.analysis("2330.TW")[1]["checks"]}["market"]
            self.assertTrue(market)  # 先沿用前一天的大盤，不可以當成轉弱
            self.service._scan()
            self.assertIsNone(self.service.today()["scan"])  # 等大盤資料到了才選股
            late["on"] = False
            self.service._tried.clear()
            self.service.analysis(INDEX)
            self.service._scan()
            self.assertEqual(self.service.today()["scan"]["scanned"], 1)

    def test_digest_is_written_once_from_computed_facts(self):
        with self.service.store.db() as c:
            c.execute("DELETE FROM watchlist WHERE symbol != '2330.TW'")
            c.execute("INSERT INTO warnings VALUES ('2330.TW', 'punish', '2026-12-24', '2026-12-29', '')")
            c.execute("INSERT INTO exdates VALUES ('2330.TW', '2026-12-28', '息', 5)")
        self.service.analysis(INDEX)
        self.service.analysis("2330.TW")
        series, result = self.service._cache["2330.TW"][1:]
        result["verdict"], series.verdicts[-2] = AVOID, ENTER
        index = self.service._cache[INDEX][1]
        index.verdicts[-2] = index.verdicts[-1]
        self.now = at("2026-12-24T14:44")
        self.service._write_digest()
        self.assertIsNone(self.service.digest_error)  # 還沒到時間
        self.now = at("2026-12-24T14:45")
        self.service._write_digest()
        self.assertEqual((self.service.today()["digest"], self.service.today()["digest_error"]), (None, "沒開"))
        self.service._tried.clear()
        with patch.object(llm, "stream", side_effect=lambda _: iter(["今天", "目標 98765"])) as ask:
            self.service._write_digest()
            self.service._tried.clear()
            self.service._write_digest()
            self.assertEqual(ask.call_count, 1)
            with self.service.store.db() as c:
                c.execute("DELETE FROM digests")
            self.service.watch("2412.TW")  # 停牌：沒有當天的資料
            self.service.analysis("2412.TW")[1]["as_of"] = "2026-12-23"
            for when, total in (("15:59", 1), ("16:00", 2)):
                self.now = at(f"2026-12-24T{when}")
                self.service._tried.clear()
                self.service._write_digest()
                self.assertEqual(ask.call_count, total, when)
            self.service.unwatch("2412.TW")
            with self.service.store.db() as c:
                c.execute("DELETE FROM digests")
            with patch.object(self.service, "_summary", return_value=(["x"], [])):
                self.service._tried.clear()
                self.service._write_digest()
            self.assertEqual(ask.call_count, 2)  # 沒有變化就不叫 AI
            with self.service.store.db() as c:
                c.execute("INSERT INTO digests VALUES ('2026-12-24', '今天目標 98765', '[\"98765\"]')")
        today = self.service.today()
        self.assertEqual((today["digest"]["text"], today["digest"]["unknown"]), ("今天目標 98765", ["98765"]))
        self.assertEqual(today["events"], ["台積電：判斷從「可以考慮買」變成「先不要買」", "台積電：是處置股，交易所限制買賣到 2026-12-29，想賣時不一定能馬上賣掉",
                                           "台積電：2026-12-28 才除息，到那天股價會先扣掉股利，那天看起來下跌是正常的，和今天的漲跌無關"])
        self.assertNotIn("沒有變化", ask.call_args[0][0])
        for event in today["events"]:
            self.assertIn(event.split("：", 1)[1], ask.call_args[0][0])

    def test_http(self):
        port = self.serve()
        self.assertEqual(self.call(port, "GET", "/")[0], 200)
        self.assertEqual(self.call(port, "GET", "/../web.py")[0], 404)
        self.assertEqual(self.call(port, "GET", "/api/live", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call(port, "GET", "/api/stock?symbol=bad")[0], 400)
        for body, headers, status in [('{"symbol":"2412.TW"}', {}, 200), ('{"symbol":"2882.TW"}', {"Origin": "http://evil.example"}, 403), ("[]", {}, 400), ("{", {}, 400), ('{"symbol":5}', {}, 400), ("x" * 20000, {}, 413)]:
            self.assertEqual(self.call(port, "POST", "/api/watch", body, headers)[0], status, body[:20])
        symbols = [w["symbol"] for w in self.service.watchlist()]
        self.assertIn("2412.TW", symbols)
        self.assertNotIn("2882.TW", symbols)

    def test_ask_streams_and_reports_errors(self):
        port = self.serve()
        with patch.object(llm, "stream", return_value=(t for t in ("先等等，", "目標 98765"))):
            status, text = self.call(port, "POST", "/api/ask", '{"symbol":"2330.TW"}')
        self.assertEqual((status, [json.loads(x) for x in text.splitlines()]), (200, [{"t": "先等等，"}, {"t": "目標 98765"}, {"done": True, "unknown": ["98765"]}]))

        def broken(prompt):
            raise llm.LLMError("連不到 Ollama")
            yield
        with patch.object(llm, "stream", broken):
            self.assertIn("連不到 Ollama", self.call(port, "POST", "/api/ask", '{"symbol":"2330.TW"}')[1])


if __name__ == "__main__":
    unittest.main()
