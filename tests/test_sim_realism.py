"""舊版資料庫升級：資料不遺失、升級前自動備份。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db.database import get_connection, init_db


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

            backups = list(Path(tmp).glob("legacy.backup-*.db"))
            self.assertEqual(len(backups), 1)  # 只在第一次升級時備份
            old = sqlite3.connect(str(backups[0]))
            try:
                self.assertEqual(old.execute("SELECT price FROM orders;").fetchone()[0], 1000.0)
            finally:
                old.close()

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
                # 重建後的 orders 支援掛單（價格可為空）
                c2.execute(
                    "INSERT INTO orders (account_id, symbol, side, order_type, price_type, quantity, status, trade_date)"
                    " VALUES (1, '2330.TW', 'BUY', 'MANUAL', 'MARKET', 1, 'PENDING', '2026-12-24');"
                )
            finally:
                c2.close()


if __name__ == "__main__":
    unittest.main()
