"""前後端整合：透過真實 ThreadingHTTPServer 走完行情更新、下單、帳戶與安全檢查。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.adapters.base import Quote
from app.web import create_server
from tests.fakes import FakeRealtime, FakeYahoo, make_book, taipei


class WebAppTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.now = taipei(10)
        self.yahoo, self.mis = FakeYahoo(), FakeRealtime()
        self.server = create_server(f"{self.tmp.name}/w.db", port=0, yahoo_adapter=self.yahoo, realtime_adapter=self.mis, clock=lambda: self.now)
        self.service = self.server.app_service  # type: ignore[attr-defined]
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.service.refresh_market()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def call(self, method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urlopen(Request(self.base + path, data=data, headers=headers or {}, method=method), timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except HTTPError as err:
            return err.code, json.loads(err.read())

    def buy(self, **kw: object) -> dict:
        return self.call("POST", "/api/orders", {"symbol": "2330.TW", "side": "BUY", "quantity": 10, "confirmed_by_user": True, **kw})[1]

    def test_overview_separates_live_price_from_completed_bars(self) -> None:
        self.mis.books["2330.TW"] = make_book(price=1050.0, prev_close=1000.0)
        self.service.refresh_market()
        _, data = self.call("GET", "/api/overview")
        stock = next(s for s in data["stocks"] if s["symbol"] == "2330.TW")
        self.assertEqual((stock["as_of"], stock["latest_close"], stock["live"]["price"]), ("2026-12-23", 1000.0, 1050.0))
        self.assertEqual((data["session"]["state"], data["feed_errors"], data["blocked"]), ("OPEN", {}, {}))
        _, chart = self.call("GET", "/api/stocks/2330.TW/chart")
        self.assertEqual((chart["bars"][-1]["date"], chart["bars"][-1]["close"]), ("2026-12-24", 1050.0))

    def test_order_roundtrip_and_background_stop(self) -> None:
        body = {"symbol": "2330.TW", "side": "BUY", "quantity": 10, "stop_loss_price": 950}
        self.assertTrue(self.call("POST", "/api/orders/preview", body)[1]["requires_confirmation"])
        self.assertEqual(self.call("POST", "/api/orders", body)[1]["status"], "PREVIEW")  # 沒確認就不會成交
        self.assertEqual(self.buy(stop_loss_price=950)["status"], "FILLED")
        self.call("DELETE", "/api/watchlist/2330.TW")  # 移出自選後，持股仍須持續監控停損
        self.mis.books["2330.TW"] = make_book(price=940.0, prev_close=1000.0, trade_time="2026-12-24T02:05:00Z")
        self.service.refresh_market()
        _, data = self.call("GET", "/api/overview")
        self.assertEqual(data["portfolio"]["positions"], [])
        self.assertEqual(data["portfolio"]["recent_orders"][0]["order_type"], "STOP_LOSS")

    def test_pending_cancel_exits_and_journal(self) -> None:
        order = self.buy(price_type="LIMIT", limit_price=950)["order"]
        self.assertEqual(self.call("POST", f"/api/orders/{order['id']}/cancel", {})[1]["order"]["status"], "CANCELLED")
        filled = self.buy()["order"]
        self.assertEqual(self.call("PUT", "/api/positions/2330.TW", {"stop_loss_price": 900})[0], 200)
        self.assertEqual(self.call("PUT", "/api/positions/2330.TW", {"stop_loss_price": 2000})[0], 400)
        self.assertEqual(self.call("PUT", f"/api/orders/{filled['id']}/journal", {"journal_note": "x"})[1]["order"]["journal_note"], "x")

    def test_unadjusted_split_pauses_matching(self) -> None:
        self.buy(stop_loss_price=950)
        self.mis.books["2330.TW"] = make_book(price=250.0, prev_close=250.0, trade_time="2026-12-24T02:05:00Z")
        self.service.refresh_market()
        _, data = self.call("GET", "/api/overview")
        self.assertIn("2330.TW", data["blocked"])
        self.assertEqual(data["portfolio"]["positions"][0]["quantity"], 10)
        self.assertEqual(self.buy()["status"], "REJECTED")

    def test_typhoon_day_postpones_orders_and_can_recover(self) -> None:
        order_id = self.buy(price_type="LIMIT", limit_price=950)["order"]["id"]
        stale = {s: make_book(s, trade_date="2026-12-23", trade_time="2026-12-23T05:30:00Z") for s in self.mis.known}
        with self.service._db() as conn, conn:
            conn.execute("DELETE FROM live_quotes;")
        self.mis.books = stale

        def state() -> tuple:
            data = self.call("GET", "/api/overview")[1]
            order = next(o for o in data["portfolio"]["recent_orders"] if o["id"] == order_id)
            return data["session"]["state"], order["status"], order["trade_date"]

        self.now = taipei(9, 5)
        self.service.refresh_market()
        self.assertEqual(state(), ("OPEN", "PENDING", "2026-12-24"))
        self.now = taipei(9, 11)
        self.service.refresh_market()
        self.assertEqual(state(), ("HOLIDAY", "PENDING", "2026-12-28"))
        self.now = taipei(14)
        self.service.refresh_market()
        self.assertEqual(state(), ("HOLIDAY", "PENDING", "2026-12-28"))
        self.mis.books, self.now = {}, taipei(10)
        self.service.refresh_market(force=True)
        self.assertEqual(state()[0], "OPEN")

    def test_feed_outage_keeps_data_and_refuses_orders(self) -> None:
        self.mis.down = True
        self.yahoo.fail = {"2330.TW"}
        status, _, error = self.service.refresh_market(force=True)
        self.assertEqual(status, "PARTIAL")
        self.assertIn("2330.TW", error)
        _, data = self.call("GET", "/api/overview")
        self.assertEqual(set(data["feed_errors"]), {"realtime", "history"})
        self.assertTrue(all(s["ready"] for s in data["stocks"]))
        self.assertEqual(self.call("POST", "/api/orders", {"symbol": "2330.TW", "side": "BUY", "quantity": 1, "confirmed_by_user": True})[0], 502)

    def test_missing_yahoo_day_is_filled_from_exchange(self) -> None:
        original = self.yahoo.fetch_history
        self.yahoo.fetch_history = lambda s: (original(s)[0][:-1], [])  # type: ignore[method-assign]
        self.mis.daily = [Quote("2330.TW", datetime(2026, 12, 23, 1, tzinfo=timezone.utc), 990, 995, 980, 985, 9_000_000, "yahoo")]
        self.service.refresh_market(force=True)
        stock = next(s for s in self.call("GET", "/api/overview")[1]["stocks"] if s["symbol"] == "2330.TW")
        self.assertEqual((stock["as_of"], stock["latest_close"]), ("2026-12-23", 985.0))

    def test_history_is_not_refetched_every_tick(self) -> None:
        count = len(self.yahoo.calls)
        self.service.refresh_market()
        self.assertEqual(len(self.yahoo.calls), count)
        self.now = taipei(14, 10)
        self.service.refresh_market()
        self.assertGreater(len(self.yahoo.calls), count)

    def test_watchlist_quote_search(self) -> None:
        self.mis.known.add("6488.TWO")
        self.assertEqual(self.call("POST", "/api/watchlist", {"symbol": "6488"})[1]["symbol"], "6488.TWO")
        self.assertEqual(self.call("POST", "/api/watchlist", {"symbol": "6488"})[0], 400)
        self.assertEqual(self.call("POST", "/api/watchlist", {"symbol": "9999"})[0], 400)
        self.assertEqual(self.call("GET", "/api/quote?symbol=2330")[1]["asks"][0], [1000.0, 5000])
        self.assertEqual(self.call("GET", "/api/stocks/search?q=2330")[1]["items"][0]["symbol"], "2330.TW")

    def test_accounts_research_schedules(self) -> None:
        acct = self.call("POST", "/api/accounts", {"name": "小資", "initial_cash": 50000})[1]["account"]
        self.assertEqual(self.call("PUT", f"/api/accounts/{acct['id']}", {"fee_discount": 0.6})[1]["account"]["fee_discount"], 0.6)
        self.buy(account_id=acct["id"], quantity=5)
        reset = self.call("POST", f"/api/accounts/{acct['id']}/reset", {"initial_cash": 80000})[1]["account"]
        self.assertEqual(reset["cash_balance"], 80000)
        self.assertEqual(self.call("GET", "/api/overview?account_id=99")[0], 404)
        self.assertEqual(len(self.call("GET", "/api/reality-check")[1]["per_symbol"]), 5)
        self.assertEqual(self.call("POST", "/api/scenario", {"symbol": "2330.TW", "market_change_pct": -5})[1]["beta"], 1.0)
        self.assertEqual(self.call("POST", "/api/scenario", {"symbol": "2330.TW", "market_change_pct": 99})[0], 400)
        self.assertEqual(self.call("POST", "/api/schedules/fetch_post_market/run", {})[1]["status"], "SUCCESS")
        self.assertEqual(self.call("PUT", "/api/schedules/fetch_post_market", {"cron_expr": "bad"})[0], 400)
        self.assertEqual(len(self.call("GET", "/api/schedules")[1]["schedules"]), 3)

    def test_rejects_other_origins_and_bad_bodies(self) -> None:
        body = {"symbol": "2330.TW", "side": "BUY", "quantity": 1, "confirmed_by_user": True}
        for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}, {"Origin": "null"}):
            self.assertEqual(self.call("POST", "/api/orders", body, headers)[0], 403, headers)
        self.assertEqual(self.call("GET", "/api/overview", headers={"Origin": self.base})[0], 200)
        for bad in ({"quantity": 1.5}, {"quantity": True}, {"symbol": "'; DROP"}, {"stop_loss_price": "abc"}, {"account_id": "x"}):
            self.assertEqual(self.call("POST", "/api/orders", {**body, **bad})[0], 400, bad)


if __name__ == "__main__":
    unittest.main()
