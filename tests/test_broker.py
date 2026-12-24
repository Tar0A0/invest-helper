"""模擬撮合：市價／限價、預約單、收盤撮合、停損停利、除權息與風控。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date

from app.core import broker
from app.core.broker import OrderTicket
from app.core.market_calendar import TradingCalendar
from app.db.database import get_connection, init_db
from tests.fakes import HOLIDAYS, make_book, taipei

CAL = TradingCalendar(HOLIDAYS, {2026, 2027})


class BrokerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        path = f"{self.tmp.name}/b.db"
        init_db(path)
        self.conn = get_connection(path)
        broker.save_live_books(self.conn, {"2330.TW": make_book()}, taipei(10))

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def order(self, side="BUY", qty=10, book=None, now=None, preview=False, **kw):
        ticket = OrderTicket("2330.TW", side, qty, confirmed=True, **kw)
        return broker.submit_order(self.conn, ticket, book=book or make_book(), calendar=CAL, preview=preview, now=now or taipei(10))

    def tick(self, book, now, **kw):
        broker.save_live_books(self.conn, {book.symbol: book}, now)
        return broker.process_market(self.conn, {book.symbol: book}, CAL, now=now, **kw)

    def portfolio(self, now=None):
        return broker.get_portfolio(self.conn, now=now or taipei(10))

    def status(self, order_id):
        return self.conn.execute("SELECT status FROM orders WHERE id = ?;", (order_id,)).fetchone()[0]

    def test_market_buy_and_sell_use_ask_and_bid_with_costs(self) -> None:
        buy = self.order(qty=10)
        self.assertEqual((buy.status, buy.order["price"], buy.order["fee"]), ("FILLED", 1000.0, 3.0))
        self.assertEqual(self.portfolio()["cash_balance"], 1_000_000 - 10_000 - 3)
        sell = self.order("SELL", 10)
        self.assertEqual((sell.order["price"], sell.order["tax"]), (995.0, 29.0))
        self.assertEqual(sell.order["realized_pnl"], -50 - 3 - 3 - 29)
        self.assertEqual(self.portfolio()["positions"], [])

    def test_preview_writes_nothing_even_when_risk_rejects(self) -> None:
        self.assertFalse(self.order(qty=1000, preview=True).ok)
        for table in ("orders", "risk_lockouts", "positions"):
            self.assertEqual(self.conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()[0], 0, table)

    def test_rejects_bad_input(self) -> None:
        cases = [dict(qty=1500), dict(qty=0), dict(qty=10, price_type="LIMIT"), dict(qty=10, price_type="LIMIT", limit_price=1001.0),
                 dict(qty=10, price_type="LIMIT", limit_price=1200.0), dict(qty=10, stop_loss_price=1000.0),
                 dict(qty=10, take_profit_price=float("nan")), dict(side="SELL", qty=1), dict(qty=1000)]
        for kw in cases:
            self.assertEqual(self.order(**kw).status, "REJECTED", kw)
        self.assertEqual(self.portfolio()["cash_balance"], 1_000_000)

    def test_limit_order_waits_then_fills_at_book_price(self) -> None:
        res = self.order(price_type="LIMIT", limit_price=980.0)
        self.assertEqual(res.status, "PENDING")
        self.assertLess(self.portfolio()["available_cash"], 1_000_000)
        self.tick(make_book(price=990.0), taipei(10, 5))
        self.assertEqual(self.status(res.order["id"]), "PENDING")
        self.tick(make_book(price=975.0), taipei(10, 10))
        pos = self.portfolio()["positions"][0]
        self.assertEqual((self.status(res.order["id"]), pos["quantity"]), ("FILLED", 10))
        self.assertAlmostEqual(pos["avg_cost"], 975.3, places=1)
        self.assertEqual(self.portfolio()["reserved_cash"], 0)

    def test_after_hours_order_waits_for_next_trading_day(self) -> None:
        res = self.order(now=taipei(20))
        self.assertEqual((res.status, res.order["trade_date"]), ("PENDING", "2026-12-28"))
        self.tick(make_book(), taipei(21))
        self.assertEqual(self.status(res.order["id"]), "PENDING")
        monday = date(2026, 12, 28)
        self.tick(make_book(price=1010.0, trade_date="2026-12-28"), taipei(9, 1, monday))
        self.assertEqual(self.status(res.order["id"]), "FILLED")

    def test_closing_auction_fills_at_close_and_leftovers_expire(self) -> None:
        market = self.order(now=taipei(13, 26))
        limit = self.order(now=taipei(13, 26), price_type="LIMIT", limit_price=950.0)
        close = make_book(price=1005.0, trade_time="2026-12-24T05:30:00Z", asks=[], bids=[])
        self.tick(close, taipei(13, 31))
        self.assertEqual((self.status(market.order["id"]), self.status(limit.order["id"])), ("FILLED", "PENDING"))
        self.assertAlmostEqual(self.portfolio()["positions"][0]["avg_cost"], 1005.4, places=1)
        self.tick(close, taipei(13, 50))
        self.assertEqual(self.status(limit.order["id"]), "EXPIRED")
        self.assertEqual(self.portfolio()["reserved_cash"], 0)

    def test_stop_loss_uses_real_bids_and_waits_when_limit_down_locked(self) -> None:
        self.order(stop_loss_price=950.0)
        locked = make_book(price=900.0, bids=[])
        self.assertEqual(self.tick(locked, taipei(10, 5))["triggered"], [])
        fell = make_book(price=940.0)
        self.assertEqual(self.tick(fell, taipei(10, 6), blocked={"2330.TW": "疑似分割"})["triggered"], [])
        done = self.tick(fell, taipei(10, 7))["triggered"]
        self.assertEqual((done[0]["order_type"], done[0]["price"]), ("STOP_LOSS", 935.0))
        self.assertEqual(self.portfolio()["positions"], [])

    def test_stop_loss_sells_what_a_thin_book_can_take(self) -> None:
        self.order(stop_loss_price=950.0)
        self.conn.execute("UPDATE positions SET quantity = 2500;")
        self.conn.commit()
        for minute, sold, left in ((5, 1000, 1500), (6, 1000, 500), (7, 500, None)):
            book = make_book(price=940.0, bids=[(935.0, 1000)])
            done = self.tick(book, taipei(10, minute))["triggered"]
            self.assertEqual([(o["quantity"], o["price"]) for o in done], [(sold, 935.0)])
            held = self.portfolio()["positions"]
            self.assertEqual(held[0]["quantity"] if held else None, left)

    def test_closing_price_does_not_fill_more_than_the_day_traded(self) -> None:
        cheap = {"price": 30.0, "trade_time": "2026-12-24T05:30:00Z", "asks": [], "bids": []}
        order_id = self.order(qty=5000, now=taipei(13, 26), book=make_book(price=30.0)).order["id"]
        self.tick(make_book(**cheap, volume=4000), taipei(13, 31))
        self.assertEqual(self.status(order_id), "PENDING")
        self.tick(make_book(**cheap, volume=5000), taipei(13, 32))
        self.assertEqual(self.status(order_id), "FILLED")

    def test_take_profit_and_edit_exits(self) -> None:
        self.order()
        with self.assertRaises(ValueError):
            broker.update_position_exits(self.conn, 1, "2330.TW", stop_loss_price=1001.0, take_profit_price=None)
        broker.update_position_exits(self.conn, 1, "2330.TW", stop_loss_price=None, take_profit_price=1100.0)
        self.assertEqual(self.tick(make_book(price=1105.0), taipei(11))["triggered"][0]["order_type"], "TAKE_PROFIT")

    def test_split_and_dividend_are_applied_once_to_shares_held_before_ex_date(self) -> None:
        self.order(qty=100, stop_loss_price=900.0)
        actions = [
            {"symbol": "2330.TW", "ex_date": "2026-12-24", "action_type": "DIVIDEND", "amount": 9.0},  # 買進當天除息，不該入帳
            {"symbol": "2330.TW", "ex_date": "2026-12-28", "action_type": "SPLIT", "amount": 4.0},
            {"symbol": "2330.TW", "ex_date": "2026-12-29", "action_type": "DIVIDEND", "amount": 1.5},
        ]
        broker.save_corporate_actions(self.conn, actions)
        later = taipei(8, 0, date(2026, 12, 29))
        cash = self.portfolio()["cash_balance"]
        for _ in range(2):
            broker.apply_corporate_actions(self.conn, 1, now=later)
        pos = self.portfolio(later)["positions"][0]
        self.assertEqual((pos["quantity"], pos["stop_loss_price"]), (400, 225.0))
        self.assertEqual(self.portfolio(later)["cash_balance"] - cash, 600.0)

    def test_cancel_releases_cash(self) -> None:
        res = self.order(price_type="LIMIT", limit_price=950.0)
        broker.cancel_order(self.conn, res.order["id"])
        self.assertEqual(self.portfolio()["available_cash"], 1_000_000)
        with self.assertRaises(ValueError):
            broker.cancel_order(self.conn, res.order["id"])

    def test_fourth_order_in_an_hour_is_locked(self) -> None:
        self.assertEqual([self.order(qty=1).ok for _ in range(4)], [True, True, True, False])
        self.assertTrue(self.portfolio()["active_lockout"])
        self.assertTrue(self.order("SELL", 3).ok)  # 冷靜期仍可賣出

    def test_outdated_snapshot_never_replaces_newer_one(self) -> None:
        old = make_book(price=900.0, trade_time="2026-12-24T01:59:00Z")
        self.assertEqual(broker.drop_outdated_books(self.conn, {"2330.TW": old})["2330.TW"].price, 1000.0)

    def test_impossible_legacy_fills_are_reported(self) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO market_quotes (symbol, source, quote_time, open, high, low, close, volume)"
                " VALUES ('0050.TW', 'yahoo', '2026-12-01T01:00:00Z', 96, 97, 95, 96, 1000);")
            self.conn.execute(
                "INSERT INTO orders (account_id, symbol, side, order_type, price_type, quantity, price, status, trade_date, filled_at)"
                " VALUES (1, '0050.TW', 'SELL', 'MANUAL', 'MARKET', 100, 208.28, 'FILLED', NULL, '2026-12-01T02:00:00Z');")
        self.assertEqual(self.portfolio()["suspicious_fills"][0]["price"], 208.28)


if __name__ == "__main__":
    unittest.main()
