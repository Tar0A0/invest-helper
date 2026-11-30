"""SQLite 資料庫連線與初始化工具模組。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
TAIPEI_TZ = timezone(timedelta(hours=8))

CORE_TABLES: tuple[str, ...] = (
    "market_quotes",
    "watchlist",
    "schedule_configs",
    "job_logs",
    "strategy_signals",
    "accounts",
    "positions",
    "orders",
    "risk_lockouts",
    "corporate_actions",
    "dividend_logs",
    "equity_snapshots",
    "yahoo_categories",
    "yahoo_category_quotes",
)

# 預設排程種子資料：對應「盤前、盤中、盤後、策略分析、白話日報」五個日常任務
DEFAULT_SCHEDULES = (
    ("fetch_pre_market", "fetch_pre", "30 8 * * 1-5", 1, 2, "盤前市場與新聞資料抓取"),
    ("fetch_intraday", "fetch_intraday", "*/15 9-13 * * 1-5", 1, 1, "盤中定時輪詢報價"),
    ("fetch_post_market", "fetch_post", "0 14 * * 1-5", 1, 2, "盤後完整日線資料抓取"),
    ("run_strategy_analysis", "strategy", "30 14 * * 1-5", 1, 2, "每日數據驗證與白話策略評分"),
    ("generate_daily_report", "daily_report", "0 15 * * 1-5", 1, 1, "產出每日盤後小白白話日報"),
    ("sync_yahoo_classes", "sync_classes", "*/15 9-14 * * 1-5", 1, 2, "每日盤中與盤後同步 Yahoo 台股全類別與即時報價"),
)

DEFAULT_WATCHLIST_SEEDS = (
    ("0050.TW", "台灣 50 ETF"),
    ("0056.TW", "高股息 ETF"),
    ("2330.TW", "台積電"),
    ("2317.TW", "鴻海"),
    ("2454.TW", "聯發科"),
)


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """建立啟用 WAL 模式、busy_timeout 與外鍵約束的 SQLite 連線。"""
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def db_health_check(db_path: str | Path) -> dict[str, Any]:
    """檢查 SQLite 資料庫連線健康度、檔案大小與各核心資料表筆數。"""
    path = Path(db_path)
    if not path.exists():
        return {
            "ok": False,
            "db_path": str(path),
            "exists": False,
            "file_size_bytes": 0,
            "journal_mode": None,
            "table_counts": {},
            "error": "資料庫檔案不存在",
        }

    file_size = path.stat().st_size
    conn: sqlite3.Connection | None = None
    try:
        conn = get_connection(path)
        conn.execute("SELECT 1;").fetchone()
        jm_row = conn.execute("PRAGMA journal_mode;").fetchone()
        journal_mode = str(jm_row[0]) if jm_row else None

        existing_tables = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';").fetchall()
        }
        table_counts: dict[str, int] = {}
        for table in CORE_TABLES:
            if table in existing_tables:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table};").fetchone()
                table_counts[table] = int(row["cnt"]) if row else 0
            else:
                table_counts[table] = 0

        return {
            "ok": True,
            "db_path": str(path),
            "exists": True,
            "file_size_bytes": file_size,
            "journal_mode": journal_mode,
            "table_counts": table_counts,
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - 健康檢查必須安全回傳錯誤摘要
        return {
            "ok": False,
            "db_path": str(path),
            "exists": path.exists(),
            "file_size_bytes": file_size,
            "journal_mode": None,
            "table_counts": {},
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if conn is not None:
            conn.close()


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
    return {str(r["name"]) for r in rows}


def _today_taipei() -> str:
    return datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")


def init_db(db_path: str | Path) -> None:
    """建立資料表並寫入預設風控參數、多帳戶與排程設定（可重複安全執行，含舊版資料庫無痛平滑升級）。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")

    conn = get_connection(path)
    try:
        conn.executescript(schema_sql)

        # 1. 若既有資料庫的 schedule_configs 尚未包含 sync_classes 約束，進行無痛欄位約束升級
        tbl_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'schedule_configs';"
        ).fetchone()
        if tbl_row and "sync_classes" not in (tbl_row["sql"] or ""):
            conn.execute("PRAGMA foreign_keys=OFF;")
            with conn:
                conn.execute("ALTER TABLE schedule_configs RENAME TO _schedule_configs_old;")
                conn.execute(
                    """
                    CREATE TABLE schedule_configs (
                        job_name    TEXT    PRIMARY KEY,
                        job_type    TEXT    NOT NULL CHECK (
                            job_type IN ('fetch_pre', 'fetch_intraday', 'fetch_post', 'strategy', 'daily_report', 'sync_classes')
                        ),
                        cron_expr   TEXT    NOT NULL,
                        enabled     INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                        max_retries INTEGER NOT NULL DEFAULT 2 CHECK (max_retries >= 0),
                        description TEXT    NOT NULL DEFAULT '',
                        updated_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                    );
                    """
                )
                conn.execute("INSERT INTO schedule_configs SELECT * FROM _schedule_configs_old;")
                conn.execute("DROP TABLE _schedule_configs_old;")
            conn.execute("PRAGMA foreign_keys=ON;")

        # 2. 若舊版 positions 尚無 account_id，平滑重建為 PRIMARY KEY (account_id, symbol) 並補新欄位
        pos_cols = _table_columns(conn, "positions")
        if "account_id" not in pos_cols:
            conn.execute("PRAGMA foreign_keys=OFF;")
            with conn:
                conn.execute("ALTER TABLE positions RENAME TO _positions_old;")
                conn.execute(
                    """
                    CREATE TABLE positions (
                        account_id         INTEGER NOT NULL DEFAULT 1,
                        symbol             TEXT    NOT NULL,
                        quantity           INTEGER NOT NULL CHECK (quantity >= 0),
                        avg_cost           REAL    NOT NULL CHECK (avg_cost >= 0),
                        stop_loss_price    REAL    CHECK (stop_loss_price IS NULL OR stop_loss_price > 0),
                        take_profit_price  REAL    CHECK (take_profit_price IS NULL OR take_profit_price > 0),
                        entry_mindset_tags TEXT    NOT NULL DEFAULT '',
                        first_bought_date  TEXT,
                        updated_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        PRIMARY KEY (account_id, symbol)
                    );
                    """
                )
                conn.execute(
                    """
                    INSERT INTO positions
                        (account_id, symbol, quantity, avg_cost, stop_loss_price, take_profit_price,
                         entry_mindset_tags, first_bought_date, updated_at)
                    SELECT 1, symbol, quantity, avg_cost, stop_loss_price, take_profit_price,
                           '', substr(updated_at, 1, 10), updated_at
                    FROM _positions_old;
                    """
                )
                conn.execute("DROP TABLE _positions_old;")
            conn.execute("PRAGMA foreign_keys=ON;")
        else:
            with conn:
                if "entry_mindset_tags" not in pos_cols:
                    conn.execute("ALTER TABLE positions ADD COLUMN entry_mindset_tags TEXT NOT NULL DEFAULT '';")
                if "first_bought_date" not in pos_cols:
                    conn.execute("ALTER TABLE positions ADD COLUMN first_bought_date TEXT;")

        # 3. 若舊版 orders 缺少多帳戶、費稅或復盤欄位，無痛補齊
        order_cols = _table_columns(conn, "orders")
        with conn:
            if "account_id" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1;")
            if "fee" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN fee REAL NOT NULL DEFAULT 0;")
            if "tax" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN tax REAL NOT NULL DEFAULT 0;")
            if "realized_pnl" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN realized_pnl REAL;")
            if "mindset_tags" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN mindset_tags TEXT NOT NULL DEFAULT '';")
            if "journal_note" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN journal_note TEXT NOT NULL DEFAULT '';")

        # 4. 若舊版 risk_lockouts 缺少 account_id，無痛補齊
        lock_cols = _table_columns(conn, "risk_lockouts")
        if "account_id" not in lock_cols:
            with conn:
                conn.execute("ALTER TABLE risk_lockouts ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1;")

        with conn:
            # 確保新欄位索引在遷移完成後建立（避免舊庫缺欄位報錯）
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_orders_account_created ON orders (account_id, created_at DESC);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_risk_lockouts_account_unlock ON risk_lockouts (account_id, unlock_at DESC);"
            )

            # 寫入預設防呆風控設定（單一標的上限 20%、每小時最多 3 單、當日虧損上限 5%、冷靜 60 分鐘）
            conn.execute("INSERT OR IGNORE INTO risk_settings (id) VALUES (1);")
            conn.execute("INSERT OR IGNORE INTO account_state (id) VALUES (1);")

            # 若 accounts 為空，從 account_state (id=1) 搬移建立預設模擬帳戶 id=1
            acct_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM accounts;").fetchone()["cnt"]
            if acct_cnt == 0:
                legacy = conn.execute("SELECT * FROM account_state WHERE id = 1;").fetchone()
                init_cash = float(legacy["initial_cash"]) if legacy else 1_000_000.0
                cash_bal = float(legacy["cash_balance"]) if legacy else 1_000_000.0
                daily_pnl = float(legacy["daily_realized_pnl"]) if legacy else 0.0
                today_tpe = _today_taipei()
                conn.execute(
                    """
                    INSERT INTO accounts
                        (id, name, initial_cash, cash_balance, daily_realized_pnl, pnl_date,
                         fee_discount, min_fee_lot, min_fee_odd)
                    VALUES (1, '預設模擬帳戶 (100萬)', ?, ?, ?, ?, 0.28, 20, 1);
                    """,
                    (init_cash, cash_bal, daily_pnl, today_tpe),
                )

            conn.executemany(
                """
                INSERT OR IGNORE INTO schedule_configs
                    (job_name, job_type, cron_expr, enabled, max_retries, description)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                DEFAULT_SCHEDULES,
            )
            # 僅於 watchlist 全空時寫入預設 5 檔，讓使用者刪除後重啟不會自動復活
            wl_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM watchlist;").fetchone()["cnt"]
            if wl_cnt == 0:
                conn.executemany(
                    "INSERT INTO watchlist (symbol, name) VALUES (?, ?);",
                    DEFAULT_WATCHLIST_SEEDS,
                )
    finally:
        conn.close()
