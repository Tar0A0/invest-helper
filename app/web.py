"""網站後端：真實行情更新、模擬交易服務與 REST API（僅用 Python 標準函式庫）。"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, time as clock_time, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, unquote, urlparse

from app.adapters.local_llm import LocalLLMClient, LocalLLMError, LocalLLMUnavailableError
from app.adapters.twse import INDEX_SYMBOL, BookQuote, TwseRealtimeAdapter
from app.adapters.yahoo import YahooFinanceAdapter
from app.adapters.yahoo_class import TAIPEI_TZ, CategoryDef, YahooClassScraper
from app.core import broker
from app.core.ai_prompts import (
    DISCLAIMER_TEXT,
    build_daily_brief_prompt,
    build_stock_analysis_prompt,
    build_stock_qa_prompt,
    parse_structured_json_response,
)
from app.core.market_calendar import CLOSE_TIME, CLOSING_PASS_END, TradingCalendar, iso_utc, now_utc, to_taipei
from app.core.reality_check import run_backtest, summarize_backtests
from app.core.scheduler import TaskScheduler
from app.core.strategy import (
    ANALYSIS_WINDOW,
    analyze_quotes,
    build_daily_report,
    load_bars,
    market_scenario,
    run_strategy_and_save,
)
from app.core.trading_rules import MINDSET_TAGS
from app.core.validator import save_validated_quotes, validate_quotes
from app.db.database import DEFAULT_SCHEDULES, db_health_check, get_connection, init_db

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "stockmate.db"
SOURCE_LABEL = "證交所即時報價＋Yahoo Finance 歷史日線"
HISTORY_RETRY = timedelta(minutes=5)
UNSCHEDULED_HOLIDAY = "臨時休市（例如颱風假）"
SYMBOL_PATTERN = re.compile(r"[0-9A-Z]{4,7}\.(?:TW|TWO)")

STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: Any) -> Any:
    """防範 CSV 公式注入：字串若以 =, +, -, @ 等字元開頭則安全前綴單引號，數值欄位保留原樣。"""
    if not isinstance(value, str) or not value:
        return value
    stripped = value.lstrip(" \t\r")
    if value[0] in _CSV_FORMULA_PREFIXES or (stripped and stripped[0] in ("=", "+", "-", "@")):
        return f"'{value}"
    return value


class UpstreamError(RuntimeError):
    """外部行情來源暫時無法使用。"""


class AppService:
    """協調行情更新、背景撮合、類股爬蟲、排程與 AI。"""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        yahoo_adapter: Any = None,
        realtime_adapter: Any = None,
        class_scraper: YahooClassScraper | None = None,
        llm_client: LocalLLMClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.yahoo_adapter = yahoo_adapter or YahooFinanceAdapter()
        self.realtime = realtime_adapter or TwseRealtimeAdapter()
        self.class_scraper = class_scraper or YahooClassScraper()
        self.llm = llm_client or LocalLLMClient()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.scheduler = TaskScheduler(self.db_path)
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._live_lock = threading.Lock()
        self._ai_cache_lock = threading.Lock()
        self._blocked: dict[str, str] = {}
        self._last_book: tuple[float, BookQuote | None] = (0.0, None)
        self._ai_cache: dict[tuple[str, str, str, str, str], tuple[float, dict[str, Any]]] = {}
        self._ai_cache_ttl_sec = 300.0
        self._backtest_cache: dict[tuple[str, str], dict[str, Any] | None] = {}
        self._feed_errors: dict[str, str | None] = {"realtime": None, "history": None, "calendar": None}
        self._live_wake = threading.Event()
        self._live_stop = threading.Event()
        self._live_thread: threading.Thread | None = None
        self._live_immediate = False
        self._live_state: dict[str, Any] = {
            "enabled": True,
            "interval_sec": 60,
            "data_version": 1,
            "tick_count": 0,
            "ticking": False,
            "last_tick_at": None,
            "next_tick_at": None,
            "last_status": "READY",
            "last_error": None,
        }
        self._sync_state: dict[str, Any] = {
            "running": False,
            "synced_categories": 0,
            "total_categories": 0,
            "total_quote_rows": 0,
            "failed_categories": 0,
            "last_finished_at": None,
            "last_error": None,
        }

        init_db(self.db_path)
        jobs = {
            "fetch_pre_market": self.job_daily_sync,
            "fetch_post_market": self.job_daily_sync,
            "sync_yahoo_classes": self.job_sync_classes,
        }
        for name, job_type, cron, _, retries, desc in DEFAULT_SCHEDULES:
            self.scheduler.register_job(
                name, jobs[name], job_type=job_type, cron_expr=cron, max_retries=retries, description=desc
            )

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = get_connection(self.db_path)
            try:
                yield conn
            finally:
                conn.close()

    @staticmethod
    def _get_watchlist(conn: sqlite3.Connection) -> dict[str, str]:
        rows = conn.execute("SELECT symbol, name FROM watchlist ORDER BY added_at, symbol;").fetchall()
        return {str(r["symbol"]): str(r["name"]) for r in rows}

    # ------------------------------------------------------------ 行情更新

    def _tracked_symbols(self, conn: sqlite3.Connection) -> list[str]:
        """需要持續更新的標的：自選＋所有帳戶持股＋掛單＋基準。"""
        held = [r["symbol"] for r in conn.execute(
            "SELECT symbol FROM positions WHERE quantity > 0 UNION SELECT symbol FROM orders WHERE status = 'PENDING';"
        ).fetchall()]
        return list(dict.fromkeys([INDEX_SYMBOL, broker.BENCHMARK_SYMBOL, *self._get_watchlist(conn), *held]))

    def _completed_before(self, calendar: TradingCalendar) -> str:
        """「已收盤」日線的日期上界：盤中不拿走到一半的 K 棒來判斷趨勢。"""
        tpe = to_taipei(self.clock())
        done = calendar.is_trading_day(tpe.date()) and tpe.time() > CLOSING_PASS_END
        return (tpe.date() + timedelta(days=1 if done else 0)).isoformat()

    def _ensure_calendar(self) -> TradingCalendar:
        with self._db() as conn:
            calendar = TradingCalendar.load(conn)
        tpe = to_taipei(self.clock())
        wanted = {tpe.year} | ({tpe.year + 1} if tpe.month == 12 else set())
        for year in sorted(wanted - calendar.years):
            try:
                holidays = self.realtime.fetch_holidays(year)
            except Exception as exc:  # noqa: BLE001 - 行事曆抓不到時退回「週一至週五」，介面會標示
                self._feed_errors["calendar"] = f"{type(exc).__name__}: {exc}"
                continue
            with self._db() as conn:
                TradingCalendar.save_year(conn, year, holidays, self.clock())
                calendar = TradingCalendar.load(conn)
            self._feed_errors["calendar"] = None
        return calendar

    def _history_checkpoint(self) -> datetime:
        """最近一次「應該已更新」的時間點：每天 08:00 與 14:05（台北）。"""
        tpe = to_taipei(self.clock())
        for hour, minute in ((14, 5), (8, 0)):
            point = tpe.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if tpe >= point:
                return point
        return tpe.replace(hour=14, minute=5, second=0, microsecond=0) - timedelta(days=1)

    def sync_history(self, symbols: list[str], *, force: bool = False) -> tuple[int, dict[str, str]]:
        """下載 5 年還原日線與除權息並整批取代，分割後的歷史價格才會一致。"""
        now, checkpoint = now_utc(self.clock()), self._history_checkpoint()
        with self._db() as conn:
            state = {r["symbol"]: r for r in conn.execute("SELECT * FROM symbol_sync;").fetchall()}

        def due(symbol: str) -> bool:
            row = state.get(symbol)
            if force or row is None:
                return True
            if row["synced_at"] and datetime.fromisoformat(row["synced_at"].replace("Z", "+00:00")) >= checkpoint:
                return False
            return now - datetime.fromisoformat(row["attempted_at"].replace("Z", "+00:00")) >= HISTORY_RETRY

        targets = [s for s in symbols if due(s)]
        if not targets:
            return 0, {}

        def fetch(symbol: str) -> tuple[str, Any, str | None]:
            try:
                quotes, actions = self.yahoo_adapter.fetch_history(symbol)
                return symbol, (quotes, actions), None if quotes else "沒有回傳任何日線"
            except Exception as exc:  # noqa: BLE001 - 單檔失敗不影響其他標的
                return symbol, None, f"{type(exc).__name__}: {exc}"

        with ThreadPoolExecutor(max_workers=4) as pool:
            fetched = list(pool.map(fetch, targets))

        fetched = [(s, (self._fill_recent_gaps(s, *d), d[1]) if err is None else d, err) for s, d, err in fetched]
        saved, errors = 0, {}
        with self._db() as conn:
            for symbol, data, error in fetched:
                if error is None:
                    result = validate_quotes(data[0], max_daily_change_pct=0.25, now=now)
                    old = conn.execute(
                        "SELECT COUNT(*) AS c FROM market_quotes WHERE symbol = ? AND source = 'yahoo';", (symbol,)
                    ).fetchone()["c"]
                    if len(result.valid_quotes) < old * 0.8:
                        error = f"只收到 {len(result.valid_quotes)} 筆，少於既有 {old} 筆，保留原資料"
                    else:
                        with conn:
                            conn.execute("DELETE FROM market_quotes WHERE symbol = ? AND source = 'yahoo';", (symbol,))
                            saved += save_validated_quotes(conn, result)
                        broker.save_corporate_actions(conn, data[1], now)
                        conn.commit()
                if error is not None:
                    errors[symbol] = error
                with conn:
                    conn.execute(
                        """INSERT INTO symbol_sync (symbol, synced_at, attempted_at, last_error) VALUES (?, ?, ?, ?)
                           ON CONFLICT(symbol) DO UPDATE SET synced_at = COALESCE(excluded.synced_at, symbol_sync.synced_at),
                               attempted_at = excluded.attempted_at, last_error = excluded.last_error;""",
                        (symbol, None if error else iso_utc(now), iso_utc(now), error),
                    )
        self._feed_errors["history"] = next(iter(errors.values()), None)
        return saved, errors

    def _fill_recent_gaps(self, symbol: str, quotes: list[Any], actions: list[dict[str, Any]]) -> list[Any]:
        """Yahoo 偶爾漏掉某個交易日；最近兩週的缺口改用證交所／櫃買官方日成交補上。"""
        with self._db() as conn:
            calendar = TradingCalendar.load(conn)
        today = to_taipei(self.clock()).date()
        have = {to_taipei(q.quote_time).date() for q in quotes}
        last_split = max((a["ex_date"] for a in actions if a["action_type"] == "SPLIT"), default="")
        gaps = [d for d in (today - timedelta(days=n) for n in range(1, 15))
                if calendar.is_trading_day(d) and d not in have and d >= min(have) and d.isoformat() >= last_split]
        filled = list(quotes)
        for month in sorted({f"{d:%Y-%m}" for d in gaps}):
            try:
                filled += [q for q in self.realtime.fetch_daily(symbol, month) if to_taipei(q.quote_time).date() in gaps]
            except Exception as exc:  # noqa: BLE001 - 補不到就維持缺口，介面會顯示資料截至日
                logger.warning("%s 補 %s 缺漏日線失敗：%s", symbol, month, exc)
        return sorted(filled, key=lambda q: q.quote_time)

    def _books_needed(self, calendar: TradingCalendar, symbols: list[str]) -> list[str]:
        """盤中與收盤後短時間內全部重抓；其他時間只補還沒有最新一日快照的標的。"""
        tpe = to_taipei(self.clock())
        session = calendar.session(self.clock())["state"]
        if session in ("OPEN", "AUCTION") or (session == "CLOSED" and tpe.time() <= CLOSING_PASS_END):
            return symbols
        if session == "PRE" and tpe.hour >= 8:
            return symbols
        # 收盤定盤之後抓到的快照才算完整
        day = tpe.date()
        while not (calendar.is_trading_day(day) and (day < tpe.date() or tpe.time() >= CLOSE_TIME)):
            day -= timedelta(days=1)
        settled = iso_utc(datetime.combine(day, CLOSING_PASS_END, TAIPEI_TZ))
        with self._db() as conn:
            fresh = {r["symbol"] for r in conn.execute(
                "SELECT symbol FROM live_quotes WHERE fetched_at > ?;", (settled,)).fetchall()}
        return [s for s in symbols if s not in fresh]

    @staticmethod
    def _suspected_adjustments(conn: sqlite3.Connection, books: dict[str, BookQuote]) -> dict[str, str]:
        """官方參考價和我們最後一根日線差太多 → 可能剛分割／減資，暫停撮合以免誤觸停損。"""
        blocked: dict[str, str] = {}
        for symbol, book in books.items():
            bars = load_bars(conn, symbol, before=book.trade_date, limit=1)
            if symbol != INDEX_SYMBOL and bars and book.prev_close and abs(book.prev_close / bars[-1]["close"] - 1) > 0.11:
                blocked[symbol] = (
                    f"{book.name} 官方昨收 {book.prev_close:g} 與歷史收盤 {bars[-1]['close']:g} 差距過大，"
                    "可能剛分割或減資；已暫停此檔撮合與停損，待歷史資料更新"
                )
        return blocked

    def _check_unscheduled_holiday(
        self, conn: sqlite3.Connection, books: dict[str, BookQuote], calendar: TradingCalendar
    ) -> TradingCalendar:
        """颱風假不在年度休市表：開盤 10 分鐘後大盤仍停在前一天，就記為休市並把掛單順延。"""
        tpe, index = to_taipei(self.clock()), books.get(INDEX_SYMBOL)
        today = tpe.date().isoformat()
        if index is None or tpe.time() < clock_time(9, 10):
            return calendar
        if index.trade_date < today and calendar.is_trading_day(tpe.date()):
            with conn:
                conn.execute("INSERT INTO market_holidays (day, name) VALUES (?, ?);", (today, UNSCHEDULED_HOLIDAY))
                conn.execute(
                    "UPDATE orders SET trade_date = ? WHERE status = 'PENDING' AND trade_date = ?;",
                    (calendar.next_trading_day(tpe.date()).isoformat(), today),
                )
        elif index.trade_date == today and calendar.holidays.get(today) == UNSCHEDULED_HOLIDAY:
            with conn:  # 其實有開盤（先前拿到舊快照）：按「更新行情」就會走到這裡恢復
                conn.execute("DELETE FROM market_holidays WHERE day = ?;", (today,))
        else:
            return calendar
        return TradingCalendar.load(conn)

    def _apply_books(self, conn: sqlite3.Connection, books: dict[str, BookQuote], calendar: TradingCalendar) -> dict[str, Any]:
        """寫入快照、更新今日 K 棒、處理除權息，然後撮合。"""
        now = now_utc(self.clock())
        books = broker.drop_outdated_books(conn, books)
        broker.save_live_books(conn, books, now)
        calendar = self._check_unscheduled_holiday(conn, books, calendar)
        with conn:
            # 含先前存下的今日快照：日線整批重抓後，今天這根才不會不見
            today = to_taipei(now).date().isoformat()
            for b in {**broker.load_live_books(conn), **books}.values():
                if b.trade_date != today or b.price is None or not (b.open and b.high and b.low):
                    continue
                conn.execute(
                    """INSERT INTO market_quotes (symbol, source, quote_time, open, high, low, close, volume)
                       VALUES (?, 'yahoo', ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(symbol, source, quote_time) DO UPDATE SET open = excluded.open, high = excluded.high,
                           low = excluded.low, close = excluded.close, volume = excluded.volume;""",
                    (b.symbol, f"{b.trade_date}T01:00:00Z", b.open, max(b.high, b.price), min(b.low, b.price), b.price, b.volume),
                )
        blocked = self._suspected_adjustments(conn, books)
        accounts = [int(r["id"]) for r in conn.execute("SELECT id FROM accounts;").fetchall()]
        for account_id in accounts:
            broker.apply_corporate_actions(conn, account_id, now=now)
        result = broker.process_market(conn, books, calendar, blocked=blocked, now=now)
        if calendar.session(now)["state"] in ("OPEN", "AUCTION", "CLOSED"):
            for account_id in accounts:
                broker.record_equity_snapshot(conn, account_id, now=now)
        self._blocked = blocked
        return result

    def refresh_market(self, *, force: bool = False) -> tuple[str, int, str | None]:
        """一次完整更新。網路請求都在資料庫鎖外進行。"""
        with self._refresh_lock:
            calendar = self._ensure_calendar()
            with self._db() as conn:
                symbols = self._tracked_symbols(conn)
            saved, errors = self.sync_history(symbols, force=force)
            messages = [f"{s}: {e}" for s, e in errors.items()]
            books: dict[str, BookQuote] = {}
            needed = symbols if force else self._books_needed(calendar, symbols)
            if needed:
                try:
                    books = self.realtime.fetch_books(needed)
                    self._feed_errors["realtime"] = None
                except Exception as exc:  # noqa: BLE001 - 即時報價失敗時保留上次資料並在介面標示
                    self._feed_errors["realtime"] = f"{type(exc).__name__}: {exc}"
                    messages.append(f"證交所即時報價：{exc}")
            with self._db() as conn:
                self._apply_books(conn, books, calendar)
                if saved:
                    run_strategy_and_save(conn, self._get_watchlist(conn), before=self._completed_before(calendar))
        if books or saved:
            self.bump_data_version()
        status = "SUCCESS" if not messages else ("PARTIAL" if books or saved else "FAILED")
        return status, saved + len(books), "；".join(messages) or None

    def job_daily_sync(self) -> tuple[str, int, str | None]:
        return self.refresh_market(force=True)

    def fetch_book(self, symbol: str, *, max_age_sec: float = 0.0) -> BookQuote | None:
        """向證交所取最新五檔。真正送單一律重抓；試算可沿用幾秒內的結果，避免打字時狂發請求。"""
        fetched_at, cached = self._last_book
        if cached is not None and cached.symbol == symbol and time.monotonic() - fetched_at < max_age_sec:
            return cached
        try:
            book = self.realtime.fetch_books([symbol]).get(symbol)
            self._last_book = (time.monotonic(), book)
            return book
        except Exception as exc:  # noqa: BLE001
            raise UpstreamError(f"目前無法取得證交所即時報價，請稍後再試（{type(exc).__name__}）") from exc

    # ------------------------------------------------------------ 查詢

    def _analyze(self, conn: sqlite3.Connection, symbol: str, name: str, before: str) -> dict[str, Any] | None:
        bars = load_bars(conn, symbol, before=before, limit=ANALYSIS_WINDOW)
        if len(bars) < 20:
            return None
        return {**analyze_quotes(symbol, name, bars), "as_of": bars[-1]["date"]}

    @staticmethod
    def _live_view(book: BookQuote | None) -> dict[str, Any] | None:
        if book is None or book.reference_price is None:
            return None
        change = (book.reference_price / book.prev_close - 1) * 100 if book.prev_close else 0.0
        return {
            "price": book.reference_price, "traded": book.price is not None, "change_pct": round(change, 2),
            "prev_close": book.prev_close, "trade_date": book.trade_date, "trade_time": book.trade_time,
            "best_bid": book.bids[0][0] if book.bids else None, "best_ask": book.asks[0][0] if book.asks else None,
            "limit_up": book.limit_up, "limit_down": book.limit_down, "volume": book.volume,
        }

    def get_overview(self, *, account_id: int = 1) -> dict[str, Any]:
        now = now_utc(self.clock())
        with self._db() as conn:
            calendar = TradingCalendar.load(conn)
            before = self._completed_before(calendar)
            watchlist = self._get_watchlist(conn)
            books = broker.load_live_books(conn)
            stocks: list[dict[str, Any]] = []
            for symbol, name in watchlist.items():
                analysis = self._analyze(conn, symbol, name, before)
                stocks.append({
                    "symbol": symbol, "name": name, "ready": analysis is not None, **(analysis or {}),
                    "live": self._live_view(books.get(symbol)),
                })
            ready = [s for s in stocks if s["ready"]]
            portfolio = broker.get_portfolio(conn, watchlist, account_id=account_id, now=now)
            accounts = broker.list_accounts(conn, now=now)
            return {
                "session": calendar.session(now),
                "index": self._live_view(books.get(INDEX_SYMBOL)),
                "source_label": SOURCE_LABEL,
                "feed_errors": {k: v for k, v in self._feed_errors.items() if v},
                "blocked": self._blocked,
                "stocks": stocks,
                "daily_report": build_daily_report(ready, max((s["as_of"] for s in ready), default=None)),
                "accounts": accounts,
                "current_account": next(a for a in accounts if a["id"] == account_id),
                "portfolio": portfolio,
                "mindset_tag_labels": dict(MINDSET_TAGS),
            }

    def get_stock_chart(self, symbol: str, days: int = 120) -> dict[str, Any]:
        with self._db() as conn:
            bars = load_bars(conn, symbol, limit=days + 20)
        if not bars:
            raise KeyError(f"還沒有 {symbol} 的歷史日線")
        closes = [b["close"] for b in bars]
        for i, bar in enumerate(bars):
            bar["ma20"] = round(sum(closes[i - 19 : i + 1]) / 20, 2) if i >= 19 else None
        return {"symbol": symbol, "bars": [{k: b[k] for k in ("date", "open", "high", "low", "close", "volume", "ma20")} for b in bars[-days:]]}

    def resolve_symbol(self, raw: str) -> tuple[str, BookQuote]:
        """把使用者輸入（2330、2330.TW、台積電）換成證交所確實存在的標的。"""
        text = raw.split(" - ", 1)[0].strip().upper()
        if not text:
            raise ValueError("請輸入股票代碼或名稱")
        with self._db() as conn:
            row = conn.execute("SELECT symbol FROM yahoo_category_quotes WHERE symbol_name = ? LIMIT 1;", (text,)).fetchone()
        code = str(row["symbol"]) if row else text
        candidates = [code] if "." in code else [f"{code}.TW", f"{code}.TWO"]
        candidates = [c for c in candidates if SYMBOL_PATTERN.fullmatch(c)]
        if not candidates:
            raise ValueError("找不到這檔股票，請輸入代碼（例如 2330）或從建議清單選取")
        try:
            books = self.realtime.fetch_books(candidates)
        except Exception as exc:  # noqa: BLE001
            logger.warning("查詢 %s 失敗：%s: %s", candidates, type(exc).__name__, exc)
            raise UpstreamError("目前無法連線證交所確認股票代碼，請稍後再試") from exc
        for symbol in candidates:
            if symbol in books:
                self._last_book = (time.monotonic(), books[symbol])
                return symbol, books[symbol]
        raise ValueError(f"證交所查無 {text}（興櫃與已下市股票不支援）")

    def get_quote(self, raw_symbol: str) -> dict[str, Any]:
        symbol, book = self.resolve_symbol(raw_symbol)
        with self._db() as conn:
            calendar = TradingCalendar.load(conn)
            analysis = self._analyze(conn, symbol, book.name, self._completed_before(calendar))
        return {"symbol": symbol, "name": book.name, **(self._live_view(book) or {}), "asks": book.asks, "bids": book.bids,
                "suggested_stop_loss": analysis["suggested_stop_loss"] if analysis else None,
                "session": calendar.session(self.clock())}

    def search_stocks(self, q: str, limit: int = 20) -> list[dict[str, Any]]:
        keyword = q.strip().upper()
        if not keyword:
            return []
        like = f"%{keyword}%"
        with self._db() as conn:
            rows = conn.execute(
                """SELECT symbol, MAX(symbol_name) AS symbol_name FROM (
                       SELECT symbol, symbol_name FROM yahoo_category_quotes WHERE exchange != 'OES'
                       UNION ALL SELECT symbol, name FROM watchlist)
                   WHERE symbol LIKE ? OR symbol_name LIKE ? GROUP BY symbol
                   ORDER BY (symbol LIKE ?) DESC, LENGTH(symbol), symbol LIMIT ?;""",
                (like, like, f"{keyword}%", limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_watchlist_symbol(self, raw_symbol: str) -> dict[str, Any]:
        symbol, book = self.resolve_symbol(raw_symbol)
        with self._db() as conn:
            if symbol in self._get_watchlist(conn):
                raise ValueError(f"{book.name}（{symbol}）已在追蹤清單中")
        _, errors = self.sync_history([symbol])
        with self._db() as conn:
            with conn:
                conn.execute("INSERT OR IGNORE INTO watchlist (symbol, name) VALUES (?, ?);", (symbol, book.name))
            broker.save_live_books(conn, {symbol: book}, self.clock())
        self.bump_data_version()
        return {"symbol": symbol, "name": book.name, "warning": errors.get(symbol)}

    def remove_watchlist_symbol(self, symbol: str) -> None:
        with self._db() as conn, conn:
            if conn.execute("DELETE FROM watchlist WHERE symbol = ?;", (symbol.strip().upper(),)).rowcount == 0:
                raise KeyError(f"追蹤清單中找不到：{symbol}")
        self.bump_data_version()

    # ------------------------------------------------------------ 交易

    def submit_order(self, ticket: broker.OrderTicket, account_id: int, *, preview: bool) -> broker.OrderResult:
        book = self.fetch_book(ticket.symbol, max_age_sec=5.0 if preview else 0.0)
        if not preview:
            # 先確認這檔的除權息資料是最新的，否則持股可能在分割日被錯誤計價
            self.sync_history([ticket.symbol])
        with self._db() as conn:
            if book is not None:
                book = broker.drop_outdated_books(conn, {book.symbol: book})[book.symbol]
                blocked = self._suspected_adjustments(conn, {book.symbol: book})
                if blocked:
                    return broker.OrderResult(False, "REJECTED", list(blocked.values()))
                broker.save_live_books(conn, {book.symbol: book}, self.clock())
            result = broker.submit_order(
                conn, ticket, book=book, calendar=TradingCalendar.load(conn),
                account_id=account_id, preview=preview, now=self.clock(),
            )
        if result.ok:
            self.bump_data_version()
        return result

    def with_account(self, fn: Callable[..., Any], *args: Any, changed: bool = True, **kwargs: Any) -> Any:
        """在鎖內執行 broker 函式，並通知前端資料已變更。"""
        with self._db() as conn:
            result = fn(conn, *args, now=self.clock(), **kwargs)
        if changed:
            self.bump_data_version()
        return result

    def sync_dividends(self, *, account_id: int = 1) -> dict[str, Any]:
        with self._db() as conn:
            symbols = [r["symbol"] for r in conn.execute(
                "SELECT DISTINCT symbol FROM orders WHERE account_id = ? AND status = 'FILLED';", (account_id,)).fetchall()]
        _, errors = self.sync_history(symbols, force=True)
        return {**self.with_account(broker.apply_corporate_actions, account_id), "fetch_errors": errors}

    # ------------------------------------------------------------ 研究

    def get_reality_check(self) -> dict[str, Any]:
        with self._db() as conn:
            before = self._completed_before(TradingCalendar.load(conn))
            watchlist = self._get_watchlist(conn)
        results = []
        for symbol, name in watchlist.items():
            with self._db() as conn:
                last = load_bars(conn, symbol, before=before, limit=1)
                synced = conn.execute("SELECT synced_at FROM symbol_sync WHERE symbol = ?;", (symbol,)).fetchone()
            key = (symbol, f"{last[-1]['date'] if last else ''}|{synced['synced_at'] if synced else ''}")
            if key not in self._backtest_cache:
                conn = get_connection(self.db_path)  # 計算需數百毫秒，不佔用服務鎖
                try:
                    outcome = run_backtest(conn, symbol, name, before=before)
                finally:
                    conn.close()
                self._backtest_cache = {k: v for k, v in self._backtest_cache.items() if k[0] != symbol} | {key: outcome}
            if self._backtest_cache[key] is not None:
                results.append(self._backtest_cache[key])
        return summarize_backtests(results)

    def simulate_scenario(self, symbol: str, market_change_pct: float) -> dict[str, Any]:
        with self._db() as conn:
            stock, market = load_bars(conn, symbol), load_bars(conn, INDEX_SYMBOL)
            name = self._get_watchlist(conn).get(symbol, symbol)
            price = broker.get_latest_prices(conn).get(symbol)
        if not stock or price is None:
            raise KeyError(f"還沒有 {symbol} 的歷史日線")
        return {"symbol": symbol, "name": name, "market_change_pct": market_change_pct,
                **market_scenario(stock, market, market_change_pct=market_change_pct, price=price)}

    def get_schedules(self) -> dict[str, Any]:
        with self._db() as conn:
            configs = [dict(r) for r in conn.execute("SELECT * FROM schedule_configs ORDER BY job_name;").fetchall()]
        return {
            "schedules": [c for c in configs if c["job_name"] in self.scheduler._jobs],
            "logs": self.scheduler.get_recent_logs(limit=30),
        }

    def get_health(self) -> dict[str, Any]:
        db_health = db_health_check(self.db_path)
        return {
            "status": "ok" if db_health.get("ok") else "degraded",
            "timestamp": iso_utc(),
            "database": db_health,
            "feed_errors": {k: v for k, v in self._feed_errors.items() if v},
            "live_updater": {**self.get_live_state(), "running": bool(self._live_thread and self._live_thread.is_alive())},
            "ai": self.llm.get_status(),
        }

    def _load_stock_context_for_ai(self, symbol: str) -> tuple[dict[str, Any], str]:
        with self._db() as conn:
            name = self._get_watchlist(conn).get(symbol, symbol)
            stock = self._analyze(conn, symbol, name, self._completed_before(TradingCalendar.load(conn)))
        if stock is None:
            raise KeyError(f"{symbol} 的歷史日線不足，無法分析")
        return stock, stock["as_of"]

    # ------------------------------------------------------------ 背景更新

    def bump_data_version(self) -> int:
        """遞增全域資料版本號，通知前端自動無痛刷新最新動態。"""
        with self._live_lock:
            self._live_state["data_version"] += 1
            return int(self._live_state["data_version"])

    def get_live_state(self) -> dict[str, Any]:
        with self._live_lock:
            state = dict(self._live_state)
        state["server_time"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state["sync_status"] = self.get_class_sync_status()
        return state

    def update_live_config(
        self,
        *,
        enabled: bool | None = None,
        interval_sec: int | None = None,
    ) -> dict[str, Any]:
        """動態調整自動即時更新的開關與更新間隔（15~3600 秒）；由暫停切回啟用或縮短間隔時立刻觸發一輪更新。"""
        if interval_sec is not None and not (15 <= interval_sec <= 3600):
            raise ValueError("更新間隔必須介於 15 到 3600 秒之間")

        with self._live_lock:
            prev_enabled = bool(self._live_state["enabled"])
            prev_interval = int(self._live_state["interval_sec"])

            if enabled is not None:
                self._live_state["enabled"] = bool(enabled)
            if interval_sec is not None:
                self._live_state["interval_sec"] = int(interval_sec)

            now_utc = datetime.now(timezone.utc)
            if self._live_state["enabled"]:
                resumed = not prev_enabled
                shortened = interval_sec is not None and int(interval_sec) < prev_interval
                if resumed or shortened:
                    self._live_immediate = True
                    self._live_state["next_tick_at"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    nxt = now_utc + timedelta(seconds=int(self._live_state["interval_sec"]))
                    self._live_state["next_tick_at"] = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                self._live_immediate = False
                self._live_state["next_tick_at"] = None

        self._live_wake.set()
        return self.get_live_state()

    def run_live_tick(self) -> dict[str, Any]:
        """執行單次背景即時更新（抓價、重算白話策略與停損停利掃描）。"""
        with self._live_lock:
            self._live_state["ticking"] = True
        try:
            status, _, err_msg = self.refresh_market()
            now_utc = datetime.now(timezone.utc)
            with self._live_lock:
                self._live_state["tick_count"] += 1
                self._live_state["last_tick_at"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                self._live_state["last_status"] = status
                self._live_state["last_error"] = err_msg
                if self._live_state["enabled"]:
                    nxt = now_utc + timedelta(seconds=int(self._live_state["interval_sec"]))
                    self._live_state["next_tick_at"] = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception as exc:  # noqa: BLE001
            now_utc = datetime.now(timezone.utc)
            with self._live_lock:
                self._live_state["tick_count"] += 1
                self._live_state["last_tick_at"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                self._live_state["last_status"] = "FAILED"
                self._live_state["last_error"] = f"{type(exc).__name__}: {exc}"
                if self._live_state["enabled"]:
                    nxt = now_utc + timedelta(seconds=int(self._live_state["interval_sec"]))
                    self._live_state["next_tick_at"] = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
        finally:
            with self._live_lock:
                self._live_state["ticking"] = False
        return self.get_live_state()

    def start_live_updater(self, *, initial_delay_sec: float = 1.0) -> None:
        """啟動背景即時更新執行緒：啟動後短延遲即跑首輪同步，並依設定間隔自動更新動態。"""
        if self._live_thread is not None and self._live_thread.is_alive():
            return

        self._live_stop.clear()
        self._live_wake.clear()
        delay = max(0.0, float(initial_delay_sec))
        with self._live_lock:
            self._live_immediate = False
            if self._live_state["enabled"]:
                nxt = datetime.now(timezone.utc) + timedelta(seconds=delay)
                self._live_state["next_tick_at"] = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")

        def _worker() -> None:
            if delay > 0:
                self._live_stop.wait(timeout=delay)
            if self._live_stop.is_set():
                return

            with self._live_lock:
                run_initial = bool(self._live_state["enabled"])
                self._live_immediate = False
            if run_initial and not self._live_stop.is_set():
                self.run_live_tick()

            while not self._live_stop.is_set():
                with self._live_lock:
                    enabled = bool(self._live_state["enabled"])
                    interval = int(self._live_state["interval_sec"])
                    immediate = bool(self._live_immediate)
                    self._live_immediate = False

                if not enabled:
                    self._live_wake.wait(timeout=10.0)
                    self._live_wake.clear()
                    continue

                if immediate:
                    self.run_live_tick()
                    continue

                woken = self._live_wake.wait(timeout=float(interval))
                self._live_wake.clear()
                if self._live_stop.is_set():
                    break
                if woken:
                    # 若是恢復啟用或縮短間隔，下一輪頂部會立即消費 _live_immediate 觸發更新
                    continue
                self.run_live_tick()

        self._live_thread = threading.Thread(target=_worker, daemon=True)
        self._live_thread.start()

    def stop_live_updater(self) -> None:
        """安全停止背景即時更新執行緒。"""
        self._live_stop.set()
        self._live_wake.set()
        if self._live_thread is not None:
            self._live_thread.join(timeout=2)
            self._live_thread = None

    def job_sync_classes(self) -> tuple[str, int, str | None]:
        """同步 Yahoo 台股全類別與即時報價並更新進度狀態。"""
        with self._sync_lock:
            if self._sync_state["running"]:
                return ("PARTIAL", 0, "已有全類別同步任務進行中")
            self._sync_state.update(
                {
                    "running": True,
                    "synced_categories": 0,
                    "total_categories": 0,
                    "total_quote_rows": 0,
                    "failed_categories": 0,
                    "last_error": None,
                }
            )

        def on_progress(done: int, total: int, rows: int) -> None:
            with self._sync_lock:
                self._sync_state["synced_categories"] = done
                self._sync_state["total_categories"] = total
                self._sync_state["total_quote_rows"] = rows

        try:
            summary = self.class_scraper.sync_all_categories(self.db_path, progress_cb=on_progress)
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            err_msg = "；".join(summary["errors"][:3]) if summary["errors"] else None
            with self._sync_lock:
                self._sync_state.update(
                    {
                        "running": False,
                        "synced_categories": summary["synced_categories"],
                        "total_categories": summary["total_categories"],
                        "total_quote_rows": summary["total_quote_rows"],
                        "failed_categories": summary["failed_categories"],
                        "last_finished_at": now_iso,
                        "last_error": err_msg,
                    }
                )
            status = "SUCCESS" if summary["failed_categories"] == 0 else ("PARTIAL" if summary["synced_categories"] > 0 else "FAILED")
            self.bump_data_version()
            return (status, int(summary["total_quote_rows"]), err_msg)
        except Exception as exc:
            with self._sync_lock:
                self._sync_state.update(
                    {
                        "running": False,
                        "last_error": f"{type(exc).__name__}: {exc}",
                    }
                )
            raise

    def start_async_class_sync(self) -> tuple[bool, dict[str, Any]]:
        """非同步觸發全類別同步（給網頁按鈕呼叫，不阻塞 HTTP 回應）。"""
        with self._sync_lock:
            if self._sync_state["running"]:
                return False, dict(self._sync_state)

        threading.Thread(target=self.scheduler.rerun_job, args=("sync_yahoo_classes",), daemon=True).start()
        return True, self.get_class_sync_status()

    def get_class_sync_status(self) -> dict[str, Any]:
        with self._sync_lock:
            return dict(self._sync_state)

    def get_classes(self, *, group: str = "", q: str = "") -> dict[str, Any]:
        """查詢台股全類別目錄、各分組計數與統計摘要。"""
        with self._lock:
            conn = get_connection(self.db_path)
            try:
                clauses: list[str] = []
                params: list[Any] = []
                if group:
                    clauses.append("group_type = ?")
                    params.append(group)
                if q:
                    clauses.append("(name LIKE ? OR category_key LIKE ?)")
                    like_q = f"%{q}%"
                    params.extend([like_q, like_q])
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

                rows = conn.execute(
                    f"""
                    SELECT category_key, group_type, name, sector_id, exchange,
                           stock_count, avg_change_pct, up_count, down_count, updated_at
                    FROM yahoo_categories
                    {where}
                    ORDER BY group_type, stock_count DESC, name;
                    """,
                    params,
                ).fetchall()

                grp_rows = conn.execute(
                    "SELECT group_type, COUNT(*) AS cnt FROM yahoo_categories GROUP BY group_type;"
                ).fetchall()
                max_row = conn.execute("SELECT MAX(updated_at) AS max_u FROM yahoo_categories;").fetchone()
                quote_cnt = conn.execute("SELECT COUNT(DISTINCT symbol) AS u_sym, COUNT(*) AS total_rows FROM yahoo_category_quotes;").fetchone()

                return {
                    "categories": [dict(r) for r in rows],
                    "group_counts": {r["group_type"]: int(r["cnt"]) for r in grp_rows},
                    "unique_symbols": int(quote_cnt["u_sym"]) if quote_cnt else 0,
                    "total_quote_rows": int(quote_cnt["total_rows"]) if quote_cnt else 0,
                    "last_updated_at": max_row["max_u"] if max_row else None,
                    "sync_status": self.get_class_sync_status(),
                }
            finally:
                conn.close()

    def get_category_quotes(self, category_key: str, *, q: str = "", refresh: bool = False) -> dict[str, Any]:
        """查詢指定類別的成分股即時報價；refresh=True 時即時重抓該類別最新動態。"""
        with self._lock:
            conn = get_connection(self.db_path)
            try:
                cat = conn.execute(
                    "SELECT * FROM yahoo_categories WHERE category_key = ?;",
                    (category_key,),
                ).fetchone()
                if cat is None:
                    raise KeyError(f"找不到類別：{category_key}")
                cat_dict = dict(cat)
            finally:
                conn.close()

        refresh_error: str | None = None
        if refresh:
            cat_def = CategoryDef(
                category_key=cat_dict["category_key"],
                group_type=cat_dict["group_type"],
                name=cat_dict["name"],
                sector_id=cat_dict["sector_id"],
                exchange=cat_dict["exchange"],
                category_param=cat_dict["category_param"],
                category_label=cat_dict["category_label"],
            )
            try:
                fresh_quotes = self.class_scraper.fetch_category_quotes(cat_def)
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                trade_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
                changes = [item["change_pct"] for item in fresh_quotes if item["change_pct"] is not None]
                avg_chg = round(sum(changes) / len(changes), 2) if changes else None
                up_cnt = sum(1 for item in fresh_quotes if (item["change_pct"] or 0) > 0)
                down_cnt = sum(1 for item in fresh_quotes if (item["change_pct"] or 0) < 0)
                turnovers = [item["turnover_m"] for item in fresh_quotes if item["turnover_m"] is not None]
                total_turnover = round(sum(turnovers), 2) if turnovers else None

                with self._lock:
                    u_conn = get_connection(self.db_path)
                    try:
                        with u_conn:
                            u_conn.execute("DELETE FROM yahoo_category_quotes WHERE category_key = ?;", (category_key,))
                            u_conn.executemany(
                                """
                                INSERT INTO yahoo_category_quotes
                                    (category_key, symbol, symbol_name, exchange, price, change, change_pct,
                                     change_status, open, high, low, prev_close, volume, turnover_m,
                                     limit_up, limit_down, market_status, quote_time, updated_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                                """,
                                [
                                    (
                                        category_key, item["symbol"], item["symbol_name"], item["exchange"],
                                        item["price"], item["change"], item["change_pct"], item["change_status"],
                                        item["open"], item["high"], item["low"], item["prev_close"], item["volume"],
                                        item["turnover_m"], item["limit_up"], item["limit_down"], item["market_status"],
                                        item["quote_time"], now_iso,
                                    )
                                    for item in fresh_quotes
                                ],
                            )
                            u_conn.execute(
                                """
                                UPDATE yahoo_categories
                                SET stock_count = ?, avg_change_pct = ?, up_count = ?, down_count = ?, updated_at = ?
                                WHERE category_key = ?;
                                """,
                                (len(fresh_quotes), avg_chg, up_cnt, down_cnt, now_iso, category_key),
                            )
                            u_conn.execute(
                                """
                                INSERT INTO yahoo_category_daily_snapshots
                                    (trade_date, category_key, stock_count, avg_change_pct, up_count, down_count, total_turnover_m, updated_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(trade_date, category_key) DO UPDATE SET
                                    stock_count = excluded.stock_count,
                                    avg_change_pct = excluded.avg_change_pct,
                                    up_count = excluded.up_count,
                                    down_count = excluded.down_count,
                                    total_turnover_m = excluded.total_turnover_m,
                                    updated_at = excluded.updated_at;
                                """,
                                (trade_date, category_key, len(fresh_quotes), avg_chg, up_cnt, down_cnt, total_turnover, now_iso),
                            )
                    finally:
                        u_conn.close()
            except Exception as exc:  # noqa: BLE001 - 仍回傳資料庫快取，但明確標示不是最新
                logger.warning("類別 %s 刷新失敗：%s", category_key, exc)
                refresh_error = "即時刷新失敗，以下是上次同步的資料"

        with self._lock:
            conn = get_connection(self.db_path)
            try:
                cat = conn.execute(
                    "SELECT * FROM yahoo_categories WHERE category_key = ?;",
                    (category_key,),
                ).fetchone()
                params: list[Any] = [category_key]
                filter_sql = ""
                if q:
                    filter_sql = "AND (symbol LIKE ? OR symbol_name LIKE ?)"
                    params.extend([f"%{q}%", f"%{q}%"])

                rows = conn.execute(
                    f"""
                    SELECT symbol, symbol_name, exchange, price, change, change_pct, change_status,
                           open, high, low, prev_close, volume, turnover_m, limit_up, limit_down,
                           market_status, quote_time
                    FROM yahoo_category_quotes
                    WHERE category_key = ? {filter_sql}
                    ORDER BY (change_pct IS NULL) ASC, change_pct DESC, turnover_m DESC;
                    """,
                    params,
                ).fetchall()
                return {
                    "category": dict(cat),
                    "quotes": [dict(r) for r in rows],
                    "refresh_error": refresh_error,
                }
            finally:
                conn.close()

    def export_classes_csv(self, *, category_key: str = "", group: str = "") -> bytes:
        """將類別與即時報價匯出為 UTF-8-SIG CSV（Excel 可直接開起不亂碼）。"""
        with self._lock:
            conn = get_connection(self.db_path)
            try:
                clauses: list[str] = []
                params: list[Any] = []
                if category_key:
                    clauses.append("c.category_key = ?")
                    params.append(category_key)
                if group:
                    clauses.append("c.group_type = ?")
                    params.append(group)
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

                rows = conn.execute(
                    f"""
                    SELECT c.group_type, c.name AS category_name, q.symbol, q.symbol_name,
                           q.exchange, q.price, q.change, q.change_pct, q.open, q.high, q.low,
                           q.prev_close, q.volume, q.turnover_m, q.limit_up, q.limit_down, q.quote_time
                    FROM yahoo_category_quotes q
                    INNER JOIN yahoo_categories c ON q.category_key = c.category_key
                    {where}
                    ORDER BY c.group_type, c.name, q.change_pct DESC;
                    """,
                    params,
                ).fetchall()

                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([
                    "分組", "類別名稱", "股票代碼", "股票名稱", "市場", "成交價", "漲跌",
                    "漲跌幅(%)", "開盤", "最高", "最低", "昨收", "成交量(股)", "成交值(百萬)", "漲停", "跌停", "報價時間(UTC)",
                ])
                for r in rows:
                    writer.writerow([
                        _sanitize_csv_cell(r["group_type"]),
                        _sanitize_csv_cell(r["category_name"]),
                        _sanitize_csv_cell(r["symbol"]),
                        _sanitize_csv_cell(r["symbol_name"]),
                        _sanitize_csv_cell(r["exchange"]),
                        _sanitize_csv_cell(r["price"]),
                        _sanitize_csv_cell(r["change"]),
                        _sanitize_csv_cell(r["change_pct"]),
                        _sanitize_csv_cell(r["open"]),
                        _sanitize_csv_cell(r["high"]),
                        _sanitize_csv_cell(r["low"]),
                        _sanitize_csv_cell(r["prev_close"]),
                        _sanitize_csv_cell(r["volume"]),
                        _sanitize_csv_cell(r["turnover_m"]),
                        _sanitize_csv_cell(r["limit_up"]),
                        _sanitize_csv_cell(r["limit_down"]),
                        _sanitize_csv_cell(r["quote_time"]),
                    ])
                return buf.getvalue().encode("utf-8-sig")
            finally:
                conn.close()

    def get_ai_status(self) -> dict[str, Any]:
        """回傳本機模型是否可用，以及不能用的原因。"""
        return self.llm.get_status()

    def _ai_cache_get(self, key: tuple[str, str, str, str, str]) -> dict[str, Any] | None:
        now_mono = time.monotonic()
        with self._ai_cache_lock:
            entry = self._ai_cache.get(key)
            if entry is None:
                return None
            saved_at, payload = entry
            if now_mono - saved_at >= self._ai_cache_ttl_sec:
                self._ai_cache.pop(key, None)
                return None
            return dict(payload)

    def _ai_cache_set(self, key: tuple[str, str, str, str, str], payload: dict[str, Any]) -> None:
        now_mono = time.monotonic()
        with self._ai_cache_lock:
            if len(self._ai_cache) >= 128:
                expired = [k for k, (ts, _) in self._ai_cache.items() if now_mono - ts >= self._ai_cache_ttl_sec]
                for k in expired:
                    self._ai_cache.pop(k, None)
            self._ai_cache[key] = (now_mono, dict(payload))

    @staticmethod
    def _parse_ai(raw_text: str, keys: tuple[str, ...]) -> dict[str, Any]:
        try:
            return parse_structured_json_response(raw_text, keys)
        except ValueError as exc:
            raise UpstreamError(str(exc)) from exc

    def ai_stock_analysis(self, symbol: str, *, force_refresh: bool = False) -> dict[str, Any]:
        """以已驗證量化數據為依據，呼叫 本機模型 產出個股白話深度診斷與走向推演（外部 HTTP 不鎖 DB）。"""
        clean_sym = (symbol or "").strip().upper()
        if not clean_sym:
            raise ValueError("請指定股票代碼")
        self.llm.ensure_ready()

        stock, latest_qt = self._load_stock_context_for_ai(clean_sym)
        cache_key = ("stock_analysis", clean_sym, SOURCE_LABEL, str(latest_qt or ""), self.llm.model)
        if not force_refresh:
            cached = self._ai_cache_get(cache_key)
            if cached is not None:
                cached["cached"] = True
                return cached

        sys_inst, user_prompt = build_stock_analysis_prompt(
            stock, source_label=SOURCE_LABEL, latest_quote_time=latest_qt
        )
        raw_text = self.llm.generate_text(
            sys_inst,
            user_prompt,
            expect_json=True,
            temperature=0.1,
            max_output_tokens=1500,
        )
        parsed = self._parse_ai(
            raw_text,
            ("summary", "trend_outlook", "key_levels", "action_plan", "risk_warning"),
        )
        result = {
            "symbol": stock["symbol"],
            "name": stock["name"],
            "model": self.llm.model,
            "cached": False,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "analysis": parsed,
            "disclaimer": DISCLAIMER_TEXT,
        }
        self._ai_cache_set(cache_key, result)
        return result

    def ai_daily_brief(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """整合目前自選股強弱勢與健康度，呼叫 本機模型 產出盤後白話深度總結（外部 HTTP 不鎖 DB）。"""
        self.llm.ensure_ready()

        overview = self.get_overview()
        stocks = [st for st in overview["stocks"] if st["ready"]]
        if not stocks:
            raise ValueError("目前自選清單尚無可分析之報價資料")
        latest_qt = overview["daily_report"]["report_date"]
        daily_report = overview.get("daily_report") or {}

        symbols_sig = ",".join(str(s.get("symbol", "")) for s in stocks)
        cache_key = ("daily_brief", symbols_sig, SOURCE_LABEL, str(latest_qt or ""), self.llm.model)
        if not force_refresh:
            cached = self._ai_cache_get(cache_key)
            if cached is not None:
                cached["cached"] = True
                return cached

        sys_inst, user_prompt = build_daily_brief_prompt(
            stocks, daily_report, source_label=SOURCE_LABEL, latest_quote_time=latest_qt
        )
        raw_text = self.llm.generate_text(
            sys_inst,
            user_prompt,
            expect_json=True,
            temperature=0.1,
            max_output_tokens=1500,
        )
        parsed = self._parse_ai(
            raw_text,
            ("headline", "market_mood", "focus_points", "caution"),
        )
        result = {
            "model": self.llm.model,
            "cached": False,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "brief": parsed,
            "disclaimer": DISCLAIMER_TEXT,
        }
        self._ai_cache_set(cache_key, result)
        return result

    def ai_stock_qa(self, symbol: str, question: str) -> dict[str, Any]:
        """以選中個股真實量化數據為上下文，由 本機模型 回答新手提問（外部 HTTP 不鎖 DB）。"""
        clean_sym = (symbol or "").strip().upper()
        if not clean_sym:
            raise ValueError("請指定股票代碼")
        clean_q = (question or "").strip()
        if not clean_q:
            raise ValueError("請輸入想詢問的問題")
        if len(clean_q) > 400:
            raise ValueError("問題長度不可超過 400 字")
        self.llm.ensure_ready()

        stock, latest_qt = self._load_stock_context_for_ai(clean_sym)
        sys_inst, user_prompt = build_stock_qa_prompt(
            stock, clean_q, source_label=SOURCE_LABEL, latest_quote_time=latest_qt
        )
        answer = self.llm.generate_text(
            sys_inst,
            user_prompt,
            expect_json=False,
            temperature=0.1,
            max_output_tokens=1500,
        )
        return {
            "symbol": stock["symbol"],
            "name": stock["name"],
            "question": clean_q,
            "model": self.llm.model,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "answer": answer.replace("**", ""),  # 前端以純文字顯示
            "disclaimer": DISCLAIMER_TEXT,
        }


def _parse_account_id(raw: Any, *, default: int = 1) -> int:
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        raise ValueError("account_id 格式不正確")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("account_id 必須為正整數") from exc
    if val <= 0:
        raise ValueError("account_id 必須大於 0")
    return val


def _opt_float(body: dict[str, Any], key: str) -> float | None:
    raw = body.get(key)
    if raw in (None, ""):
        return None
    if isinstance(raw, bool):
        raise ValueError(f"{key} 必須是數字")
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"{key} 必須是有限數字")
    return value


def _parse_order_request(body: dict[str, Any]) -> tuple[broker.OrderTicket, int]:
    symbol = str(body.get("symbol") or "").strip().upper()
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise ValueError("股票代碼格式不正確（例如 2330.TW）")
    quantity = body.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int):
        raise ValueError("下單股數必須為整數")
    ticket = broker.OrderTicket(
        symbol=symbol,
        side=str(body.get("side") or "").upper(),
        quantity=quantity,
        price_type=str(body.get("price_type") or "MARKET").upper(),
        limit_price=_opt_float(body, "limit_price"),
        stop_loss_price=_opt_float(body, "stop_loss_price"),
        take_profit_price=_opt_float(body, "take_profit_price"),
        confirmed=body.get("confirmed_by_user") is True,
        mindset_tags=body.get("mindset_tags"),
        journal_note=str(body.get("journal_note") or ""),
    )
    if ticket.price_type == "MARKET":
        ticket.limit_price = None
    if ticket.side == "SELL":
        ticket.stop_loss_price = ticket.take_profit_price = None
    return ticket, _parse_account_id(body.get("account_id"))


# ---------------------------------------------------------------- HTTP

Route = tuple[str, re.Pattern[str], Callable[..., Any]]


def _build_routes(sv: AppService) -> list[Route]:
    """每個處理函式收到（網址參數..., query, body），回傳可 JSON 化的資料。"""

    def account_of(source: dict[str, Any]) -> int:
        return _parse_account_id(source.get("account_id"))

    def create_account(q: dict[str, str], b: dict[str, Any]) -> Any:
        acct = sv.with_account(
            broker.create_account, str(b.get("name") or ""), float(b.get("initial_cash", 1_000_000)),
            fee_discount=float(b.get("fee_discount", 0.28)), min_fee_lot=int(b.get("min_fee_lot", 20)),
            min_fee_odd=int(b.get("min_fee_odd", 1)),
        )
        return {"account": acct}

    def update_account(raw_id: str, q: dict[str, str], b: dict[str, Any]) -> Any:
        casts: dict[str, Callable[[Any], Any]] = {"name": str, "fee_discount": float, "min_fee_lot": int, "min_fee_odd": int}
        changes = {k: cast(b[k]) for k, cast in casts.items() if k in b}
        return {"account": sv.with_account(broker.update_account, int(raw_id), **changes)}

    def place(b: dict[str, Any], preview: bool) -> Any:
        ticket, account_id = _parse_order_request(b)
        return sv.submit_order(ticket, account_id, preview=preview).to_dict()

    def set_exits(symbol: str, q: dict[str, str], b: dict[str, Any]) -> Any:
        sv.with_account(broker.update_position_exits, account_of(b), symbol.upper(),
                        stop_loss_price=_opt_float(b, "stop_loss_price"), take_profit_price=_opt_float(b, "take_profit_price"))
        return {"ok": True}

    def journal(raw_id: str, q: dict[str, str], b: dict[str, Any]) -> Any:
        with sv._db() as conn:
            order = broker.update_order_journal(conn, int(raw_id), mindset_tags=b.get("mindset_tags"), journal_note=b.get("journal_note"))
        sv.bump_data_version()
        return {"order": order}

    def cancel(raw_id: str, q: dict[str, str], b: dict[str, Any]) -> Any:
        with sv._db() as conn:
            order = broker.cancel_order(conn, int(raw_id))
        sv.bump_data_version()
        return {"order": order}

    def update_schedule(name: str, q: dict[str, str], b: dict[str, Any]) -> Any:
        enabled = b.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise ValueError("enabled 必須為 true 或 false")
        sv.scheduler.update_schedule(name, cron_expr=b.get("cron_expr"), enabled=enabled)
        return sv.get_schedules()

    def class_sync(q: dict[str, str], b: dict[str, Any]) -> Any:
        started, state = sv.start_async_class_sync()
        return {"started": started, "sync_status": state}

    def remove_watch(symbol: str, q: dict[str, str], b: dict[str, Any]) -> Any:
        sv.remove_watchlist_symbol(symbol)
        return {"ok": True}

    def refresh(q: dict[str, str], b: dict[str, Any]) -> Any:
        status, count, error = sv.refresh_market(force=True)
        return {"status": status, "records": count, "error": error}

    def scenario(q: dict[str, str], b: dict[str, Any]) -> Any:
        change = _opt_float(b, "market_change_pct")
        if change is None or not -30 <= change <= 30:
            raise ValueError("大盤漲跌幅請介於 -30% 到 +30%")
        return sv.simulate_scenario(str(b.get("symbol") or "").upper(), change)

    table: list[tuple[str, str, Callable[..., Any]]] = [
        ("GET", "/api/health", lambda q, b: sv.get_health()),
        ("GET", "/api/overview", lambda q, b: sv.get_overview(account_id=account_of(q))),
        ("GET", "/api/live", lambda q, b: sv.get_live_state()),
        ("POST", "/api/live", lambda q, b: sv.update_live_config(
            enabled=b.get("enabled") if isinstance(b.get("enabled"), bool) else None,
            interval_sec=int(b["interval_sec"]) if "interval_sec" in b else None)),
        ("POST", "/api/refresh", refresh),
        ("GET", "/api/quote", lambda q, b: sv.get_quote(q.get("symbol", ""))),
        ("GET", "/api/stocks/search", lambda q, b: {"items": sv.search_stocks(q.get("q", ""))}),
        ("GET", "/api/stocks/([^/]+)/chart", lambda s, q, b: sv.get_stock_chart(s.upper())),
        ("POST", "/api/watchlist", lambda q, b: sv.add_watchlist_symbol(str(b.get("symbol") or ""))),
        ("DELETE", "/api/watchlist/([^/]+)", remove_watch),
        ("GET", "/api/accounts", lambda q, b: {"accounts": sv.with_account(broker.list_accounts, changed=False)}),
        ("POST", "/api/accounts", create_account),
        ("PUT", r"/api/accounts/(\d+)", update_account),
        ("POST", r"/api/accounts/(\d+)/reset", lambda i, q, b: {
            "account": sv.with_account(broker.reset_account, int(i), initial_cash=_opt_float(b, "initial_cash"))}),
        ("GET", "/api/performance", lambda q, b: sv.with_account(broker.get_performance, account_of(q), changed=False)),
        ("POST", "/api/dividends/sync", lambda q, b: sv.sync_dividends(account_id=account_of(b))),
        ("POST", "/api/orders/preview", lambda q, b: place(b, True)),
        ("POST", "/api/orders", lambda q, b: place(b, False)),
        ("POST", r"/api/orders/(\d+)/cancel", cancel),
        ("PUT", r"/api/orders/(\d+)/journal", journal),
        ("PUT", "/api/positions/([^/]+)", set_exits),
        ("GET", "/api/reality-check", lambda q, b: sv.get_reality_check()),
        ("POST", "/api/scenario", scenario),
        ("GET", "/api/schedules", lambda q, b: sv.get_schedules()),
        ("PUT", "/api/schedules/([^/]+)", update_schedule),
        ("POST", "/api/schedules/([^/]+)/run", lambda n, q, b: asdict(sv.scheduler.rerun_job(n))),
        ("GET", "/api/classes", lambda q, b: sv.get_classes(group=q.get("group", ""), q=q.get("q", ""))),
        ("GET", "/api/classes/sync-status", lambda q, b: sv.get_class_sync_status()),
        ("POST", "/api/classes/sync", class_sync),
        ("GET", "/api/classes/([^/]+)/quotes", lambda k, q, b: sv.get_category_quotes(
            k, q=q.get("q", ""), refresh=q.get("refresh") in ("1", "true"))),
        ("GET", "/api/ai/status", lambda q, b: sv.get_ai_status()),
        ("POST", "/api/ai/stock-analysis", lambda q, b: sv.ai_stock_analysis(
            str(b.get("symbol") or ""), force_refresh=b.get("force_refresh") is True)),
        ("POST", "/api/ai/daily-brief", lambda q, b: sv.ai_daily_brief(force_refresh=b.get("force_refresh") is True)),
        ("POST", "/api/ai/stock-qa", lambda q, b: sv.ai_stock_qa(str(b.get("symbol") or ""), str(b.get("question") or ""))),
    ]
    return [(method, re.compile(pattern), fn) for method, pattern, fn in table]


def create_server(
    db_path: str | Path = DEFAULT_DB_PATH, host: str = "127.0.0.1", port: int = 8000, *,
    start_scheduler: bool = False, start_live: bool = False, **service_kwargs: Any,
) -> ThreadingHTTPServer:
    service = AppService(db_path, **service_kwargs)
    routes = _build_routes(service)

    class AppHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def end_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            super().end_headers()

        def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, data: Any) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _is_local_request(self) -> bool:
            """只接受本機網址，並拒絕其他網站發來的請求（防 DNS rebinding 與跨站偽造下單）。"""
            allowed = {f"{h}:{self.server.server_address[1]}" for h in ("127.0.0.1", "localhost", host)}
            origin = self.headers.get("Origin")
            return self.headers.get("Host", "") in allowed and (origin is None or urlparse(origin).netloc in allowed)

        def _read_json(self, raw: bytes) -> dict[str, Any]:
            if not raw:
                return {}
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON 根節點必須為物件")
            return parsed

        def _dispatch(self) -> None:
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= 1_000_000:
                raise ValueError("請求內容長度無效")
            raw = self.rfile.read(length)  # 拒絕前也要讀完，否則 Windows 會重置連線、對方收不到錯誤訊息
            query = {k: v[0].strip() for k, v in parse_qs(url.query).items()}
            if not self._is_local_request():
                return self._send_json(HTTPStatus.FORBIDDEN, {"error": "只接受從本機網址開啟的請求"})
            if self.command == "GET":
                if url.path == "/favicon.ico":
                    self.send_response(HTTPStatus.NO_CONTENT)
                    return self.end_headers()
                if url.path in STATIC_FILES:
                    filename, ctype = STATIC_FILES[url.path]
                    return self._send(HTTPStatus.OK, (STATIC_DIR / filename).read_bytes(), ctype)
                if url.path == "/api/classes/export.csv":
                    data = service.export_classes_csv(category_key=query.get("category_key", ""), group=query.get("group", ""))
                    return self._send(HTTPStatus.OK, data, "text/csv; charset=utf-8",
                                      {"Content-Disposition": 'attachment; filename="tw_stock_classes.csv"'})
            for method, pattern, fn in routes:
                match = pattern.fullmatch(url.path) if method == self.command else None
                if match:
                    body = {} if method in ("GET", "DELETE") else self._read_json(raw)
                    return self._send_json(HTTPStatus.OK, fn(*(unquote(g) for g in match.groups()), query, body))
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "找不到指定路徑"})

        def _handle(self) -> None:
            try:
                self._dispatch()
            except ConnectionError:  # 瀏覽器中途關閉
                return
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc.args[0]) if exc.args else "找不到資料"})
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except LocalLLMUnavailableError as exc:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc), "configured": False})
            except (LocalLLMError, UpstreamError) as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            except Exception:  # noqa: BLE001 - 不把內部錯誤細節回給前端，但要留在主控台
                logger.exception("處理 %s %s 時發生錯誤", self.command, self.path)
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "伺服器內部錯誤，詳情請看主控台訊息"})

        do_GET = do_POST = do_PUT = do_DELETE = _handle  # noqa: N815

    # 先確認連接埠可用再啟動背景工作
    server = ThreadingHTTPServer((host, port), AppHandler)
    server.app_service = service  # type: ignore[attr-defined]
    if start_scheduler:
        service.scheduler.start_builtin_loop()
    if start_live:
        service.start_live_updater()
    return server


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    server = create_server(port=port, start_scheduler=True, start_live=True)
    print(f"股伴 StockMate 已啟動：http://127.0.0.1:{port}（按 Ctrl+C 結束）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.app_service.stop_live_updater()  # type: ignore[attr-defined]
        server.app_service.scheduler.stop_builtin_loop()  # type: ignore[attr-defined]
        server.server_close()


if __name__ == "__main__":
    main()
