"""自動排程，以及給畫面的資料。

三條執行緒互不等待：即時報價與提醒、每天的分析、其他較慢的工作（警示、財報、AI、每週檢驗）。
每一步都用「交易日」記在 jobs 表：做過的不重做，中途關機下次從沒做完的地方接著做。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as Slow
from dataclasses import replace
from datetime import date, datetime, time as clock, timedelta
from pathlib import Path
from typing import Any, Iterable

from stockmate import answers, coach, engine, llm, sources
from stockmate.coach import when
from stockmate.forecast import FEATURES, HORIZONS, INDEX_DROPS, after_drops, confidence, estimate, past_moves, realised
from stockmate.market import INDEX, SYMBOL, TAIPEI, is_etf, is_trading_day, last_settled_day, next_trading_day, round_down_to_tick, session
from stockmate.notify import notify
from stockmate.plan import QUESTIONS, make_plan
from stockmate.practice import Practice, reference_price
from stockmate.rules import ENTER, FINDS, WAIT, Series, money
from stockmate.store import Store
from stockmate.study import aftermath

log = logging.getLogger("stockmate")
PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
UPDATED = 3  # 結束代碼：程式改版，請 __main__ 重開
TOP = 200
FOLLOW = (5, 20)  # 自動找到的事，幾個交易日後回頭看
BACKUPS = 7
RETRY = 1800  # 資料還沒公布時，隔多久再問一次
PUBLISHED = {"valuation": (16, 30), "chips": (18, 0), "margin": (20, 30)}  # 當天的檔案幾點起才有
STEPS = {"prices": "抓下整個股市的收盤行情", "close": "分析成交最多的股票", "valuation": "抓每家公司的本益比", "chips": "抓外資和基金的買賣", "margin": "抓借錢買股票的張數",
         "night": "加上這些資料，全部再算一次", "decide": "示範帳戶自己決定下一天要不要買賣", "digest": "電腦裡的 AI 寫好收盤重點"}  # 給人看的說法；名稱和 jobs 表一樣
CHIP_DAYS = 25  # 法人與融資要最近 21 個交易日才算得出一個月的變化
FINMIND_HOURLY = 250  # 官方上限 300，留一點餘裕，超過會被封鎖
COMMON = re.compile(r"[1-9]\d{3}\.(TW|TWO)")  # 普通股，不含 ETF 與存託憑證


def now() -> datetime:
    """全程式唯一的「現在」，測試與演練換掉它就能調整時間。"""
    return datetime.now(TAIPEI)


def at(day: str | date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(date.fromisoformat(str(day)), clock(hour, minute), TAIPEI)


def read_study(path: Path) -> dict[str, Any] | None:
    """檢驗結果壞掉、不完整，或是舊程式訓練的，都當作沒有。"""
    try:
        s = json.loads(path.read_text(encoding="utf-8"))
        ok = all(len(s["model"][str(h)][k]) == len(FEATURES) for h in HORIZONS for k in ("mean", "sd", "coef"))
        ok = ok and all(s["forecast_test"][str(h)]["etf"]["mae_pct"] >= 0 for h in HORIZONS) and s["replay"]["etf"] and "passed" in s["rules"] and s["etf"]["worst_drop_pct"]
        return s if ok and date.fromisoformat(s["to"]) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_study(path: Path) -> dict[str, Any]:
    """隨程式附的檢驗結果，或每週自動重做的那份，取較新的。"""
    shipped, local = read_study(PACKAGE / "study.json"), read_study(path)
    if shipped is None:
        raise RuntimeError("stockmate/study.json 壞掉了，請重新下載程式")
    if not local or local["to"] <= shipped["to"]:
        return shipped
    local["rules"]["passed"] = shipped["rules"]["passed"]  # 買賣規則只檢驗一次；每週重看同一段資料，總有一天會碰巧通過
    return local


def newer(old: sources.Quote | None, new: sources.Quote) -> sources.Quote | None:
    """證交所有好幾台伺服器，忙的時候會回比剛才更舊的報價（回傳 None），或漏掉最後成交價（沿用同一天的）。"""
    if old and new.time < old.time and (old.price or new.day < old.day):  # 同一天還沒有價格時，第一筆成交一定要收
        return None
    return replace(new, price=old.price) if old and old.day == new.day and new.price is None else new


def error_ratio(study: dict[str, Any]) -> float:
    """漲跌模型的平均差距，和「一律猜 0%」相比；用比例才不會因為新加入的那週震盪大就變差。"""
    tests = study["forecast_test"].values()
    return sum(t["mae_pct"] / t["zero_mae_pct"] for t in tests) / len(tests)


def code_files() -> dict[str, float]:
    return {p.name: p.stat().st_mtime for p in PACKAGE.glob("*.py")}


def run_python(*args: str, timeout: float) -> None:
    subprocess.run([sys.executable, "-X", "utf8", *args], cwd=ROOT, check=True, capture_output=True, timeout=timeout,
                   stdin=subprocess.DEVNULL,  # 沿用 __main__ 的管線會卡住
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def check_symbol(symbol: Any) -> str:
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
        raise ValueError("找不到這檔股票。請用「看股票」頁的搜尋再找一次。")
    return symbol


def kind_of(symbol: str) -> str:
    return "index" if symbol == INDEX else "etf" if is_etf(symbol) else "stock"


class Service:
    def __init__(self, store: Store, supervised: bool = False) -> None:
        self.store = store
        self._open = sqlite3.connect(store.path, check_same_thread=False)  # 一直開著，其他短連線關閉時才不會每次都整理整個檔案
        self._open.execute("SELECT 1 FROM synced").fetchone()
        self.supervised = supervised  # 有 __main__ 看著，才可以為了改版而結束自己
        self.code = code_files()
        self.data = store.path.parent
        self.study = load_study(self.data / "study.json")
        self.practice = Practice(store, self._stop_for, self._review, self._active_day, self._effective)
        self.quotes: dict[str, sources.Quote] = {}
        self.live_breadth: dict[str, Any] | None = None
        self.errors: dict[str, str] = {}
        self.work: dict[str, str] = {}  # 執行緒名稱 → 現在自動在做什麼
        self.digest_error: str | None = None
        self.answering: set[Any] = set()  # 正在回答的 AI 請求
        self.viewed: deque[str] = deque(maxlen=5)
        self.wake = threading.Event()
        self.holidays = {r["day"]: r["name"] for r in store.rows("SELECT * FROM holidays")}
        self.names = {r["symbol"]: r for r in store.rows("SELECT * FROM companies")}
        self.rows = {r["symbol"]: json.loads(r["data"]) | {"day": r["day"], "stage": r["stage"]} for r in store.rows("SELECT * FROM analyses")}
        self.follow = self._follow()
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._tried: dict[str, float] = {}
        self._no_trade: set[tuple[str, str]] = set()  # （代號, 日期）：那天確定沒有交易
        self._finmind: deque[float] = deque()
        self._finmind_pause = 0.0
        self._loader = ThreadPoolExecutor(1, "finmind")

    # ------------------------------------------------------------ 排程

    def run_forever(self) -> None:
        self._run(("休市日", self._update_holidays))  # 第一次打開時要先知道休市日，才不會去等一個沒開盤的日子
        for name, steps in (("daily", self._daily), ("other", self._other)):
            threading.Thread(target=self._loop, args=(name, steps), daemon=True).start()
        while True:
            self.wake.clear()
            self._run(("休市日", self._update_holidays))
            self._run(("即時報價", self._update_quotes), wait=0)
            self.wake.wait(20)

    def _loop(self, name: str, steps: Any) -> None:
        while True:
            steps()
            self.work.pop(name, None)
            self.wake.wait(20)
            time.sleep(1)

    def _daily(self) -> None:
        self._run(("自選股的股價", self._update_own), ("收盤行情", self._market_prices), ("練習帳戶", self._settle), ("漲跌分析", self._close),
                  ("法人與融資", self._market_files), ("晚上的分析", self._night), ("新模型的分析", self._remodel), ("示範帳戶", self._decide), ("變化通知", self._notify_changes))

    def _other(self) -> None:
        self._run(("紀錄備份", self._backup), ("舊版的資料", self._retry_import), ("公司名單", self._update_companies), ("注意股票名單", self._update_warnings), ("除權息日期", self._update_exdates), ("月營收", self._update_revenue),
                  ("漲跌家數", self._update_breadth), ("公司獲利", self._update_fundamentals), ("AI 重點", self._write_digest), ("每週檢驗", self._weekly_study), ("新版程式", self._apply_new_code))

    def _run(self, *steps: tuple[str, Any], wait: float = 300) -> None:
        """一步失敗不影響別步。失敗的說明會留在畫面上，直到那一步真的成功（回傳 False 是這次沒做，不算成功）。"""
        for label, step in steps:
            if label in self.errors and time.monotonic() - self._tried.get(f"failed {label}", -1e9) < wait:
                continue
            try:
                if step() is not False:
                    self.errors.pop(label, None)
            except Exception as e:  # 背景執行緒不能因為單一來源失敗就停掉
                log.warning("%s：%s", label, e, exc_info=not isinstance(e, (OSError, ValueError, RuntimeError)))
                self.errors[label] = f"{label}更新失敗，股伴會自動再試。畫面上先用上次的資料。"
                self._tried[f"failed {label}"] = time.monotonic()

    def _due(self, key: str, seconds: float) -> bool:
        if time.monotonic() - self._tried.get(key, -1e9) < seconds:
            return False
        self._tried[key] = time.monotonic()
        return True

    def _stale(self, key: str, hours: float) -> bool:
        """上次成功是不是太久以前；記在資料庫，重開程式不會重抓。"""
        rows = self.store.rows("SELECT at FROM synced WHERE key = ?", (key,))
        return not rows or now() - datetime.fromisoformat(rows[0]["at"]) >= timedelta(hours=hours)

    def _mark(self, key: str) -> None:
        self.store.save_rows("synced", [(key, now().isoformat(timespec="seconds"))])

    def done(self, name: str, day: str) -> bool:
        return bool(self.store.rows("SELECT 1 FROM jobs WHERE name = ? AND day = ?", (name, day)))

    def _finish(self, name: str, day: str, note: str = "") -> None:
        self.store.save_rows("jobs", [(name, day, now().isoformat(timespec="seconds"), note)])
        log.info("%s %s 完成 %s", day, name, note)

    def settled(self) -> str:
        """最近一個已經收盤、日線完整的交易日。"""
        return last_settled_day(now(), self.holidays).isoformat()

    def _next_day(self, day: str) -> str:
        return next_trading_day(date.fromisoformat(day), self.holidays).isoformat()

    def _effective(self, day: str) -> str:
        """除權息日遇到颱風或休市時，順延到下一個交易日才生效。"""
        return day if is_trading_day(date.fromisoformat(day), self.holidays) else self._next_day(day)

    def _active_day(self) -> str:
        """除權息與帳本已生效的交易日：今天已開盤就用今天，開盤前或休市用上一個收盤日。"""
        moment = now()
        return moment.date().isoformat() if is_trading_day(moment.date(), self.holidays) and moment.time() >= clock(9) else self.settled()

    def _days(self, until: str, n: int) -> list[str]:
        """最近 n 個真的有開盤的日子（以大盤日線為準，颱風假不會混進來），舊到新。"""
        return [r["day"] for r in self.store.rows("SELECT day FROM bars WHERE symbol = ? AND day <= ? ORDER BY day DESC LIMIT ?", (INDEX, until, n))][::-1]

    # ------------------------------------------------------------ 即時報價與提醒

    def _retry_import(self) -> bool | None:
        """第一次開啟時舊版還開著、讀不到舊資料庫，就每分鐘再試一次。"""
        if self.store.import_pending:
            if not self._due("import", 60):
                return False
            self.store.import_pending = Store(self.store.path, self.data / "market.db").import_pending
        return None

    def _update_holidays(self) -> bool | None:
        today = now().date()
        missing = [y for y in sorted({today.year, (today + timedelta(days=14)).year}) if self._stale(f"holidays {y}", 24 * 400)]
        if not missing:
            return None
        for year in missing:
            days = sources.fetch_holidays(year)
            self.store.save_rows("holidays", days.items())
            self.holidays = self.holidays | days
            self._mark(f"holidays {year}")
        return None

    def own(self) -> list[str]:
        """每天一定要分析的：大盤、兩檔 ETF、自選股、真的買了的、練習帳戶裡的。"""
        return list(dict.fromkeys([INDEX, engine.ETF, "006208.TW", *(w["symbol"] for w in self.watchlist()), *self._held(), *self.practice.symbols()]))

    def _held(self) -> list[str]:
        return [r["symbol"] for r in self.store.rows("SELECT symbol FROM holdings")]

    def _merge(self, fetched: dict[str, sources.Quote]) -> None:
        """報價要先抓完再合併：抓的時候別的執行緒可能也更新了，不能用抓之前的舊內容蓋掉。"""
        self.quotes = self.quotes | {s: q for s, new in fetched.items() if (q := newer(self.quotes.get(s), new))}

    def _old_quote(self, symbol: str) -> bool:
        """要不要重抓：沒有報價、開盤中超過一分鐘，或收盤後還停在收盤前的價錢。"""
        if not (q := self.quotes.get(symbol)):
            return True
        moment, at = now(), datetime.fromisoformat(q.time)
        close = moment.replace(hour=13, minute=30, second=0, microsecond=0)
        old = moment - at > timedelta(minutes=1) if self.session()["state"] == "open" else is_trading_day(moment.date(), self.holidays) and at < close <= moment
        return old and self._due(f"again {symbol}", 60)

    def _update_quotes(self) -> bool | None:
        wanted = list(dict.fromkeys([*self.own(), "2330.TW", *self.viewed]))
        new = [s for s in wanted if s not in self.quotes and self._due(f"quote {s}", 300)]
        if self.session()["state"] != "open" and not new and not self._due("quotes", 300):
            return False
        self._merge(sources.fetch_quotes(wanted))
        self._note_closed_days()
        self._check_stops()
        before = last_settled_day(now().replace(hour=9, minute=0), self.holidays).isoformat()  # 今天以前最近的交易日
        if (self.store.rows("SELECT MAX(day) AS day FROM equity")[0]["day"] or "") >= before:  # 前幾天的單還沒補做時先等，不能拿今天的價錢成交
            self.practice.fill_live(self.quotes, now())
        return None

    def _note_closed_days(self) -> None:
        """大盤報價的日期比應該有的舊，就是臨時休市（例如颱風假），年度休市表不會有。"""
        index = self.quotes.get(INDEX)
        if not index:
            return
        moment = now()
        day = moment.date() if is_trading_day(moment.date(), self.holidays) and moment.hour >= 10 else last_settled_day(moment, self.holidays)
        wrong = {d for d, name in self.holidays.items() if name == "臨時休市" and d == index.day}
        closed = {}
        while day.isoformat() > index.day and len(closed) < 5:
            if is_trading_day(day, self.holidays):
                closed[day.isoformat()] = "臨時休市"
            day -= timedelta(days=1)
        if closed or wrong:
            with self.store.db() as c:
                c.executemany("DELETE FROM holidays WHERE day = ?", [(d,) for d in wrong])
                c.executemany("INSERT OR IGNORE INTO holidays VALUES (?, ?)", closed.items())
            self.holidays = {d: n for d, n in (self.holidays | closed).items() if d not in wrong}

    def _check_stops(self) -> None:
        for symbol, held in self.holdings().items():
            name = self.name_of(symbol)
            if held["rights"]:
                self._alert_once(f"rights {symbol} {held['rights_day']}", f"{name}除權，請重新記買進價", held["rights"])
            q = self.quotes.get(symbol)
            if held["stop"] and q and q.price and q.day == now().date().isoformat() and q.price <= held["stop"]:
                self._alert_once(f"stop {symbol} {q.day}", f"{name}跌到停損價",
                                 f"現在 {money(q.price)} 元，停損價 {money(held['stop'])} 元（買進價 {money(held['price'])} 元）。照原本的計畫，這時該考慮賣出。")

    def _alert_once(self, key: str, title: str, text: str) -> None:
        with self.store.db() as c:
            is_new = c.execute("INSERT OR IGNORE INTO alerts VALUES (?)", (key,)).rowcount
        if is_new:
            notify(title, text)

    def _update_breadth(self) -> bool | None:
        """盤中整個股市的漲跌家數，和收盤後的官方數字算同一批公司。"""
        if self.session()["state"] != "open" or now().time() < clock(9, 5) or not self._due("breadth", 300):
            return False
        symbols = [s for s, c in self.names.items() if c["industry"] != "ETF" and s != INDEX]
        b = sources.fetch_breadth(symbols) if symbols else None
        if b and b["at"][:10] == now().date().isoformat():
            self.live_breadth = {"day": b["at"][:10], "at": b["at"], "live": True, "up": b["up"], "down": b["down"], "flat": b["flat"], "limit_up": None, "limit_down": None}
        return None

    # ------------------------------------------------------------ 日線

    def _last_bar(self, symbol: str) -> str | None:
        return self.store.rows("SELECT MAX(day) AS day FROM bars WHERE symbol = ?", (symbol,))[0]["day"]

    def _official(self, symbol: str, day: str) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT * FROM daily WHERE symbol = ? AND day = ?", (symbol, day))
        return rows[0] if rows else None

    def _load_prices(self, day: str) -> bool:
        """整個市場一天的官方收盤行情；還沒公布時是 False。"""
        with self._locks["prices"]:
            if self.done("prices", day):
                return True
            if not self._due(f"prices {day}", 300):
                return False
            rows, breadth, sectors = sources.fetch_market_prices(day)
            if not rows:
                return False
            self.store.save_rows("daily", [(r[0], day, *r[1:]) for r in rows])
            self.store.save_rows("breadth", [(day, m, b["up"], b["down"], b["flat"], b["limit_up"], b["limit_down"]) for m, b in breadth.items()])
            self.store.save_rows("sector_index", [(day, *s) for s in sectors])
            with self.store.db() as c:
                c.execute("DELETE FROM daily WHERE day NOT IN (SELECT DISTINCT day FROM daily ORDER BY day DESC LIMIT 40)")
            self._finish("prices", day, f"{len(rows)} 檔")
            return True

    def _sync(self, symbol: str, day: str, years: int = 2) -> None:
        """把日線補到 day。平常直接接上官方收盤行情；遇到除權息、分割或缺好幾天，才向 Yahoo 重抓整段歷史。"""
        with self._locks[symbol]:
            last = self._last_bar(symbol)
            full = years > 2 and self._stale(f"long {symbol}", 24 * 3650)  # 使用者看的股票要 10 年，掃描的兩年就夠
            if last and not full and (last >= day or self._append(symbol, last, day)):
                return
            if last and not self._due(f"history {symbol} {full}", RETRY):
                return
            years = 10 if full or not self._stale(f"long {symbol}", 24 * 3650) else years
            try:
                history = sources.fetch_history(symbol, years)
                bars = [b for b in history.bars if b[0] <= day]  # 盤中那根還沒走完，不拿來判斷
                if not bars:
                    raise ValueError(f"查不到 {symbol} 的股價")
            except (OSError, ValueError, RuntimeError) as e:
                if last:
                    log.warning("%s 的股價沒有更新，先用到 %s：%s", symbol, last, e)
                    return
                if isinstance(e, ValueError):
                    raise ValueError("找不到這檔股票。請用「看股票」頁的搜尋再找一次。") from e
                raise
            dividends = self._exdate_cash(symbol, bars, history)
            self.store.save_history(symbol, sources.History(self._fill_gaps(symbol, bars, history.splits, day), dividends, history.splits), now().isoformat(timespec="seconds"))
            if years > 2:
                self._mark(f"long {symbol}")

    def _append(self, symbol: str, last: str, day: str) -> bool:
        """只缺今天，而且官方的漲跌和昨天的收盤價對得上（沒有除權息或分割）時，直接接上。"""
        if self._next_day(last) != day:
            return False
        if symbol == INDEX:
            bar = self._index_bar(day)
        else:
            r = self._official(symbol, day)
            if not r or r["change_pct"] is None or self.store.rows("SELECT 1 FROM exdates WHERE symbol = ? AND day > ? AND day <= ?", (symbol, last, day)):
                return False
            before = self.store.rows("SELECT close FROM bars WHERE symbol = ? AND day = ?", (symbol, last))[0]["close"]
            if abs(r["close"] / (1 + r["change_pct"] / 100) / before - 1) > 0.0005:
                return False
            bar = (day, r["open"], r["high"], r["low"], r["close"], r["volume"])
        if bar:
            self.store.save_rows("bars", [(symbol, *bar)])
        return bar is not None

    def _index_bar(self, day: str) -> tuple | None:
        q = self.quotes.get(INDEX)
        return (day, q.open, q.high, q.low, q.price, 0) if q and q.day == day and now() >= at(day, 14, 5) and None not in (q.open, q.high, q.low, q.price) else None

    def _fill_gaps(self, symbol: str, bars: list[sources.Bar], splits: dict[str, float], day: str) -> list[sources.Bar]:
        """Yahoo 有時漏掉最近的交易日，用官方收盤行情補；已經有官方數字的日子也以官方為準。"""
        have = {b[0]: b for b in bars}
        recent = [d.isoformat() for n in range(10) if is_trading_day(d := date.fromisoformat(day) - timedelta(days=n), self.holidays) and d.isoformat() > bars[0][0]]
        missing = [d for d in recent if d not in have]
        try:
            if symbol == INDEX:
                for month in {d[:7] for d in missing}:
                    have |= {b[0]: b for b in sources.fetch_official_month(INDEX, month) if b[0] in missing}
            else:
                for d in missing:
                    self._load_prices(d)
        except (OSError, RuntimeError) as e:
            log.warning("%s 缺少 %s，官方資料也抓不到：%s", symbol, "、".join(missing), e)
        if symbol == INDEX:
            if day not in have and (bar := self._index_bar(day)):
                have[day] = bar
            return [have[d] for d in sorted(have)]
        for d in recent:
            if r := self._official(symbol, d):
                ratio = math.prod(v for s, v in splits.items() if s > d)
                have[d] = (d, *(round(r[k] / ratio, 4) for k in ("open", "high", "low", "close")), round(r["volume"] * ratio))
        return [have[d] for d in sorted(have)]

    def _exdate_cash(self, symbol: str, bars: list[sources.Bar], history: sources.History) -> dict[str, float]:
        """除息當天 Yahoo 可能還沒登記股利，用交易所的預告補，漲跌才不會算錯。"""
        out = dict(history.dividends)
        for r in self.store.rows("SELECT * FROM exdates WHERE symbol = ? AND day > ? AND day <= ? AND cash > 0 AND COALESCE(stock_rate, 0) = 0", (symbol, bars[0][0], bars[-1][0])):
            if not any(abs((date.fromisoformat(d) - date.fromisoformat(r["day"])).days) <= 3 for d in out):
                out[r["day"]] = r["cash"]
        return out

    def _sync_many(self, symbols: list[str], day: str) -> None:
        count = iter(range(1, len(symbols) + 1))

        def one(symbol: str) -> None:
            try:
                self._sync(symbol, day)
            except (OSError, ValueError, RuntimeError) as e:
                log.warning("%s 的股價抓不到：%s", symbol, e)
            self.work["daily"] = f"正在抓 {len(symbols)} 檔股票的股價，已完成 {next(count)} 檔"

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, symbols))

    # ------------------------------------------------------------ 分析

    def series(self, symbol: str) -> Series:
        return Series(self.store.inputs(symbol))

    def analyse(self, s: Series) -> dict[str, Any]:
        """一檔股票的全部分析。ETF 和指數沒有「能不能買」的判斷：規則只檢驗過單一公司的股票。"""
        i, single = len(s.days) - 1, kind_of(s.symbol) == "stock"
        verdict = s.verdict(i) if single else None
        model, before = self.study["model"], estimate(s, self.study["model"], i - 1) if i else []
        return {"close": s.close[i], "pct": round((s.total[i] / s.total[i - 1] - 1) * 100, 2) if i else None, "past": past_moves(s), "forecast": estimate(s, model),
                "verdict": verdict, "checks": s.checks(i) if single else [], "finds": s.finds(i) if single else {}, "turnover": s.turnover[i],
                "before": {"verdict": s.verdict(i - 1) if single and i else None, "est20": next((e["est_pct"] for e in before if e["days"] == 20), None)},
                "stop": s.stop_price(i) if single and i else None, "stop_pct": round((s.stop_price(i) / s.close[i] - 1) * 100, 1) if single and i else None,
                "max_position_pct": s.max_position_pct(i) if single and i else None}

    def _analyse_many(self, symbols: Iterable[str], day: str, stage: str) -> list[str]:
        """算完全部才一次存檔，中途當機不會留下一半新、一半舊的結果。回傳有 day 當天資料的股票。"""
        symbols, rows, checked = list(symbols), {}, []
        for n, symbol in enumerate(symbols, 1):
            s = self.series(symbol)
            if len(s.days) > 1:
                rows[symbol] = self.analyse(s) | {"day": s.days[-1], "stage": stage}
                checked += self._answers(s)
            self.work["daily"] = f"正在分析 {len(symbols)} 檔股票，已完成 {n} 檔"
            time.sleep(0)  # 讓畫面的請求先走
        fixed = now() >= at(self._next_day(day), 9)  # 下一次開盤以後才算出來的不能當成事前的估計
        with self.store.db() as c:
            c.executemany("INSERT OR REPLACE INTO analyses VALUES (?, ?, ?, ?)",
                          [(s, r["day"], stage, json.dumps({k: v for k, v in r.items() if k not in ("day", "stage")}, ensure_ascii=False)) for s, r in rows.items()])
            if not fixed:  # 舊版帶進來的紀錄（est_pct 是空的）不蓋掉
                c.executemany("""INSERT INTO forecasts (symbol, day, days, close, est_pct, up_pct, low, high) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                 ON CONFLICT (symbol, day, days) DO UPDATE SET close = excluded.close, est_pct = excluded.est_pct, up_pct = excluded.up_pct,
                                 low = excluded.low, high = excluded.high WHERE est_pct IS NOT NULL AND due IS NULL""",
                              [(s, day, e["days"], r["close"], e["est_pct"], e["up_pct"], e["low"], e["high"]) for s, r in rows.items() if r["day"] == day for e in r["forecast"]])
                c.executemany("DELETE FROM found WHERE day = ? AND symbol = ?", [(day, s) for s, r in rows.items() if r["day"] == day])  # 晚上多了法人資料，整檔重記
                c.executemany("INSERT INTO found VALUES (?, ?, ?)", [(day, s, key) for s, r in rows.items() if r["day"] == day for key in r["finds"]])
            c.executemany("UPDATE forecasts SET due = ?, actual = ? WHERE symbol = ? AND day = ? AND days = ?", checked)
        self.rows = self.rows | rows
        return [s for s, r in rows.items() if r["day"] == day]

    def _answers(self, s: Series) -> list[tuple]:
        """到期的估計對答案。actual 存成含股利的價格，才能直接和當時的範圍比。"""
        out, index = [], {d: i for i, d in enumerate(s.days)}
        for f in self.store.rows("SELECT * FROM forecasts WHERE symbol = ? AND due IS NULL", (s.symbol,)):
            if (pct := realised(s, f["day"], f["days"])) is not None:
                out.append((s.days[index[f["day"]] + f["days"]], round(f["close"] * (1 + pct / 100), 4), s.symbol, f["day"], f["days"]))
        return out

    def record(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        """實際使用以來的成績；舊版帶進來的紀錄用的是別的算法，不混在一起算。"""
        rows = {r["days"]: r for r in self.store.rows(
            f"""SELECT days, COUNT(*) AS made, COUNT(due) AS checked, AVG(CASE WHEN due IS NOT NULL THEN (actual > close) = (est_pct > 0) END) * 100 AS direction_pct,
                AVG(CASE WHEN due IS NOT NULL THEN actual BETWEEN low AND high END) * 100 AS hit_pct FROM forecasts WHERE est_pct IS NOT NULL {'AND symbol = ?' if symbol else ''} GROUP BY days""",
            (symbol,) if symbol else ())}
        rounded = lambda v: None if v is None else round(v, 1)
        return {str(h): {"made": r["made"], "checked": r["checked"], "direction_pct": rounded(r["direction_pct"]), "hit_pct": rounded(r["hit_pct"])}
                if (r := rows.get(h)) else {"made": 0, "checked": 0, "direction_pct": None, "hit_pct": None} for h in HORIZONS}

    # ------------------------------------------------------------ 每天的步驟

    def _behind(self, symbol: str, day: str) -> bool:
        return (symbol not in self.rows or self.rows[symbol]["day"] < day) and (symbol, day) not in self._no_trade

    def _update_own(self) -> bool | None:
        """14:05 起，自己的股票先算，不用等整個市場的檔案。"""
        day = self.settled()
        if not (behind := [s for s in self.own() if self._behind(s, day)]):
            return None
        todo = [s for s in behind if self._due(f"own {s} {day}", RETRY / 6)]
        if not todo:
            return False
        self._sync_many([INDEX] if INDEX in todo else [], day)
        self._sync_many([s for s in todo if s != INDEX], day)
        self._analyse_many([s for s in todo if self._last_bar(s)], day, "night" if self.done("night", day) else "close")
        if self.done("prices", day):
            self._no_trade |= {(s, day) for s in todo if s != INDEX and s in self.rows and not self._official(s, day)}
        if late := [self.name_of(s) for s in self.own() if self._behind(s, day)]:
            raise RuntimeError(f"還沒有 {day} 的股價：{'、'.join(late)}")
        return None

    def _market_prices(self) -> bool | None:
        return None if self._load_prices(self.settled()) else False

    def _settle(self) -> bool | None:
        """假錢帳戶一個交易日一個交易日補上：先補做前一天的決定，再成交、記下總資產。"""
        day, last = self.settled(), self.store.rows("SELECT MAX(day) AS day FROM equity")[0]["day"]
        if last is None:
            self.store.save_rows("equity", [(a, day, engine.START_CASH, engine.START_CASH) for a in ("me", "demo", "etf")])
            return None
        if last >= day:
            return None
        if any(self._behind(s, day) for s in {INDEX, engine.ETF, *self.practice.symbols()}) or not self.done("prices", day) and now() < at(day, 17):
            return False
        for d in [d for d in self._days(day, 400) if d > last]:
            if not self.done("decide", last):
                self._decide_day(last, d)
            self.practice.close_day(d)
            last = d
        return None

    def _top(self, day: str) -> list[str]:
        rows = self.store.rows("SELECT symbol FROM daily WHERE day = (SELECT MAX(day) FROM daily WHERE day <= ?) ORDER BY turnover DESC LIMIT 1000", (day,))
        return [r["symbol"] for r in rows if COMMON.fullmatch(r["symbol"])][:TOP]

    def _close(self) -> bool | None:
        """收盤分析：成交最多的 200 檔全部重算，並替到期的估計對答案。"""
        day = self.settled()
        if self.done("close", day):
            return None
        if self._behind(INDEX, day) or not self.done("prices", day):  # 大盤或收盤行情晚到時先等，免得看起來像整個股市在跌
            return False
        own = set(self.own())
        others = [s for s in self._top(day) if s not in own]
        since = (date.fromisoformat(day) - timedelta(days=130)).isoformat()
        waiting = {r["symbol"] for r in self.store.rows("SELECT DISTINCT symbol FROM forecasts WHERE due IS NULL AND day >= ? AND day < ?", (since, day))} - own - set(others)
        self._sync_many([*others, *sorted(waiting)], day)
        fresh = self._analyse_many(others, day, "close")
        answers = [a for s in sorted(waiting) for a in self._answers(self.series(s))]  # 掉出前 200 名的也要對答案，成績才不會挑過
        with self.store.db() as c:
            c.executemany("UPDATE forecasts SET due = ?, actual = ? WHERE symbol = ? AND day = ? AND days = ?", answers)
        if len(fresh) < len(others) * 0.8:
            raise RuntimeError(f"{len(others)} 檔只查到 {len(fresh)} 檔")
        with self.store.db() as c:
            c.execute(f"DELETE FROM analyses WHERE day < ? AND symbol NOT IN ({','.join('?' * len(own))})", (day, *own))
        self.rows = {s: r for s, r in self.rows.items() if r["day"] >= day or s in own}
        self._finish("close", day, f"{len(fresh)} 檔")
        self.follow = self._follow()
        return None

    def _missing_files(self, day: str) -> list[tuple[str, str]]:
        """還沒抓的法人、融資、本益比檔案，新的先抓。"""
        have = {(r["name"], r["day"]) for r in self.store.rows("SELECT name, day FROM jobs WHERE name IN ('chips', 'margin', 'valuation')")}
        days = self._days(day, CHIP_DAYS)[::-1]
        wanted = [("valuation", d) for d in days[:2]] + [(k, d) for d in days for k in ("chips", "margin")]  # 本益比只看最新一天
        return [w for w in wanted if w not in have]

    def _market_files(self) -> bool | None:
        day = self.settled()
        if self._behind(INDEX, day):
            return False
        missing = self._missing_files(day)
        todo = [(k, d) for k, d in missing if (d != day or now() >= at(day, *PUBLISHED[k])) and self._due(f"{k} {d}", RETRY)]
        fetch = {"chips": sources.fetch_market_chips, "margin": sources.fetch_market_margin, "valuation": sources.fetch_market_valuation}
        for n, (kind, d) in enumerate(todo, 1):
            if len(todo) > 3:
                self.work["daily"] = f"正在補最近 {CHIP_DAYS} 個交易日的法人與融資資料，已完成 {n - 1}/{len(todo)}"
            if rows := fetch[kind](d):
                if kind == "margin" and self.store.rows("SELECT 1 FROM jobs WHERE name = 'chips' AND day = ? AND at < ?", (d, at(d, 20, 15).isoformat())):
                    self.store.save_rows("chips", [(r[0], d, *r[1:]) for r in fetch["chips"](d)])  # 晚上 8 點會補上鉅額交易，要再抓一次
                self.store.save_rows(kind, [(r[0], d, *r[1:]) for r in rows])
                self._finish(kind, d, f"{len(rows)} 檔")
        if todo and not self._missing_files(day):
            old = (date.fromisoformat(day) - timedelta(days=60)).isoformat()
            with self.store.db() as c:  # 整個市場一天 6 千多筆，只留算得到的；查過的股票保留本益比歷史
                c.execute("DELETE FROM chips WHERE day < ?", (old,))
                c.execute("DELETE FROM margin WHERE day < ?", (old,))
                c.execute("DELETE FROM valuation WHERE day < ? AND symbol NOT IN (SELECT substr(key, 14) FROM synced WHERE key LIKE 'fundamentals %')", (old,))
        return None if todo or not missing else False

    def _night(self) -> bool | None:
        """法人與融資公布後，同一天的分析再算一次。"""
        day = self.settled()
        if self.done("night", day):
            return None
        missing = {d for k, d in self._missing_files(day) if k != "valuation"}
        if not self.done("close", day) or day in missing or len(missing) > 5:  # 以前缺幾天不影響計算，不能讓它一直擋著
            return False
        fresh = self._analyse_many([s for s, r in self.rows.items() if r["day"] == day], day, "night")
        self._finish("night", day, f"{len(fresh)} 檔")
        self.follow = self._follow()
        return None

    def _remodel(self) -> bool | None:
        """每週檢驗或程式改版換了模型或門檻：存著的分析重算，「今天」和「看股票」的估計才會一樣。"""
        mark, day = hashlib.md5(json.dumps([self.study["model"], FINDS]).encode()).hexdigest(), self.settled()
        if self.setting("model") == mark:
            return None
        if not self.done("close", day):
            return False
        self._analyse_many(list(self.rows), day, "night" if self.done("night", day) else "close")
        self.follow = self._follow()
        self.save_setting("model", mark)
        return None

    def _evening(self, day: str) -> bool:
        """當天的分析已經定案：晚上那次算完了，或收盤分析完成後等到 22:30 仍未公布就用現有的。"""
        return self.done("night", day) or (self.done("close", day) and "法人與融資" not in self.errors and now() >= at(day, 22, 30) and not self._behind(engine.ETF, day))

    def _decide(self) -> bool | None:
        day = self.settled()
        if self.done("decide", day):
            return None
        if not self._evening(day) or self.store.rows("SELECT MAX(day) AS day FROM equity")[0]["day"] != day:
            return False
        self._decide_day(day, self._next_day(day))
        return None

    def _decide_day(self, day: str, next_day: str) -> None:
        plan = self.plan_result()
        warned, rows = self.warnings(), [(s, r) for s, r in self.rows.items() if r["day"] == day and r["verdict"]]
        candidates = [{"symbol": s, "verdict": WAIT if r["verdict"] == ENTER and s in warned else r["verdict"], "stop": r["stop"], "max_position_pct": r["max_position_pct"]}
                      for s, r in sorted(rows, key=lambda x: (-(x[1]["turnover"] or 0), x[0]))]
        known = {c["symbol"] for c in candidates}
        for symbol in {s for a in ("demo", "etf") for s in self.practice.state(a, day)["positions"]} - known:  # 電腦沒開的那幾天，只判斷手上的要不要賣
            s = self.series(symbol)
            if kind_of(symbol) == "stock" and day in s.days and (verdict := s.verdict(s.days.index(day))):
                candidates.append({"symbol": symbol, "verdict": verdict if verdict != ENTER else WAIT})
        self.practice.decide(day, next_day, now(), plan["stock_pct"] if plan and plan["ready"] else 100, candidates, self.study["rules"]["passed"])

    def _notify_changes(self) -> bool | None:
        """自己的股票判斷改變、或估計從漲變跌（跌變漲），一天最多合成一則通知。"""
        day = self.settled()
        if not self._evening(day):
            return False
        changed = [f"{self.name_of(s)}：{'，'.join(c)}" for s in self.mine() if (r := self.rows.get(s)) and r["day"] == day and (c := self._changes(r))]
        if changed:
            more = f"\n還有 {len(changed) - 3} 檔" if len(changed) > 3 else ""  # Windows 通知放不下太多字
            self._alert_once(f"changes {day}", f"{when(day)}收盤，{len(changed)} 檔股票的分析有變化", "\n".join(changed[:3]) + more)
        return None

    @staticmethod
    def _changes(r: dict[str, Any]) -> list[str]:
        now20 = next((e["est_pct"] for e in r["forecast"] if e["days"] == 20), None)
        return [c for c in (coach.changed_verdict(r["before"]["verdict"], r["verdict"]), coach.changed_estimate(r["before"]["est20"], now20)) if c]

    # ------------------------------------------------------------ 較慢的步驟

    def _update_companies(self) -> bool | None:
        if not self._stale("companies", 24 * 7):
            return None
        rows = sources.fetch_companies()
        self.store.save_rows("companies", rows)
        self.names = {r["symbol"]: r for r in self.store.rows("SELECT * FROM companies")}
        self._mark("companies")
        return None

    def _update_warnings(self) -> bool | None:
        if not self._stale("warnings", 2):
            return None
        rows = sources.fetch_warnings()
        self.store.save_rows("warnings", rows)
        with self.store.db() as c:
            c.execute("DELETE FROM warnings WHERE end < ?", ((now().date() - timedelta(days=30)).isoformat(),))
        self._mark("warnings")
        return None

    def warnings(self) -> dict[str, dict[str, Any]]:
        """目前有效的警示：處置到結束日為止；注意股以該市場最近一次公布的為準，當天的名單晚上才公布，之前先沿用前一天的。兩種都有時以處置為主。"""
        previous = last_settled_day(at(self.settled(), 0), self.holidays).isoformat()
        rows = self.store.rows("""SELECT * FROM warnings AS w WHERE (kind = 'punish' AND end >= ?) OR (kind = 'notice' AND start >= ? AND start =
                                  (SELECT MAX(start) FROM warnings WHERE kind = 'notice' AND (symbol LIKE '%.TWO') = (w.symbol LIKE '%.TWO'))) ORDER BY kind, start""",
                               (now().date().isoformat(), previous))
        return {r["symbol"]: r for r in rows}

    def _update_exdates(self) -> bool | None:
        fetched = self._stale("exdates", 2)
        today = now().date().isoformat()
        if fetched:
            rows = sources.fetch_exdates()
            with self.store.db() as c:
                c.execute("DELETE FROM exdates WHERE day > ?", (today,))  # 日期可能更改，未來的整批換掉
                c.executemany("INSERT OR REPLACE INTO exdates VALUES (?, ?, ?, ?, ?)", rows)
            self._mark("exdates")
        active = self._active_day()
        following, mine = self._next_day(active), set(self.mine())
        for r in self.store.rows("SELECT * FROM exdates WHERE day > ? AND day <= ?", (active, following)):  # 除權息日剛好休市時，下一個交易日才反映
            eff = self._effective(r["day"])
            if r["symbol"] in mine and active < eff <= following:
                gives = f"每股 {money(r['cash'])} 元股利" if r["cash"] else "要發的股利或股票"
                self._alert_once(f"ex {r['symbol']} {r['day']}", f"{self.name_of(r['symbol'])} {when(eff)}除{r['kind']}", f"那天股價會先扣掉{gives}，看起來下跌是正常的，不是大跌。")
        return None

    def _update_revenue(self) -> bool | None:
        research = self.data / "research.db"
        if research.exists() and self._stale("research revenue", 24 * 7):  # 回推用的資料裡有完整的營收歷史，直接借用，不必再問 FinMind
            old = sqlite3.connect(f"{research.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
            try:
                rows = old.execute("SELECT symbol, month, amount FROM revenue").fetchall()
            finally:
                old.close()
            self.store.save_rows("revenue", rows)
            self._mark("research revenue")
        if not self._stale("revenue", 24):
            return None
        self.store.save_rows("revenue", sources.fetch_latest_revenue())
        self._mark("revenue")
        return None

    def _update_fundamentals(self) -> bool | None:
        """自己的和看過的公司：5 年本益比、營收和每股盈餘。每個月更新一次。"""
        wanted = [s for s in dict.fromkeys([*self.own(), *self.viewed]) if kind_of(s) == "stock" and self._stale(f"fundamentals {s}", 24 * 30)]
        if not wanted:
            return None
        if time.monotonic() < self._finmind_pause:
            return False
        self._loader.submit(self._load_fundamentals, wanted[0]).result()
        return None if len(wanted) == 1 else False

    def _load_fundamentals(self, symbol: str) -> None:
        if not self._stale(f"fundamentals {symbol}", 24 * 30):
            return
        start = (now().date() - timedelta(days=int(365.25 * 5) + 90)).isoformat()
        for kind in ("revenue", "earnings", "valuation"):  # 法人與融資用整個市場的每日檔案，不必再問
            moment = time.monotonic()
            while self._finmind and moment - self._finmind[0] > 3600:
                self._finmind.popleft()
            if moment < self._finmind_pause or len(self._finmind) >= FINMIND_HOURLY:
                raise sources.QuotaError("FinMind 這個小時的查詢次數用完了")
            self._finmind.append(moment)
            try:
                rows = sources.fetch_finmind(kind, symbol, start)
            except sources.QuotaError:
                self._finmind_pause = moment + 3600  # 被擋後連續重試會被封鎖
                raise
            self.store.save_rows(kind, [(symbol, *r) for r in rows])
        self._mark(f"fundamentals {symbol}")

    def _backup(self) -> None:
        """每天第一次執行時備份一次，保留最近 7 份。"""
        folder = self.data / "backups"
        path = folder / f"assistant-{now().date()}.db"
        if path.exists():
            return
        self.store.backup(path)
        for old in sorted(folder.glob("assistant-????-??-??.db"))[:-BACKUPS]:
            old.unlink()
        log.info("紀錄已備份到 %s", path)

    def _write_digest(self) -> bool | None:
        day = self.settled()
        if not self.done("decide", day) or not self._evening(day) or self.store.rows("SELECT 1 FROM digests WHERE day = ?", (day,)) or not self._due("digest", RETRY):
            return False
        source = llm.digest_facts(self.today(seen=False))
        self.work["other"] = "電腦裡的 AI 正在寫收盤重點"
        try:
            text = llm.fix_units("".join(llm.stream(f"資料：\n{source}\n\n{llm.DIGEST}")).strip(), source)
        except llm.LLMError as e:  # AI 是選用功能，沒開只在重點那一塊說明，不算更新失敗
            self.digest_error = str(e)
            return False
        finally:
            self.work.pop("other", None)
        self.digest_error = None
        self.store.save_rows("digests", [(day, text, json.dumps(llm.unknown_numbers(text, source)))])
        self._finish("digest", day)
        return None

    def _weekly_study(self) -> bool | None:
        """每週用另一個行程重做 10 年檢驗。新模型沒有比較準時，漲跌估計繼續用舊的。"""
        moment, day = now(), self.settled()
        opening = is_trading_day(moment.date(), self.holidays) and clock(6) <= moment.time() < clock(14, 30)
        if opening or date.fromisoformat(day) - date.fromisoformat(self.study["to"]) < timedelta(days=7) or not self.done("night", day) or not self._due("study", 6 * 3600):
            return False
        if not (self.data / "research.db").exists():
            if self._due("no research", 1e9):
                log.warning("沒有 research.db，每週的重新檢驗先跳過，繼續用隨程式附的結果")
            return False
        path = self.data / "study.json"
        self.work["other"] = "每週一次，正在用新資料重新檢驗分析準不準"
        try:
            run_python("-m", "stockmate.study", str(self.data), timeout=3 * 3600)
        finally:
            self.work.pop("other", None)
        new = read_study(path)
        if new is None:
            raise RuntimeError("重做的檢驗結果不完整")
        if error_ratio(new) > error_ratio(self.study) + 0.002:
            new |= {"model": self.study["model"], "forecast_test": self.study["forecast_test"]}
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")
            temp.replace(path)
        self.study = load_study(path)
        return None

    def _apply_new_code(self) -> bool | None:
        current = code_files()
        if not self.supervised or current == self.code or time.time() - max(current.values()) < 5 or self.answering or self.work:
            return False
        run_python("-c", "import stockmate.web", timeout=60)  # 新程式有錯就繼續用舊的
        log.info("偵測到新版程式")
        os._exit(UPDATED)

    # ------------------------------------------------------------ 使用者的資料

    def session(self) -> dict[str, str]:
        index = self.quotes.get(INDEX)
        return session(now(), self.holidays, index.day if index else None)

    def setting(self, key: str) -> Any:
        rows = self.store.rows("SELECT value FROM settings WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else None

    def save_setting(self, key: str, value: Any) -> None:
        self.store.save_rows("settings", [(key, json.dumps(value, ensure_ascii=False))])

    def plan_result(self) -> dict[str, Any] | None:
        answers = self.setting("plan_answers")
        try:
            return make_plan(answers, self.study["etf"]) if answers else None
        except ValueError:  # 題目改版後，舊的答案不能用，請使用者重答
            return None

    def plan(self) -> dict[str, Any]:
        plan = self.plan_result()
        return {"questions": QUESTIONS, "answers": self.setting("plan_answers") if plan else None, "plan": plan}

    def save_plan(self, answers: Any) -> dict[str, Any]:
        make_plan(answers, self.study["etf"])
        self.save_setting("plan_answers", {q["id"]: answers[q["id"]] for q in QUESTIONS})
        decided = self.store.rows("SELECT MAX(day) AS day FROM jobs WHERE name = 'decide'")[0]["day"]
        if decided and now() < at(self._next_day(decided), 9):
            self.practice.reconsider(decided)
            self.wake.set()
        return self.plan()

    def _lessons(self) -> list[dict[str, Any]]:
        scores = self.setting("lessons") or {}
        return [x | {"score": scores.get(x["id"], {}).get("score")} for x in json.loads((PACKAGE / "lessons.json").read_text(encoding="utf-8"))]

    def lessons(self) -> dict[str, Any]:
        etf, tsmc = self.price_of(engine.ETF), self.price_of("2330.TW")
        show = lambda x: "（現在查不到）" if x is None else money(x)
        values = {"p0050": show(etf), "p2330": show(tsmc), "lot2330": show(tsmc and tsmc * 1000), "odd2330": show(tsmc and tsmc * 10),
                  "fee10000": str(engine.fee(10000, 1)), "drop0050": f"{self.study['etf']['worst_drop_pct']:g}", "year0050": f"{self.study['etf']['avg_year_pct']:g}"}
        text = json.dumps(self._lessons(), ensure_ascii=False)
        return {"lessons": json.loads(re.sub(r"\{\{(\w+)\}\}", lambda m: values[m[1]], text))}

    def scam(self) -> dict[str, Any]:
        """假群組演練的劇本，和老師要報的股票：最近被公告「6 天漲太多」、成交最多的那一檔。沒有就是 None。"""
        rows = self.store.rows("""SELECT w.symbol, w.start AS day, w.text FROM warnings AS w JOIN daily AS d ON d.symbol = w.symbol AND d.day = (SELECT MAX(day) FROM daily)
                                  WHERE w.kind = 'notice' ORDER BY w.start DESC, d.turnover DESC""")
        stock = next(({"symbol": r["symbol"], "name": self.name_of(r["symbol"]), "day": r["day"], "up_pct": float(m[1]), "market": "櫃買中心" if r["symbol"].endswith(".TWO") else "證交所"}
                      for r in rows if kind_of(r["symbol"]) == "stock" and (m := re.search(r"最近六個營業日[^。跌]{0,20}漲幅達([\d.]+)[%％]", r["text"]))), None)
        return {"script": json.loads((PACKAGE / "scam.json").read_text(encoding="utf-8")), "stock": stock}

    def save_lesson(self, lesson_id: Any, score: Any) -> None:
        if not isinstance(lesson_id, str) or lesson_id not in {x["id"] for x in self._lessons()} or isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 3:
            raise ValueError("這一課的成績沒有存成功，請再試一次。")
        self.save_setting("lessons", (self.setting("lessons") or {}) | {lesson_id: {"score": score, "at": now().isoformat(timespec="seconds")}})

    def watchlist(self) -> list[dict[str, Any]]:
        return self.store.rows("SELECT symbol, name FROM watchlist ORDER BY id")

    def mine(self) -> list[str]:
        """「我的股票」：自選股、真的買了的、練習帳戶裡的。"""
        return list(dict.fromkeys([*(w["symbol"] for w in self.watchlist()), *self._held(), *self.practice.state("me")["positions"]]))

    def holdings(self) -> dict[str, dict[str, Any]]:
        """用真錢買的紀錄。停損價會扣掉買進後已除息的現金，否則除息那天會誤報。"""
        active, out = self._active_day(), {}
        for h in self.store.rows("SELECT * FROM holdings"):
            events = [e for e in self.practice.events(h["symbol"], active) if e[0] > h["day"]]
            unknown = [eff for r in self.store.rows("SELECT day FROM exdates WHERE symbol = ? AND day <= ? AND kind LIKE '%權%' AND stock_rate IS NULL", (h["symbol"], active))
                       if h["day"] < (eff := self._effective(r["day"])) <= active]
            changed = max([e[0] for e in events if e[2] == "split"] + unknown, default=None)  # 現金增資的配股率是 0，持股不變
            # 股數變多後股價按比例下降，舊的停損價不能用；ETF 是長期計畫，本來就不設停損
            stop = None if changed or is_etf(h["symbol"]) or not h["stop"] else round(max(0.01, h["stop"] - sum(e[3] for e in events)), 2)
            rights = changed and f"{when(changed)}公司多發股票或分割，股價按比例下降是正常的，不是大跌。原本記的買進價和停損價已經不準，停損提醒先暫停。請按「我已經賣掉了」清掉紀錄，再用券商 App 上調整後的成本價重新記一次。"
            out[h["symbol"]] = {"day": h["day"], "price": h["price"], "stop": stop, "rights": rights, "rights_day": changed}
        return out

    def _held_view(self, symbol: str) -> dict[str, Any] | None:
        held = self.holdings().get(symbol)
        return held and {k: held[k] for k in ("day", "price", "stop", "rights")}

    def buy(self, symbol: Any, price: Any) -> dict[str, Any]:
        """記下真錢的買進價並固定停損價，只用來提醒。"""
        if check_symbol(symbol) == INDEX:
            raise ValueError("指數不能直接買，想買整個市場可以看 0050。")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or not 0 < price < 1_000_000:
            raise ValueError("請填你買進的價錢，例如 52.5。")
        stop = 0.0
        if is_etf(symbol):
            if symbol not in self.names and not self._last_bar(symbol):
                self._sync(symbol, self.settled(), 2)
        else:
            self._sync(symbol, self.settled(), 10)
            s = self.series(symbol)
            if len(s.days) < 20:
                raise ValueError("這檔上市太短，算不出停損價。")
            stop = round_down_to_tick(symbol, price * s.stop_price(len(s.days) - 1) / s.close[-1])
        with self.store.db() as c:
            c.execute("INSERT OR REPLACE INTO holdings VALUES (?, ?, ?, ?)", (symbol, now().date().isoformat(), price, stop))
            c.execute("DELETE FROM alerts WHERE key LIKE ?", (f"stop {symbol} %",))  # 更正買進價後，當天要能再通知
        self.wake.set()
        text = f"記好了。跌到 {money(stop)} 元時，股伴會跳出通知提醒你。" if stop else "記好了。ETF 是照計畫長期放著的，不設停損價。"
        return {"ok": True, "text": text, "held": self._held_view(symbol)}

    def sold(self, symbol: Any) -> dict[str, Any]:
        with self.store.db() as c:
            c.execute("DELETE FROM holdings WHERE symbol = ?", (check_symbol(symbol),))
        return {"ok": True, "text": "記好了，不會再提醒這一檔。"}

    def watch(self, symbol: Any) -> None:
        if check_symbol(symbol) == INDEX:
            raise ValueError("加權指數本來就會自動分析，不用加入自選。")
        if symbol not in self.names and symbol not in self.quotes and not self._last_bar(symbol):
            raise ValueError("找不到這檔股票。請用「看股票」頁的搜尋再找一次。")
        with self.store.db() as c:
            c.execute("INSERT OR IGNORE INTO watchlist (symbol, name) VALUES (?, ?)", (symbol, self.name_of(symbol)))
        self.wake.set()

    def unwatch(self, symbol: Any) -> None:
        with self.store.db() as c:
            c.execute("DELETE FROM watchlist WHERE symbol = ?", (check_symbol(symbol),))

    # ------------------------------------------------------------ 練習帳戶

    def order(self, symbol: Any, side: Any, shares: Any, limit: Any) -> dict[str, Any]:
        if check_symbol(symbol) == INDEX:
            raise ValueError("指數不能直接買，想買整個市場可以練習買 0050。")
        if symbol not in self.quotes:
            self._merge(sources.fetch_quotes([symbol]))
        self._sync(symbol, self.settled(), 10)  # 成交和講評都要用到日線
        moment = now()
        is_open = is_trading_day(moment.date(), self.holidays) and moment.time() < clock(13, 30)  # 遇到臨時休市，單會自己留到下一個交易日
        day = moment.date().isoformat() if is_open else self._next_day(moment.date().isoformat())
        bar, quote = self.practice.bar(symbol, self.settled()), self.quotes.get(symbol)
        if quote and bar and quote.day < bar[0]:
            quote = None
        last = quote.day if quote else (bar[0] if bar else "")
        exdates = [r for r in self.store.rows("SELECT * FROM exdates WHERE symbol = ? AND day <= ? ORDER BY day", (symbol, day)) if last < self._effective(r["day"]) <= day]
        reference = reference_price(quote, bar and bar[4], exdates, day)
        if not reference:
            raise ValueError("現在查不到這檔的價錢，請晚一點再下單。")
        order_id = self.practice.order(moment, day, reference, symbol, self.name_of(symbol), side, shares, limit)
        self.wake.set()  # 開盤中馬上試著成交
        doing = "買到" if side == "buy" else "賣掉"
        text = f"收到了。現在開盤中，價錢合適的話，幾分鐘內就會{doing}。" if self.session()["state"] == "open" else f"收到了。{when(day)}上午 9 點開始等成交，結果會寫在這一頁。"
        return {"id": order_id, "text": text}

    def cancel(self, order_id: Any) -> dict[str, Any]:
        self.practice.cancel(order_id)
        return {"ok": True, "text": "取消了，假錢和股票都沒有變。"}

    def practice_view(self) -> dict[str, Any]:
        return self.practice.view(self.price_of, self.name_of)

    def _stop_for(self, symbol: str, price: float, day: str = "9999-12-31") -> float | None:
        """練習帳戶買進單一公司的股票時，順便記好停損價。"""
        if kind_of(symbol) != "stock":
            return None
        s = self.series(symbol)
        i = max((k for k, d in enumerate(s.days) if d <= day), default=len(s.days) - 1)
        return round_down_to_tick(symbol, price * s.stop_price(i) / s.close[i]) if len(s.days) > 1 else None

    def _review(self, trade: dict[str, Any], before: dict[str, Any]) -> dict[str, list[str]]:
        s = self.series(trade["symbol"])
        prices = {symbol: self.price_of(symbol) or p["avg"] for symbol, p in before["positions"].items()}
        i = max((k for k, d in enumerate(s.days) if d < trade["day"]), default=None)  # 下單前看得到的資料
        return coach.review_trade(trade, before, name=self.name_of(trade["symbol"]), prices=prices, plan=self.plan_result(), warning=self.warnings().get(trade["symbol"], {}).get("kind"),
                                  past5=(s.total[i] / s.total[i - 5] - 1) * 100 if i and i >= 5 else None, verdict=s.verdict(i) if i and kind_of(trade["symbol"]) == "stock" else None)

    # ------------------------------------------------------------ 給畫面的資料

    def name_of(self, symbol: str) -> str:
        if symbol == INDEX:
            return "加權指數"
        if company := self.names.get(symbol):
            return company["name"]
        if q := self.quotes.get(symbol):
            return q.name
        rows = self.store.rows("SELECT name FROM watchlist WHERE symbol = ? UNION ALL SELECT name FROM daily WHERE symbol = ? LIMIT 1", (symbol, symbol))
        return rows[0]["name"] if rows else symbol.split(".")[0]

    def price_of(self, symbol: str) -> float | None:
        """最新的真實股價：即時報價，沒有就用最近的收盤價。"""
        q, bar = self.quotes.get(symbol), self.practice.bar(symbol, self.settled())
        if q and (q.price or q.prev_close) and (not bar or q.day >= bar[0]):
            return q.price or q.prev_close
        return bar and bar[4]

    def version(self) -> str:
        return f"{max(self.code.values()):.0f}-{max(p.stat().st_mtime for p in (PACKAGE / 'static').iterdir() if p.is_file()):.0f}"

    def live(self) -> dict[str, Any]:
        warned = self.warnings()
        rows = [{"symbol": w["symbol"], "name": self.name_of(w["symbol"]), "verdict": (r := self.rows.get(w["symbol"])) and r["verdict"], "as_of": r and r["day"],
                 "warning": warned.get(w["symbol"], {}).get("kind"), "spark": self._spark(w["symbol"])} for w in self.watchlist()]
        quotes = {s: {"price": q.price, "prev_close": q.prev_close, "pct": round((q.price / q.prev_close - 1) * 100, 2) if q.price and q.prev_close else None,
                      "day": q.day, "time": q.time[11:19], "name": self.name_of(s)} for s, q in self.quotes.items()}
        today = self.today(seen=False)
        fixed = today | {"index": None, "mine": [r | {"price": None, "pct": None} for r in today["mine"]]}  # 報價一直在變，不算「今天頁有變」
        orders = self.store.rows("SELECT id, status FROM orders ORDER BY id DESC LIMIT 50")
        stamp = hashlib.md5(json.dumps([fixed, orders], ensure_ascii=False).encode()).hexdigest()
        errors = [*(["舊版的自選股還沒帶進來。請關掉舊版的股伴，新版會自己再試。"] if self.store.import_pending else []), *self.errors.values()]
        breadth = today["breadth"]
        if self.live_breadth and (not breadth or self.live_breadth["day"] > breadth["day"]):
            breadth = self.live_breadth
        return {"version": self.version(), "session": self.session(), "errors": errors, "quotes": quotes, "watchlist": rows,
                "breadth": breadth and {k: breadth[k] for k in ("day", "at", "live", "up", "down", "flat", "limit_up", "limit_down")},
                "holdings": {s: {k: h[k] for k in ("day", "price", "stop", "rights")} for s, h in self.holdings().items()},
                "stamp": stamp, "work": self.work.get("daily") or self.work.get("other")}

    def accuracy(self, kind: str) -> dict[str, dict[str, Any]]:
        tests = self.study["forecast_test"]
        return {h: {k: (t if kind == "stock" else t["etf"])[k] for k in ("direction_pct", "always_up_pct", "mae_pct", "zero_mae_pct", "hit_pct")} for h, t in tests.items()}

    def _breadth(self) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT day, SUM(up) AS up, SUM(down) AS down, SUM(flat) AS flat, SUM(limit_up) AS limit_up, SUM(limit_down) AS limit_down FROM breadth WHERE day = (SELECT MAX(day) FROM breadth) GROUP BY day")
        return rows[0] | {"at": f"{rows[0]['day']}T13:30:00+08:00", "live": False, "text": coach.breadth_text(rows[0]["up"], rows[0]["down"])} if rows else None

    def _row(self, symbol: str, warned: dict[str, Any]) -> dict[str, Any]:
        r, q = self.rows[symbol], self.quotes.get(symbol)
        live = q and q.price and q.prev_close and q.day >= r["day"]
        return {"symbol": symbol, "name": self.name_of(symbol), "price": q.price if live else r["close"], "pct": round((q.price / q.prev_close - 1) * 100, 2) if live else r["pct"],
                "past20": r["past"]["20"], "est": {str(e["days"]): e for e in r["forecast"]}, "verdict": r["verdict"], "warning": warned.get(symbol, {}).get("kind"), "spark": self._spark(symbol)}

    def _spark(self, symbol: str) -> list[float]:
        """最近 30 個交易日的收盤價，舊到新；股票分割已換算過。"""
        return [r["close"] for r in self.store.rows("SELECT close FROM bars WHERE symbol = ? ORDER BY day DESC LIMIT 30", (symbol,))][::-1]

    def today(self, seen: bool = True) -> dict[str, Any]:
        """seen：使用者看得到這次的結果；一個月一次的提醒只有真的看到才算提醒過。"""
        warned, rows = self.warnings(), self.rows
        day = max((r["day"] for r in rows.values()), default=None)
        stocks = [s for s, r in rows.items() if r["day"] == day and kind_of(s) == "stock"]
        ranked = sorted(((next(e["est_pct"] for e in rows[s]["forecast"] if e["days"] == 20), s) for s in stocks if rows[s]["forecast"]), reverse=True) if len(stocks) >= 50 else []
        digest = self.store.rows("SELECT * FROM digests WHERE day = ?", (day,)) if day else []
        index, breadth = rows.get(INDEX), self._breadth()
        events, notes = self._events(warned)
        looked = stocks if day and self.done("close", day) else []  # 收盤後先算好自己的股票，整個股市看完以前不能說「這一天沒有」
        return {"day": day, "stage": day and ("night" if self.done("night", day) else "close"), "task": self._task(notes, breadth, seen), "breadth": breadth,
                "index": index and {"close": index["close"], "pct": index["pct"]}, "mine": [self._row(s, warned) for s in self.mine() if s in rows],
                "top": [self._row(s, warned) for _, s in ranked[:5]], "bottom": [self._row(s, warned) for _, s in ranked[::-1][:5]], "analysed": len(stocks),
                "scan": sorted(([s, rows[s]["pct"] or 0] for s in looked), key=lambda x: -x[1]), "finds": self._found(looked, warned, day) if looked else [], "follow": self.follow, "log": self._log(day) if day else [],
                "trusted": {h: bool(t["passed"]) for h, t in self.study["forecast_test"].items()}, "accuracy": self.accuracy("stock"), "events": events,
                "digest": digest[0] | {"unknown": json.loads(digest[0]["unknown"])} if digest else None, "digest_error": self.digest_error, "demo": self._demo(day) if day else None}

    def _found(self, stocks: list[str], warned: dict[str, Any], day: str) -> list[dict[str, Any]]:
        """每一種特別的事有哪幾檔，最明顯的排前面。法人資料晚上才公布，還沒算進去時 count 是 None。"""
        size = {"volume": lambda s, v: v, "buying": lambda s, v: v[1], "selling": lambda s, v: v[1], "warned": lambda s, v: (v == "punish", self.rows[s]["turnover"] or 0)}
        out, night, tested = [], self.done("night", day), self.study.get("finds") or {}
        for key, (title, meaning, care) in coach.FOUND.items():
            hits = [(s, warned[s]["kind"]) for s in stocks if s in warned] if key == "warned" else [(s, f[key]) for s in stocks if key in (f := self.rows[s].get("finds") or {})]
            hits.sort(key=lambda x: size.get(key, lambda s, v: self.rows[s]["turnover"] or 0)(*x), reverse=True)
            out.append({"key": key, "title": title, "meaning": meaning, "care": care, "past": self._past(tested.get(key)), "count": len(hits) if night or key not in ("buying", "selling") else None, "symbols": [s for s, _ in hits],
                        "rows": [{"symbol": s, "name": self.name_of(s), "pct": self.rows[s]["pct"], "text": coach.find_text(key, v)} for s, v in hits[:5]]})
        return out

    def _follow(self) -> dict[str, dict[str, Any]]:
        """自動找到的事，一週和一個月後怎麼了：從找到那天的收盤價算起，和同一天看過的其他股票比。結果沿用估計對答案時算好的漲跌。"""
        # shortcut: 每次整理都重算最近一年（約 10 萬筆，不到 1 秒），真的變慢時再改成只算新到期的
        found, out = defaultdict(set), {}
        for r in self.store.rows("SELECT * FROM found WHERE day >= ?", ((now().date() - timedelta(days=365)).isoformat(),)):
            found[r["day"], r["symbol"]].add(r["key"])
        first = min((d for d, _ in found), default="9999")
        closed = {r["day"] for r in self.store.rows("SELECT day FROM jobs WHERE name = 'close'")}
        for h in FOLLOW:
            rows = [r | {"finds": found.get((r["day"], r["symbol"]), set())} for r in self.store.rows(
                "SELECT symbol, day, due, (actual / close - 1) * 100 AS ret FROM forecasts WHERE days = ? AND day >= ? AND est_pct IS NOT NULL", (h, first)) if kind_of(r["symbol"]) == "stock"]
            known = defaultdict(list)
            for r in rows:
                if r["due"]:
                    known[r["day"]].append(r)
            known = {d: v for d, v in known.items() if d in closed and statistics.mode(r["due"] for r in v) <= max(closed)}  # 自己的股票會先算好；整個股市到齊以前不能拿來比
            day, checked = max(known, default=None), [r for v in known.values() for r in v]
            waiting = [r["day"] for r in rows if r["finds"] and not r["due"] and r["day"] > (day or "")]  # 比較舊的是停牌，算在 halted
            due = min(waiting, default=None)
            for _ in range(h if due else 0):
                due = self._next_day(due)
            kinds = []
            for key, (title, *_) in coach.FOUND.items():
                if key == "warned":  # 會連續掛好幾天，不是某一天發生的事
                    continue
                hits, others = ([r for r in known.get(day, []) if (key in r["finds"]) == hit] for hit in (True, False))
                other = statistics.fmean(r["ret"] for r in others) if others else None
                total = aftermath(checked, key, h, sorted(known))
                kinds.append({"key": key, "title": title, "other_pct": other and round(other, 2), "better": sum(r["ret"] > other for r in hits) if others else 0,
                              "rows": [{"symbol": r["symbol"], "name": self.name_of(r["symbol"]), "pct": round(r["ret"], 2)} for r in sorted(hits, key=lambda r: -r["ret"])],
                              "total": {k: total[k] for k in ("times", "mean_pct", "other_pct")}})
            out[str(h)] = {"day": day, "due": statistics.mode(r["due"] for r in known[day]) if day else None, "halted": sum(bool(r["finds"]) and not r["due"] and r["day"] <= (day or "") for r in rows), "days": len(known), "waiting": len(waiting), "next": due, "kinds": kinds}
        return out

    @staticmethod
    def _past(tested: dict[str, Any] | None) -> dict[str, Any] | None:
        """這種事過去 10 年發生以後，一個月的漲跌；沒有檢驗過就是 None。"""
        if not tested or not tested["20"]["all"]["times"]:
            return None
        month = tested["20"]
        return {k: month["all"][k] for k in ("times", "mean_pct", "other_pct", "excess_pct")} | {"real": tested["real"], "first": month["design"]["excess_pct"], "second": month["verify"]["excess_pct"]}

    def _log(self, day: str) -> list[dict[str, Any]]:
        """這一天自動做完的每一步，時間和檔數都是當時記下的。"""
        jobs = {r["name"]: r for r in self.store.rows("SELECT name, at, note FROM jobs WHERE day = ?", (day,))}
        steps = [{"text": text, "at": jobs[name]["at"], "note": jobs[name]["note"]} for name, text in STEPS.items() if name in jobs]
        checked = self.store.rows("SELECT COUNT(*) AS n FROM forecasts WHERE due = ? AND est_pct IS NOT NULL", (day,))[0]["n"]
        if checked and "close" in jobs:
            steps.append({"text": "拿以前的估計和實際漲跌對答案", "at": jobs["close"]["at"], "note": f"{checked} 筆"})
        followed = self.store.rows(f"SELECT COUNT(*) AS n FROM forecasts f WHERE due = ? AND days IN {FOLLOW} AND EXISTS (SELECT 1 FROM found WHERE day = f.day AND symbol = f.symbol)", (day,))[0]["n"]
        if followed and "close" in jobs:
            steps.append({"text": "回頭看以前找到的事後來怎麼了", "at": jobs["close"]["at"], "note": f"{followed} 筆"})
        return sorted(steps, key=lambda x: x["at"])

    def _events(self, warned: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
        """（我的股票有哪些事, 其中今天值得看一眼的）。都由程式算出，AI 只負責寫成文字。"""
        events, notes = [], []
        active, holdings = self._active_day(), self.holdings()
        tomorrow, week = self._next_day(active), (now().date() + timedelta(days=7)).isoformat()
        newest = max((r["day"] for r in self.rows.values()), default="")
        for symbol in self.mine():
            name, r, held, look = self.name_of(symbol), self.rows.get(symbol), holdings.get(symbol), None
            texts = []
            if r and r["day"] == newest:  # 停牌時不要把舊的變化當成今天的
                texts += self._changes(r)
                if change := coach.changed_verdict(r["before"]["verdict"], r["verdict"]):
                    look = f"{change}。"
            if held and held["rights"]:
                texts.append(held["rights"])
            elif held and held["stop"] and (price := self.price_of(symbol)) and price <= held["stop"]:
                texts.append(f"已跌到你的停損價 {money(held['stop'])} 元，照原本的計畫該考慮賣出")
            if w := warned.get(symbol):
                texts.append("被列為注意股票，最近的買賣不太正常，還沒買的先不要買" if w["kind"] == "notice" else f"是處置股票，買賣受到限制到 {when(w['end'])}，想賣時不一定能馬上賣掉")
                if w["start"] >= newest:
                    look = f"交易所把它列為{'注意' if w['kind'] == 'notice' else '處置'}股票，表示最近的買賣不太正常。還沒買的先不要買。"
            for e in self.store.rows("SELECT * FROM exdates WHERE symbol = ? AND day > ? AND day <= ? ORDER BY day", (symbol, active, week)):
                eff = self._effective(e["day"])
                if not active < eff <= week:
                    continue
                gives = f"每股 {money(e['cash'])} 元的股利" if e["cash"] else "要發的股利或股票"
                texts.append(f"{when(eff)}除{e['kind']}，那天股價會先扣掉{gives}，看起來下跌是正常的")
                if eff == tomorrow:
                    look = f"{when(eff)}股價會先扣掉{gives}，看起來像下跌，不是賠錢，不用急著賣。"
            events += [f"{name}：{t}" for t in texts]
            if look:
                notes.append({"title": f"看一眼{name}的變化", "why": look, "label": f"看{name}", "href": f"#look/{symbol}"})
        selling = {r["symbol"]: r["n"] for r in self.store.rows("SELECT symbol, SUM(shares) AS n FROM orders WHERE account = 'me' AND side = 'sell' AND status = 'waiting' GROUP BY symbol")}
        for symbol, p in self.practice.state("me")["positions"].items():
            if p["stop"] and selling.get(symbol, 0) < p["shares"] and (price := self.price_of(symbol)) and price <= p["stop"]:
                name = self.name_of(symbol)
                notes.insert(0, {"title": f"練習帳戶的{name}跌到停損價了", "why": f"你買的時候定好跌到 {money(p['stop'])} 元就賣，現在是 {money(price)} 元。用假錢練習照計畫賣一次，以後用真錢才做得到。",
                                 "label": "去練習賣出", "href": f"#practice/{symbol}/sell"})
        return events, notes

    def _task(self, notes: list[dict[str, Any]], breadth: dict[str, Any] | None, seen: bool) -> dict[str, Any]:
        alerts, today = [], now().date().isoformat()
        for symbol, held in self.holdings().items():
            name, price = self.name_of(symbol), self.price_of(symbol)
            if held["rights"]:
                alerts.append({"title": f"重新記{name}的買進價", "why": held["rights"], "label": f"打開{name}", "href": f"#look/{symbol}"})
            elif held["stop"] and price and price <= held["stop"]:
                alerts.insert(0, {"title": f"{name}跌到停損價了", "why": f"你用真錢買的{name}，現在 {money(price)} 元，停損價是 {money(held['stop'])} 元。照原本的計畫，該考慮在券商 App 賣出。賣掉後回來按「我已經賣掉了」。",
                                  "label": f"看{name}", "href": f"#look/{symbol}"})
        plan, lessons = self.plan_result(), self._lessons()
        practiced = bool(self.store.rows("SELECT 1 FROM trades WHERE account = 'me' UNION SELECT 1 FROM orders WHERE account = 'me' AND status = 'waiting' LIMIT 1"))
        reminder = self.setting("etf_reminder") or ""
        buy_etf = bool(plan and plan["ready"] and practiced and any(x["score"] is not None for x in lessons) and (reminder[:7] != today[:7] or reminder == today))
        if buy_etf and seen and not alerts and reminder != today:
            self.save_setting("etf_reminder", today)
        lesson_days = {v["at"][:10] for v in (self.setting("lessons") or {}).values()}
        return coach.today_task(alerts=alerts, plan=plan, lessons=lessons, practiced=practiced, buy_etf=buy_etf, notes=notes, lesson_today=today in lesson_days,
                                practice_etf_date=when(self._next_etf_day()), breadth_text=breadth and f"{when(breadth['day'])}{breadth['text']}")

    def _next_etf_day(self) -> str:
        """示範帳戶下一次買 0050 的日子：每月第一個交易日收盤後決定，隔天開盤買。"""
        this_month = now().date().replace(day=1)
        for first in (this_month, (this_month + timedelta(days=32)).replace(day=1)):
            decided = self._next_day((first - timedelta(days=1)).isoformat())
            if (buying := self._next_day(decided)) > now().date().isoformat() and not self.done("decide", decided):
                break
        return buying

    def _demo(self, day: str) -> dict[str, Any]:
        trades = self.store.rows("SELECT * FROM trades WHERE account = 'demo' AND day = ? ORDER BY id", (day,))
        orders = self.store.rows("SELECT * FROM orders WHERE account = 'demo' AND status = 'waiting' ORDER BY id")
        doing = {"buy": "買進", "sell": "賣出"}
        actions = [{"text": f"{doing[t['side']]} {t['shares']:,} 股{self.name_of(t['symbol'])}，一股 {money(t['price'])} 元", "reason": t["reason"]} for t in trades]
        plan = self.plan_result()
        if orders:
            parts = "；".join(f"{doing[o['side']]} {o['shares']:,} 股{self.name_of(o['symbol'])}。原因：{o['reason']}" for o in orders)
            text = f"{when(orders[0]['day'])}開盤時，會用開盤價{parts}。"
        elif not self.done("decide", day):
            text = "晚上資料到齊後，它會自己決定下一個交易日要不要買賣。"
        else:
            bought = self.store.rows("SELECT 1 FROM trades WHERE account = 'demo' AND symbol = ? AND side = 'buy' AND substr(day, 1, 7) = ?", (engine.ETF, day[:7]))
            why = "這個月已經買過 0050" if bought else "0050 已經買到計畫的比例，或剩下的錢太少"
            other = "也沒有單一公司的股票需要買賣" if self.study["rules"]["passed"] else "挑單一公司的規則沒有通過檢驗，所以也不買個股"
            text = f"下一個交易日不買也不賣：{why}，{other}。下一次看要不要買 0050，大約在 {when(self._next_etf_day())}。"
        if plan is None:
            text += "你還沒有計畫，所以它先假設 10 萬元都可以慢慢放進股市。"
        elif not plan["ready"]:
            text += "你的計畫是先存錢，它只是用假錢示範，你不用跟著買。"
        else:
            text += f"它照你的計畫，最多把 {plan['stock_pct']}% 放進股市。"
        return {"day": day, "actions": actions, "next": text}

    def _open_symbol(self, symbol: str, day: str) -> None:
        """使用者要看一檔股票：補齊大盤和這一檔的日線，之後也跟著更新報價。"""
        try:
            self._sync(INDEX, day, 10)
        except (OSError, ValueError, RuntimeError) as e:
            log.warning("大盤的股價抓不到：%s", e)
        self._sync(symbol, day, 10)
        if symbol not in self.viewed:
            self.viewed.append(symbol)
        if self._old_quote(symbol):
            try:
                self._merge(sources.fetch_quotes([symbol]))
            except (OSError, ValueError, RuntimeError) as e:
                log.warning("%s 的報價抓不到：%s", symbol, e)  # 沒有即時價仍可分析

    def ready(self, symbol: str) -> Series:
        """問股伴用：只要股價，不等營收和獲利。"""
        self._open_symbol(symbol, self.settled())
        return self.series(symbol)

    check = staticmethod(check_symbol)

    def quick(self, body: dict[str, Any]) -> dict[str, Any]:
        """不用 AI 的問答，見 answers.py。"""
        return answers.reply(self, body)

    def stock(self, symbol: Any) -> dict[str, Any]:
        day, kind = self.settled(), kind_of(check_symbol(symbol))
        known = symbol in self.names or bool(self._last_bar(symbol))
        loading = self._loader.submit(self._load_fundamentals, symbol) if kind == "stock" and known else None
        self._open_symbol(symbol, day)
        if kind == "stock" and loading is None:
            loading = self._loader.submit(self._load_fundamentals, symbol)
        if loading:
            try:
                loading.result(timeout=12)
            except (Slow, OSError, ValueError, RuntimeError) as e:  # 先用手上的資料打開，下次再看就會有
                log.warning("%s 的營收與獲利還沒補到：%s", symbol, e or "還在下載")
        inputs = self.store.inputs(symbol)
        s, plan, warned = Series(inputs), self.plan_result(), self.warnings()
        r, i = self.analyse(s), len(s.days) - 1
        today, prev = now().date().isoformat(), self.settled() if not is_trading_day(now().date(), self.holidays) else last_settled_day(now().replace(hour=0, minute=0), self.holidays).isoformat()
        exdates = [x | {"day": eff} for x in self.store.rows("SELECT day, kind, cash, stock_rate FROM exdates WHERE symbol = ? AND day > ? ORDER BY day", (symbol, prev))
                   if (eff := self._effective(x["day"])) >= today]
        company, learning = self.names.get(symbol, {}), kind == "stock" and not self.study["rules"]["passed"]
        held, warning = self._held_view(symbol), warned.get(symbol)
        facts = {"symbol": symbol, "name": self.name_of(symbol), "kind": kind, "industry": company.get("industry"), "close": s.close[i], "turnover": r["turnover"], "past": r["past"], "forecast": r["forecast"],
                 "verdict": r["verdict"], "checks": r["checks"], "plan": plan, "warning": warning, "exdate": exdates[0] if exdates else None, "held": held, "learning_only": learning,
                 "first": s.days[0], **self._company_numbers(symbol, inputs, s)}
        sure = confidence(s, r["forecast"], self.accuracy(kind)) if symbol == engine.ETF else None
        drops = {"etf": after_drops(s), "index": INDEX_DROPS} if symbol == engine.ETF else None
        out = {"symbol": symbol, "name": facts["name"], "as_of": s.days[i], "market": company.get("market") or ("TWO" if symbol.endswith("TWO") else "TW"), "industry": facts["industry"], "kind": kind,
               "warning": warning and {k: warning[k] for k in ("kind", "start", "end", "text")}, "exdate": facts["exdate"], "held": held, "watched": any(w["symbol"] == symbol for w in self.watchlist()),
               "steps": coach.steps(facts), "accuracy": self.accuracy(kind), "record": self.record(symbol), "learning_only": learning,
               "confidence": sure, "drops": drops, "against": coach.against(r["forecast"], sure, drops) if drops else None,
               "bars": [[*b, *(None if m[k] is None else round(m[k], 2) for m in (s.ma20, s.ma60))] for k, b in enumerate(s.bars) if k > i - 250]}
        return out | {k: r[k] for k in ("past", "forecast", "verdict", "checks", "stop", "stop_pct", "max_position_pct")} | {"suggest": self._suggest(symbol, r, plan, learning) if r["verdict"] == ENTER and not warning else None}

    def _company_numbers(self, symbol: str, inputs: Any, s: Series) -> dict[str, Any]:
        i, last = len(s.days) - 1, date.fromisoformat(s.days[-1])
        year_ago = (last - timedelta(days=365)).isoformat()
        ranked = self.store.rows("SELECT symbol FROM daily WHERE day = (SELECT MAX(day) FROM daily) ORDER BY turnover DESC")
        place = next((n for n, r in enumerate(ranked, 1) if r["symbol"] == symbol), None)
        valuation = s.valuation[i]
        history = [v[0] for d, v in inputs.valuation.items() if v[0] and d > (last - timedelta(days=1826)).isoformat()]
        first = min((d for d in inputs.valuation if d > (last - timedelta(days=1826)).isoformat()), default=s.days[-1])
        years = max(1, round((last - date.fromisoformat(first)).days / 365.25))
        span = (last - date.fromisoformat(s.days[0])).days / 365.25
        return {"rank": place and (place, len(ranked)), "yearly": round(sum(v for d, v in inputs.dividends.items() if d > year_ago), 4) if span >= 1 else None,
                "eps": [eps for _, _, eps in inputs.earnings], "valuation": valuation, "revenue3": s.yoy(i), "year_high": max(b[2] for b in s.bars[-250:]) if i >= 249 else None,
                "per_rank": (sum(v < valuation[0] for v in history) / len(history) * 100, years) if valuation and valuation[0] and len(history) >= 240 else None,
                "avg_year": ((s.total[i] / s.total[0]) ** (1 / span) - 1) * 100 if span >= 5 else None, "years": span}

    def _suggest(self, symbol: str, r: dict[str, Any], plan: dict[str, Any] | None, learning: bool) -> dict[str, Any] | None:
        real = bool(not learning and plan and plan["ready"] and plan["single_stock_max"])
        base = plan["lump_etf"] if real else self.practice_view()["accounts"]["me"]["total"]
        shares = int(base * r["max_position_pct"] / 100 / r["close"])
        if not shares:
            return None
        cost, back = shares * r["close"], shares * r["stop"]
        loss = cost - back + engine.fee(r["close"], shares) + engine.fee(r["stop"], shares) + engine.tax(symbol, r["stop"], shares)
        who = "照你的計畫，最多買這麼多。" if real else "這是用你的假錢帳戶算的，練習時最多買這麼多。"
        return {"shares": shares, "cost": round(cost), "text": f"{who}跌到停損價賣掉，連費用大約賠 {loss:,.0f} 元，是總金額的 {loss / base * 100:.1f}%。"}

    def search(self, text: Any) -> list[dict[str, Any]]:
        text = str(text or "").strip().upper().replace("臺", "台")
        if not text:
            return []
        found = [c for s, c in self.names.items() if s.startswith(text) or text in c["name"].upper().replace("臺", "台")]
        found.sort(key=lambda c: (not c["symbol"].startswith(text), not c["name"].upper().replace("臺", "台").startswith(text), len(c["symbol"]), c["symbol"]))
        code = text.partition(".")[0]
        if not found and re.fullmatch(r"\d{4,6}[A-Z]?", code):  # 公司名單還沒下載好時，直接問交易所
            quotes = sources.fetch_quotes([f"{code}.TW", f"{code}.TWO"])
            self.quotes = self.quotes | quotes
            found = [{"symbol": q.symbol, "name": q.name, "industry": "ETF" if is_etf(q.symbol) else ""} for q in quotes.values()]
        return [{k: c[k] for k in ("symbol", "name", "industry")} for c in found[:8]]

    def sectors(self) -> dict[str, Any]:
        rows = self.store.rows("""SELECT i.day, i.name, i.market, i.pct, COALESCE(SUM(d.change_pct > 0), 0) AS up, COALESCE(SUM(d.change_pct < 0), 0) AS down
            FROM sector_index AS i LEFT JOIN companies AS c ON c.industry = i.name AND c.market = i.market LEFT JOIN daily AS d ON d.symbol = c.symbol AND d.day = i.day
            WHERE i.day = (SELECT MAX(day) FROM sector_index) GROUP BY i.market, i.name ORDER BY i.pct DESC""")
        return {"day": rows[0]["day"] if rows else None, "sectors": [{k: r[k] for k in ("name", "market", "pct", "up", "down")} for r in rows]}

    def sector(self, name: str, market: str) -> list[dict[str, Any]]:
        return self.store.rows("""SELECT d.symbol, c.name, d.close, d.change_pct AS pct, d.turnover FROM companies AS c JOIN daily AS d ON d.symbol = c.symbol
            WHERE c.industry = ? AND c.market = ? AND d.day = (SELECT MAX(day) FROM daily) ORDER BY d.turnover DESC""", (name, market))

    def proof(self) -> dict[str, Any]:
        return {k: v for k, v in self.study.items() if k != "model"} | {"record": self.record()}

    def ask_source(self, question: str, symbol: Any = None) -> str:
        """回答問題需要的全部事實，數字都先算好。"""
        plan = self.plan_result()
        if not symbol:
            return llm.general(self.today(seen=False), self.practice_view(), plan, self.study, question)
        stock = self.stock(symbol)
        position = self.practice.state("me")["positions"].get(symbol)
        return llm.facts(stock | {"price": self.price_of(symbol) or stock["bars"][-1][4], "position": position}, plan, question)
