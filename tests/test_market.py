"""休市日曆、證交所報價解析、升降單位與回測／情境計算。"""

from __future__ import annotations

import unittest
from datetime import date

from app.adapters.twse import parse_daily_rows, parse_mis_item
from app.core.broker import save_corporate_actions
from app.core.market_calendar import TradingCalendar, parse_twse_holidays
from app.core.reality_check import run_backtest, summarize_backtests
from app.core.strategy import load_bars, market_scenario
from app.core.trading_rules import is_valid_tick, price_limit_range, securities_tax_rate, walk_book
from app.core.validator import save_validated_quotes, validate_quotes
from app.db.database import get_connection, init_db
from tests.fakes import HOLIDAYS, make_bars, taipei


class CalendarTest(unittest.TestCase):
    cal = TradingCalendar(HOLIDAYS, {2026, 2027})

    def test_session_states(self) -> None:
        expected = {(8, 0): "PRE", (9, 0): "OPEN", (13, 24): "OPEN", (13, 26): "AUCTION", (13, 30): "CLOSED", (20, 0): "CLOSED"}
        for (h, m), state in expected.items():
            self.assertEqual(self.cal.session(taipei(h, m))["state"], state, (h, m))
        holiday = self.cal.session(taipei(10, day=date(2026, 12, 25)))
        self.assertEqual((holiday["state"], holiday["reason"]), ("HOLIDAY", "行憲紀念日"))

    def test_order_after_close_skips_holiday_and_weekend(self) -> None:
        self.assertEqual(self.cal.order_trade_date(taipei(10)), date(2026, 12, 24))
        self.assertEqual(self.cal.order_trade_date(taipei(14)), date(2026, 12, 28))

    def test_holiday_table_keeps_first_and_last_trading_days_open(self) -> None:
        rows = [["2026-01-01", "中華民國開國紀念日", ""], ["2026-01-02", "國曆新年開始交易日", ""], ["2026-02-11", "農曆春節前最後交易日", ""]]
        self.assertEqual(list(parse_twse_holidays({"data": rows})), ["2026-01-01"])


class ParseTest(unittest.TestCase):
    ITEM = {"c": "2330", "ex": "tse", "n": "台積電", "d": "20261224", "tlong": "1798077600000", "z": "-", "trade": {"z": "2120.0"},
            "y": "2065.0", "o": "2100", "h": "2130", "l": "2095", "v": "12000", "u": "2270", "w": "1860",
            "a": "2120_2125_", "f": "10_20_", "b": "2115_2110_", "g": "5_6_"}

    def test_mis_item(self) -> None:
        book = parse_mis_item(self.ITEM)
        self.assertEqual((book.symbol, book.price, book.volume), ("2330.TW", 2120.0, 12_000_000))
        self.assertEqual(book.asks, [(2120.0, 10_000), (2125.0, 20_000)])
        no_limit = parse_mis_item({**self.ITEM, "u": "99999.95", "w": "0.01"})
        self.assertIsNone(no_limit.limit_up)
        self.assertIsNone(parse_mis_item({"c": "", "ex": "tse"}))

    def test_official_daily_rows(self) -> None:
        tse = parse_daily_rows("0050.TW", {"data": [
            ["115/12/22", "98,901,290", "0", "91.95", "92.75", "90.35", "90.45", "-2.70", "1", ""],
            ["115/12/23", "0", "0", "--", "--", "--", "--", "0", "0", ""]]})
        self.assertEqual([(q.quote_time.isoformat(), q.close, q.volume) for q in tse], [("2026-12-22T01:00:00+00:00", 90.45, 98_901_290)])
        otc = parse_daily_rows("6488.TWO", {"tables": [{"data": [["115/12/23", "6,451", "1", "566", "566", "515", "516", "-34", "1"]]}]})
        self.assertEqual((otc[0].close, otc[0].volume), (516.0, 6_451_000))


class RulesTest(unittest.TestCase):
    def test_ticks_limits_and_tax(self) -> None:
        self.assertTrue(is_valid_tick("2330.TW", 1005.0))
        self.assertFalse(is_valid_tick("2330.TW", 1001.0))
        self.assertTrue(is_valid_tick("0050.TW", 89.15))
        self.assertEqual(price_limit_range("2330.TW", 2065.0), (1860.0, 2270.0))  # 與證交所 2026-12-24 公布值相同
        self.assertEqual(price_limit_range("2412.TW", 169.5), (153.0, 186.0))
        self.assertEqual([securities_tax_rate(s, date(2026, 12, 24)) for s in ("2330.TW", "0050.TW", "00679B.TWO")], [0.003, 0.001, 0.0])

    def test_walk_book_averages_levels_and_respects_limit(self) -> None:
        asks = [(100.0, 1000), (101.0, 1000)]
        self.assertEqual(walk_book(asks, 2000, side="BUY", limit_price=None)[0], 100.5)
        self.assertIsNone(walk_book(asks, 2000, side="BUY", limit_price=100.0)[0])
        self.assertIsNone(walk_book(asks, 3000, side="BUY", limit_price=None)[0])


class ResearchTest(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        path = f"{self.tmp.name}/r.db"
        init_db(path)
        self.conn = get_connection(path)
        for symbol, price in (("2330.TW", 1000.0), ("^TWII", 38000.0)):
            save_validated_quotes(self.conn, validate_quotes(make_bars(symbol, price, 300), now=taipei(10)))

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_backtest_has_no_lookahead(self) -> None:
        """截掉後面的資料，前面的權益曲線不可以改變。"""
        full = run_backtest(self.conn, "2330.TW", "台積電", before="2026-12-24")
        cutoff = load_bars(self.conn, "2330.TW")[-40]["date"]
        part = run_backtest(self.conn, "2330.TW", "台積電", before=cutoff)
        full_samples = full["_samples"]
        self.assertEqual(part["_samples"], full_samples[: len(part["_samples"])])
        summary = summarize_backtests([full])
        self.assertNotIn("_samples", summary["per_symbol"][0])
        self.assertTrue(summary["verdict"])

    def test_buy_and_hold_counts_dividends(self) -> None:
        before = run_backtest(self.conn, "2330.TW", "台積電", before="2026-12-24")["hold_return_pct"]
        day = load_bars(self.conn, "2330.TW")[-20]["date"]
        save_corporate_actions(self.conn, [{"symbol": "2330.TW", "ex_date": day, "action_type": "DIVIDEND", "amount": 50.0}])
        self.assertGreater(run_backtest(self.conn, "2330.TW", "台積電", before="2026-12-24")["hold_return_pct"], before + 3)

    def test_scenario_recovers_known_beta(self) -> None:
        market = load_bars(self.conn, "^TWII")
        stock = [{**b, "close": b["close"] * 0.01} for b in market]
        res = market_scenario(stock, market, market_change_pct=-5.0, price=380.0)
        self.assertEqual((res["beta"], res["r_squared"], res["expected_price"]), (1.0, 1.0, 361.0))


if __name__ == "__main__":
    unittest.main()
