import copy
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from stockmate import market, research, sources
from stockmate.market import INDEX, TAIPEI
from stockmate.sources import History
from stockmate.store import DEFAULT_WATCHLIST, Store, earnings_deadline, revenue_growth


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TAIPEI)


class MarketTest(unittest.TestCase):
    holidays = {"2026-12-25": "行憲紀念日"}

    def test_session(self):
        for when, index_day, state in [
            ("2026-12-24T08:59", None, "closed"), ("2026-12-24T09:00", None, "open"), ("2026-12-24T13:29", "2026-12-24", "open"),
            ("2026-12-24T13:30", "2026-12-24", "closed"), ("2026-12-25T10:00", None, "closed"), ("2026-12-26T10:00", None, "closed"),
            ("2026-12-24T09:30", "2026-12-23", "closed"),  # 颱風假：大盤沒有今天的報價
        ]:
            self.assertEqual(market.session(at(when), self.holidays, index_day)["state"], state, when)

    def test_trading_days(self):
        self.assertEqual(market.last_settled_day(at("2026-12-24T14:04"), self.holidays), date(2026, 12, 23))
        self.assertEqual(market.last_settled_day(at("2026-12-24T14:05"), self.holidays), date(2026, 12, 24))
        self.assertEqual(market.last_settled_day(at("2026-12-28T10:00"), self.holidays), date(2026, 12, 24))
        self.assertEqual(market.next_trading_day(date(2026, 12, 24), self.holidays), date(2026, 12, 28))

    def test_tick_limits_and_tax(self):
        prices = (9.999, 49.99, 99.99, 499.9, 999.9, 1003)
        self.assertEqual([market.round_down_to_tick("2330.TW", p) for p in prices], [9.99, 49.95, 99.9, 499.5, 999, 1000])
        self.assertEqual(market.round_down_to_tick("0050.TW", 89.27), 89.25)
        self.assertEqual(market.price_limits("2603.TW", 187), (168.5, 205.5))  # 證交所公布的漲跌停價
        self.assertEqual(market.price_limits("2317.TW", 114), (103, 125))
        self.assertEqual([market.sell_tax_rate(s) for s in ("2330.TW", "0050.TW", "00679B.TWO", INDEX, "9105.TW", "910861.TW")], [0.003, 0.001, 0, 0, 0.001, 0.001])  # 91 開頭是存託憑證
        with patch.object(market, "datetime") as clock:
            for day, step in (("2027-07-04", 5), ("2027-07-05", 1)):
                clock.now.return_value = at(f"{day}T10:00")
                self.assertEqual(market.tick("2330.TW", 1500), step)

    def test_symbols(self):
        for text, ok in (("2330.TW", True), ("00679B.TWO", True), ("^TWII", True), ("2330", False), ("2330.TW;", False), ("../a", False)):
            self.assertEqual(bool(market.SYMBOL.fullmatch(text)), ok, text)


class FetchTest(unittest.TestCase):
    def test_retry_once_only_for_temporary_failures(self):
        def broken(code):
            return HTTPError("https://x.example", code, "", {}, None)
        with patch.object(sources.time, "sleep"):
            for error, calls in ((URLError("timed out"), 2), (IncompleteRead(b"x", 10), 2), (broken(525), 2), (broken(403), 1), (broken(429), 1)):
                with patch.object(sources, "urlopen", side_effect=error) as opened, self.assertRaises(OSError):
                    sources.fetch("https://x.example/")
                self.assertEqual(opened.call_count, calls, error)

    def test_blocked_page_is_a_network_error_not_an_unknown_symbol(self):
        with patch.object(sources, "fetch", return_value="<html>因為安全性考量</html>"), self.assertRaises(OSError):
            sources.fetch_history("2330.TW")

    def test_unexpected_json_is_a_format_error(self):
        fetches = [lambda: sources.fetch_history("2330.TW"), lambda: sources.fetch_quotes(["2330.TW"]), lambda: sources.fetch_official_month("8069.TWO", "2026-12"),
                   lambda: sources.fetch_fundamentals("2330.TW"), lambda: sources.fetch_market_prices("2026-12-24"), lambda: sources.fetch_market_chips("2026-12-24"),
                   lambda: sources.fetch_market_margin("2026-12-24"), lambda: sources.fetch_market_valuation("2026-12-24"), lambda: sources.fetch_events(2020, {"2330"}),
                   sources.fetch_latest_revenue, sources.fetch_companies, sources.fetch_warnings, sources.fetch_exdates, lambda: sources.fetch_holidays(2026)]
        for text in ("null", "1", '"x"', "[null]"):
            with patch.object(sources, "fetch", return_value=text):
                for n, call in enumerate(fetches):
                    with self.subTest(text=text, n=n), self.assertRaises(RuntimeError):
                        call()

    def test_unknown_symbol(self):
        with patch.object(sources, "fetch", side_effect=HTTPError("u", 404, "", {}, None)), self.assertRaises(ValueError):
            sources.fetch_history("9999.TW")

    def test_finmind_quota(self):
        for code in (402, 403, 429):
            with patch.object(sources, "fetch", side_effect=HTTPError("u", code, "", {}, None)), self.assertRaises(sources.QuotaError):
                sources.fetch_fundamentals("2330.TW")
        with patch.object(sources, "fetch", return_value='{"msg":"Requests reach the upper limit.","status":402}'), self.assertRaises(sources.QuotaError):
            sources.fetch_fundamentals("2330.TW")


class QuoteTest(unittest.TestCase):
    item = {"c": "2330", "n": "台積電", "ex": "tse", "d": "20261224", "tlong": "1798093800000", "z": "-", "trade": {"z": "2120.0"},
            "y": "2065", "o": "2100", "h": "2140", "l": "2095", "v": "13512"}

    def test_price_between_two_trades_is_the_last_trade(self):
        q = sources.parse_quote(self.item)
        self.assertEqual((q.symbol, q.day, q.time, q.price, q.volume), ("2330.TW", "2026-12-24", "2026-12-24T14:30:00+08:00", 2120, 13_512_000))
        self.assertIsNone(sources.parse_quote(self.item | {"trade": None}).price)
        self.assertIsNone(sources.parse_quote({"c": "2330", "ex": "tse", "d": ""}))
        self.assertEqual(sources.parse_quote(self.item | {"c": "t00", "z": "38040.02"}).volume, 0)

    def test_breadth_counts_only_stocks_that_traded_on_the_latest_day(self):
        def quote(code, **changes):
            return sources.parse_quote(self.item | {"c": code} | changes)
        quotes = [quote("1101"), quote("1102", trade={"z": "2065"}), quote("1103", trade={"z": "2000"}), quote("1104", trade=None),
                  quote("1105", d="20261223"), quote("t00", z="38040")]
        got = sources.count_breadth({q.symbol: q for q in quotes})
        self.assertEqual((got["up"], got["down"], got["flat"]), (1, 1, 1))
        self.assertIsNone(sources.count_breadth({}))

    def test_breadth_retries_the_failed_part_and_never_counts_half_the_market(self):
        symbols, asked = [f"{n}.TW" for n in range(1101, 1351)], []

        def busy(times):
            def fetch(part):
                asked.append(part[0])
                if part[0] == "1201.TW" and asked.count("1201.TW") <= times:
                    raise OSError("忙")
                return {s: sources.parse_quote(self.item | {"c": s[:4]}) for s in part}
            return fetch
        with patch.object(sources.time, "sleep"), patch.object(sources, "fetch_quotes", side_effect=busy(2)):
            self.assertEqual(sources.fetch_breadth(symbols)["up"], 250)
        self.assertEqual(asked, ["1101.TW", "1201.TW", "1301.TW", "1201.TW", "1201.TW"])
        clock = iter(range(0, 10_000, 50))
        with patch.object(sources.time, "sleep"), patch.object(sources.time, "monotonic", lambda: next(clock)), patch.object(sources, "fetch_quotes", side_effect=busy(10 ** 6)), self.assertRaises(OSError):
            sources.fetch_breadth(symbols)


class HistoryTest(unittest.TestCase):
    def test_latest_price_empty_days_and_events(self):
        t = [int(at(f"2026-12-{d}T09:00").timestamp()) for d in (22, 23)]
        payload = {"chart": {"result": [{
            "timestamp": t, "indicators": {"quote": [{"open": [10, None], "high": [11, None], "low": [9, None], "close": [10.5, None], "volume": [100, None]}]},
            "meta": {"regularMarketTime": int(at("2026-12-24T13:30").timestamp()), "regularMarketPrice": 12, "regularMarketDayHigh": 12.5, "regularMarketDayLow": 11, "regularMarketVolume": 7},
            "events": {"dividends": {"x": {"date": t[0], "amount": 0.5}, "z": {"date": t[1], "amount": 2.1}}, "splits": {"y": {"date": t[1], "numerator": 1050.0, "denominator": 1000.0}}}}]}}
        got = sources.parse_history(payload)
        self.assertEqual(got.bars, [("2026-12-22", 10, 11, 9, 10.5, 100), ("2026-12-24", 12, 12.5, 11, 12, 7)])
        self.assertEqual((got.dividends, got.splits), ({"2026-12-22": 0.5, "2026-12-23": 2.0}, {"2026-12-23": 1.05}))  # 23 日缺價也保留原日期，之後補官方價才會用對比例；同一天配股又配息
        with self.assertRaises(ValueError):
            sources.parse_history({"chart": {"error": {"description": "Not Found"}}})

    def test_answer_without_daily_prices_never_replaces_saved_history(self):
        meta = {"regularMarketTime": int(at("2026-12-24T13:30").timestamp()), "regularMarketPrice": 12}
        for result in ({"meta": meta, "indicators": {"quote": [{}]}}, {"meta": {"symbol": "2330.TW"}}):
            with patch.object(sources, "fetch_json", return_value={"chart": {"result": [result]}}), self.assertRaises(OSError):
                sources.fetch_history("2330.TW")

    def test_impossible_one_day_price_is_dropped(self):
        def history(closes):
            t = [int(at(f"2026-12-{d}T09:00").timestamp()) for d in range(21, 21 + len(closes))]
            return [b[4] for b in sources.parse_history({"chart": {"result": [{"timestamp": t, "indicators": {"quote": [dict.fromkeys(("open", "high", "low", "close"), closes) | {"volume": closes}]}}]}}).bars]
        self.assertEqual(history([41.2, 4215, 42]), [41.2, 42])
        self.assertEqual(history([41.2, 0.4, 42]), [41.2, 42])
        self.assertEqual(history([41.2, 45.3, 42]), [41.2, 45.3, 42])

    def test_official_month(self):
        fields = ["日期", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差", "成交筆數", "註記"]
        twse = {"stat": "OK", "fields": fields, "data": [
            ["115/12/24", "14,879,244", "1", "2,100.00", "2,140.00", "2,095.00", "2,120.00", "+55", "9", ""],
            ["115/12/23", "0", "0", "--", "--", "--", "--", "0", "0", ""]]}
        self.assertEqual(sources.parse_official_month("2330.TW", twse), [("2026-12-24", 2100, 2140, 2095, 2120, 14_879_244)])
        index = {"stat": "OK", "fields": ["日期", "開盤指數", "最高指數", "最低指數", "收盤指數"], "data": [["115/12/24", "1", "4", "1", "3"]]}
        self.assertEqual(sources.parse_official_month(INDEX, index), [("2026-12-24", 1, 4, 1, 3, 0)])
        for unit in ("成交張數", "成交仟股"):  # 上櫃的量是張
            tpex = {"stat": "ok", "tables": [{"fields": ["日 期", unit, "成交仟元", "開盤", "最高", "最低", "收盤", "漲跌", "筆數"],
                                             "data": [["115/12/24", "9,583", "1", "145.00", "149.00", "141.50", "145.00", "2.00", "5"]]}]}
            self.assertEqual(sources.parse_official_month("8069.TWO", tpex), [("2026-12-24", 145, 149, 141.5, 145, 9_583_000)])
        self.assertEqual(sources.parse_official_month("2330.TW", {"stat": "很抱歉，沒有符合條件的資料!"}), [])

    def test_official_events_turn_raw_prices_into_comparable_ones(self):
        def bar(day, close):
            return (day, close, close, close, close, 1000)
        raw = [bar("2017-01-03", 100), bar("2017-01-04", 86), bar("2017-01-05", 172)]
        events = [("1.TW", "2017-01-04", 5.0, 1.1), ("1.TW", "2017-01-05", 6.0, 0.5), ("1.TW", "2016-01-01", 9.0, 2.0)]
        got = sources.adjust(raw, events)
        self.assertEqual(got.splits, {"2017-01-04": 1.1, "2017-01-05": 0.5})  # 開始日以前的事件不影響
        first, second, last = got.bars
        self.assertAlmostEqual((second[4] + got.dividends["2017-01-04"]) / first[4], (86 * 1.1 + 5) / 100, 4)  # 配股加現金，不是大跌
        self.assertAlmostEqual((last[4] + got.dividends["2017-01-05"]) / second[4], (172 * 0.5 + 6) / 86, 4)  # 減資不是大漲，退還的現金也算
        self.assertEqual((last[4:], first[5]), ((172, 1000), 550))
        typhoon = sources.adjust([bar("2026-07-09", 542), bar("2026-07-13", 467.5)], [("3034.TW", "2026-07-10", 23.0, 1.0)])
        self.assertEqual(typhoon.dividends, {"2026-07-13": 23})  # 除息日颱風休市，下一個交易日才反映

    def test_exchange_event_tables(self):
        def twse(**names):
            return {"fields": list(names), "data": [list(names.values())]}
        pages = {
            "TWT49U?": {"fields": ["資料日期", "股票代號", "除權息前收盤價", "減除股利參考價", "權/息"], "data": [
                ["113年07月25日", "1519", "940.00", "849.09", "權息"], ["111年01月12日", "2406", "28.15", "28.15", "權"],  # 現金增資：沒參加的人沒有變
                ["111年01月12日", "3008", "2,470.00", "2,438.84", "息"], ["111年01月12日", "9999", "10.00", "9.00", "息"]]},
            "TWT49UDetail": twse(**{"(每股配發現金股利)除息": "6 元／股", "A. 按普通股股東持股比例每千股無償配股": "100 股"}),
            "TWTAUU": twse(恢復買賣日期="111/09/19", 股票代號="2603", 詳細資料="2603  ,20220906"),
            "TWTAVUDetail": twse(**{"每壹仟股換發新股票：": "400.00000000 股", "每股退還股款：": "6.000000 元/股", "原股每股配發現金股利：": "0 元/股"}),
            "TWTB8U": twse(恢復買賣日期="114/08/25", 股票代號="2327", 停止買賣前收盤價格="546.00", 恢復買賣參考價="136.50"),
            "TWTCAU": twse(恢復買賣日期="114/06/18", ETF代號="0050", 停止買賣前收盤價格="188.65", 恢復買賣參考價="47.16"),
            "exDailyQ": {"tables": [twse(代號="5287", 除權息日期="111/01/04", 現金股利="0.00000000", 每仟股無償配股="183.09383515")]},
            "revivt": {"tables": [twse(股票代號="3086", 恢復買賣日期="1060330", 詳細資料="<tr><th>每壹仟股換發新股票:</th><td>495.31897000&nbsp股</td></tr><tr><th>每股退還股款:</th><td>0.00000000&nbsp元/股</td></tr>")]}}
        with patch.object(sources, "fetch_json", side_effect=lambda url: next(page for name, page in pages.items() if name in url)):
            got = {code: (day, round(cash, 4), round(ratio, 6)) for code, day, cash, ratio in sources.fetch_events(2022, {"1519", "2406", "3008", "2603"})}
        with patch.object(sources, "fetch_json", side_effect=lambda url: {"stat": "很抱歉，沒有符合條件的資料!"} if "twse" in url else next(page for name, page in pages.items() if name in url)):
            self.assertEqual({e[0] for e in sources.fetch_events(2016, {"1519"})}, {"5287.TWO", "3086.TWO"})  # 證交所那一年沒有
        self.assertEqual(got.pop("3008.TW"), ("2022-01-12", 31.16, 1))
        self.assertEqual(got, {"1519.TW": ("2024-07-25", 6, 1.1), "2406.TW": ("2022-01-12", 0, 1), "2603.TW": ("2022-09-19", 6, 0.4), "2327.TW": ("2025-08-25", 0, 4),
                               "0050.TW": ("2025-06-18", 0, 4), "5287.TWO": ("2022-01-04", 0, 1.183094), "3086.TWO": ("2017-03-30", 0, 0.495319)})


class MarketFilesTest(unittest.TestCase):
    prices = {"stat": "OK", "date": "20261224", "tables": [
        {"title": "價格指數", "fields": ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)", "特殊處理註記"],
         "data": [["水泥類指數", "116.76", "+", "2.21", "1.93", ""], ["電子工業類指數", "1", "+", "1", "1", ""], ["航運類指數", "208.87", "-", "0.01", "--", ""],
                  ["其他電子類指數", "215.05", "+", "4", "2.27", ""], ["其他類指數", "254.33", "+", "1", "0.58", ""]]},
        {},
        {"title": "漲跌證券數合計", "fields": ["類型", "整體市場", "股票"], "data": [["上漲(漲停)", "5,024(48)", "651(18)"], ["下跌(跌停)", "4,695(139)", "321(1)"], ["持平", "798", "105"], ["未成交", "29,203", "7"]]},
        {"title": "每日收盤行情", "fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌(+/-)", "漲跌價差"],
         "data": [["2330", "台積電", "14,879,244", "1", "31,465,122,842", "2,100.00", "2,140.00", "2,095.00", "2,120.00", "<p style= color:red>+</p>", "55.00"],
                  ["2412", "中華電", "10", "1", "1,700", "170.00", "170.00", "170.00", "170.00", "<p style= color:green>-</p>", "0.50"],
                  ["2603", "長榮", "10", "1", "1,700", "93.50", "93.50", "93.50", "93.50", "<p>X</p>", "0.00"],
                  ["9999", "沒成交", "0", "0", "0", "--", "--", "--", "--", "", "0.00"], ["03001P", "某權證", "1", "1", "1", "1", "1", "1", "1", "+", "1"]]}]}

    def test_prices_breadth_and_sectors(self):
        rows = sources.parse_market_prices("TW", self.prices)
        self.assertEqual(rows[0], ("2330.TW", "台積電", 2100, 2140, 2095, 2120, 14_879_244, 31_465_122_842, 2.66))
        self.assertEqual([(r[0], r[8]) for r in rows[1:]], [("2412.TW", -0.29), ("2603.TW", None)])  # 除權息日不比價
        self.assertEqual(sources.parse_breadth("TW", self.prices), {"up": 651, "down": 321, "flat": 105, "limit_up": 18, "limit_down": 1})
        self.assertEqual(sources.parse_sector_index("TW", self.prices), [
            ("TW", "水泥工業", 116.76, 1.93), ("TW", "航運業", 208.87, 0.0), ("TW", "其他電子業", 215.05, 2.27), ("TW", "其他", 254.33, 0.58)])
        tpex = {"tables": [{"fields": ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "均價", "成交股數", "成交金額(元)"],
                            "data": [["8069", "元太", "145.00", "+2.00 ", "145.00", "149.00", "141.50", "1", "9,582,929", "1,396,291,744"], ["700001", "權證", *"11111111"]]}]}
        self.assertEqual(sources.parse_market_prices("TWO", tpex), [("8069.TWO", "元太", 145, 149, 141.5, 145, 9_582_929, 1_396_291_744, 1.4)])

    def test_not_published_yet_is_empty_but_changed_format_is_an_error(self):
        nothing = {"stat": "很抱歉，沒有符合條件的資料!"}
        with patch.object(sources, "_twse", return_value=nothing), patch.object(sources, "_tpex", return_value={"date": "20261225", "tables": [{"data": []}]}):
            self.assertEqual(sources.fetch_market_prices("2026-12-25"), ([], {}, []))
            for fetch in (sources.fetch_market_chips, sources.fetch_market_margin, sources.fetch_market_valuation):
                self.assertEqual(fetch("2026-12-25"), [])
        self.assertFalse(sources._published(self.prices, "2026-12-25"))  # 給了別天的資料
        with self.assertRaises(RuntimeError):
            sources.parse_market_prices("TW", {"tables": [{"fields": ["代碼"], "data": [["2330"]]}]})
        with self.assertRaises(RuntimeError):
            sources.parse_market_chips("TWO", {"tables": [{"fields": ["代號"] * 24, "data": []}]})

    def test_one_market_without_rows_is_not_published(self):
        """證交所的檔案裡還有指數與合計表，那些有資料不代表個股已經公布。"""
        def page(fields, *row):
            return {"date": "20261224", "tables": [{"fields": fields, "data": [list(row)] if row else []}]}
        quotes = ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "成交股數", "成交金額(元)"]
        tpex = {"dailyQuotes": page(quotes, "8069", "元太", "145", "+2", "145", "149", "141", "9", "1"), "highlight": page(["上漲家數", "下跌家數", "平盤家數", "漲停家數", "跌停家數"], *"11111"),
                "indexSummary": page(["指數", "收市指數", "漲跌幅度(%)"], "紡織纖維類", "1", "1"), "margin": page(["代號", "資餘額"], "8069", "5")}
        half = copy.deepcopy(self.prices)
        half["tables"][3]["data"] = []
        summary = page(["代號", "名稱", "今日餘額"])
        summary["tables"].insert(0, {"fields": ["項目", "今日餘額"], "data": [["融資", "1"]]})
        listed = page(["代號", "名稱", "今日餘額"], "2330", "台積電", "7")
        def ask(twse, **changes):
            pages = tpex | changes
            return patch.multiple(sources, _twse=lambda *a, **k: twse, _tpex=lambda path, day, **k: next(p for name, p in pages.items() if name in path))
        with ask(self.prices):
            self.assertEqual([r[0] for r in sources.fetch_market_prices("2026-12-24")[0]], ["2330.TW", "2412.TW", "2603.TW", "8069.TWO"])
        with ask(half):
            self.assertEqual(sources.fetch_market_prices("2026-12-24"), ([], {}, []))
        for twse, changes, expected in ((listed, {}, [("2330.TW", 7), ("8069.TWO", 5)]), (summary, {}, []), (listed, {"margin": page(["代號", "資餘額"], "合計", "5")}, [])):
            with ask(twse, **changes):
                self.assertEqual(sources.fetch_market_margin("2026-12-24"), expected)

    def test_chips_margin_valuation(self):
        t86 = {"fields": ["證券代號", "證券名稱", "外陸資買賣超股數(不含外資自營商)", "投信買賣超股數"], "data": [["2330", "台積電", "3,014,681", "-134,312"], ["03001P", "權證", "1", "1"]]}
        self.assertEqual(sources.parse_market_chips("TW", t86), [("2330.TW", 3_014_681, -134_312)])
        fields = ["代號", "名稱"] + ["買進股數", "賣出股數", "買賣超股數"] * 7 + ["三大法人買賣超股數合計"]
        row = ["8069", "元太", *(str(i) for i in range(2, 24))]
        self.assertEqual(sources.parse_market_chips("TWO", {"tables": [{"fields": fields, "data": [row]}]}), [("8069.TWO", 4, 13)])
        margin = {"tables": [{"fields": ["項目", "今日餘額"], "data": []}, {"fields": ["代號", "名稱", "買進", "今日餘額", "買進", "今日餘額"], "data": [["2330", "台積電", "1", "27,570", "1", "9"]]}]}
        self.assertEqual(sources.parse_market_margin("TW", margin), [("2330.TW", 27_570)])  # 第二個今日餘額是融券
        value = {"fields": ["證券代號", "殖利率(%)", "本益比", "股價淨值比"], "data": [["2330", "1.04", "21.58", "7.86"], ["1101", "0.00", "-", "0.78"]]}
        self.assertEqual(sources.parse_market_valuation("TW", value), [("2330.TW", 21.58, 7.86, 1.04), ("1101.TW", None, 0.78, 0.0)])

    def test_revenue_brings_last_year_too(self):
        row = {"公司代號": "1101", "資料年月": "11511", "營業收入-當月營收": "13955298", "營業收入-去年當月營收": "13121753"}
        self.assertEqual(sources.parse_revenue("TW", [row]), [("1101.TW", "2026-11", 13_955_298_000), ("1101.TW", "2025-11", 13_121_753_000)])

    def test_companies(self):
        got = sources.parse_companies("TW", [{"公司代號": "2330", "公司簡稱": "台積電", "產業別": "24"}, {"公司代號": "9998", "公司簡稱": "新產業", "產業別": "77"}],
                                      [{"基金代號": "0050", "基金簡稱": "元大台灣50"}])
        self.assertEqual(got, [("2330.TW", "台積電", "半導體業", "TW"), ("9998.TW", "新產業", "其他", "TW"), ("0050.TW", "元大台灣50", "ETF", "TW")])

    def test_warnings(self):
        fields = ["編號", "公布日期", "證券代號", "證券名稱", "累計", "處置條件", "處置起迄時間", "處置措施", "處置內容", "備註"]
        twse = {"stat": "OK", "fields": fields, "data": [[1, "115/12/17", "1795", "美時", 1, "連續三次", "115/12/18～115/12/24", "第一次處置", "處置原因\n處置期間", ""], [2, "115/12/17", "059664", "權證", 1, "", "115/12/18～115/12/24", "", "", ""]]}
        self.assertEqual(sources.parse_warnings("TW", "punish", twse), [("1795.TW", "punish", "2026-12-18", "2026-12-24", "處置原因 處置期間")])
        tpex = [{"Date": "1151223", "SecuritiesCompanyCode": "3259", "DispositionPeriod": "1151224~1151231", "DisposalCondition": "x"}]
        self.assertEqual(sources.parse_warnings("TWO", "punish", tpex), [("3259.TWO", "punish", "2026-12-24", "2026-12-31", "x")])
        self.assertEqual(sources.parse_warnings("TW", "notice", {"stat": "OK"}), [])

    def test_exdates(self):
        twse = {"fields": ["除權除息日期", "股票代號", "名稱", "除權息", "無償配股率", "現金股利"], "data": [
            ["116年01月07日", "0056", "高股息", "息", "0.00000000", "<p>待公告</p>"], ["115年12月28日", "2412", "中華電", "權息", "0.05000000", "1.50000000"],
            ["115年12月31日", "6885", "現金增資", "權", "0.00000000", "0.00000000"]]}
        self.assertEqual(sources.parse_exdates("TW", twse), [("0056.TW", "2027-01-07", "息", None, 0), ("2412.TW", "2026-12-28", "權息", 1.5, 0.05), ("6885.TW", "2026-12-31", "權", 0, 0)])
        tpex = [{"ExRrightsExDividendDate": "1151215", "SecuritiesCompanyCode": "00942B", "ExRrightsExDividend": "除息", "CashDividend": "0.06200000", "StockDividendRatio": "0.00000000"}]
        self.assertEqual(sources.parse_exdates("TWO", tpex), [("00942B.TWO", "2026-12-15", "息", 0.062, 0)])

    def test_holidays_skip_trading_days(self):
        rows = [["2026-01-01", "開國紀念日", ""], ["2026-01-02", "國曆新年開始交易日", ""], ["2026-02-11", "農曆春節前最後交易日", ""]]
        self.assertEqual(sources.parse_holidays({"fields": ["日期", "名稱", "說明"], "data": rows}), {"2026-01-01": "開國紀念日"})

    def test_finmind_rows(self):
        day = {"date": "2016-12-01"}
        chips = [day | {"name": "Foreign_Investor", "buy": 10, "sell": 3}, day | {"name": "Foreign_Dealer_Self", "buy": 9, "sell": 0}, day | {"name": "Investment_Trust", "buy": 0, "sell": 5}]
        self.assertEqual(sources.parse_chips(chips), [("2016-12-01", 7, -5)])
        for kind, row, expected in (
            ("margin", day | {"MarginPurchaseTodayBalance": 14901}, ("2016-12-01", 14901)), ("valuation", day | {"PER": 0, "PBR": 1.75, "dividend_yield": 4.66}, ("2016-12-01", None, 1.75, 4.66)),
            ("revenue", {"date": "2017-01-01", "revenue_year": 2016, "revenue_month": 12, "revenue": 5}, ("2016-12", 5)), ("earnings", {"date": "2016-12-31", "type": "EPS", "value": -1.2}, ("2016-12-31", -1.2))):
            self.assertEqual(sources.FINMIND[kind][1]([row]), [expected])


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_old_records_are_imported_once_without_touching_the_old_file(self):
        old = self.dir / "market.db"
        c = sqlite3.connect(old)
        c.executescript("""
            CREATE TABLE watchlist (id INTEGER PRIMARY KEY, symbol TEXT, name TEXT); INSERT INTO watchlist (symbol, name) VALUES ('4571.TW', '鈞興-KY'), ('bad', 'x');
            CREATE TABLE holdings (symbol TEXT, day TEXT, price REAL, stop REAL); INSERT INTO holdings VALUES ('4571.TW', '2026-12-01', 100, 90);
            CREATE TABLE predictions (symbol TEXT, day TEXT, days INTEGER, close REAL, low REAL, high REAL, due TEXT, actual REAL);
            INSERT INTO predictions VALUES ('4571.TW', '2026-12-01', 5, 100, 95, 106, '2026-12-08', 101);""")
        c.close()
        before = old.read_bytes()
        store = Store(self.dir / "new.db", old=old)
        self.assertEqual([r["symbol"] for r in store.rows("SELECT symbol FROM watchlist")], ["4571.TW"])
        self.assertEqual(store.rows("SELECT price, stop FROM holdings"), [{"price": 100, "stop": 90}])
        self.assertEqual(store.rows("SELECT * FROM forecasts"), [{"symbol": "4571.TW", "day": "2026-12-01", "days": 5, "close": 100, "est_pct": None, "up_pct": None, "low": 95, "high": 106, "due": "2026-12-08", "actual": 101}])
        self.assertEqual(old.read_bytes(), before)
        store.rows("DELETE FROM watchlist")
        self.assertEqual(Store(self.dir / "new.db", old=old).rows("SELECT * FROM watchlist"), [])

    def test_locked_old_file_is_imported_at_the_next_start(self):
        old = self.dir / "market.db"
        c = sqlite3.connect(old)
        c.executescript("CREATE TABLE watchlist (id INTEGER PRIMARY KEY, symbol TEXT, name TEXT); INSERT INTO watchlist (symbol, name) VALUES ('4571.TW', '鈞興-KY'); BEGIN EXCLUSIVE;")
        real = sqlite3.connect
        with patch.object(sqlite3, "connect", side_effect=lambda *a, **k: real(*a, **k | {"timeout": 0.05})):
            store = Store(self.dir / "new.db", old=old)  # 照樣能開啟
        self.assertTrue(store.import_pending)
        self.assertEqual((store.rows("SELECT * FROM watchlist"), store.rows("SELECT * FROM synced")), ([], []))
        c.rollback()
        c.close()
        store = Store(self.dir / "new.db", old=old)  # 其他表本來就沒有，不算失敗
        self.assertFalse(store.import_pending)
        self.assertEqual([r["symbol"] for r in store.rows("SELECT symbol FROM watchlist")], ["4571.TW"])

    def test_two_first_starts_at_the_same_time(self):
        gate, real = threading.Barrier(2, timeout=5), Store._import
        def together(*args):
            try:
                gate.wait(0.5)  # 兩邊都確認過「還沒帶入」才往下走
            except threading.BrokenBarrierError:
                pass
            return real(*args)
        Store(self.dir / "a.db").rows("DELETE FROM synced")
        failed = []
        def start():
            try:
                Store(self.dir / "a.db")
            except Exception as e:
                failed.append(e)
        with patch.object(Store, "_import", side_effect=together):
            threads = [threading.Thread(target=start) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(failed, [])
        self.assertEqual(Store(self.dir / "a.db").rows("SELECT COUNT(*) AS n FROM watchlist"), [{"n": len(DEFAULT_WATCHLIST)}])

    def test_missing_or_broken_old_file_gives_the_default_watchlist(self):
        broken = self.dir / "broken.db"
        broken.write_bytes(b"not a database" * 100)
        for n, old in enumerate((None, self.dir / "missing.db", broken)):
            got = Store(self.dir / f"new{n}.db", old=old).rows("SELECT symbol FROM watchlist ORDER BY id")
            self.assertEqual([r["symbol"] for r in got], ["0050.TW", "006208.TW", "2330.TW", "2317.TW"])
        self.assertFalse((self.dir / "missing.db").exists())

    def test_history_is_replaced_as_a_whole(self):
        store = Store(self.dir / "a.db")
        store.save_history("0050.TW", History([("2025-06-10", 188, 189, 187, 188, 5), ("2025-06-18", 47, 48, 46, 47, 9)], {"2025-01-17": 2.7}, {}), "x")
        after = History([("2025-06-10", 47, 47.25, 46.75, 47, 20)], {"2025-01-17": 0.675}, {"2025-06-11": 4.0})
        store.save_history("0050.TW", after, "y")
        self.assertEqual(store.history("0050.TW"), after)
        self.assertEqual(store.rows("SELECT at FROM synced WHERE key = 'history 0050.TW'"), [{"at": "y"}])
        self.assertEqual(store.history("2330.TW"), History([]))

    def test_reading_while_history_is_replaced_never_mixes_old_and_new(self):
        store = Store(self.dir / "a.db")
        before, after = History([("2025-06-10", 4, 4, 4, 4, 1)]), History([("2025-06-10", 1, 1, 1, 1, 4)], {"2025-01-17": 1.0}, {"2025-06-11": 4.0})
        real = sqlite3.connect
        class Reader(sqlite3.Connection):
            def execute(self, sql, *args):
                got = super().execute(sql, *args)
                if "FROM bars" in sql and not saved:  # 剛讀完股價，背景更新就把整批換掉
                    rows = got.fetchall()
                    saved.append(1)
                    with patch.object(sqlite3, "connect", real):
                        store.save_history("0050.TW", after, "y")
                        store.save_history(INDEX, after, "y")
                    return rows
                return got
        for read in (store.history, store.inputs):
            store.save_history("0050.TW", before, "x")
            store.save_history(INDEX, before, "x")
            saved = []
            with patch.object(sqlite3, "connect", side_effect=lambda *a, **k: real(*a, factory=Reader, **k)):
                got = read("0050.TW")
            self.assertEqual((got.bars, got.dividends, got.splits), (before.bars, {}, {}))
            self.assertEqual(getattr(got, "market", before.bars), before.bars)

    def test_failed_write_changes_nothing(self):
        store = Store(self.dir / "a.db")
        with self.assertRaises(sqlite3.Error):
            store.save_history("2330.TW", History([("2026-12-24", 1, 1, 1, 1, 1), ("2026-12-24", 1, 1, 1, 1, 1)]), "x")
        self.assertEqual((store.history("2330.TW"), store.rows("SELECT * FROM synced WHERE key LIKE 'history%'")), (History([]), []))

    def test_inputs_never_show_numbers_before_they_are_public(self):
        store = Store(self.dir / "a.db")
        store.save_history(INDEX, History([("2026-12-24", 1, 1, 1, 1, 0)]), "x")
        store.save_rows("chips", [("2330.TW", "2026-12-24", 7, -5)])
        store.save_rows("margin", [("2330.TW", "2026-12-24", 27570)])
        store.save_rows("valuation", [("2330.TW", "2026-12-24", None, 7.86, 1.04)])
        store.save_rows("revenue", [("2330.TW", "2025-11", 100), ("2330.TW", "2026-11", 125), ("2330.TW", "2025-12", 100), ("2330.TW", "2026-12", 90)])
        store.save_rows("earnings", [("2330.TW", "2025-12-31", 19.5), ("2330.TW", "2026-03-31", 22.1)])
        got = store.inputs("2330.TW")
        self.assertEqual((got.chips, got.margin, got.valuation), ({"2026-12-24": (7, -5)}, {"2026-12-24": 27570}, {"2026-12-24": (None, 7.86, 1.04)}))
        self.assertEqual([(d, round(pct, 6)) for d, pct in got.revenue], [("2026-12-11", 25), ("2027-01-11", -10)])
        self.assertEqual(got.earnings, [("2026-03-31", "2025-12-31", 19.5), ("2026-05-15", "2026-03-31", 22.1)])
        self.assertEqual((got.bars, len(got.market)), ([], 1))
        self.assertEqual([earnings_deadline(f"2026-{q}") for q in ("06-30", "09-30")], ["2026-08-14", "2026-11-14"])
        self.assertEqual(revenue_growth({"2025-01": 0, "2026-01": 5}), [])


class ResearchTest(unittest.TestCase):
    def test_restart_continues_and_later_runs_only_add_new_days(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(research, "print", create=True), patch.object(research.time, "sleep"):
            store = Store(Path(folder) / "research.db")
            store.save_rows("universe", [(2016, "2311.TW")])
            asked = []
            def finmind(kind, symbol, start):
                asked.append((kind, symbol))
                if len(asked) == 3:
                    raise KeyboardInterrupt
                return [("2016-10" if kind == "revenue" else "2016-12-01", *{"prices": ("x", 10, 10, 10, 10, 1, 1, 0)}.get(kind, range({"chips": 2, "valuation": 3}.get(kind, 1))))]
            row = ("2311.TW", "日月光", 9, 9, 9, 9, 1, 1, -10.0)
            events = [("2311.TW", "2016-12-02", 1.0, 1.0)]
            with patch.object(research, "now", side_effect=lambda: self.now), patch.object(sources, "fetch_finmind", side_effect=finmind), \
                    patch.object(sources, "fetch_events", side_effect=lambda year, codes: events if year == 2016 else []) as official, patch.object(sources, "fetch_latest_revenue", return_value=[("2311.TW", "2016-11", 5), ("9999.TW", "2016-11", 5)]), \
                    patch.object(sources, "fetch_market_prices", return_value=([row, ("9999.TW", *row[1:])], {}, [])) as daily, patch.object(sources, "fetch_official_month", return_value=[("2016-12-02", 5, 5, 5, 5, 0)]), \
                    patch.object(sources, "fetch_market_chips", return_value=[("2311.TW", 7, 8)]), patch.object(sources, "fetch_market_margin", return_value=[("2311.TW", 9)]), patch.object(sources, "fetch_market_valuation", return_value=[("2311.TW", 1, 2, 3)]):
                self.now = at("2016-12-02T15:00")
                with self.assertRaises(KeyboardInterrupt):
                    research.main(folder)
                research.main(folder)
                self.assertEqual(len(asked), 1 + 2 * 3 + 3 * 5 + 1)  # 大盤、2 檔 ETF、3 檔股票，中斷的那一次重做
                self.assertEqual((len(set(asked)), daily.call_count, [c.args[0] for c in official.call_args_list]), (len(asked) - 1, 0, [2015, 2016]))
                self.now = at("2016-12-05T15:00")  # 星期一：只補星期五
                research.main(folder)
                self.assertEqual(([c.args for c in daily.call_args_list], len(asked)), ([("2016-12-02",)], 23))
            got = store.inputs("2311.TW")
            self.assertEqual([b[4] for b in got.bars], [10, 9])
            self.assertEqual((got.dividends, got.chips["2016-12-02"], got.margin["2016-12-02"], len(got.market)), ({"2016-12-02": 1}, (7, 8), 9, 2))
            self.assertEqual(store.rows("SELECT COUNT(*) AS n FROM daily WHERE symbol = '9999.TW'"), [{"n": 0}])

    def weekdays(self, first, last):
        days = (date.fromisoformat(first) + timedelta(days=n) for n in range(60))
        return [d.isoformat() for d in days if d.weekday() < 5 and d.isoformat() <= last]

    def test_no_holes_after_an_interrupted_run_a_later_stock_or_a_late_file(self):
        """已經在用的資料庫沒有「補齊到哪一天」的記號，要能從各檔的下載時間推回去。"""
        closed, late = "2026-11-10", "2026-11-12"  # 颱風休市；法人資料晚公布
        def finmind(kind, symbol, start):
            return [] if kind == "revenue" else [(d, *{"prices": ("x", 10, 10, 10, 10, 1, 1, 0), "chips": (1, 1), "margin": (1,), "valuation": (1, 1, 1)}[kind])
                                                 for d in self.weekdays("2026-11-02", (self.now - timedelta(days=1)).date().isoformat()) if d != closed]
        def market_file(*values):
            return lambda day: [] if day in (closed, self.missing) else [(s, *values) for s in ("2311.TW", "2603.TW", "2330.TW", "2317.TW", "0050.TW", "006208.TW")]
        prices = market_file("n", 9, 9, 9, 9, 1, 1, 0.0)
        with tempfile.TemporaryDirectory() as folder, patch.object(research, "print", create=True), patch.object(research.time, "sleep"), \
                patch.object(research, "now", side_effect=lambda: self.now), patch.multiple(
                    sources, fetch_finmind=finmind, fetch_events=lambda *a: [], fetch_latest_revenue=lambda: [], fetch_market_prices=lambda d: (prices(d) if d != self.missing else [("x", *"12345678")], {}, []),
                    fetch_official_month=lambda s, month: [(d, 5, 5, 5, 5, 0) for d in self.weekdays("2026-11-02", (self.now - timedelta(days=1)).date().isoformat()) if d != closed and d[:7] == month],
                    fetch_market_chips=market_file(1, 1), fetch_market_margin=market_file(1), fetch_market_valuation=market_file(1, 1, 1)):
            store, self.missing = Store(Path(folder) / "research.db"), None
            store.save_rows("universe", [(year, "2311.TW") for year in range(2017, 2027)])
            self.now = at("2026-11-04T20:00")
            research.download(store, [INDEX, "0050.TW", "006208.TW", "2330.TW"])  # 中斷，隔幾天才繼續
            self.now, self.missing = at("2026-11-14T20:00"), late
            store.save_rows("universe", [(2026, "2603.TW")])  # 後來才加入的股票
            research.main(folder)
            self.assertEqual(max(d for d in store.inputs("0050.TW").chips), "2026-11-11")  # 沒公布完整的那天之後先不補
            self.now, self.missing = at("2026-11-19T20:00"), None
            research.main(folder)
            for symbol in (INDEX, "0050.TW", "2311.TW", "2603.TW"):
                got = store.inputs(symbol)
                expected = [d for d in self.weekdays("2026-11-02", "2026-11-18") if d != closed]
                self.assertEqual([b[0] for b in got.bars], expected, symbol)
                if symbol != INDEX:
                    self.assertEqual((list(got.chips), list(got.margin)), (expected, expected), symbol)
                if symbol not in (INDEX, "0050.TW"):
                    self.assertEqual(list(got.valuation), expected, symbol)
            with patch.object(sources, "fetch_market_prices") as asked:
                research.main(folder)
            self.assertEqual(asked.call_count, 0)  # 都補齊了就不再問

    def test_new_year_universe_counts_only_the_sampled_days(self):
        """去年入選的股票整個 12 月都有資料，全部加起來會讓它們永遠留在名單裡。"""
        old, new = ([f"{first + n}.TW" for n in range(60)] for first in (2000, 3000))
        with tempfile.TemporaryDirectory() as folder, patch.object(research, "print", create=True), patch.object(research, "now", return_value=at("2027-01-09T12:00")):
            store = Store(Path(folder) / "research.db")
            store.save_rows("universe", [(year, s) for year in range(2017, 2027) for s in old])
            store.save_rows("daily", [(s, d, "n", 1, 1, 1, 1, 1, 100.0, 0.0) for s in old for d in self.weekdays("2026-12-01", "2026-12-31")])
            with patch.object(sources, "fetch_market_prices", return_value=([(s, "n", 1, 1, 1, 1, 1, money, 0.0) for group, money in ((old, 100.0), (new, 300.0)) for s in group], {}, [])):
                research.build_universe(store)
            self.assertEqual({r["symbol"] for r in store.rows("SELECT symbol FROM universe WHERE year = 2027")}, set(new))

    def test_quota_waits_long_and_is_not_hammered(self):
        with patch.object(research, "print", create=True), patch.object(research.time, "sleep") as sleep:
            answers = iter([sources.QuotaError("402"), 7])
            def call():
                if isinstance(a := next(answers), Exception):
                    raise a
                return a
            self.assertEqual(research.patient(call), 7)
            self.assertGreaterEqual(sleep.call_args.args[0], 600)


if __name__ == "__main__":
    unittest.main()
