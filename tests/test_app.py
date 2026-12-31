"""自動排程、練習帳戶、教練、網頁與本機 AI 的測試。資料來源都是假的，不連網。"""

import json
import math
import os
import random
import re
import socket
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from stockmate import coach, engine, llm, sources
from stockmate.__main__ import autostart
from stockmate.market import INDEX, TAIPEI
from stockmate.practice import reference_price
from stockmate.service import UPDATED, Service, error_ratio, load_study
from stockmate.sources import History, Quote
from stockmate.store import Store
from stockmate.web import Server, make_handler

HOLIDAYS = {"2026-12-25": "行憲紀念日"}
STOCKS = [f"{1101 + i}.TW" for i in range(60)]
ANSWERS = {"savings": 100000, "monthly": 5000, "buffer": "yes", "years": "10+", "loss": 20}
END = date(2027, 1, 15)


EVENING = []


def moment(text):
    return datetime.fromisoformat(text).replace(tzinfo=TAIPEI)


def weekdays(n):
    out, day = [], END
    while len(out) < n:
        if day.weekday() < 5 and day.isoformat() not in HOLIDAYS and day.isoformat() != "2027-01-01":
            out.append(day.isoformat())
        day -= timedelta(days=1)
    return out[::-1]


DAYS = weekdays(330)


def make_bars(symbol, drift=0.001, noise=0.012):
    rng, price, out = random.Random(symbol), 100.0, []
    for d in DAYS:
        old = price
        price = round(price * math.exp(max(-0.09, min(0.09, drift + rng.gauss(0, noise)))), 2)
        out.append((d, old, round(max(old, price) * 1.004, 2), round(min(old, price) * 0.996, 2), price, 5_000_000 + STOCKS.index(symbol) * 10000 if symbol in STOCKS else 9_000_000))
    return out


ALL = {s: make_bars(s) for s in [INDEX, "0050.TW", "006208.TW", "2330.TW", "2317.TW", "2412.TW", *STOCKS]}


class Market:
    """假的資料來源：只給「現在」已經公布的資料，並記下被問了幾次。"""

    def __init__(self, app):
        self.app, self.bars, self.asked = app, {s: list(b) for s, b in ALL.items()}, []
        self.dividends, self.splits, self.down, self.missing = {}, {}, set(), set()
        self.night = True

    def visible(self, day):
        return moment(f"{day}T14:00") <= self.app.now

    def ask(self, name, *args):
        self.asked.append((name, *args))
        if name in self.down:
            raise OSError("連不上")

    def history(self, symbol, years=10):
        self.ask("history", symbol)
        if symbol not in self.bars:
            raise ValueError("Yahoo 沒有這檔的資料")
        started = [b for b in self.bars[symbol] if moment(f"{b[0]}T09:00") <= self.app.now and (symbol, b[0]) not in self.missing]
        return History(started, dict(self.dividends.get(symbol, {})), dict(self.splits.get(symbol, {})))

    def prices(self, day):
        self.ask("prices", day)
        if day not in DAYS or not self.visible(day):
            return [], {}, []
        k, rows = DAYS.index(day), []
        for s, b in self.bars.items():
            if s != INDEX:
                _, o, h, low, c, v = b[k]
                rows.append((s, f"公司{s[:4]}", o, h, low, c, v, c * v, None if day in self.dividends.get(s, {}) else round((c / b[k - 1][4] - 1) * 100, 2)))
        up = {"up": 40, "down": 20, "flat": 5, "limit_up": 1, "limit_down": 0}
        return rows, {"TW": up, "TWO": up}, [("TW", "水泥工業", 100.0, 1.5)]

    def file(self, name, row):
        def fetch(day):
            self.ask(name, day)
            return [(s, *row) for s in self.bars if s != INDEX] if self.visible(day) and (self.night or day < self.app.now.date().isoformat()) else []
        return fetch

    def quotes(self, symbols):
        self.ask("quotes", *symbols)
        return {s: self.app.quote(s) for s in symbols if s in self.bars}


class AppCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now = moment("2026-12-23T23:00")
        self.market = m = Market(self)
        self.live = {}
        fakes = {"fetch_quotes": m.quotes, "fetch_history": m.history, "fetch_market_prices": m.prices, "fetch_official_month": lambda s, month: [b for b in m.bars[s] if b[0][:7] == month and m.visible(b[0])],
                 "fetch_market_chips": m.file("chips", (1000, 500)), "fetch_market_margin": m.file("margin", (900,)), "fetch_market_valuation": m.file("valuation", (15.0, 2.0, 4.0)),
                 "fetch_warnings": lambda: [], "fetch_exdates": lambda: [], "fetch_holidays": lambda year: {d: n for d, n in HOLIDAYS.items() if d[:4] == str(year)} | ({"2027-01-01": "元旦"} if year == 2027 else {}),
                 "fetch_companies": lambda: [(s, f"公司{s[:4]}", "ETF" if s.startswith("00") else "水泥工業", "TW") for s in ALL if s != INDEX], "fetch_latest_revenue": lambda: [], "fetch_breadth": lambda s: None,
                 "fetch_finmind": lambda kind, symbol, start: []}
        self.sent = []
        for p in [patch("stockmate.service.now", lambda: self.now), patch("stockmate.service.notify", lambda *a: self.sent.append(a)), patch.object(llm, "stream", side_effect=llm.LLMError("沒開"))] + [patch.object(sources, k, v) for k, v in fakes.items()]:
            p.start()
            self.addCleanup(p.stop)
        connect = sqlite3.connect

        def fast(*args, **kwargs):  # 測試用的暫存檔不必等硬碟真的寫完
            conn = connect(*args, **kwargs)
            conn.execute("PRAGMA synchronous = OFF")
            return conn
        p = patch("sqlite3.connect", fast)
        p.start()
        self.addCleanup(p.stop)
        self.service = self.start(Store(self.dir / "assistant.db"))

    def start(self, store):
        service = Service(store)
        self.addCleanup(service._loader.shutdown)
        self.addCleanup(service._open.close)
        return service

    def quote(self, symbol, price=None, day=None):
        """現在看得到的報價；self.live 可以指定盤中價。"""
        started = [k for k, d in enumerate(DAYS) if moment(f"{d}T09:00") <= self.now]
        k = DAYS.index(day) if day else started[-1]
        d, o, h, low, c, v = self.market.bars[symbol][k]
        price = price or self.live.get(symbol, c)
        return Quote(symbol, symbol, d, f"{d}T10:00:00+08:00", price, self.market.bars[symbol][k - 1][4], o, max(h, price), min(low, price), v)

    def tick(self, when=None, times=2):
        """時間到了，讓三條執行緒各做幾輪。"""
        if when:
            self.now = moment(when)
        for _ in range(times):
            self.service._tried.clear()
            self.service._run(("休市日", self.service._update_holidays), ("即時報價", self.service._update_quotes))
            self.service._daily()
            self.service._other()

    def evening(self):
        """2026-12-23 晚上全部算完的樣子。只真的跑一次，其他測試用複製的資料庫重新打開，才不會慢。"""
        self.now = moment("2026-12-23T23:00")
        if not EVENING:
            self.tick()
            with self.service.store.db() as c:
                EVENING.append(c.serialize())
            return
        path = self.dir / "evening.db"
        path.write_bytes(EVENING[0])
        self.service = self.start(Store(path))
        self.service.quotes = {s: self.quote(s) for s in self.service.own()}

    def rows(self, sql, *args):
        return self.service.store.rows(sql, args)

    def serve(self):
        server = Server(("127.0.0.1", 0), make_handler(self.service))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, port, method, path, body=None, headers={}):
        c = HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, body if body is None or isinstance(body, str) else json.dumps(body), headers)
        res = c.getresponse()
        out = res.status, res.read().decode()
        c.close()
        return out


class ScheduleTest(AppCase):
    def test_a_whole_day_runs_without_any_button(self):
        self.tick()  # 第一次打開：12-23 晚上
        today = self.service.today()
        self.assertEqual((today["day"], today["stage"], today["analysed"]), ("2026-12-23", "night", 63))
        self.assertEqual((len(today["top"]), len(today["bottom"]), len(today["mine"])), (5, 5, 4))
        best = [r["est"]["20"]["est_pct"] for r in today["top"] + today["bottom"][::-1]]
        self.assertEqual(best, sorted(best, reverse=True))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM forecasts")[0]["n"], 66 * 3)
        order = self.rows("SELECT * FROM orders WHERE account = 'demo'")
        self.assertEqual([(o["symbol"], o["side"], o["day"], o["status"]) for o in order], [("0050.TW", "buy", "2026-12-24", "waiting")])
        self.assertIn("開盤時，會用開盤價買進", today["demo"]["next"])

        asked = len(self.market.asked)
        self.tick("2026-12-24T09:00")  # 開盤：示範帳戶用開盤價成交
        opening = next(b for b in ALL["0050.TW"] if b[0] == "2026-12-24")[1]
        trades = {t["account"]: t for t in self.rows("SELECT * FROM trades")}
        self.assertEqual({(t["day"], t["price"]) for t in trades.values()}, {("2026-12-24", opening)})
        self.assertGreater(trades["etf"]["shares"], trades["demo"]["shares"] * 5)
        self.assertEqual(self.service.today()["day"], "2026-12-23")  # 沒走完的一天不分析
        self.assertFalse([a for a in self.market.asked[asked:] if a[0] == "history"])

        self.market.night = False
        self.tick("2026-12-24T14:10")
        today = self.service.today()
        self.assertEqual((today["day"], today["stage"]), ("2026-12-24", "close"))
        again = {a[1] for a in self.market.asked[asked:] if a[0] == "history"}
        self.assertEqual(again, {"0050.TW", "006208.TW", "2330.TW", "2317.TW"})  # 自己的股票不等官方檔案；其他的直接接上收盤行情，不必重抓
        close = {r["symbol"]: r["est_pct"] for r in self.rows("SELECT * FROM forecasts WHERE day = '2026-12-24' AND days = 20")}
        self.assertEqual(len(self.rows("SELECT * FROM equity WHERE day = '2026-12-24'")), 3)
        self.assertEqual(len(self.rows("SELECT * FROM jobs WHERE name = 'decide' AND day = '2026-12-24'")), 0)

        self.market.night = True
        self.tick("2026-12-24T21:30")
        self.assertEqual(self.service.today()["stage"], "night")
        self.assertEqual(set(close), {r["symbol"] for r in self.rows("SELECT * FROM forecasts WHERE day = '2026-12-24' AND days = 20")})
        self.assertIn("不買也不賣：這個月已經買過 0050", self.service.today()["demo"]["next"])
        self.assertEqual([a["text"][:2] for a in self.service.today()["demo"]["actions"]], ["買進"])

        frozen = self.rows("SELECT * FROM forecasts WHERE day = '2026-12-24' ORDER BY symbol, days")
        self.now = moment("2026-12-28T09:00")  # 下一次開盤以後，估計就不能再改
        self.service.study = self.service.study | {"model": {h: m | {"intercept": 0.5, "etf": m["etf"] | {"intercept": 0.5}} for h, m in self.service.study["model"].items()}}
        self.service._analyse_many(["1101.TW", "2330.TW"], "2026-12-24", "night")
        self.assertEqual(self.rows("SELECT * FROM forecasts WHERE day = '2026-12-24' ORDER BY symbol, days"), frozen)

        done = len(self.market.asked)
        restarted = self.start(self.service.store)  # 重開：做過的都不重做
        self.now = moment("2026-12-27T12:00")
        restarted._run(("報價", restarted._update_quotes))
        restarted._daily()
        self.assertEqual({a[0] for a in self.market.asked[done:]}, {"quotes"})
        self.assertEqual(restarted.today()["day"], "2026-12-24")
        self.assertEqual(self.service.errors, {})

    def test_automatic_finds_and_log_are_real(self):
        self.now = moment("2026-12-23T15:00")
        d, o, h, low, c, v = self.market.bars["1105.TW"][k := DAYS.index("2026-12-23")]
        self.market.bars["1105.TW"][k] = (d, o, h, low, c, v * 4)
        self.service.store.save_rows("warnings", [("1106.TW", "punish", "2026-12-23", "2026-12-29", ""), ("1159.TW", "notice", "2026-12-23", "2026-12-23", "")])
        self.market.night = False
        with patch.object(self.market, "visible", return_value=False), patch.object(sources, "fetch_market_prices", return_value=([], {}, [])):
            self.tick("2026-12-23T14:10")
        waiting = self.service.today()  # 只算好自己的股票，還沒看整個股市
        self.assertEqual((waiting["day"], waiting["scan"], waiting["finds"]), ("2026-12-23", [], []))
        self.tick("2026-12-23T15:00")
        today = self.service.today()
        finds = {f["key"]: f for f in today["finds"]}
        self.assertEqual((len(today["scan"]), [r["symbol"] for r in finds["volume"]["rows"]], finds["volume"]["rows"][0]["text"]), (today["analysed"], ["1105.TW"], "平常的 4.0 倍"))
        self.assertEqual((finds["warned"]["symbols"], finds["warned"]["rows"][0]["text"]), (["1106.TW", "1159.TW"], "處置股票"))
        self.assertEqual((finds["buying"]["count"], finds["selling"]["count"]), (None, None))  # 法人資料晚上才公布
        month = self.service.study["finds"]["volume"]["20"]
        self.assertEqual((finds["volume"]["past"]["times"], finds["volume"]["past"]["first"], finds["warned"]["past"]), (month["all"]["times"], month["design"]["excess_pct"], None))
        with patch.dict(self.service.study):  # 舊的檢驗檔沒有這一段，畫面照樣要能打開
            del self.service.study["finds"]
            self.assertEqual({f["key"]: f["past"] for f in self.service.today()["finds"]}["volume"], None)
        self.assertEqual([x["text"] for x in today["log"]], ["抓下整個股市的收盤行情", "分析成交最多的股票"])

        self.service._finish("chips", "2026-12-23")  # 抓到了但還沒重算完，不能說「這一天沒有」
        self.assertIsNone({f["key"]: f["count"] for f in self.service.today()["finds"]}["buying"])
        with self.service.store.db() as conn:
            conn.execute("DELETE FROM jobs WHERE name = 'chips' AND day = '2026-12-23'")
        self.market.night = True
        with patch.object(llm, "stream", side_effect=lambda _: iter(["今天"])):
            self.tick("2026-12-23T21:30")
        today = self.service.today()
        self.assertEqual({f["key"]: f["count"] for f in today["finds"]}["buying"], 0)
        self.assertEqual([x["at"][:16] for x in today["log"]], ["2026-12-23T15:00"] * 2 + ["2026-12-23T21:30"] * 6)
        self.assertEqual(today["log"][-1]["text"], "電腦裡的 AI 寫好收盤重點")
        self.tick("2026-12-31T21:30")
        self.assertIn("拿以前的估計和實際漲跌對答案", [x["text"] for x in self.service.today()["log"]])

    def test_finds_are_followed_up_by_themselves(self):
        k = DAYS.index("2026-12-23")
        d, o, h, low, c, v = self.market.bars["1105.TW"][k]
        self.market.bars["1105.TW"][k] = (d, o, h, low, c, v * 4)
        self.tick("2026-12-23T23:00")
        week = self.service.today()["follow"]["5"]
        noted = self.rows("SELECT * FROM found WHERE day = '2026-12-23'")
        self.assertIn({"day": "2026-12-23", "symbol": "1105.TW", "key": "volume"}, noted)
        self.assertEqual((week["day"], week["waiting"], week["next"]), (None, len({r["symbol"] for r in noted}), "2026-12-31"))
        with patch.dict("stockmate.rules.FINDS", {"volume": 0.5}):  # 下一次開盤以後改門檻，不能回頭改當時找到什麼
            self.now = moment("2026-12-24T10:00")
            self.service._analyse_many(["1105.TW", "1106.TW"], "2026-12-23", "night")
        self.assertEqual(self.rows("SELECT * FROM found WHERE day = '2026-12-23'"), noted)

        self.now = moment("2026-12-31T14:10")  # 自己的股票先對好答案，整個股市還沒到齊
        with patch.object(self.market, "visible", return_value=False), patch.object(sources, "fetch_market_prices", return_value=([], {}, [])):
            self.tick()
        self.assertIsNone(self.service._follow()["5"]["day"])
        self.tick("2026-12-31T21:30")
        today = self.service.today()
        week, month = today["follow"]["5"], today["follow"]["20"]
        self.assertEqual((week["day"], week["due"], week["days"], month["day"]), ("2026-12-23", "2026-12-31", 1, None))
        volume, gain = next(x for x in week["kinds"] if x["key"] == "volume"), lambda s: (ALL[s][DAYS.index("2026-12-31")][4] / ALL[s][k][4] - 1) * 100
        others = [gain(s) for s in {r["symbol"] for r in self.rows("SELECT symbol FROM forecasts WHERE day = '2026-12-23'")} if not s.startswith(("00", "^")) and s != "1105.TW"]
        self.assertEqual([r["symbol"] for r in volume["rows"]], ["1105.TW"])
        self.assertAlmostEqual(volume["rows"][0]["pct"], gain("1105.TW"), delta=0.02)
        self.assertAlmostEqual(volume["other_pct"], sum(others) / len(others), delta=0.02)
        self.assertEqual((volume["better"], volume["total"]["times"]), (int(gain("1105.TW") > sum(others) / len(others)), 1))
        self.assertIn("回頭看以前找到的事後來怎麼了", [x["text"] for x in today["log"]])
        self.assertEqual(self.start(self.service.store).follow, self.service.follow)  # 重開以後一樣
        with self.service.store.db() as conn:
            conn.execute("UPDATE forecasts SET due = NULL, actual = NULL WHERE symbol = '1105.TW'")  # 停牌：等不到結果要說出來，不能默默漏掉
            conn.execute("UPDATE forecasts SET due = '2027-01-08' WHERE symbol = '1106.TW' AND day = '2026-12-23' AND days = 5")  # 一檔晚到，不能把整批的日期改掉
        late = self.service._follow()["5"]
        self.assertEqual((week["halted"], late["halted"], late["due"]), (0, 1, "2026-12-31"))

    def test_new_finds_threshold_recalculates_saved_analyses(self):
        self.evening()
        with patch.dict("stockmate.rules.FINDS", {"volume": 0.5}):
            self.tick(times=1)
            self.assertIn("volume", self.service.rows["1105.TW"]["finds"])

    def test_forecasts_are_checked_when_due_even_after_leaving_the_top(self):
        self.evening()
        split = 4.0
        for s in ("1101.TW",):  # 期間內一股分割成四股，而且之後掉出前 200 名
            self.market.bars[s] = [(d, *(round(x / split, 4) for x in p), v) if d < "2026-12-29" else (d, *(round(x / split, 4) for x in p), 0) for d, *p, v in ALL[s]]
            self.market.splits[s] = {"2026-12-29": split}
        with patch("stockmate.service.TOP", 55):
            self.tick("2026-12-31T21:30")
        self.assertNotIn("1101.TW", {s for s, r in self.service.rows.items() if r["day"] == "2026-12-31"})
        made, expected = self.rows("SELECT * FROM forecasts WHERE symbol = '1101.TW' AND day = '2026-12-23' ORDER BY days"), {b[0]: b[4] for b in ALL["1101.TW"]}
        self.assertEqual([f["due"] for f in made], ["2026-12-31", None, None])
        self.assertAlmostEqual(made[0]["actual"], expected["2026-12-31"], delta=0.05)
        record = self.service.record()
        self.assertEqual((record["5"]["checked"], record["20"]["checked"]), (66, 0))
        self.assertEqual(record["5"]["made"], 66 + 58)
        self.assertIsNone(record["20"]["direction_pct"])
        self.assertEqual(self.service.record("1101.TW")["5"]["checked"], 1)

    def test_days_off_are_caught_up(self):
        self.evening()
        self.tick("2027-01-07T21:30")  # 電腦關了兩個星期
        days = [r["day"] for r in self.rows("SELECT DISTINCT day FROM equity ORDER BY day")]
        self.assertEqual(days, [d for d in DAYS if "2026-12-23" <= d <= "2027-01-07"])
        bought = self.rows("SELECT day, price FROM trades WHERE account = 'demo' ORDER BY day")
        opening = {b[0]: b[1] for b in ALL["0050.TW"]}
        self.assertEqual([(t["day"], t["price"]) for t in bought], [(d, opening[d]) for d in ("2026-12-24", "2027-01-05")])  # 1-4 是一月第一個交易日，隔天買
        self.assertEqual({r["day"] for r in self.rows("SELECT DISTINCT day FROM forecasts")}, {"2026-12-23", "2027-01-07"})  # 錯過的日子不補事後的估計
        self.assertEqual(self.service.record()["5"]["checked"], 66)
        for account in ("me", "demo", "etf"):
            for day in days:
                s = self.service.practice.state(account, day)
                prices = {b[0]: b[4] for b in ALL["0050.TW"]}
                self.assertAlmostEqual(self.rows("SELECT total FROM equity WHERE account = ? AND day = ?", account, day)[0]["total"], engine.total(s, {"0050.TW": prices[day]}), places=1)

    def test_a_crash_in_the_middle_leaves_nothing_half_done(self):
        real, calls = Service.analyse, []

        def crash(service, s):
            calls.append(s.symbol)
            if len(calls) == 30:
                raise KeyboardInterrupt
            return real(service, s)
        with patch.object(Service, "analyse", crash), self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertFalse(self.service.done("close", "2026-12-23"))
        self.assertLess(self.rows("SELECT COUNT(*) AS n FROM analyses")[0]["n"], 10)
        again = self.start(self.service.store)
        asked = len(self.market.asked)
        self.service = again
        self.tick()
        self.assertFalse([a for a in self.market.asked[asked:] if a[0] == "history"])  # 抓過的股價不重抓
        self.assertEqual((again.today()["stage"], again.today()["analysed"]), ("night", 63))
        self.assertEqual(len(self.rows("SELECT * FROM orders")), 2)

    def test_unfinished_day_is_not_analysed_until_settled(self):
        self.now = moment("2026-12-24T11:00")
        self.assertEqual(self.service.stock("2330.TW")["as_of"], "2026-12-23")
        self.now = moment("2026-12-24T14:10")
        self.service._tried.clear()
        self.assertEqual(self.service.stock("2330.TW")["as_of"], "2026-12-24")

    def test_missing_day_is_filled_from_official_source(self):
        self.market.missing = {("2330.TW", "2026-12-22"), (INDEX, "2026-12-21")}
        self.service.stock("2330.TW")
        self.assertEqual(self.service.store.history("2330.TW").bars[-3:], [b for b in ALL["2330.TW"] if b[0] <= "2026-12-23"][-3:])
        self.assertIn("2026-12-21", self.service._days("2026-12-23", 5))

    def test_source_failure_keeps_old_history_and_stays_visible(self):
        self.evening()
        self.market.down = {"history", "prices"}
        self.now = moment("2026-12-24T15:00")
        self.service._tried.clear()
        self.service._daily()
        self.assertEqual(self.service.today()["day"], "2026-12-23")
        self.assertIn("自選股的股價", self.service.errors)
        self.assertIn("收盤行情", self.service.errors)
        asked = len(self.market.asked)
        self.service._daily()  # 還沒到重試時間，只是跳過：不再連線，錯誤要留著
        self.assertEqual(len(self.market.asked), asked)
        self.assertEqual(len(self.service.live()["errors"]), 2)
        self.assertEqual(self.service.stock("2330.TW")["as_of"], "2026-12-23")
        with self.assertRaises(OSError):
            self.service.stock("9999.TW")
        self.market.down = set()
        self.tick()
        self.assertEqual((self.service.errors, self.service.today()["day"]), ({}, "2026-12-24"))

    def test_one_old_missing_file_does_not_block_the_evening(self):
        whole = sources.fetch_market_chips
        with patch.object(sources, "fetch_market_chips", side_effect=lambda day: [] if day == "2026-12-08" else whole(day)) as ask:
            self.tick("2026-12-23T23:00", times=1)
            self.assertEqual(self.service.today()["stage"], "night")
            asked = ask.call_count
            self.service._daily()  # 半小時後才再問一次
            self.assertEqual(ask.call_count, asked)

    def test_one_failing_source_does_not_stop_the_others(self):
        with patch.object(sources, "fetch_warnings", side_effect=OSError("down")), patch.object(sources, "fetch_exdates", side_effect=RuntimeError("改版")):
            self.tick()
        self.assertEqual(set(self.service.errors), {"注意股票名單", "除權息日期"})
        self.assertEqual(self.service.today()["stage"], "night")
        self.assertTrue(self.service.names)

    def test_late_index_waits_instead_of_looking_like_a_falling_market(self):
        self.evening()
        index = self.market.bars[INDEX]
        self.market.bars[INDEX] = [b for b in index if b[0] < "2026-12-24"]
        with patch.object(self.market, "quotes", lambda s: {}), patch.object(sources, "fetch_quotes", return_value={}):
            self.service.quotes = {}
            self.now = moment("2026-12-24T15:00")
            self.service._tried.clear()
            self.service._daily()
        self.assertFalse(self.service.done("close", "2026-12-24"))
        self.market.bars[INDEX] = index
        self.tick()
        self.assertTrue(self.service.done("close", "2026-12-24"))

    def test_typhoon_day_is_not_a_trading_day(self):
        self.evening()
        self.market.bars = {s: [b for b in rows] for s, rows in self.market.bars.items()}
        old = self.quote(INDEX, day="2026-12-23")
        self.now = moment("2026-12-24T10:30")
        with patch.object(sources, "fetch_quotes", return_value={INDEX: old}):
            self.service._tried.clear()
            self.service._update_quotes()
        self.assertEqual(self.service.holidays["2026-12-24"], "臨時休市")
        self.assertEqual(self.service.settled(), "2026-12-23")
        self.service._tried.clear()
        self.service._update_quotes()  # 後來又有報價，是交易所的資料晚到
        self.assertNotIn("2026-12-24", self.service.holidays)

    def test_study_is_redone_weekly_only_when_market_is_closed(self):
        self.tick("2026-12-24T21:30")
        self.service.study = self.service.study | {"to": "2026-12-17"}
        with patch("stockmate.service.run_python") as run:
            self.service._weekly_study()
            self.assertEqual(run.call_count, 0)  # 沒有研究資料就跳過
            (self.dir / "research.db").touch()
            for when, calls in (("2026-12-28T10:00", 0), ("2026-12-27T20:00", 1), ("2026-12-27T20:01", 1)):
                self.now = moment(when)
                self.service._tried.pop("study", None) if calls == 0 else None
                new = self.service.study | {"to": "2026-12-24"}
                (self.dir / "study.json").write_text(json.dumps(new), encoding="utf-8")
                self.service._weekly_study()
                self.assertEqual(run.call_count, calls, when)

    def test_worse_model_is_not_used(self):
        self.tick("2026-12-24T21:30")
        (self.dir / "research.db").touch()
        old = self.service.study = self.service.study | {"to": "2026-12-17"}
        for factor, kept in ((1.1, True), (0.9, False)):
            new = json.loads(json.dumps(old | {"to": "2026-12-31"}))
            for h in new["model"]:
                new["model"][h]["intercept"] = 0.123
                new["forecast_test"][h]["mae_pct"] *= factor

            def study(*args, timeout, new=new):
                (self.dir / "study.json").write_text(json.dumps(new), encoding="utf-8")
            self.service.study = old
            self.service._tried.clear()
            with patch("stockmate.service.run_python", study):
                self.service._weekly_study()
            self.assertEqual(self.service.study["to"], "2026-12-31")
            self.assertEqual(self.service.study["model"] == old["model"], kept)
            self.assertAlmostEqual(error_ratio(self.service.study) / error_ratio(old), 1 if kept else 0.9)

    def test_new_model_recalculates_saved_analyses(self):
        self.tick("2026-12-24T21:30")
        new = json.loads(json.dumps(self.service.study))
        for h in new["model"]:
            new["model"][h]["intercept"] += 0.5
        self.service.study = new
        est = lambda r: [e["est_pct"] for e in r["forecast"]]
        fresh = est(self.service.analyse(self.service.series("2330.TW")))
        self.assertNotEqual(est(self.service.rows["2330.TW"]), fresh)
        self.tick("2026-12-24T21:40")
        self.assertEqual(est(self.service.rows["2330.TW"]), fresh)
        with patch.object(self.service, "_analyse_many") as again:
            self.service._remodel()
        again.assert_not_called()  # 同一個模型只重算一次

    def test_broken_or_older_study_file_is_ignored(self):
        path = self.dir / "study.json"
        shipped = load_study(path)
        short = json.loads(json.dumps(shipped | {"to": "2999-01-01"}))
        short["model"]["5"]["coef"].pop()
        for text, to in (("{", shipped["to"]), ("{}", shipped["to"]), (json.dumps(shipped | {"to": "2000-01-01"}), shipped["to"]), (json.dumps(short), shipped["to"]), (json.dumps(shipped | {"to": "2999-01-01"}), "2999-01-01")):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(load_study(path)["to"], to)

    def test_weekly_study_cannot_switch_the_rules_on(self):
        shipped = load_study(self.dir / "study.json")
        lucky = shipped | {"to": "2999-01-01", "rules": shipped["rules"] | {"passed": not shipped["rules"]["passed"]}}
        (self.dir / "study.json").write_text(json.dumps(lucky), encoding="utf-8")
        study = load_study(self.dir / "study.json")
        self.assertEqual((study["to"], study["rules"]["passed"]), ("2999-01-01", shipped["rules"]["passed"]))

    def test_locked_old_database_is_imported_later(self):
        old = sqlite3.connect(self.dir / "market.db", isolation_level=None)
        self.addCleanup(old.close)
        old.executescript("CREATE TABLE watchlist (id INTEGER PRIMARY KEY, symbol TEXT, name TEXT); INSERT INTO watchlist VALUES (1, '2412.TW', '中華電')")
        old.execute("BEGIN EXCLUSIVE")
        with patch("stockmate.store.sqlite3.connect", side_effect=lambda *a, timeout=0, _real=sqlite3.connect, **k: _real(*a, timeout=0.1, **k)):
            self.service = self.start(Store(self.dir / "new.db", self.dir / "market.db"))
            self.assertIn("舊版的自選股還沒帶進來", self.service.live()["errors"][0])
            self.service._retry_import()
            self.assertEqual(self.service.watchlist(), [])
            old.execute("ROLLBACK")
            self.service._retry_import()  # 還沒過一分鐘
            self.assertEqual(self.service.watchlist(), [])
            self.service._tried.clear()
            self.service._retry_import()
        self.assertEqual([w["symbol"] for w in self.service.watchlist()], ["2412.TW"])
        self.assertEqual(self.service.live()["errors"], [])

    def test_new_code_restarts_only_when_safe(self):
        s = self.service
        s.code = {"old.py": 0.0}
        with patch("stockmate.service.os._exit") as leave, patch("stockmate.service.run_python") as check, patch("stockmate.service.code_files", return_value={"web.py": 1.0}):
            s._apply_new_code()  # 沒有人看著，不可以結束
            s.supervised = True
            s.answering.add(1)
            s._apply_new_code()  # AI 還在回答
            s.answering.clear()
            s.work["daily"] = "正在分析"
            s._apply_new_code()
            s.work.clear()
            check.side_effect = subprocess.CalledProcessError(1, "python")
            with self.assertRaises(subprocess.CalledProcessError):
                s._apply_new_code()  # 新程式有錯
            leave.assert_not_called()
            check.side_effect = None
            s._apply_new_code()
            leave.assert_called_once_with(UPDATED)

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_autostart_and_single_instance(self):
        autostart(True, self.dir)
        self.assertIn("-m stockmate", (self.dir / "StockMate.cmd").read_text(encoding="mbcs"))
        autostart(False, self.dir)
        self.assertFalse((self.dir / "StockMate.cmd").exists())
        with self.assertRaises(OSError):
            Server(("127.0.0.1", self.serve()), make_handler(self.service))

    def test_finmind_is_asked_rarely_and_quota_stops_it(self):
        with patch.object(sources, "fetch_finmind", side_effect=lambda kind, symbol, start: []) as ask:
            for _ in range(3):
                self.service._run(("公司獲利", self.service._update_fundamentals))
            self.assertEqual({c.args[1] for c in ask.call_args_list}, {"2330.TW", "2317.TW"})  # ETF 不問
            self.assertEqual(ask.call_count, 6)
        with patch.object(sources, "fetch_finmind", side_effect=sources.QuotaError("額度")) as ask:
            self.assertEqual(self.service.stock("2412.TW")["symbol"], "2412.TW")  # 先用手上的資料打開
            self.service.stock("2412.TW")
            self.assertEqual(ask.call_count, 1)


class AlertTest(AppCase):
    def alerts(self, word):
        return [a for a in self.sent if word in a[0]]

    def test_stop_alert_fires_once_a_day_at_the_fixed_stop(self):
        self.service.buy("2412.TW", 100)
        stop = self.service.holdings()["2412.TW"]["stop"]
        self.assertTrue(80 <= stop < 100)
        self.assertIn("2412.TW", self.service.mine())
        for price, day, today, total in ((stop + 0.1, "24", "24", 0), (stop - 5, "23", "24", 0), (stop, "24", "24", 1), (stop - 5, "24", "24", 1), (stop, "28", "28", 2)):
            self.now = moment(f"2026-12-{today}T10:00")
            self.service.quotes = {"2412.TW": self.quote("2412.TW", price, f"2026-12-{day}")}
            self.service._check_stops()
            self.assertEqual(len(self.alerts("停損")), total, (price, day))
        self.assertIn("該考慮", self.service.today()["task"]["why"])
        self.now = moment("2026-12-29T10:00")
        self.service.quotes = {"2412.TW": self.quote("2412.TW", 150, "2026-12-29")}
        self.service.buy("2412.TW", 200)
        self.service._check_stops()
        self.service.buy("2412.TW", 100)  # 買進價填錯再改，當天要能重新通知
        self.service.quotes = {"2412.TW": self.quote("2412.TW", 70, "2026-12-29")}
        self.service._check_stops()
        self.assertEqual(len(self.alerts("停損")), 4)
        self.service.sold("2412.TW")
        self.now = moment("2026-12-30T10:00")
        self.service.quotes = {"2412.TW": self.quote("2412.TW", 1, "2026-12-30")}
        self.service._check_stops()
        self.assertEqual(len(self.alerts("停損")), 4)
        for bad in (0, -1, None, "100", True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.service.buy("2412.TW", bad)

    def test_etf_is_a_long_plan_without_a_stop(self):
        self.assertIsNone(self.service.buy("0050.TW", 100)["held"]["stop"])
        self.now = moment("2026-12-24T10:00")
        self.service.quotes = {"0050.TW": self.quote("0050.TW", 30)}
        self.service._check_stops()
        self.assertEqual(self.sent, [])

    def test_exdate_notice_and_stop_adjustment(self):
        self.service.holidays = dict(HOLIDAYS)
        self.now = moment("2026-12-24T15:00")
        self.service.buy("2412.TW", 100)
        stop = self.service.holdings()["2412.TW"]["stop"]
        rows = [("2412.TW", "2026-12-28", "息", 4.0, None), ("9999.TW", "2026-12-28", "息", 1.0, None)]
        with patch.object(sources, "fetch_exdates", return_value=rows):
            self.service._update_exdates()
            self.service._update_exdates()
        self.assertEqual(len(self.sent), 1)  # 12-28 是下一個交易日；和我無關的不通知
        self.assertEqual(self.service.holdings()["2412.TW"]["stop"], stop)
        self.now = moment("2026-12-28T10:00")
        self.assertEqual(self.service.holdings()["2412.TW"]["stop"], round(stop - 4, 2))
        self.service.quotes = {"2412.TW": self.quote("2412.TW", stop - 1)}
        self.service._check_stops()
        self.assertEqual(len(self.sent), 1)  # 只是扣掉股利，不算跌破
        self.service.store.save_rows("dividends", [("2412.TW", "2026-12-29", 4.0)])
        self.now = moment("2026-12-29T10:00")
        self.assertEqual(self.service.holdings()["2412.TW"]["stop"], round(stop - 4, 2))  # 兩個來源都有、日期差一天，也不重複扣

    def test_stock_dividend_asks_for_a_new_price_instead_of_a_stop_alert(self):
        self.now = moment("2026-12-24T15:00")
        self.service.buy("2412.TW", 100)
        self.service.store.save_rows("exdates", [("2412.TW", "2026-12-28", "權息", 1.0, 0.5)])
        for day in ("28", "29"):  # 隔天股價仍是除權後的價格，也不能誤報
            self.now = moment(f"2026-12-{day}T10:00")
            self.service.quotes = {"2412.TW": self.quote("2412.TW", 60)}
            self.service._check_stops()
        self.assertEqual([a[0] for a in self.sent], ["2412.TW除權，請重新記買進價"])
        self.assertIn("重新記", self.service.today()["task"]["title"])
        self.service.buy("2412.TW", 70)
        self.service._check_stops()
        self.assertEqual(len(self.alerts("停損")), 1)
        self.service.store.save_rows("exdates", [("2412.TW", "2026-12-30", "權", 0.0, 0.0)])  # 現金增資，股數不變
        self.now = moment("2026-12-30T10:00")
        self.assertIsNone(self.service.holdings()["2412.TW"]["rights"])

    def test_warnings_expire(self):
        rows = [("2330.TW", "notice", "2026-12-24", "2026-12-24", "a"), ("2330.TW", "punish", "2026-12-24", "2026-12-29", "b"), ("2412.TW", "notice", "2026-12-23", "2026-12-23", "c")]
        self.now = moment("2026-12-24T20:00")
        with patch.object(sources, "fetch_warnings", return_value=rows):
            self.service._update_warnings()
        for when, expected in (("2026-12-24T20:00", {"2330.TW": "punish"}), ("2026-12-29T20:00", {"2330.TW": "punish"}), ("2026-12-30T20:00", {})):
            self.now = moment(when)
            self.assertEqual({s: w["kind"] for s, w in self.service.warnings().items()}, expected, when)

    def test_notice_stays_until_that_market_publishes_a_new_list(self):
        def add(*rows):
            self.service.store.save_rows("warnings", [(s, "notice", d, d, "") for s, d in rows])
        add(("2412.TW", "2026-12-23"), ("5483.TWO", "2026-12-23"))
        self.now = moment("2026-12-24T14:30")  # 收盤了，今天的名單還沒公布
        self.assertEqual(set(self.service.warnings()), {"2412.TW", "5483.TWO"})
        add(("2330.TW", "2026-12-24"))  # 上市的先公布
        self.assertEqual(set(self.service.warnings()), {"2330.TW", "5483.TWO"})

    def test_scam_group_uses_a_stock_from_the_real_list(self):
        self.tick("2026-12-23T23:00")
        self.assertIsNone(self.service.scam()["stock"])
        tpex, twse = "最近六個營業日(含當日)累積之最後成交價漲幅達59.32%(第一款)", "最近六個營業日累積收盤價漲幅達35.55%﹝第一款﹞。"
        day = "2026-12-23"
        self.service.store.save_rows("warnings", [("2330.TW", "notice", day, day, "最近六個營業日累積收盤價跌幅達35.43%﹝第一款﹞。"), ("0050.TW", "notice", day, day, twse),
                                                  ("2412.TW", "notice", day, day, twse), ("2412.TW", "punish", day, "2026-12-30", "處置")])
        self.assertEqual(self.service.scam()["stock"], {"symbol": "2412.TW", "name": self.service.name_of("2412.TW"), "day": day, "up_pct": 35.55, "market": "證交所"})
        self.service.store.save_rows("warnings", [("2412.TW", "notice", day, day, tpex)])
        self.assertEqual(self.service.scam()["stock"]["up_pct"], 59.32)

    def test_changes_are_sent_in_one_notice_per_day(self):
        self.evening()
        self.sent.clear()
        with self.service.store.db() as c:
            c.execute("DELETE FROM alerts")
        for s in self.service.mine():
            r = self.service.rows[s]
            est = next(e for e in r["forecast"] if e["days"] == 20)["est_pct"]
            r["before"] = {"verdict": r["verdict"], "est20": est}
        self.service._notify_changes()
        self.assertEqual(self.sent, [])
        self.service.rows["2330.TW"] |= {"verdict": "avoid", "before": {"verdict": "wait", "est20": -3.0}}
        next(e for e in self.service.rows["2330.TW"]["forecast"] if e["days"] == 20)["est_pct"] = 2.0
        self.service._notify_changes()
        self.service._notify_changes()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("公司2330：股伴的判斷從「先等等」變成「先不要買」，一個月後的估計從跌 3.0%變成漲 2.0%", self.sent[0][1])
        self.assertNotIn("2317", self.sent[0][1])


class PracticeTest(AppCase):
    def setUp(self):
        super().setUp()
        self.evening()

    def bar(self, symbol, day):
        return next(b for b in self.market.bars[symbol] if b[0] == day)

    def statuses(self):
        return [(o["status"], o["day"]) for o in reversed(self.service.practice_view()["orders"])]

    def test_orders_are_checked(self):
        close = self.bar("2330.TW", "2026-12-23")[4]
        price = engine.math.floor(close * 2) / 2
        for args, words in ((("2330.TW", "buy", 0, price), "整數"), (("2330.TW", "buy", 1.5, price), "整數"), (("2330.TW", "buy", True, price), "整數"), (("2330.TW", "hold", 1, price), "買還是賣"),
                            (("2330.TW", "buy", 1, price + 0.07), "一格"), (("2330.TW", "buy", 1, round(price * 1.2)), "10%"), (("2330.TW", "buy", 1, float("nan")), "大於 0"), (("2330.TW", "buy", 1, None), "大於 0"),
                            (("2330.TW", "buy", 5000, price), "假錢不夠"), (("2330.TW", "sell", 1, price), "沒有"), ((INDEX, "buy", 1, price), "指數"), (("9999.TW", "buy", 1, price), ""), (("x", "buy", 1, price), "找不到")):
            with self.assertRaises(ValueError, msg=args) as e:
                self.service.order(*args)
            self.assertIn(words, str(e.exception))
        n = int(60000 / price)
        self.service.order("2330.TW", "buy", n, price)
        with self.assertRaisesRegex(ValueError, "先留了"):  # 等著成交的單也占住錢
            self.service.order("2330.TW", "buy", n, price)
        order = self.service.practice_view()["orders"][0]
        self.assertEqual((order["status"], order["day"], order["limit"]), ("waiting", "2026-12-24", price))
        self.assertTrue(self.service.cancel(order["id"])["ok"])
        for bad in (order["id"], None, "1", 999):
            with self.assertRaises(ValueError):
                self.service.cancel(bad)

    def test_live_fill_review_and_ledger(self):
        limit = engine.math.floor(self.bar("2330.TW", "2026-12-23")[4] * 1.05)
        stamp = self.service.live()["stamp"]
        self.service.order("2330.TW", "buy", 100, float(limit))
        self.assertNotEqual(self.service.live()["stamp"], stamp)
        stamp = self.service.live()["stamp"]
        self.service.cancel(self.service.practice_view()["orders"][0]["id"])
        self.assertNotEqual(self.service.live()["stamp"], stamp)
        self.service.order("2330.TW", "buy", 100, float(limit))
        self.tick("2026-12-24T09:01", times=1)
        view = self.service.practice_view()
        trade = next(t for t in view["trades"] if t["account"] == "me")
        self.assertEqual(trade["price"], self.bar("2330.TW", "2026-12-24")[1])  # 開盤前掛的單，用比限價便宜的開盤價買到
        self.assertTrue(trade["review"]["good"] or trade["review"]["risk"])
        self.assertTrue(any("最多放一成" in r or "只占總資金" in r for r in trade["review"]["risk"] + trade["review"]["good"]))
        position = view["positions"][0]
        self.assertTrue(position["stop"] < trade["price"])
        self.assertEqual(view["accounts"]["me"]["cash"], round(100000 - engine.amount(trade["price"], 100) - trade["fee"]))
        self.assertEqual(view["accounts"]["me"]["total"], round(view["accounts"]["me"]["cash"] + 100 * position["price"]))
        with self.assertRaisesRegex(ValueError, "最多還能賣"):
            self.service.order("2330.TW", "sell", 101, float(limit))
        self.tick("2026-12-24T14:30")
        self.assertEqual(self.service.practice_view()["curve"][-1][0], "2026-12-24")

    def test_order_placed_in_the_session_never_uses_earlier_prices(self):
        self.now = moment("2026-12-24T11:00")
        day = self.bar("2330.TW", "2026-12-24")
        self.live["2330.TW"] = day[2]
        limit = coach.money(day[3])
        limit = math.ceil(day[3] * 2) / 2
        self.assertLess(limit, day[4])
        self.service.order("2330.TW", "buy", 1, limit)  # 今天的低點已經過去了
        self.tick("2026-12-24T11:05", times=1)
        self.assertEqual(self.statuses()[-1][0], "waiting")
        self.live.clear()
        self.tick("2026-12-24T14:30")
        order = self.service.practice_view()["orders"][0]
        self.assertEqual(order["status"], "expired")
        self.assertIn("假錢沒有少", order["reason"])

    def test_closed_app_fills_or_expires_from_the_days_bar(self):
        day = self.bar("2330.TW", "2026-12-24")
        low = math.floor(day[3] * 2) / 2 - 1
        for limit in (float(math.ceil(day[1])), low):
            self.service.order("2330.TW", "buy", 1, limit)
        self.tick("2026-12-28T21:30")  # 整天沒開，隔了一個週末
        self.assertEqual(self.statuses(), [("filled", "2026-12-24"), ("expired", "2026-12-24")])
        mine = self.rows("SELECT * FROM trades WHERE account = 'me'")
        self.assertEqual([(t["day"], t["price"]) for t in mine], [("2026-12-24", day[1])])
        self.assertIn("當天最低只到", self.service.practice_view()["orders"][0]["reason"])

    def test_dividends_and_splits_keep_the_account_right(self):
        self.service.order("2412.TW", "buy", 100, float(math.ceil(self.bar("2412.TW", "2026-12-23")[4] * 1.03)))
        self.tick("2026-12-24T21:30")
        before = self.service.practice.state("me")
        self.assertEqual(before["positions"]["2412.TW"]["shares"], 100)
        self.service.store.save_rows("exdates", [("2412.TW", "2026-12-28", "權息", 3.0, 0.1)])  # Yahoo 還沒登記，先用預告
        self.assertEqual(self.service.practice.state("me", "2026-12-24"), before)
        after = self.service.practice.state("me", "2026-12-28")
        self.assertEqual((after["cash"] - before["cash"], after["positions"]["2412.TW"]["shares"]), (300, 110))
        self.service.store.save_rows("splits", [("2412.TW", "2026-12-28", 1.1)])
        self.service.store.save_rows("dividends", [("2412.TW", "2026-12-28", 3.0 / 1.1)])
        later = self.service.practice.state("me", "2026-12-28")  # Yahoo 登記後不會重複發
        self.assertAlmostEqual(later["cash"], after["cash"], delta=1)
        self.assertEqual(later["positions"]["2412.TW"]["shares"], 110)
        self.assertAlmostEqual(self.service.practice.bar("2412.TW", "2026-12-24")[4], self.bar("2412.TW", "2026-12-24")[4] * 1.1, delta=0.01)

    def test_future_and_typhoon_exdates_wait_until_effective_trading_day(self):
        self.service.order("2412.TW", "buy", 100, float(math.ceil(self.bar("2412.TW", "2026-12-23")[4] * 1.03)))
        self.tick("2026-12-24T21:30")
        self.service.buy("2412.TW", 100)
        stop = self.service.holdings()["2412.TW"]["stop"]
        self.service.store.save_rows("holdings", [("2317.TW", "2026-12-20", 100.0, 0.0)])  # 舊版帶入、沒有停損價的紀錄
        self.service.holidays["2026-12-25"] = "臨時休市"
        self.service.store.save_rows("exdates", [("2412.TW", "2026-12-25", "權息", 4.0, 0.2), ("2317.TW", "2026-12-24", "息", 2.0, 0.0)])
        self.assertIsNone(self.service.holdings()["2317.TW"]["stop"])
        for early in ("2026-12-24T21:30", "2026-12-26T10:00", "2026-12-28T08:45"):
            self.now = moment(early)
            pos = {p["symbol"]: p for p in self.service.practice_view()["positions"]}["2412.TW"]
            self.assertEqual(pos["shares"], 100, early)
            self.assertEqual(self.service.holdings()["2412.TW"]["stop"], stop, early)
            self.assertEqual(self.service.stock("2412.TW")["exdate"]["day"], "2026-12-28", early)
        self.now = moment("2026-12-28T09:05")
        pos = {p["symbol"]: p for p in self.service.practice_view()["positions"]}["2412.TW"]
        self.assertEqual(pos["shares"], 120)
        self.assertIsNone(self.service.holdings()["2412.TW"]["stop"])
        self.assertIn("12 月 28 日", self.service.holdings()["2412.TW"]["rights"])

    def test_busy_exchange_never_turns_the_price_back(self):
        self.now = moment("2026-12-24T10:00")
        first = replace(self.quote("0050.TW"), price=89.5, time="2026-12-24T10:00:00+08:00", day="2026-12-24")
        answers = [first, replace(first, price=88.0, time="2026-12-24T09:58:00+08:00"), replace(first, price=None, time="2026-12-24T10:01:00+08:00"),
                   replace(first, price=None, day="2026-12-28", time="2026-12-28T09:00:00+08:00"), replace(first, time="2026-12-24T13:30:00+08:00"),
                   replace(first, price=90.0, day="2026-12-28", time="2026-12-28T08:59:55+08:00")]
        seen = []
        for answer in answers:
            with patch.object(sources, "fetch_quotes", return_value={"0050.TW": answer}), patch.object(self.service, "session", return_value={"state": "open"}):
                self.service._update_quotes()
            q = self.service.quotes["0050.TW"]
            seen.append((q.price, q.time[8:16]))
        self.assertEqual(seen, [(89.5, "24T10:00"), (89.5, "24T10:00"), (89.5, "24T10:01"), (None, "28T09:00"), (None, "28T09:00"), (90.0, "28T08:59")])

    def test_stale_quote_and_waiting_practice_stop_sell(self):
        self.service.order("2330.TW", "buy", 10, float(math.ceil(self.bar("2330.TW", "2026-12-23")[4] * 1.03)))
        self.tick("2026-12-24T21:30")
        self.service.save_plan(ANSWERS)
        self.service.save_lesson("what-is-stock", 3)
        self.service.save_setting("etf_reminder", "2026-12-01")
        pos = self.service.practice_view()["positions"][0]
        self.service.quotes["2330.TW"] = Quote("2330.TW", "台積電", "2026-12-24", "2026-12-24T13:30:00+08:00", round(pos["stop"] - 1, 1), pos["price"], pos["stop"], pos["price"], pos["stop"] - 1, 1000)
        self.assertIn("練習帳戶", self.service.today(seen=False)["task"]["title"])
        low = price_floor = self.service.quotes["2330.TW"].price
        self.service.order("2330.TW", "sell", 10, float(math.ceil(price_floor)))
        self.assertNotIn("練習帳戶", self.service.today(seen=False)["task"]["title"])  # 已掛賣單就不再重複催
        self.service.quotes["2412.TW"] = Quote("2412.TW", "中華電", "2026-12-20", "2026-12-20T13:30:00+08:00", 50.0, 50.0, 50.0, 50.0, 50.0, 1000)
        close = self.bar("2412.TW", "2026-12-24")[4]
        self.assertTrue(self.service.order("2412.TW", "buy", 1, float(math.floor(close)))["id"])  # 舊報價不會蓋過較新的收盤價
        with patch.object(self.service.practice, "bar", return_value=None), patch.object(sources, "fetch_quotes", return_value={}):
            self.service.quotes.pop("2317.TW", None)
            with self.assertRaisesRegex(ValueError, "查不到這檔的價錢"):
                self.service.order("2317.TW", "buy", 1, 100.0)

    def test_automatic_order_filled_on_an_ex_day(self):
        with self.service.store.db() as c:
            c.execute("DELETE FROM orders")
            c.execute("INSERT INTO orders (account, symbol, side, shares, limit_price, stop, placed_at, day, status, reason) VALUES ('demo', '2412.TW', 'buy', 10, NULL, 90, '2026-12-23T22:00:00+08:00', '2026-12-24', 'waiting', '')")
        self.service.store.save_rows("exdates", [("2412.TW", "2026-12-24", "息", 8.0, None)])
        self.tick("2026-12-24T09:01", times=1)
        self.assertEqual([(t["shares"], t["stop"]) for t in self.rows("SELECT * FROM trades")], [(10, 82)])
        self.assertEqual(self.service.practice.state("demo")["positions"]["2412.TW"]["stop"], 82)

    def test_reference_price_on_an_ex_dividend_day(self):
        q = Quote("2330.TW", "", "2026-12-24", "", 100.0, 98.0, 1, 1, 1, 1)
        self.assertEqual(reference_price(q, 90, [], "2026-12-28"), 100)
        self.assertEqual(reference_price(q, 90, [{"cash": 5.0, "stock_rate": None}], "2026-12-28"), 95)
        self.assertEqual(reference_price(q, 90, [], "2026-12-24"), 98)
        self.assertEqual(reference_price(None, 90, [], "2026-12-28"), 90)

    def test_new_plan_changes_the_waiting_demo_order(self):
        shares = lambda: {o["account"]: o["shares"] for o in self.rows("SELECT * FROM orders WHERE status = 'waiting'")}
        before = shares()
        self.service.save_plan(ANSWERS)
        self.tick(times=1)
        self.assertEqual(shares()["etf"], before["etf"])
        self.assertLess(shares()["demo"], before["demo"])
        self.tick("2026-12-24T09:01")
        self.service.save_plan(ANSWERS | {"buffer": "no"})  # 已經開盤，今天的決定不能再改
        self.tick(times=1)
        self.assertEqual((len(self.rows("SELECT * FROM trades")), shares()), (2, {}))

    def test_demo_sells_at_the_stop_and_warned_stocks_are_not_bought(self):
        self.service.study = self.service.study | {"rules": self.service.study["rules"] | {"passed": True}}
        self.service.rows["1101.TW"] |= {"verdict": "enter", "turnover": 9e12, "stop": 90.0, "max_position_pct": 8.0}
        self.service.rows["1102.TW"] |= {"verdict": "enter", "turnover": 9e11, "stop": 90.0, "max_position_pct": 8.0}
        self.service.store.save_rows("warnings", [("1101.TW", "punish", "2026-12-20", "2026-12-30", "")])
        with self.service.store.db() as c:
            c.execute("DELETE FROM orders")
            c.execute("DELETE FROM jobs WHERE name = 'decide'")
        self.service._decide()
        bought = {o["symbol"] for o in self.rows("SELECT * FROM orders WHERE account = 'demo'")}
        self.assertIn("1102.TW", bought)
        self.assertNotIn("1101.TW", bought)


class CoachTest(AppCase):
    def finish(self, *ids):
        for i in ids:
            self.service.save_lesson(i, 3)

    def test_one_next_step_in_order(self):
        self.now = moment("2026-12-23T12:00")
        titles, s = [], self.service
        step = lambda: titles.append(s.today()["task"]["title"])
        step()
        s.save_plan(ANSWERS)
        step()
        self.finish("what-is-stock")
        step()
        self.tick("2026-12-23T23:00", times=1)
        s.order("0050.TW", "buy", 1, s.price_of("0050.TW") // 0.05 * 0.05)
        step()
        self.now = moment("2026-12-24T08:00")
        with patch.object(s, "_events", return_value=([], [])):
            step()
            self.finish(*(x["id"] for x in s._lessons()))
            step()
            self.now = moment("2027-01-04T08:00")
            step()
        self.assertEqual([t[:9] for t in titles], ["先回答 5 個問題"[:9], "上第 1 課：股票與"[:9], "用假錢買第一筆 0050"[:9], "這個月的 ETF 買了嗎？"[:9], "有空的話，上第 2 課"[:9], "今天不用做任何事", "這個月的 ETF 買了嗎？"[:9]])

    def test_plan_without_buffer_never_says_buy(self):
        self.service.save_plan(ANSWERS | {"buffer": "no"})
        self.finish(*(x["id"] for x in self.service._lessons()))
        self.tick("2026-12-23T23:00")
        self.assertIn("先存錢", coach.steps(self.facts("0050.TW"))[-1]["verdict_text"])
        self.assertNotIn("券商 App", json.dumps(self.service.today()["task"], ensure_ascii=False))
        self.assertIn("先存錢", self.service.today()["demo"]["next"])

    def facts(self, symbol):
        seen = {}
        with patch.object(coach, "steps", side_effect=lambda d: seen.update(d) or []):
            self.service.stock(symbol)
        return seen

    def test_steps_for_every_kind_are_plain_and_complete(self):
        self.evening()
        self.service.store.save_rows("revenue", [("2330.TW", f"{y}-{m:02}", 100 + 10 * (y - 2024)) for y in (2024, 2025, 2026) for m in range(1, 12)])
        self.service.store.save_rows("earnings", [("2330.TW", f"{y}-{d}", 5.0) for y in (2025, 2026) for d in ("03-31", "06-30", "09-30")])
        self.service.store.save_rows("companies", [("00631L.TW", "元大台灣50正2", "ETF", "TW")])
        for symbol, words in (("2330.TW", "^(現在不適合買|不適合用真錢買)："), ("0050.TW", "^適合買，但要每個月固定買"), (INDEX, "^不適合買：")):
            r = self.service.stock(symbol)
            self.assertEqual([x["key"] for x in r["steps"]], ["what", "earn", "price", "move", "decide"])
            self.assertRegex(r["steps"][-1]["verdict_text"], words)
            text = json.dumps(r["steps"], ensure_ascii=False)
            for bad in ("None", "nan", "null", "保證賺", "一定會漲"):
                self.assertNotIn(bad, text.replace('"industry": null', ""), symbol)
            for x in r["steps"]:
                self.assertTrue(x["verdict_text"] and x["text"])
                self.assertLessEqual(len(x["facts"]), 5)
            json.dumps(r, allow_nan=False)
        etf = self.service.stock("0050.TW")
        self.assertEqual((etf["checks"], etf["stop"], etf["suggest"], etf["verdict"], etf["learning_only"]), ([], None, None, None, False))
        self.assertNotIn("本益比", json.dumps(etf["steps"], ensure_ascii=False))
        stock = self.service.stock("2330.TW")
        self.assertIn("比去年多", json.dumps(stock["steps"][1], ensure_ascii=False))
        self.assertEqual(stock["learning_only"], not self.service.study["rules"]["passed"])
        self.assertEqual(coach.etf_kind("00631L.TW"), "double")
        self.assertIn("新手不要買", coach.steps(self.facts("0050.TW") | {"symbol": "00631L.TW"})[-1]["verdict_text"])

    def test_missing_data_is_said_not_invented(self):
        self.evening()
        for kind in ("valuation", "chips", "margin"):
            with self.service.store.db() as c:
                c.execute(f"DELETE FROM {kind}")
        steps = {x["key"]: x for x in self.service.stock("2317.TW")["steps"]}
        self.assertIn("還沒有這家公司的營收和獲利資料", steps["earn"]["verdict_text"])
        self.assertIn("還沒有本益比", steps["price"]["verdict_text"])

    def test_reviews(self):
        base = {"day": "2026-12-24", "fee": 1, "tax": 0, "stop": None}
        account = {"cash": 100000, "positions": {}}
        review = lambda t, before=account, **more: coach.review_trade(base | t, before, **({"name": "甲", "prices": {}, "plan": None, "warning": None, "past5": 0.0, "verdict": "wait"} | more))
        text = lambda r, k: "".join(r[k])
        big = review({"symbol": "2330.TW", "side": "buy", "shares": 300, "price": 100.0, "stop": 92.0}, warning="punish", past5=12.0, verdict="avoid")
        for words in ("30%", "少買 201 股", "處置股票", "漲了 12.0%", "先不要買"):
            self.assertIn(words, text(big, "risk"))
        small = review({"symbol": "0050.TW", "side": "buy", "shares": 1, "price": 100.0})
        self.assertIn("50 家公司", text(small, "good"))
        self.assertIn("1.0%", text(small, "risk"))
        held = {"cash": 50000, "positions": {"2330.TW": {"shares": 100, "cost": 10014, "avg": 100.14, "stop": 92.0, "since": "2026-12-01"}}}
        sell = lambda price: review({"symbol": "2330.TW", "side": "sell", "shares": 100, "price": price, "fee": 13, "tax": 27}, held)
        self.assertIn("照計畫賣", text(sell(91.5), "good"))
        self.assertIn("晚了一步", text(sell(80.0), "risk"))
        self.assertIn("還沒跌到停損價", text(sell(95.0), "risk"))
        self.assertIn("賺", text(sell(110.0), "good"))
        self.assertIn("23 天", text(sell(110.0), "risk"))
        self.assertIn("攤平", text(review({"symbol": "2330.TW", "side": "buy", "shares": 10, "price": 90.0}, held), "risk"))

    def test_digest_is_written_once_from_computed_facts(self):
        self.now = moment("2026-12-24T15:00")
        self.market.night = False
        self.tick("2026-12-24T15:00")
        self.assertIsNone(self.service.digest_error)  # 晚上的資料還沒到
        self.service.store.save_rows("warnings", [("2330.TW", "punish", "2026-12-24", "2026-12-29", "")])
        self.market.night = True
        self.tick("2026-12-24T21:30")
        self.assertEqual((self.service.today()["digest"], self.service.today()["digest_error"]), (None, "沒開"))
        self.assertNotIn("AI 重點", self.service.errors)
        with patch.object(llm, "stream", side_effect=lambda _: iter(["今天", "目標 98765"])) as ask:
            for _ in range(2):
                self.service._tried.clear()
                self.service._write_digest()
            self.assertEqual(ask.call_count, 1)
        today = self.service.today()
        self.assertEqual((today["digest"]["text"], today["digest"]["unknown"], today["digest_error"]), ("今天目標 98765", ["98765"], None))
        self.assertTrue(any("處置股票，買賣受到限制到 12 月 29 日" in e for e in today["events"]))
        for event in today["events"]:
            self.assertIn(event, ask.call_args[0][0])
        self.market.night = False
        self.tick("2026-12-28T15:00")
        self.assertIsNone(self.service.today()["digest"])  # 新的一天收盤後，不能拿前一天的收盤重點充數

    def test_digest_ranking_is_done_by_the_program(self):
        def facts(*moves):
            return llm.digest_facts({"day": "2026-12-24", "index": None, "breadth": None, "events": [], "mine": [{"name": n, "pct": p} for n, p in moves]})
        text = facts(("甲", 2.7), ("乙", 3.5), ("丙", -0.5), ("丁", 0.0), ("戊", None))
        self.assertIn("共 4 檔：2 檔漲、1 檔跌、1 檔沒變", text)
        self.assertIn("漲最多的是乙，", text)
        self.assertIn("唯一跌的是丙，", text)
        self.assertNotIn("甲", text)
        self.assertIn("漲最多的是乙、甲，", facts(("甲", 9.98), ("乙", 9.96), ("丙", 1)).replace("甲、乙", "乙、甲"))  # 都漲停，畫面上的數字一樣
        self.assertIn("共 2 檔：0 檔漲、0 檔跌、2 檔沒變", facts(("甲", 0.03), ("乙", -0.04)))  # 寫出來是「沒有漲跌」，就不能算漲
        self.assertNotIn("最多", facts(("甲", 0.0)))
        self.assertIn("沒有要處理的事", facts())

    def test_daily_backup_keeps_seven_good_copies(self):
        s, folder = self.service, Path(self.service.data, "backups")
        for n in range(1, 10):
            self.now = moment(f"2026-12-{n:02}T10:00")
            s.save_setting("mark", n)
            s._backup()
        s.save_setting("mark", 99)
        s._backup()  # 同一天只備份一次
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [f"assistant-2026-12-{n:02}.db" for n in range(3, 10)])
        restored = Path(s.data, "restored.db")
        restored.write_bytes((folder / "assistant-2026-12-09.db").read_bytes())
        self.assertEqual(Store(restored).rows("SELECT value FROM settings WHERE key = 'mark'"), [{"value": "9"}])
        self.now = moment("2026-12-10T10:00")
        real = sqlite3.connect

        class Broken(sqlite3.Connection):
            def execute(self, sql, *args):
                return super().execute("SELECT '第 5 頁壞了'" if "quick_check" in sql else sql, *args)
        with patch("stockmate.store.sqlite3.connect", lambda *a, **k: real(*a, **k, factory=Broken)), self.assertRaises(sqlite3.DatabaseError):
            s._backup()
        self.assertEqual(len(list(folder.glob("assistant-*.db"))), 7)  # 壞掉的不算一份，也沒有擠掉好的

    def test_digest_and_demo_do_not_wait_forever(self):
        self.market.night = False
        self.tick("2026-12-24T22:00")
        self.assertFalse(self.service.done("decide", "2026-12-24"))
        self.now = moment("2026-12-24T22:31")
        self.service.errors["法人與融資"] = "失敗"  # 網路錯誤等重試時，不能直接跳過
        self.assertFalse(self.service._evening("2026-12-24"))
        self.service.errors.clear()
        self.tick("2026-12-24T22:31")  # 融資一直沒公布，就用現有的
        self.assertTrue(self.service.done("decide", "2026-12-24"))
        self.assertEqual(self.service.today()["digest_error"], "沒開")

    def test_live_poll_does_not_consume_monthly_etf_reminder(self):
        self.service.save_plan(ANSWERS)
        self.service.save_lesson("what-is-stock", 3)
        self.tick("2026-12-23T23:00", times=1)
        self.service.order("0050.TW", "buy", 1, self.service.price_of("0050.TW") // 0.05 * 0.05)
        self.service.live()  # 背景輪詢不算使用者已經看過今天頁
        self.assertIsNone(self.service.setting("etf_reminder"))
        self.assertEqual(self.service.today()["task"]["title"], "這個月的 ETF 買了嗎？")
        self.assertEqual(self.service.setting("etf_reminder"), "2026-12-23")

    def test_unknown_stock_does_not_leak_english_or_pollute_finmind(self):
        with patch.object(sources, "fetch_finmind") as ask:
            for action in (lambda: self.service.stock("9999.TW"), lambda: self.service.buy("009999.TW", 50)):
                with self.assertRaises(ValueError) as e:
                    action()
                self.assertIn("找不到這檔股票", str(e.exception))
                self.assertNotRegex(str(e.exception), "[A-Za-z]")
            self.assertNotIn("9999.TW", self.service.viewed)
            self.assertEqual(ask.call_count, 0)


class LLMTest(AppCase):
    def test_wrong_units_are_corrected_from_the_source(self):
        source = "加權指數收在 38,040 點，當天漲 2.06%。漲的比跌的多，1.8 倍。台積電：當天漲 2%"
        self.assertEqual(llm.fix_units("收在 38,040 點，漲 2.06 點，有 1,8 倍，台積電漲 2 點。離 40 點", source),
                         "收在 38,040 點，漲 2.06%，有 1.8 倍，台積電漲 2%。離 40 點")

    def test_unknown_numbers(self):
        self.assertEqual(llm.unknown_numbers("停損 92.5，上漲 58%，分 3 步，目標 1,250", "停損價 92.54，機會 58%"), ["1250"])
        self.assertEqual(llm.unknown_numbers("拿 11 萬買 ETF，可能跌到 3,426 元，不是 15 萬", "存款 110,000 元，範圍 3,426.8 元"), ["15"])

    def test_facts_do_the_arithmetic_and_keep_the_conclusion(self):
        self.evening()
        source = self.service.ask_source("我有 20 萬元，可以買多少？", "2330.TW")
        stock = self.service.stock("2330.TW")
        self.assertIn(f"如果總共有 20 萬，這一檔最多放 {200000 * stock['max_position_pct'] / 100:,.0f} 元", source)
        self.assertIn("結論：" + stock["steps"][-1]["verdict_text"], source)
        for e in stock["forecast"]:
            self.assertIn(f"上漲機會 {e['up_pct']}%", source)
        for e in self.service.stock("0050.TW")["forecast"]:  # 落在範圍裡的比例要用 ETF 自己測出來的
            self.assertIn(f"100 次約 {self.service.study['forecast_test'][str(e['days'])]['etf']['hit_pct']:.0f} 次", self.service.ask_source("會漲嗎", "0050.TW"))
        self.assertEqual("僅供參考" in source, not all(e["trusted"] for e in stock["forecast"]))
        self.assertEqual([stock[k] for k in ("confidence", "drops", "against")], [None] * 3)  # 只給 0050
        self.assertNotIn("為什麼可能不漲", source)
        fund, said = self.service.stock("0050.TW"), self.service.ask_source("跌這麼多要不要加碼？", "0050.TW")
        self.assertIn("為什麼可能不漲：" + fund["against"][0], said)
        self.assertIn("整個股市從 1997 年起", said)
        for bad in ("None", "保證賺", "一定會漲"):
            self.assertNotIn(bad, said + "".join(fund["against"]))
        sure = fund["confidence"]
        self.assertEqual([c["days"] for c in sure], [5, 20, 60])
        self.assertFalse(sure[0]["guess"])  # 隨程式附的檢驗：一週輸給每次都猜漲
        self.assertIn("沒有買這一檔", source)
        self.assertIn("回答 5 題", source)
        self.service.save_plan(ANSWERS)
        self.assertIn("買多少：照你的計畫", self.service.ask_source("我有 20 萬，可以買多少？", "0050.TW"))
        self.assertIn("110,000 元慢慢買進", self.service.ask_source("我有 20 萬，可以買多少？", "0050.TW"))
        self.service.store.save_rows("companies", [("0056.TW", "元大高股息", "ETF", "TW")])
        self.market.bars["0056.TW"] = self.market.bars["0050.TW"]
        self.assertIn("買多少：先不要買這一檔", self.service.ask_source("我有 20 萬，可以買多少？", "0056.TW"))
        general = self.service.ask_source("我每個月該買多少？")
        self.assertIn(f"每個月用 {self.service.plan_result()['monthly_etf']:,} 元買 0050", general)
        self.assertNotIn("None", source + general)

    def test_facts_use_the_users_own_purchase(self):
        self.evening()
        price = self.service.price_of("2330.TW")
        for paid, words in ((round(price * 1.4, 1), "該考慮賣出"), (round(price, 1), "先不用賣")):
            self.service.buy("2330.TW", paid)
            line = next(x for x in self.service.ask_source("該賣嗎", "2330.TW").splitlines() if x.startswith("該不該賣"))
            self.assertIn(words, line)
            self.assertIn(coach.money(paid), line)
        self.service.buy("0050.TW", 200)
        self.assertIn("跌的時候不用賣", self.service.ask_source("該賣嗎", "0050.TW"))

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_simplified_characters_are_converted(self):
        self.assertEqual(llm.traditional("落在这个範圍，有风险，台積電 80%"), "落在這個範圍，有風險，台積電 80%")

    def test_only_local_address_and_models(self):
        patch.object(llm, "DOTENV", self.dir / "none").start()
        self.addCleanup(patch.stopall)
        for url in ("http://example.com", "https://127.0.0.1:11434", "http://127.0.0.1.evil.com", "http://127.0.0.1/x"):
            with patch.dict(os.environ, {"LOCAL_LLM_URL": url}), self.assertRaises(llm.LLMError):
                llm.settings()

        class Reply:
            def __init__(self, data):
                self.data = json.dumps(data).encode()
            __enter__ = lambda self: self
            __exit__ = lambda *a: None
            read = lambda self: self.data
        for entry, model in (({"name": "a:latest", "remote_host": "https://ollama.com"}, "a"), ({"name": "b:cloud"}, "b:cloud"), ({"name": "x"}, "c")):
            with patch.dict(os.environ, {"LOCAL_LLM_MODEL": model, "LOCAL_LLM_URL": "http://127.0.0.1:1"}), patch.object(llm, "_open", return_value=Reply({"models": [entry]})), self.assertRaises(llm.LLMError):
                llm.check()

    def test_tells_closed_from_stuck_and_only_opens_when_closed(self):
        with tempfile.TemporaryDirectory() as folder, socket.create_server(("127.0.0.1", 0)) as stuck:  # 接了電話卻不說話
            app = Path(folder, "Programs/Ollama/ollama app.exe")
            busy = f"http://127.0.0.1:{stuck.getsockname()[1]}"
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "LOCAL_LLM_URL": busy}), self.assertRaisesRegex(llm.LLMError, "沒有回應"):
                llm.check()
            refused = URLError(ConnectionRefusedError())
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "LOCAL_LLM_URL": llm.DEFAULTS["LOCAL_LLM_URL"]}), patch.object(llm.subprocess, "Popen") as run:
                with patch.object(llm, "_open", side_effect=refused):
                    self.assertRaisesRegex(llm.LLMError, "沒有打開", llm.check)
                    llm.start()
                    run.assert_not_called()  # 沒有安裝
                    app.parent.mkdir(parents=True)
                    app.touch()
                    with patch.dict(os.environ, {"LOCAL_LLM_URL": "http://127.0.0.1:1"}):
                        llm.start()
                    run.assert_not_called()  # 使用者改用別的位址
                    if os.name == "nt":
                        llm.start()
                        self.assertEqual(run.call_args.kwargs["cwd"], app.parent)
                run.reset_mock()
                with patch.object(llm, "_open", side_effect=TimeoutError):
                    llm.start()
                run.assert_not_called()  # 已經開著，只是卡住


class WebTest(AppCase):
    def test_http(self):
        self.evening()
        port = self.serve()
        c = HTTPConnection("127.0.0.1", port)
        c.request("GET", "/app.js")
        r = c.getresponse()
        r.read()
        c.close()
        self.assertEqual((r.status, r.headers["Content-Type"], r.headers["Cache-Control"]), (200, "text/javascript; charset=utf-8", "no-cache"))
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        for path, status in (("/", 200), ("/styles.css", 200), ("/../web.py", 404), ("/%2e%2e/web.py", 404), ("/static/app.js", 404), ("/C:/x.js", 404), ("/api/none", 404), ("/api/stock?symbol=bad", 400), ("/api/stock", 400)):
            self.assertEqual(self.call(port, "GET", path)[0], status, path)
        self.assertEqual(self.call(port, "GET", "/api/live", headers={"Host": "evil.example"})[0], 403)
        for body, headers, status in (('{"symbol":"2412.TW"}', {}, 200), ('{"symbol":"1101.TW"}', {"Origin": "http://evil.example"}, 403), ('{"symbol":"1101.TW"}', {"Origin": f"https://127.0.0.1:{port}"}, 403),
                                      ("[]", {}, 400), ("{", {}, 400), ('{"symbol":5}', {}, 400), ('{"symbol":"9999.TW"}', {}, 400), ("x" * 20000, {}, 413)):
            code, text = self.call(port, "POST", "/api/watch", body, headers)
            self.assertEqual(code, status, body[:20])
            if status != 200:
                self.assertRegex(json.loads(text)["error"], "[\u4e00-\u9fff]")
        self.assertIn("2412.TW", self.service.mine())
        self.assertNotIn("1101.TW", self.service.mine())

    def test_every_page_has_its_data(self):
        port = self.serve()
        self.assertEqual({len(w["spark"]) for w in self.service.live()["watchlist"]}, {0})
        for path in ("live", "today", "lessons", "scam", "game?kind=mystery", "plan", "practice", "sectors", "proof", "search?q=0050"):  # 資料庫還是空的
            status, text = self.call(port, "GET", f"/api/{path}")
            self.assertEqual(status, 200, (path, text))
        today = json.loads(self.call(port, "GET", "/api/today")[1])
        self.assertEqual((today["day"], today["stage"], today["mine"], today["top"], today["demo"]), (None, None, [], [], None))
        self.tick("2026-12-23T23:00")
        get = lambda path: json.loads(self.call(port, "GET", f"/api/{path}")[1])
        self.assertEqual([len(r["spark"]) for r in get("today")["mine"] + get("today")["top"] + get("live")["watchlist"]], [30] * 13)
        self.assertEqual(get("today")["mine"][0]["spark"], [b[4] for b in ALL["0050.TW"] if b[0] <= "2026-12-23"][-30:])
        self.assertNotIn("{{", json.dumps(get("lessons")))
        self.assertNotIn("model", get("proof"))
        self.assertEqual(self.call(port, "GET", "/api/game?kind=x")[0], 400)
        self.assertEqual(get("sectors")["sectors"][0]["name"], "水泥工業")
        self.assertEqual(len(get("sector?name=%E6%B0%B4%E6%B3%A5%E5%B7%A5%E6%A5%AD&market=TW")), 63)
        self.assertEqual([x["symbol"] for x in get("search?q=2330")], ["2330.TW"])
        self.assertEqual(self.call(port, "POST", "/api/plan", {"answers": ANSWERS | {"loss": 33}})[0], 400)
        self.assertTrue(json.loads(self.call(port, "POST", "/api/plan", {"answers": ANSWERS})[1])["plan"]["ready"])
        self.assertEqual(self.call(port, "POST", "/api/lesson", {"id": "scams", "score": 3})[0], 200)
        for bad in ({"id": "scams", "score": 4}, {"id": "x", "score": 1}, {"id": ["x"], "score": 1}):
            self.assertEqual(self.call(port, "POST", "/api/lesson", bad)[0], 400)
        self.assertEqual({x["id"]: x["score"] for x in get("lessons")["lessons"]}["scams"], 3)

    def test_ask_streams_and_reports_errors(self):
        self.evening()
        port = self.serve()
        with patch.object(llm, "stream", return_value=(t for t in ("先等等，", "目標 98765"))):
            status, text = self.call(port, "POST", "/api/ask", {"symbol": "2330.TW", "question": "可以買嗎"})
        self.assertEqual((status, [json.loads(x) for x in text.splitlines()]), (200, [{"t": "先等等，"}, {"t": "目標 98765"}, {"done": True, "unknown": ["98765"]}]))

        def broken(prompt):
            raise llm.LLMError("Ollama 沒有打開")
            yield
        with patch.object(llm, "stream", broken):
            self.assertIn("Ollama 沒有打開", self.call(port, "POST", "/api/ask", {"question": "我該做什麼"})[1])
        self.assertEqual(self.call(port, "POST", "/api/ask", {"question": "x" * 501})[0], 400)
        self.assertEqual(self.service.answering, set())


if __name__ == "__main__":
    unittest.main()
