"""模擬交易真實度升級整合測試：多帳戶平滑遷移、純市價防作弊、台股費稅、股利入帳、績效基準與復盤 API。"""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.broker import (
    create_account,
    execute_order,
    get_latest_prices,
    get_performance,
    get_portfolio,
    list_accounts,
    preview_order_with_costs,
    record_equity_snapshot,
    reset_account,
    sync_and_credit_dividends,
    update_account,
    update_order_journal,
)
from app.core.risk_guard import OrderRequest
from app.db.database import get_connection, init_db
from app.web import create_server


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._in = io.BytesIO(raw_request)
        self._out = io.BytesIO()

    def makefile(self, mode: str, *_args: object, **_kwargs: object) -> io.BytesIO:
        return self._in if "r" in mode else self._out

    def sendall(self, data: bytes) -> None:
        self._out.write(data)

    def close(self) -> None:
        return

    def get_response_bytes(self) -> bytes:
        return self._out.getvalue()


def _dispatch_http(
    server: object,
    method: str,
    path: str,
    body: dict | None = None,
) -> tuple[int, dict[str, str], dict]:
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    header_lines = [
        f"{method} {path} HTTP/1.1",
        "Host: 127.0.0.1",
        "Connection: close",
    ]
    if body is not None:
        header_lines.append("Content-Type: application/json")
        header_lines.append(f"Content-Length: {len(payload)}")
    raw_req = ("\r\n".join(header_lines) + "\r\n\r\n").encode("utf-8") + payload
    sock = _FakeSocket(raw_req)
    server.RequestHandlerClass(sock, ("127.0.0.1", 12345), server)  # type: ignore[attr-defined]
    raw_resp = sock.get_response_bytes()
    head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_code = int(lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, (json.loads(body_bytes.decode("utf-8")) if body_bytes else {})


class LegacyMigrationTest(unittest.TestCase):
    def test_init_db_smoothly_migrates_legacy_schema_without_data_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.executescript(
                    """
                    CREATE TABLE positions (
                        symbol TEXT PRIMARY KEY,
                        quantity INTEGER NOT NULL,
                        avg_cost REAL NOT NULL,
                        stop_loss_price REAL,
                        take_profit_price REAL,
                        updated_at TEXT NOT NULL DEFAULT '2026-10-01T02:00:00Z'
                    );
                    CREATE TABLE orders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        symbol TEXT NOT NULL,
                        side TEXT NOT NULL,
                        order_type TEXT NOT NULL,
                        quantity INTEGER NOT NULL,
                        price REAL NOT NULL,
                        max_loss_estimate REAL NOT NULL DEFAULT 0,
                        confirmed_by_user INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL,
                        reject_reason TEXT,
                        created_at TEXT NOT NULL DEFAULT '2026-10-01T02:00:00Z'
                    );
                    CREATE TABLE risk_lockouts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        reason TEXT NOT NULL,
                        locked_at TEXT NOT NULL,
                        unlock_at TEXT NOT NULL
                    );
                    CREATE TABLE account_state (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        initial_cash REAL NOT NULL DEFAULT 1000000.0,
                        cash_balance REAL NOT NULL DEFAULT 850000.0,
                        daily_realized_pnl REAL NOT NULL DEFAULT 1200.0,
                        updated_at TEXT NOT NULL DEFAULT '2026-10-01T02:00:00Z'
                    );
                    INSERT INTO account_state (id, initial_cash, cash_balance, daily_realized_pnl)
                    VALUES (1, 1000000.0, 850000.0, 1200.0);
                    INSERT INTO positions (symbol, quantity, avg_cost, stop_loss_price)
                    VALUES ('2330.TW', 100, 1000.0, 950.0);
                    INSERT INTO orders (symbol, side, order_type, quantity, price, status, confirmed_by_user)
                    VALUES ('2330.TW', 'BUY', 'MANUAL', 100, 1000.0, 'FILLED', 1);
                    """
                )
                conn.commit()
            finally:
                conn.close()

            # 連續執行兩次驗證冪等無痛遷移
            init_db(db_path)
            init_db(db_path)

            c2 = get_connection(db_path)
            try:
                acct = c2.execute("SELECT * FROM accounts WHERE id = 1;").fetchone()
                self.assertIsNotNone(acct)
                self.assertEqual(acct["name"], "預設模擬帳戶 (100萬)")
                self.assertAlmostEqual(acct["cash_balance"], 850000.0)
                self.assertAlmostEqual(acct["fee_discount"], 0.28)

                pos = c2.execute("SELECT * FROM positions WHERE account_id = 1 AND symbol = '2330.TW';").fetchone()
                self.assertIsNotNone(pos)
                self.assertEqual(pos["quantity"], 100)
                self.assertEqual(pos["first_bought_date"], "2026-10-01")

                ord_row = c2.execute("SELECT account_id, fee, tax, mindset_tags, journal_note FROM orders LIMIT 1;").fetchone()
                self.assertEqual(ord_row["account_id"], 1)
                self.assertEqual(ord_row["fee"], 0)
                self.assertEqual(ord_row["mindset_tags"], "")
            finally:
                c2.close()


class SimRealismCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "realism.db"
        init_db(self.db_path)
        conn = get_connection(self.db_path)
        try:
            with conn:
                conn.executemany(
                    """
                    INSERT INTO market_quotes (symbol, source, quote_time, open, high, low, close, volume)
                    VALUES (?, 'mock', ?, ?, ?, ?, ?, ?);
                    """,
                    [
                        ("2330.TW", "2026-11-25T05:30:00Z", 990.0, 1010.0, 985.0, 1000.0, 30000),
                        ("0050.TW", "2026-11-25T05:30:00Z", 198.0, 202.0, 197.0, 200.0, 20000),
                        ("0056.TW", "2026-11-25T05:30:00Z", 39.5, 40.5, 39.2, 40.0, 50000),
                    ],
                )
        finally:
            conn.close()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_market_price_anti_cheat_fees_taxes_and_mindset_inheritance(self) -> None:
        conn = get_connection(self.db_path)
        try:
            now1 = datetime(2026, 11, 25, 2, 0, tzinfo=timezone.utc)
            # 1. 蓄意送出假價格 price=1.0 試圖作弊 -> 伺服端強制以最新市價 1000.0 撮合
            spoof_req = OrderRequest("2330.TW", "BUY", 100, 1.0, stop_loss_price=950.0, confirmed_by_user=True)
            preview_check, preview_costs = preview_order_with_costs(conn, spoof_req, source="mock", account_id=1, now=now1)
            self.assertTrue(preview_check.requires_confirmation)
            # RiskCheckResult.max_loss_estimate 維持純價差虧損 (1000 - 950) * 100 = 5000
            self.assertAlmostEqual(preview_check.max_loss_estimate, 5000.0)
            self.assertIsNotNone(preview_costs)
            assert preview_costs is not None
            self.assertAlmostEqual(preview_costs["market_price"], 1000.0)
            self.assertTrue(preview_costs["is_odd_lot"])
            # 買進零股 100,000 * 0.001425 * 0.28 = 39.9 -> 無條件捨去為 39 元
            self.assertEqual(preview_costs["fee"], 39.0)
            self.assertGreater(preview_costs["net_max_loss_estimate"], 5000.0)

            ok, _, buy_info = execute_order(
                conn,
                spoof_req,
                source="mock",
                account_id=1,
                mindset_tags=["fomo_chase", "invalid_tag"],
                journal_note="看到大漲就追進去",
                now=now1,
            )
            self.assertTrue(ok)
            assert buy_info is not None
            self.assertAlmostEqual(buy_info["market_price"], 1000.0)
            self.assertEqual(buy_info["fee"], 39.0)
            self.assertEqual(buy_info["mindset_tags"], ["fomo_chase"])

            # 現金應扣 100,000 + 39 = 100,039；均價應含買進手續費 (100039 / 100 = 1000.39)
            pf_after_buy = get_portfolio(conn, source="mock", account_id=1, now=now1)
            self.assertAlmostEqual(pf_after_buy["cash_balance"], 1_000_000.0 - 100_039.0)
            self.assertAlmostEqual(pf_after_buy["positions"][0]["avg_cost"], 1000.39)

            # 2. 查無市價之標的不可撮合
            ok_missing, check_missing, _ = execute_order(
                conn,
                OrderRequest("9999.TW", "BUY", 10, 50.0, confirmed_by_user=True),
                source="mock",
                account_id=1,
                now=now1,
            )
            self.assertFalse(ok_missing)
            self.assertIn("查無", check_missing.reasons[0])

            # 3. 賣出平倉未填標籤 -> 自動繼承進場心態標籤 ["fomo_chase"]，扣賣出手續費與 0.3% 個股證交稅
            with conn:
                conn.execute(
                    "UPDATE market_quotes SET close = 980.0 WHERE symbol = '2330.TW' AND source = 'mock';"
                )
            sell_req = OrderRequest("2330.TW", "SELL", 100, 9999.0, confirmed_by_user=True)
            ok_sell, _, sell_info = execute_order(conn, sell_req, source="mock", account_id=1, now=now1 + timedelta(minutes=5))
            self.assertTrue(ok_sell)
            assert sell_info is not None
            self.assertAlmostEqual(sell_info["market_price"], 980.0)
            # 賣出 98,000: fee = int(98000*0.001425*0.28)=39, tax = int(98000*0.003)=294
            self.assertEqual(sell_info["fee"], 39.0)
            self.assertEqual(sell_info["tax"], 294.0)
            # realized_pnl = (980 - 1000.39)*100 - 39 - 294 = -2039 - 333 = -2372.0
            self.assertAlmostEqual(sell_info["realized_pnl"], -2372.0)
            self.assertEqual(sell_info["mindset_tags"], ["fomo_chase"])

            # 4. 事後更新復盤心得並驗證心態統計
            updated_ord = update_order_journal(
                conn,
                sell_info["order_id"],
                mindset_tags=["fomo_chase", "panic_sell"],
                journal_note="下次要先等回檔再進場",
            )
            self.assertEqual(updated_ord["mindset_tags"], ["fomo_chase", "panic_sell"])
            self.assertEqual(updated_ord["journal_note"], "下次要先等回檔再進場")

            perf = get_performance(conn, account_id=1, source="mock", now=now1 + timedelta(minutes=10))
            self.assertGreaterEqual(len(perf["mindset_stats"]), 2)
            self.assertTrue(bool(perf["journal_insight"]))

            # 5. 台北跨日自動歸零 daily_realized_pnl（UTC+8 隔天）
            next_day = datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)
            pf_next_day = get_portfolio(conn, source="mock", account_id=1, now=next_day)
            self.assertAlmostEqual(pf_next_day["daily_realized_pnl"], 0.0)
        finally:
            conn.close()

    def test_multi_account_isolation_dividends_and_split_notices(self) -> None:
        conn = get_connection(self.db_path)
        try:
            t_buy = datetime(2026, 10, 1, 2, 0, tzinfo=timezone.utc)
            # 建立帳戶 #2（10萬小資帳戶，6 折手續費）
            acct2 = create_account(conn, "小資練功 10萬", 100_000.0, fee_discount=0.6, min_fee_lot=20, min_fee_odd=1, source="mock", now=t_buy)
            acct2_id = acct2["id"]
            self.assertEqual(len(list_accounts(conn, source="mock", now=t_buy)), 2)

            # 帳戶 #2 買進 500 股 0056.TW（40 元 * 500 = 20,000，佔 10 萬剛好 20%）
            ok, _, info = execute_order(
                conn,
                OrderRequest("0056.TW", "BUY", 500, 40.0, stop_loss_price=36.0, confirmed_by_user=True),
                source="mock",
                account_id=acct2_id,
                now=t_buy,
            )
            self.assertTrue(ok)
            assert info is not None
            # 帳戶 #1 完全不受帳戶 #2 下單影響
            pf1 = get_portfolio(conn, source="mock", account_id=1, now=t_buy)
            self.assertEqual(len(pf1["positions"]), 0)
            self.assertAlmostEqual(pf1["cash_balance"], 1_000_000.0)

            # 同步除權息事件：
            # - 2026-09-15 除息（買進前）不應入帳
            # - 2026-10-15 除息 1.07 元（買進後）應入帳 500 * 1.07 = 535.0 元
            # - 2026-10-20 股票分割 2:1（SPLIT）僅提醒不改股數
            actions = [
                {"symbol": "0056.TW", "ex_date": "2026-09-15", "action_type": "DIVIDEND", "amount": 1.0, "ratio_text": None},
                {"symbol": "0056.TW", "ex_date": "2026-10-15", "action_type": "DIVIDEND", "amount": 1.07, "ratio_text": None},
                {"symbol": "0056.TW", "ex_date": "2026-10-20", "action_type": "SPLIT", "amount": 2.0, "ratio_text": "2:1"},
            ]
            t_sync = datetime(2026, 10, 21, 2, 0, tzinfo=timezone.utc)
            res1 = sync_and_credit_dividends(conn, acct2_id, actions, now=t_sync)
            self.assertEqual(len(res1["newly_credited"]), 1)
            self.assertAlmostEqual(res1["credited_total_cash"], 535.0)
            self.assertEqual(len(res1["split_notices"]), 1)

            # 重複同步不可重複入帳
            res2 = sync_and_credit_dividends(conn, acct2_id, actions, now=t_sync)
            self.assertEqual(len(res2["newly_credited"]), 0)
            self.assertAlmostEqual(res2["credited_total_cash"], 0.0)

            pf2 = get_portfolio(conn, source="mock", account_id=acct2_id, now=t_sync)
            self.assertEqual(pf2["positions"][0]["quantity"], 500)
            self.assertIsNotNone(pf2["positions"][0]["split_notice"])
            self.assertAlmostEqual(pf2["cumulative_dividends"], 535.0)
            self.assertGreater(pf2["total_return_with_div_pct"], pf2["price_return_pct"])

            # 驗證績效快照與 0050.TW 基準比較
            record_equity_snapshot(conn, acct2_id, source="mock", now=t_buy)
            with conn:
                conn.execute("UPDATE market_quotes SET close = 210.0 WHERE symbol = '0050.TW' AND source = 'mock';")
            perf2 = get_performance(conn, account_id=acct2_id, source="mock", now=t_sync)
            self.assertEqual(len(perf2["snapshots"]), 2)
            self.assertAlmostEqual(perf2["snapshots"][0]["benchmark_return_pct"], 0.0)
            self.assertAlmostEqual(perf2["snapshots"][1]["benchmark_return_pct"], 5.0)
            self.assertEqual(len(perf2["dividends"]), 1)
            self.assertEqual(len(perf2["split_notices"]), 1)

            # 更新帳戶設定並重設帳戶 #2，確認不影響帳戶 #1
            upd = update_account(conn, acct2_id, fee_discount=0.3, min_fee_lot=15, min_fee_odd=1, source="mock", now=t_sync)
            self.assertAlmostEqual(upd["fee_discount"], 0.3)
            self.assertEqual(upd["min_fee_lot"], 15)

            reset_acct = reset_account(conn, acct2_id, initial_cash=300_000.0, source="mock", now=t_sync)
            self.assertAlmostEqual(reset_acct["initial_cash"], 300_000.0)
            self.assertAlmostEqual(reset_acct["cash_balance"], 300_000.0)
            self.assertEqual(len(get_portfolio(conn, source="mock", account_id=acct2_id, now=t_sync)["positions"]), 0)
        finally:
            conn.close()


class SimRealismHttpApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "realism_http.db"
        self.server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            adapter_seed=42,
            default_source="mock",
        )

    def tearDown(self) -> None:
        self.server.server_close()
        self.tmp_dir.cleanup()

    def test_all_new_rest_endpoints_end_to_end(self) -> None:
        # 1. GET /api/accounts & GET /api/overview?account_id=1
        st, _, accts = _dispatch_http(self.server, "GET", "/api/accounts")
        self.assertEqual(st, 200)
        self.assertEqual(len(accts["accounts"]), 1)

        st, _, ov1 = _dispatch_http(self.server, "GET", "/api/overview?account_id=1")
        self.assertEqual(st, 200)
        self.assertIn("accounts", ov1)
        self.assertIn("current_account", ov1)
        self.assertIn("cumulative_dividends", ov1["portfolio"])
        self.assertIn("price_return_pct", ov1["portfolio"])
        self.assertIn("total_return_with_div_pct", ov1["portfolio"])

        # 2. POST /api/accounts 建立 30 萬新帳戶 + PUT /api/accounts/<id>
        st, _, created = _dispatch_http(
            self.server, "POST", "/api/accounts", {"name": "波段策略 30萬", "initial_cash": 300000}
        )
        self.assertEqual(st, 200)
        new_id = created["account"]["id"]
        self.assertEqual(len(created["accounts"]), 2)

        st, _, updated = _dispatch_http(
            self.server, "PUT", f"/api/accounts/{new_id}", {"fee_discount": 0.5, "min_fee_lot": 20, "min_fee_odd": 1}
        )
        self.assertEqual(st, 200)
        self.assertAlmostEqual(updated["account"]["fee_discount"], 0.5)

        # 3. 零股/整張模式驗證 + POST /api/orders/preview + POST /api/orders（無須傳 price，純市價成交）
        st_bad_odd, _, _ = _dispatch_http(
            self.server, "POST", "/api/orders/preview",
            {"account_id": new_id, "symbol": "0056.TW", "side": "BUY", "lot_mode": "odd", "quantity": 1000},
        )
        self.assertEqual(st_bad_odd, 400)

        st_prev, _, prev = _dispatch_http(
            self.server, "POST", "/api/orders/preview",
            {"account_id": new_id, "symbol": "0056.TW", "side": "BUY", "lot_mode": "lot", "lots": 1},
        )
        self.assertEqual(st_prev, 200)
        self.assertTrue(prev["requires_confirmation"])
        self.assertIn("cost_breakdown", prev)
        self.assertFalse(prev["cost_breakdown"]["is_odd_lot"])

        st_ord, _, ord_res = _dispatch_http(
            self.server, "POST", "/api/orders",
            {
                "account_id": new_id,
                "symbol": "0056.TW",
                "side": "BUY",
                "lot_mode": "lot",
                "lots": 1,
                "mindset_tags": ["value_hold"],
                "journal_note": "定期存股測試",
                "confirmed_by_user": True,
            },
        )
        self.assertEqual(st_ord, 200)
        self.assertTrue(ord_res["ok"])
        self.assertEqual(ord_res["order"]["quantity"], 1000)
        self.assertIn("cost_breakdown", ord_res)
        order_id = ord_res["order"]["order_id"]

        # 4. PUT /api/orders/<id>/journal
        st_j, _, j_res = _dispatch_http(
            self.server, "PUT", f"/api/orders/{order_id}/journal",
            {"mindset_tags": ["value_hold", "system_signal"], "journal_note": "更新復盤筆記"},
        )
        self.assertEqual(st_j, 200)
        self.assertTrue(j_res["ok"])
        self.assertEqual(j_res["order"]["mindset_tags"], ["value_hold", "system_signal"])

        # 5. GET /api/performance?account_id=<id> & POST /api/dividends/sync
        st_perf, _, perf = _dispatch_http(self.server, "GET", f"/api/performance?account_id={new_id}")
        self.assertEqual(st_perf, 200)
        self.assertEqual(perf["account_id"], new_id)
        self.assertGreaterEqual(len(perf["snapshots"]), 1)
        self.assertIn("mindset_stats", perf)
        self.assertIn("journal_insight", perf)

        st_div, _, div_res = _dispatch_http(self.server, "POST", "/api/dividends/sync", {"account_id": new_id})
        self.assertEqual(st_div, 200)
        self.assertEqual(div_res["account_id"], new_id)
        self.assertIn("newly_credited", div_res)

        # 6. POST /api/accounts/<id>/reset
        st_rst, _, rst = _dispatch_http(self.server, "POST", f"/api/accounts/{new_id}/reset", {"initial_cash": 100000})
        self.assertEqual(st_rst, 200)
        self.assertAlmostEqual(rst["account"]["initial_cash"], 100000.0)
        self.assertEqual(len(rst["overview"]["portfolio"]["positions"]), 0)


if __name__ == "__main__":
    unittest.main()
