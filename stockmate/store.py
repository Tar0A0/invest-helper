"""SQLite 儲存。每次操作開一條短連線，讀取不會被背景更新擋住。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

from stockmate.market import INDEX, SYMBOL, TAIPEI
from stockmate.sources import Bar, History

SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (symbol TEXT, day TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS dividends (symbol TEXT, day TEXT, amount REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS splits (symbol TEXT, day TEXT, ratio REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS chips (symbol TEXT, day TEXT, foreign_net INTEGER, trust_net INTEGER, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS margin (symbol TEXT, day TEXT, balance INTEGER, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS valuation (symbol TEXT, day TEXT, per REAL, pbr REAL, yield REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS revenue (symbol TEXT, month TEXT, amount REAL, PRIMARY KEY (symbol, month)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS earnings (symbol TEXT, day TEXT, eps REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS synced (key TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS companies (symbol TEXT PRIMARY KEY, name TEXT, industry TEXT, market TEXT);
CREATE TABLE IF NOT EXISTS daily (
    symbol TEXT, day TEXT, name TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER, turnover REAL, change_pct REAL,
    PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS breadth (
    day TEXT, market TEXT, up INTEGER, down INTEGER, flat INTEGER, limit_up INTEGER, limit_down INTEGER, PRIMARY KEY (day, market)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sector_index (day TEXT, market TEXT, name TEXT, close REAL, pct REAL, PRIMARY KEY (day, market, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS warnings (symbol TEXT, kind TEXT, start TEXT, end TEXT, text TEXT, PRIMARY KEY (symbol, kind, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS exdates (symbol TEXT, day TEXT, kind TEXT, cash REAL, stock_rate REAL, PRIMARY KEY (symbol, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS holidays (day TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS forecasts (
    symbol TEXT, day TEXT, days INTEGER, close REAL, est_pct REAL, up_pct REAL, low REAL, high REAL, due TEXT, actual REAL,
    PRIMARY KEY (symbol, day, days)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS found (day TEXT, symbol TEXT, key TEXT, PRIMARY KEY (day, symbol, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS analyses (symbol TEXT PRIMARY KEY, day TEXT, stage TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS jobs (name TEXT, day TEXT, at TEXT, note TEXT, PRIMARY KEY (name, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS digests (day TEXT PRIMARY KEY, text TEXT NOT NULL, unknown TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS watchlist (id INTEGER PRIMARY KEY, symbol TEXT UNIQUE NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS holdings (symbol TEXT PRIMARY KEY, day TEXT NOT NULL, price REAL NOT NULL, stop REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, account TEXT, symbol TEXT, side TEXT, shares INTEGER, limit_price REAL, placed_at TEXT, day TEXT,
    status TEXT, reason TEXT, trade_id INTEGER, stop REAL);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, account TEXT, day TEXT, at TEXT, symbol TEXT, side TEXT, shares INTEGER, price REAL, fee REAL, tax REAL,
    stop REAL, reason TEXT, review TEXT);
CREATE TABLE IF NOT EXISTS equity (account TEXT, day TEXT, cash REAL, total REAL, PRIMARY KEY (account, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS universe (year INTEGER, symbol TEXT, PRIMARY KEY (year, symbol)) WITHOUT ROWID;
"""
DEFAULT_WATCHLIST = [("0050.TW", "元大台灣50"), ("006208.TW", "富邦台50"), ("2330.TW", "台積電"), ("2317.TW", "鴻海")]


@dataclass(frozen=True)
class Inputs:
    """一檔股票做分析要用的全部資料。bars、dividends 是還原分割後的數字，chips、margin 是當天公布的原始數字。"""
    symbol: str
    bars: list[Bar]
    dividends: dict[str, float]
    splits: dict[str, float]
    chips: dict[str, tuple[int, int]]  # 日期 → 外資、投信買賣超（股）
    margin: dict[str, int]  # 日期 → 融資餘額（張）
    valuation: dict[str, tuple[float | None, float | None, float | None]]  # 日期 → 本益比、股價淨值比、殖利率 %
    revenue: list[tuple[str, float]]  # 哪天起可以知道、比去年同月多幾 %，舊到新
    earnings: list[tuple[str, str, float]]  # 哪天起可以知道、季底日、每股盈餘
    market: list[Bar]


def revenue_growth(amounts: dict[str, float]) -> list[tuple[str, float]]:
    """月營收最晚次月 10 日公布，一律算到 11 日才知道，避免回推時偷看未來。"""
    out = []
    for month, amount in sorted(amounts.items()):
        year, m = int(month[:4]), int(month[5:])
        if (base := amounts.get(f"{year - 1}-{m:02}")) and base > 0:
            out.append((f"{year + m // 12}-{m % 12 + 1:02}-11", (amount / base - 1) * 100))
    return out


def earnings_deadline(quarter_end: str) -> str:
    """財報法定公布期限。"""
    year, month = int(quarter_end[:4]), quarter_end[5:7]
    return {"03": f"{year}-05-15", "06": f"{year}-08-14", "09": f"{year}-11-14"}.get(month, f"{year + 1}-03-31")


class OldFileError(Exception):
    """舊版資料庫存在但讀不到，例如舊版程式正在寫入。"""


class Store:
    def __init__(self, path: str | Path, old: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
        self.import_pending = False  # True：舊檔正被別的程式使用，這次先不帶入，下次開啟再試
        try:
            with self.db() as c:  # 帶入和「已帶入」的記號同時寫入，中途當機下次會重來
                if not c.execute("SELECT 1 FROM synced WHERE key = 'import'").fetchone():
                    self._import(c, old)
                    c.execute("INSERT OR IGNORE INTO synced VALUES ('import', ?)", (datetime.now(TAIPEI).isoformat(timespec="seconds"),))
        except OldFileError as e:
            self.import_pending = True
            print(f"舊版的自選股與買進紀錄這次讀不到（{e}），下次開啟會再試一次", flush=True)

    @staticmethod
    def _import(c: sqlite3.Connection, path: str | Path | None) -> None:
        """帶入舊版 market.db 的自選股、買進價與預測紀錄；只讀，不會更動舊檔。"""
        def read(sql: str) -> list[tuple]:
            try:
                return [r for r in old.execute(sql) if SYMBOL.fullmatch(str(r[0]))]
            except sqlite3.Error as e:
                if "no such table" in str(e) or "not a database" in str(e):  # 只有這兩種才是真的沒有紀錄
                    return []
                raise

        watchlist, holdings, predictions = [], [], []
        if path is not None and Path(path).exists():
            try:
                old = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
                try:
                    old.execute("BEGIN")  # 三張表讀到同一個時間點
                    watchlist = read("SELECT symbol, name FROM watchlist ORDER BY id")
                    holdings = read("SELECT symbol, day, price, stop FROM holdings")
                    predictions = read("SELECT symbol, day, days, close, low, high, due, actual FROM predictions")
                finally:
                    old.close()
            except sqlite3.Error as e:
                raise OldFileError(str(e)) from e
        c.executemany("INSERT OR IGNORE INTO watchlist (symbol, name) VALUES (?, ?)", watchlist or DEFAULT_WATCHLIST)
        c.executemany("INSERT OR IGNORE INTO holdings VALUES (?, ?, ?, ?)", holdings)
        c.executemany("INSERT OR IGNORE INTO forecasts VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?)", predictions)

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def backup(self, path: Path) -> None:
        """另存一份完整的複本。確認複本沒壞才換上，壞掉的檔案不會蓋掉好的備份。"""
        path.parent.mkdir(exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.unlink(missing_ok=True)
        copy = sqlite3.connect(temp)
        try:
            with self.db() as c:
                c.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")  # 只留一個檔案，搬動時不會漏掉
            if (state := copy.execute("PRAGMA quick_check").fetchone()[0]) != "ok":
                raise sqlite3.DatabaseError(f"資料庫有損壞，沒有備份：{state}")
        finally:
            copy.close()
        temp.replace(path)

    def rows(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self.db() as c:
            return [dict(r) for r in c.execute(sql, tuple(args))]

    def save_rows(self, table: str, rows: Iterable[tuple]) -> None:
        """整列取代；table 只能是程式裡寫死的名稱。"""
        if rows := list(rows):
            with self.db() as c:
                c.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)

    def save_history(self, symbol: str, history: History, at: str) -> None:
        """整批取代：股票分割後 Yahoo 會重算全部歷史價格，不能只補新的幾天。"""
        with self.db() as c:
            for table, rows in (("bars", history.bars), ("dividends", history.dividends.items()), ("splits", history.splits.items())):
                c.execute(f"DELETE FROM {table} WHERE symbol = ?", (symbol,))
                if rows := [(symbol, *r) for r in rows]:
                    c.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
            c.execute("INSERT OR REPLACE INTO synced VALUES (?, ?)", (f"history {symbol}", at))

    @staticmethod
    def _history(c: sqlite3.Connection, symbol: str) -> History:
        def read(sql: str) -> list[tuple]:
            return [tuple(r) for r in c.execute(f"{sql} WHERE symbol = ? ORDER BY day", (symbol,))]
        return History(read("SELECT day, open, high, low, close, volume FROM bars"),
                       dict(read("SELECT day, amount FROM dividends")), dict(read("SELECT day, ratio FROM splits")))

    def history(self, symbol: str) -> History:
        with self.db() as c:
            c.execute("BEGIN")  # 背景更新可能正好換掉整批股價，三張表要讀到同一批
            return self._history(c, symbol)

    def inputs(self, symbol: str) -> Inputs:
        with self.db() as c:
            c.execute("BEGIN")
            history, market = self._history(c, symbol), self._history(c, INDEX)

            def read(columns: str, table: str) -> list[tuple]:
                return [tuple(r) for r in c.execute(f"SELECT {columns} FROM {table} WHERE symbol = ? ORDER BY 1", (symbol,))]
            return Inputs(
                symbol, history.bars, history.dividends, history.splits,
                {d: (foreign, trust) for d, foreign, trust in read("day, foreign_net, trust_net", "chips")},
                dict(read("day, balance", "margin")),
                {d: tuple(v) for d, *v in read("day, per, pbr, yield", "valuation")},
                revenue_growth(dict(read("month, amount", "revenue"))),
                sorted((earnings_deadline(d), d, eps) for d, eps in read("day, eps", "earnings")),
                market.bars)
