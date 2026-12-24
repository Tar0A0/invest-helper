"""把資料來源、儲存與分析接起來，並在背景更新。網路與計算都不會擋住畫面的請求。"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, datetime, time as clock, timedelta
from pathlib import Path
from typing import Any

from stockmate import llm, sources
from stockmate.analysis import ENTER, Series, market_trend, report
from stockmate.market import INDEX, TAIPEI, is_trading_day, last_settled_day, round_down_to_tick, session
from stockmate.notify import notify
from stockmate.store import Store

log = logging.getLogger("stockmate")
SYMBOL = re.compile(r"\^TWII|\d{4,6}[A-Z]?\.(TW|TWO)")
PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
UPDATED = 3  # 結束代碼：程式改版，請 __main__ 重開
TRACKED = (5, 20, 60)
RETRY_SECONDS = 1800  # 資料來源還沒更新時，多久再試一次


def now() -> datetime:
    return datetime.now(TAIPEI)


def load_study(path: Path) -> dict[str, Any]:
    """隨程式附的檢驗結果，或每週自動重做的那份，取較新的。"""
    shipped = json.loads((PACKAGE / "study.json").read_text(encoding="utf-8"))
    try:
        local = json.loads(path.read_text(encoding="utf-8"))
        return local if local.keys() == shipped.keys() and local["to"] > shipped["to"] else shipped
    except (OSError, ValueError, AttributeError):
        return shipped


def code_files() -> dict[str, float]:
    return {p.name: p.stat().st_mtime for p in PACKAGE.glob("*.py")}


def run_python(*args: str, timeout: float) -> None:
    subprocess.run([sys.executable, "-X", "utf8", *args], cwd=ROOT, check=True, capture_output=True, timeout=timeout,
                   stdin=subprocess.DEVNULL,  # 沿用 __main__ 的管線會卡住
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Service:
    def __init__(self, store: Store, supervised: bool = False) -> None:
        self.store = store
        self.supervised = supervised  # 有 __main__ 看著，才可以為了改版而結束自己
        self.code = code_files()
        self.answering: set[Any] = set()  # 正在回答的 AI 請求
        self.study_path = store.path.with_name("study.json")
        self.study = load_study(self.study_path)
        self.quotes: dict[str, sources.Quote] = {}
        self.errors: dict[str, str] = {}
        self.viewed = INDEX
        self.sector_job: dict[str, Any] = {"running": False, "done": 0, "total": 0, "error": None}
        self.holidays = {r["day"]: r["name"] for r in store.rows("SELECT * FROM holidays")}
        self.digest_error: str | None = None
        self._predictions_checked: str | None = None
        self.wake = threading.Event()
        self._sector_lock = threading.Lock()
        self._sync_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._tried: dict[str, float] = {}
        self._cache: dict[str, tuple[Any, Series, dict[str, Any]]] = {}

    # ------------------------------------------------------------ 背景更新

    def run_forever(self) -> None:
        """即時報價與停損提醒自己一條執行緒，不會被要跑幾十秒的工作拖慢。"""
        first = True
        while True:
            self.wake.clear()
            self._run(("休市表", self._update_holidays), ("即時報價", self._update_quotes), ("歷史股價", self._update_history), ("類股", self._update_sectors))
            if first:  # 等休市表與歷史股價就緒，慢的工作才開始
                threading.Thread(target=self._run_slow_forever, daemon=True).start()
                first = False
            self.wake.wait(20)

    def _run_slow_forever(self) -> None:
        while True:
            self._run(("預測成績", self._track_predictions), ("注意股與處置股", self._update_warnings), ("除權息", self._update_exdates),
                      ("選股", self._scan), ("判斷改變通知", self._notify_changes), ("AI 重點", self._write_digest), ("準確度檢驗", self._update_study), ("程式", self._apply_new_code))
            time.sleep(20)

    def _run(self, *steps: tuple[str, Any]) -> None:
        for label, step in steps:
            try:
                if step() is not False:  # False 代表這次跳過沒做，之前的錯誤要留著
                    self.errors.pop(label, None)
            except Exception as exc:  # 背景執行緒不能因為單一來源失敗就停掉
                log.warning("%s更新失敗：%s", label, exc)
                self.errors[label] = f"{label}更新失敗，稍後會自動再試"

    def _due(self, key: str, seconds: float) -> bool:
        if time.monotonic() - self._tried.get(key, -1e9) < seconds:
            return False
        self._tried[key] = time.monotonic()
        return True

    def _update_holidays(self) -> bool | None:
        today = now().date()
        for year in {today.year, (today + timedelta(days=14)).year}:
            if not any(d.startswith(str(year)) for d in self.holidays):
                if not self._due(f"holidays{year}", RETRY_SECONDS):
                    return False
                days = sources.fetch_holidays(year)
                with self.store.db() as c:
                    c.executemany("INSERT OR REPLACE INTO holidays VALUES (?, ?)", days.items())
                self.holidays = {**self.holidays, **days}

    def _symbols(self) -> list[str]:
        return list(dict.fromkeys([INDEX, *(w["symbol"] for w in self.watchlist()), *self.holdings(), self.viewed]))

    def _update_quotes(self) -> bool | None:
        wanted = self._symbols()
        opened = self.session()["state"] == "open"
        if opened or any(s not in self.quotes for s in wanted) or self._due("quotes", 300):
            self.quotes = {**self.quotes, **sources.fetch_quotes(wanted)}
            self._check_stops()
            return None
        return False

    def _check_stops(self) -> None:
        for symbol, held in self.holdings().items():
            if held["rights"]:
                self._alert_once(f"rights {symbol} {held['rights']}", f"{self.name_of(symbol)} 除權，請重新記買進價",
                                 "公司發了股票，股價按比例下降是正常的，不是大跌。舊的停損價已經不準，停損提醒先暫停，請用券商 App 上調整後的成本價重新記一次。")
            q = self.quotes.get(symbol)
            if q and q.price and q.day == now().date().isoformat() and q.price <= held["stop"]:
                self._alert_once(f"stop {symbol} {q.day}", f"{q.name} 跌到停損價",
                                 f"現在 {q.price:g}，停損價 {held['stop']:g}（買進價 {held['price']:g}）。照原本的計畫，這時該考慮賣出。")

    def _alert_once(self, key: str, title: str, text: str) -> None:
        with self.store.db() as c:
            is_new = c.execute("INSERT OR IGNORE INTO alerts VALUES (?)", (key,)).rowcount
        if is_new:
            notify(title, text)

    def _update_history(self) -> None:
        self.analysis(INDEX)
        failed = []

        def one(symbol: str) -> None:
            try:
                self.analysis(symbol)
            except (OSError, ValueError, RuntimeError) as exc:
                log.warning("%s 歷史更新失敗：%s", symbol, exc)
                failed.append(symbol)

        with ThreadPoolExecutor(3) as pool:
            waiting = [r["symbol"] for r in self.store.rows("SELECT DISTINCT symbol FROM predictions WHERE due IS NULL")]
            list(pool.map(one, dict.fromkeys([*self._symbols()[1:], *waiting])))  # 移出自選的也要對完答案，成績才不會挑過
        if failed:
            raise RuntimeError("、".join(failed))

    def _update_sectors(self) -> None:
        ready_at = datetime.combine(last_settled_day(now(), self.holidays), clock(14, 30), TAIPEI)
        updated = self._sectors_updated()
        if (not updated or updated < ready_at <= now()) and self._due("sectors", RETRY_SECONDS):
            self.refresh_sectors()

    def _every_two_hours(self, key: str, load: Any) -> Any:
        if not self._due(key, 7200):
            return None
        try:
            return load()
        except Exception:
            self._tried[key] += RETRY_SECONDS - 7200  # 失敗時早一點再試
            raise

    def _update_exdates(self) -> bool | None:
        rows = self._every_two_hours("exdates", sources.fetch_exdates)
        today = now().date()
        if rows is not None:
            with self.store.db() as c:
                c.execute("DELETE FROM exdates WHERE day > ?", (today.isoformat(),))  # 日期可能更改，未來的整批換掉
                c.executemany("INSERT OR REPLACE INTO exdates VALUES (?, ?, ?, ?)", rows)
        following = today + timedelta(days=1)
        while not is_trading_day(following, self.holidays):
            following += timedelta(days=1)
        mine = {*(w["symbol"] for w in self.watchlist()), *self.holdings()}
        for r in self.store.rows("SELECT * FROM exdates WHERE day = ?", (following.isoformat(),)):
            if r["symbol"] in mine:
                self._alert_once(f"ex {r['symbol']} {r['day']}", f"{self.name_of(r['symbol'])} {r['day'][5:]} 除{r['kind']}",
                                 f"當天股價會先扣掉{f'每股 {r["cash"]:g} 元股利' if r['cash'] else '要發的股利或股票'}，看起來下跌是正常的，不是大跌。")
        return False if rows is None else None

    def _update_warnings(self) -> bool | None:
        rows = self._every_two_hours("warnings", lambda: [w for market, kind in sources.WARNING_URLS for w in sources.fetch_warnings(market, kind)])
        if rows is None:
            return False
        with self.store.db() as c:
            c.executemany("INSERT OR REPLACE INTO warnings VALUES (?, ?, ?, ?, ?)", rows)
            c.execute("DELETE FROM warnings WHERE end < ?", ((now().date() - timedelta(days=30)).isoformat(),))

    def warnings(self) -> dict[str, dict[str, Any]]:
        """目前有效的警示：處置到結束日為止，注意股以該市場最近一次公布的為準。同時有兩種時以處置為主。"""
        settled = last_settled_day(now(), self.holidays)
        previous = last_settled_day(datetime.combine(settled, clock(0), TAIPEI), self.holidays)  # 當天的名單晚上才公布，之前先沿用前一天的
        rows = self.store.rows("""SELECT * FROM warnings AS w WHERE (kind = 'punish' AND end >= ?) OR (kind = 'notice' AND start >= ? AND start =
                               (SELECT MAX(start) FROM warnings WHERE kind = 'notice' AND (symbol LIKE '%.TWO') = (w.symbol LIKE '%.TWO'))) ORDER BY kind, start""",
                               (now().date().isoformat(), previous.isoformat()))
        return {r["symbol"]: r for r in rows}

    def _track_predictions(self) -> None:
        """每個交易日收盤後記下自選股的價格區間，之後不再更改；到期時和實際收盤價比對。"""
        settled = last_settled_day(now(), self.holidays).isoformat()
        rows = []
        for symbol in [INDEX, *(w["symbol"] for w in self.watchlist())]:
            cached = self._cache.get(symbol)
            if cached and cached[2]["as_of"] == settled and cached[2]["verdict"]:  # 資料落後時不記，避免變成事後預測
                r = cached[2]
                rows += [(symbol, settled, f["days"], r["close"], f["low"], f["high"]) for f in r["forecast"] if f["days"] in TRACKED]
        with self.store.db() as c:
            c.executemany("INSERT OR IGNORE INTO predictions (symbol, day, days, close, low, high) VALUES (?, ?, ?, ?, ?, ?)", rows)
        synced = self.store.rows("SELECT MAX(synced_at) AS t FROM sync")[0]["t"]
        if synced == self._predictions_checked:  # 沒有新股價，答案不會變；預測累積多了逐筆查很慢
            return
        for p in self.store.rows("SELECT * FROM predictions WHERE due IS NULL"):
            later = self.store.rows("SELECT day, close FROM bars WHERE symbol = ? AND day >= ? ORDER BY day LIMIT ?", (p["symbol"], p["day"], p["days"] + 1))
            if len(later) == p["days"] + 1 and later[0]["day"] == p["day"]:
                actual = later[-1]["close"] * p["close"] / later[0]["close"]  # 期間內若分割，換算回預測當時的價格
                with self.store.db() as c:
                    c.execute("UPDATE predictions SET due = ?, actual = ? WHERE symbol = ? AND day = ? AND days = ?",
                              (later[-1]["day"], round(actual, 2), p["symbol"], p["day"], p["days"]))
        self._predictions_checked = synced

    def track_record(self) -> dict[str, Any]:
        spans = {r["days"]: r for r in self.store.rows(
            "SELECT days, COUNT(*) AS made, COUNT(due) AS checked, COALESCE(SUM(actual BETWEEN low AND high), 0) AS hits FROM predictions GROUP BY days")}
        return {"since": self.store.rows("SELECT MIN(day) AS d FROM predictions")[0]["d"], "spans": spans}

    def _sectors_updated(self) -> datetime | None:
        updated = self.store.rows("SELECT MAX(updated_at) AS t FROM sectors")[0]["t"]
        return datetime.fromisoformat(updated) if updated else None

    def _scan(self) -> bool | None:
        """每個交易日收盤後，從成交最熱絡的 200 檔股票（不含 ETF）找出條件符合的。"""
        day = last_settled_day(now(), self.holidays)
        updated = self._sectors_updated()
        if (not updated or updated < datetime.combine(day, clock(14, 30), TAIPEI) or self.sector_job["running"]
                or self.store.rows("SELECT 1 FROM scans WHERE day = ?", (day.isoformat(),))):
            return False
        market = market_trend(self.store.history(INDEX)[0])
        if day.isoformat() not in market or not self._due("scan", RETRY_SECONDS):  # 大盤當天的資料還沒到，晚點再選
            return False
        stocks = self.store.rows("SELECT symbol, name, MAX(turnover) FROM sector_stocks WHERE symbol GLOB '[1-9][0-9][0-9][0-9].*' "
                                 "AND turnover > 0 GROUP BY symbol ORDER BY 3 DESC LIMIT 200")
        warned = self.warnings()

        def check(stock: dict[str, Any]) -> tuple | bool:
            try:
                bars, _ = sources.fetch_history(stock["symbol"], 2)  # 判斷只需要最近一年多
            except (OSError, ValueError):
                return False
            bars = [b for b in bars if b[0] <= day.isoformat()]
            if not bars or bars[-1][0] != day.isoformat():
                return False
            series = Series(stock["symbol"], bars, {}, market)
            if not series.verdicts[-1] or stock["symbol"] in warned or not all(ok for k, ok in series.checks(len(bars) - 1).items() if k != "market"):
                return True
            r = report(series)
            return stock["symbol"], stock["name"], r["close"], series.turnover[-1], r["stop"], r["verdict"] == ENTER

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(check, stocks))
        checked = [r for r in results if r]
        if len(checked) < len(stocks) * 0.8 or not checked:
            raise RuntimeError(f"{len(stocks)} 檔只查到 {len(checked)} 檔")
        with self.store.db() as c:
            c.execute("DELETE FROM picks")
            c.executemany("INSERT INTO picks VALUES (?, ?, ?, ?, ?, ?)", [r for r in checked if r is not True])
            c.execute("INSERT INTO scans VALUES (?, ?)", (day.isoformat(), len(checked)))

    def _summary(self) -> tuple[list[str], list[str]]:
        """（大盤與有變化的股票各一行事實, 需要留意的變化）。都由程式算出，AI 只負責改寫成文字。"""
        facts, events, warnings = [], [], self.warnings()
        holdings, today = self.holdings(), now().date()
        for item in [{"symbol": INDEX, "name": "加權指數"}, *self.watchlist()]:
            symbol, name, cached = item["symbol"], item["name"], self._cache.get(item["symbol"])
            if not cached or not cached[2]["verdict"]:
                continue
            series, r = cached[1], cached[2]
            before, held, notes = series.verdicts[-2], holdings.get(symbol), []
            traded = INDEX not in self._cache or r["as_of"] == self._cache[INDEX][2]["as_of"]  # 停牌時不要把舊的變化當成今天的
            if traded and before and before != r["verdict"]:
                notes.append(f"判斷從「{llm.LABELS[before]}」變成「{llm.LABELS[r['verdict']]}」")
            if held and held["rights"]:
                notes.append("除權後股價按比例下降是正常的，舊的停損價已經不準，請用券商 App 上調整後的成本價重新記一次買進價")
            elif traded and held and r["close"] <= held["stop"]:
                notes.append(f"收盤 {r['close']:g}，已跌到你的停損價 {held['stop']:g}，照原本的計畫該考慮賣出")
            if w := warnings.get(symbol):
                notes.append("被列為注意股，最近交易異常，風險比較高，還沒買的先不要急著買" if w["kind"] == "notice" else f"是處置股，交易所限制買賣到 {w['end']}，想賣時不一定能馬上賣掉")
            for e in self.store.rows("SELECT * FROM exdates WHERE symbol = ? AND day > ? AND day <= ?", (symbol, today.isoformat(), (today + timedelta(days=7)).isoformat())):
                notes.append(f"{e['day']} 才除{e['kind']}，到那天股價會先扣掉股利，那天看起來下跌是正常的，和今天的漲跌無關")
            events += [f"{name}：{n}" for n in notes]
            if not notes and symbol != INDEX:  # 沒有變化的股票不給 AI，它會湊出「今天適合買」這種建議
                continue
            move = (series.close[-1] / series.close[-2] - 1) * 100
            today_move = f"收盤 {r['close']:g}，今天{'漲' if move >= 0 else '跌'} {abs(move):.1f}%" if traded else "今天沒有交易資料"
            facts.append(f"{name}：{today_move}，{'；'.join(notes)}")
        return facts, events

    def _day_complete(self, day: date) -> bool:
        """大盤與自選股當天的資料都到了。停牌的股票不會有資料，所以自選股只等到 16:00。"""
        late = [s for s in [INDEX, *(w["symbol"] for w in self.watchlist())] if (c := self._cache.get(s)) and c[2]["as_of"] != day.isoformat()]
        return INDEX in self._cache and INDEX not in late and (not late or now() >= datetime.combine(day, clock(16), TAIPEI))

    def _notify_changes(self) -> None:
        """收盤後判斷有改變的自選股，合成一則通知。"""
        day = last_settled_day(now(), self.holidays)
        if not self._day_complete(day):
            return
        changed = [f"{w['name']}：「{llm.LABELS[before]}」變成「{llm.LABELS[r['verdict']]}」" for w in self.watchlist() if (c := self._cache.get(w["symbol"]))
                   and (r := c[2])["verdict"] and r["as_of"] == day.isoformat() and (before := c[1].verdicts[-2]) and before != r["verdict"]]
        if changed:
            more = f"，還有 {len(changed) - 3} 檔" if len(changed) > 3 else ""  # Windows 通知放不下太多字
            self._alert_once(f"verdict {day}", f"{day:%m-%d} 收盤，{len(changed)} 檔自選股的判斷改變", "\n".join(changed[:3]) + more)

    def _write_digest(self) -> None:
        day = last_settled_day(now(), self.holidays)
        if (now() < datetime.combine(day, clock(14, 45), TAIPEI) or not self._day_complete(day)
                or self.store.rows("SELECT 1 FROM digests WHERE day = ?", (day.isoformat(),))):
            return
        facts, events = self._summary()
        if not events or not self._due("digest", RETRY_SECONDS):  # 沒有變化時不叫 AI 寫，它會硬湊出不恰當的建議
            return
        # shortcut: 只取前 30 檔，避免超過模型一次能讀的長度；自選股更多時要分批
        source = f"日期：{day} 收盤\n" + "\n".join(facts[:31])
        try:
            text = "".join(llm.stream(f"資料：\n{source}\n\n問題：{llm.DIGEST}{'；'.join(events)}")).strip()
        except llm.LLMError as exc:  # AI 是選用功能，沒開只在重點頁說明，不算更新失敗
            self.digest_error = str(exc)
            return
        self.digest_error = None
        with self.store.db() as c:
            c.execute("INSERT OR REPLACE INTO digests VALUES (?, ?, ?)", (day.isoformat(), text, json.dumps(llm.unknown_numbers(text, source))))

    def today(self) -> dict[str, Any]:
        scan = self.store.rows("SELECT * FROM scans ORDER BY day DESC LIMIT 1")
        digest = self.store.rows("SELECT * FROM digests ORDER BY day DESC LIMIT 1")
        warned = self.warnings()  # 選股之後才公布的警示也要排除
        return {"digest": digest[0] | {"unknown": json.loads(digest[0]["unknown"])} if digest else None, "digest_error": self.digest_error,
                "events": self._summary()[1], "as_of": self._cache[INDEX][2]["as_of"] if INDEX in self._cache else None,
                "scan": scan[0] if scan else None, "picks": [p for p in self.store.rows("SELECT * FROM picks ORDER BY ready DESC, turnover DESC, symbol") if p["symbol"] not in warned],
                "outcomes": self.study["outcomes"]}

    def _update_study(self) -> bool | None:
        """每週收盤後重做一次，用另一個行程計算，畫面不會變慢。"""
        settled = last_settled_day(now(), self.holidays)
        if self.session()["state"] == "open" or settled - date.fromisoformat(self.study["to"]) < timedelta(days=7) or not self._due("study", 6 * 3600):
            return False
        run_python("-m", "stockmate.study", str(self.study_path), timeout=300)
        self.study = load_study(self.study_path)

    def _apply_new_code(self) -> None:
        current = code_files()
        if not self.supervised or current == self.code or time.time() - max(current.values()) < 5 or self.answering or self.sector_job["running"]:
            return
        run_python("-c", "import stockmate.web", timeout=30)  # 新程式有錯就繼續用舊的
        log.info("偵測到新版程式")
        os._exit(UPDATED)

    def version(self) -> str:
        static = max(p.stat().st_mtime for p in (PACKAGE / "static").iterdir())
        return f"{max(self.code.values())}-{static}"

    def refresh_sectors(self) -> None:
        with self._sector_lock:
            if self.sector_job["running"]:
                return
            self.sector_job = {"running": True, "done": 0, "total": 0, "error": None}
        threading.Thread(target=self._load_sectors, daemon=True).start()

    def _load_sectors(self) -> None:
        job, loaded, failed = self.sector_job, [], 0
        try:
            for total, sector, stocks in sources.fetch_all_sectors():
                job["total"], job["done"] = total, job["done"] + 1
                if stocks is None:
                    failed += 1
                else:
                    loaded.append((sector, stocks))
            if failed > len(loaded):
                raise RuntimeError(f"{failed} 個類股抓取失敗")
            self.store.save_sectors(loaded, now().isoformat(timespec="seconds"))
        except Exception as exc:
            log.warning("類股更新失敗：%s", exc)
            job["error"] = "類股更新失敗，畫面上仍是上次的資料。請稍後再按一次更新。"
        finally:
            job["running"] = False

    # ------------------------------------------------------------ 歷史與分析

    def _sync(self, symbol: str) -> None:
        with self._sync_locks[symbol]:
            expected = last_settled_day(now(), self.holidays)
            last = self.store.rows("SELECT MAX(day) AS d FROM bars WHERE symbol = ?", (symbol,))[0]["d"]
            if last and (last >= expected.isoformat() or not self._due(f"history {symbol}", RETRY_SECONDS)):
                return
            try:
                bars, dividends = sources.fetch_history(symbol)
                bars = [b for b in bars if b[0] <= expected.isoformat()]  # 盤中那根還沒走完，不拿來判斷
                if not bars:
                    raise ValueError(f"查不到 {symbol} 的歷史股價")
            except (OSError, ValueError):
                if last:
                    log.warning("%s 歷史沒有更新，先用到 %s 的資料", symbol, last)
                    return
                raise
            bars = self._fill_gaps(symbol, bars, expected)
            self.store.save_history(symbol, bars, dividends, now().isoformat())

    def _fill_gaps(self, symbol: str, bars: list[sources.Bar], expected: date) -> list[sources.Bar]:
        """Yahoo 有時漏掉最近的交易日，用證交所或櫃買中心的官方資料補上。"""
        # shortcut: 官方價格沒有還原分割，若缺漏剛好碰上分割會有跳空；Yahoo 補齊後隔天會自動更正
        have = {b[0] for b in bars}
        recent = [expected - timedelta(days=n) for n in range(10)]
        missing = {d.isoformat() for d in recent if is_trading_day(d, self.holidays)} - have
        missing = {d for d in missing if d > bars[0][0]}
        for month in {d[:7] for d in missing}:
            try:
                bars = bars + [b for b in sources.fetch_official_month(symbol, month) if b[0] in missing]
            except (OSError, ValueError) as exc:
                log.warning("%s %s 官方日成交抓取失敗：%s", symbol, month, exc)
        return sorted(bars)

    def analysis(self, symbol: str) -> tuple[Series, dict[str, Any]]:
        self._sync(symbol)
        if symbol != INDEX:
            self._sync(INDEX)
        stamps = {r["symbol"]: r["synced_at"] for r in self.store.rows("SELECT * FROM sync WHERE symbol IN (?, ?)", (symbol, INDEX))}
        cached = self._cache.get(symbol)
        if cached and cached[0] == stamps:
            return cached[1], cached[2]
        market = {} if symbol == INDEX else market_trend(self.store.history(INDEX)[0])
        bars, dividends = self.store.history(symbol)
        if market and bars:
            market.setdefault(bars[-1][0], market[max(market)])  # 大盤當天的資料晚到時先沿用前一天，否則會被當成轉弱
        series = Series(symbol, bars, dividends, market)
        result = report(series)
        self._cache[symbol] = (stamps, series, result)
        return series, result

    # ------------------------------------------------------------ 給畫面的資料

    def session(self) -> dict[str, str]:
        index = self.quotes.get(INDEX)
        return session(now(), self.holidays, index.day if index else None)

    def watchlist(self) -> list[dict[str, Any]]:
        return self.store.rows("SELECT symbol, name FROM watchlist ORDER BY id")

    def holdings(self) -> dict[str, dict[str, Any]]:
        """買進紀錄。停損價會扣掉買進後已除息的現金股利，否則除息日會誤報。"""
        today = now().date().isoformat()
        out = {}
        for h in self.store.rows("SELECT * FROM holdings"):
            args = (h["symbol"], h["day"], today)
            cash = {r["day"]: r["cash"] or 0 for r in self.store.rows("SELECT day, cash FROM exdates WHERE symbol = ? AND day > ? AND day <= ?", args)}
            cash |= {r["day"]: r["amount"] for r in self.store.rows("SELECT day, amount FROM dividends WHERE symbol = ? AND day > ? AND day <= ?", args)}
            rights = self.store.rows("SELECT MAX(day) AS day FROM exdates WHERE symbol = ? AND day > ? AND day <= ? AND kind LIKE '%權%'", args)[0]["day"]
            # 除權（發股票）後股價按比例下降，舊的停損價不能用：設成 0 就不會誤報，等使用者重新記買進價
            out[h["symbol"]] = h | {"stop": 0 if rights else round(h["stop"] - sum(cash.values()), 2), "dividends": round(sum(cash.values()), 4), "rights": rights}
        return out

    def buy(self, symbol: str, price: Any) -> None:
        """記下買進價並固定停損價，只用來提醒。"""
        # shortcut: 股票分割後買進價與停損價不會跟著換算，分割後要重新記一次
        if check_symbol(symbol) == INDEX:
            raise ValueError("加權指數不能買進")
        if not isinstance(price, (int, float)) or not math.isfinite(price) or not 0 < price < 1_000_000:
            raise ValueError("買進價請輸入大於 0 的數字")
        result = self.analysis(symbol)[1]
        if not result["verdict"]:
            raise ValueError("這檔的歷史太短，算不出停損價")
        stop = round_down_to_tick(symbol, price * result["stop"] / result["close"])
        with self.store.db() as c:
            c.execute("INSERT OR REPLACE INTO holdings VALUES (?, ?, ?, ?)", (symbol, now().date().isoformat(), price, stop))
            c.execute("DELETE FROM alerts WHERE key LIKE ?", (f"stop {symbol} %",))  # 更正買進價後，當天要能再通知
        self.watch(symbol)

    def sold(self, symbol: str) -> None:
        with self.store.db() as c:
            c.execute("DELETE FROM holdings WHERE symbol = ?", (check_symbol(symbol),))

    def live(self) -> dict[str, Any]:
        rows, warnings = [], self.warnings()
        for item in [{"symbol": INDEX, "name": "加權指數"}, *self.watchlist()]:
            cached = self._cache.get(item["symbol"])
            rows.append(item | {"verdict": cached and cached[2]["verdict"], "as_of": cached and cached[2]["as_of"], "warning": warnings.get(item["symbol"], {}).get("kind")})
        return {"session": self.session(), "watchlist": rows, "holdings": self.holdings(), "quotes": {s: asdict(q) for s, q in self.quotes.items()},
                "sector_job": self.sector_job, "errors": list(self.errors.values()), "version": self.version(),
                "today": self.store.rows("SELECT (SELECT MAX(day) FROM scans) AS scan, (SELECT MAX(day) FROM digests) AS digest")[0]}

    def name_of(self, symbol: str) -> str:
        if q := self.quotes.get(symbol):
            return q.name
        rows = self.store.rows("SELECT name FROM watchlist WHERE symbol = ? UNION ALL SELECT name FROM sector_stocks WHERE symbol = ? LIMIT 1", (symbol, symbol))
        return rows[0]["name"] if rows else symbol

    def stock(self, symbol: str) -> dict[str, Any]:
        self.viewed = check_symbol(symbol)
        if symbol not in self.quotes:
            try:
                self.quotes = {**self.quotes, **sources.fetch_quotes([symbol])}
            except (OSError, ValueError) as exc:
                log.warning("%s 報價抓取失敗：%s", symbol, exc)  # 沒有即時價仍可分析
        return self.analysis(symbol)[1] | {"name": self.name_of(symbol), "warning": self.warnings().get(symbol), "held": self.holdings().get(symbol),
                                         "exdate": next(iter(self.store.rows("SELECT * FROM exdates WHERE symbol = ? AND day >= ? ORDER BY day LIMIT 1", (symbol, now().date().isoformat()))), None)}

    def backtest(self, symbol: str) -> dict[str, Any]:
        series, result = self.analysis(check_symbol(symbol))
        return {"name": self.name_of(symbol), "backtest": series.backtest(), "study": self.study, "record": self.track_record()}

    def search(self, text: str) -> list[dict[str, str]]:
        text = text.strip().upper()
        if not text:
            return []
        found = self.store.rows(
            "SELECT DISTINCT symbol, name FROM sector_stocks WHERE instr(symbol, ?) = 1 OR instr(upper(name), ?) ORDER BY length(symbol), symbol LIMIT 8",
            (text, text))
        code = text.partition(".")[0]
        if not found and re.fullmatch(r"\d{4,6}[A-Z]?", code):
            quotes = sources.fetch_quotes([f"{code}.TW", f"{code}.TWO"])
            self.quotes = {**self.quotes, **quotes}
            found = [{"symbol": q.symbol, "name": q.name} for q in quotes.values()]
        return found

    def watch(self, symbol: str) -> None:
        if check_symbol(symbol) == INDEX:
            raise ValueError("加權指數固定顯示，不用加入自選")
        with self.store.db() as c:
            c.execute("INSERT OR IGNORE INTO watchlist (symbol, name) VALUES (?, ?)", (symbol, self.name_of(symbol)))
        self.wake.set()

    def unwatch(self, symbol: str) -> None:
        with self.store.db() as c:
            c.execute("DELETE FROM watchlist WHERE symbol = ?", (check_symbol(symbol),))

    def sectors(self) -> list[dict[str, Any]]:
        return self.store.rows("SELECT * FROM sectors ORDER BY avg_pct DESC")

    def sector(self, key: str) -> list[dict[str, Any]]:
        return self.store.rows("SELECT symbol, name, price, pct, turnover FROM sector_stocks WHERE key = ? ORDER BY pct DESC", (key,))


def check_symbol(symbol: Any) -> str:
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
        raise ValueError("股票代號格式不正確，例如 2330.TW")
    return symbol
