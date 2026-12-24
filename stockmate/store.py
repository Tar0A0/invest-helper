"""SQLite 儲存。每次操作開一條短連線，讀取不會被背景更新擋住。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from stockmate.sources import Bar

SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
    symbol TEXT, day TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
    PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS dividends (symbol TEXT, day TEXT, amount REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sync (symbol TEXT PRIMARY KEY, synced_at TEXT);
CREATE TABLE IF NOT EXISTS watchlist (id INTEGER PRIMARY KEY, symbol TEXT UNIQUE NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS holdings (symbol TEXT PRIMARY KEY, day TEXT NOT NULL, price REAL NOT NULL, stop REAL NOT NULL);
CREATE TABLE IF NOT EXISTS predictions (
    symbol TEXT, day TEXT, days INTEGER, close REAL, low REAL, high REAL, due TEXT, actual REAL,
    PRIMARY KEY (symbol, day, days)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS warnings (symbol TEXT, kind TEXT, start TEXT, end TEXT, text TEXT, PRIMARY KEY (symbol, kind, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS exdates (symbol TEXT, day TEXT, kind TEXT, cash REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scans (day TEXT PRIMARY KEY, scanned INTEGER);
CREATE TABLE IF NOT EXISTS picks (symbol TEXT PRIMARY KEY, name TEXT, close REAL, turnover REAL, stop REAL, ready INTEGER);
CREATE TABLE IF NOT EXISTS digests (day TEXT PRIMARY KEY, text TEXT NOT NULL, unknown TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS holidays (day TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sectors (
    key TEXT PRIMARY KEY, grp TEXT NOT NULL, name TEXT NOT NULL,
    stocks INTEGER, avg_pct REAL, up INTEGER, down INTEGER, updated_at TEXT);
CREATE TABLE IF NOT EXISTS sector_stocks (
    key TEXT, symbol TEXT, name TEXT, price REAL, pct REAL, turnover REAL, PRIMARY KEY (key, symbol)) WITHOUT ROWID;
"""
DEFAULT_WATCHLIST = [("0050.TW", "元大台灣50"), ("2330.TW", "台積電"), ("2317.TW", "鴻海"), ("2454.TW", "聯發科")]


class Store:
    def __init__(self, path: str | Path, legacy: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        is_new = not self.path.exists()
        with self.db() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            if is_new:
                c.executemany("INSERT OR IGNORE INTO watchlist (symbol, name) VALUES (?, ?)",
                              self._legacy_watchlist(legacy) or DEFAULT_WATCHLIST)

    @staticmethod
    def _legacy_watchlist(path: str | Path | None) -> list[tuple[str, str]]:
        """帶入舊版 stockmate.db 的自選股；只讀，不會更動舊檔。"""
        if path is None or not Path(path).exists():
            return []
        old = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            return old.execute("SELECT symbol, name FROM watchlist ORDER BY added_at, rowid").fetchall()
        except sqlite3.Error:
            return []
        finally:
            old.close()

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def rows(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self.db() as c:
            return [dict(r) for r in c.execute(sql, tuple(args))]

    def save_history(self, symbol: str, bars: list[Bar], dividends: dict[str, float], synced_at: str) -> None:
        """整批取代：股票分割後 Yahoo 會重算全部歷史價格，不能只補新的幾天。"""
        with self.db() as c:
            c.execute("DELETE FROM bars WHERE symbol = ?", (symbol,))
            c.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?)", [(symbol, *b) for b in bars])
            c.execute("DELETE FROM dividends WHERE symbol = ?", (symbol,))
            c.executemany("INSERT INTO dividends VALUES (?, ?, ?)", [(symbol, d, a) for d, a in dividends.items()])
            c.execute("INSERT OR REPLACE INTO sync VALUES (?, ?)", (symbol, synced_at))

    def history(self, symbol: str) -> tuple[list[Bar], dict[str, float]]:
        with self.db() as c:
            bars = [tuple(r) for r in c.execute(
                "SELECT day, open, high, low, close, volume FROM bars WHERE symbol = ? ORDER BY day", (symbol,))]
            return bars, {r["day"]: r["amount"] for r in c.execute("SELECT * FROM dividends WHERE symbol = ?", (symbol,))}

    def save_sectors(self, loaded: list[tuple[dict[str, str], list[tuple]]], updated_at: str) -> None:
        """一次換掉所有類股，中途關掉程式也不會留下新舊混雜的資料。"""
        with self.db() as c:
            c.execute("DELETE FROM sectors")
            c.execute("DELETE FROM sector_stocks")
            for sector, stocks in loaded:
                changes = [s[3] for s in stocks if s[3] is not None]
                c.executemany("INSERT INTO sector_stocks VALUES (?, ?, ?, ?, ?, ?)", [(sector["key"], *s) for s in stocks])
                c.execute("INSERT INTO sectors VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
                    sector["key"], sector["grp"], sector["name"], len(stocks),
                    round(sum(changes) / len(changes), 2) if changes else None,
                    sum(x > 0 for x in changes), sum(x < 0 for x in changes), updated_at))
