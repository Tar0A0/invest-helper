"""下載並更新 10 年回推用的研究資料：python -X utf8 -m stockmate.research [資料夾]

第一次要好幾個小時（FinMind 每小時限 300 次），之後每次只補新的日子。
隨時可以中斷，重跑會從沒做完的地方接下去（進度記在 synced 表）。
股價用官方原始成交價，再照官方的除權息、減資、分割結果還原；Yahoo 的舊資料錯漏太多，不能拿來回推。
"""

from __future__ import annotations

import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from stockmate import sources
from stockmate.market import INDEX, TAIPEI, is_etf
from stockmate.store import Store

ALWAYS = [INDEX, "0050.TW", "006208.TW", "2330.TW", "2317.TW"]
FIRST_YEAR, TOP = 2017, 60
START = "2015-12-01"  # 比回推起點早一年：半年線與營收年增率需要前一年的資料
PACE = 12.5  # FinMind 每小時上限 300 次

_last = 0.0


def patient(call, *args):
    """斷線就等一下再試；FinMind 額度用完時等 15 分鐘，連續重試會被封鎖。"""
    for attempt in range(1, 9):
        try:
            return call(*args)
        except OSError as e:
            wait = 900 if isinstance(e, sources.QuotaError) else 60
            print(f"  {e}，{wait} 秒後再試（第 {attempt} 次）", flush=True)
            time.sleep(wait)
    raise SystemExit("一直連不上，請晚點用同一個指令重跑，會從這裡接下去")


def finmind(call, *args):
    def paced():
        global _last
        time.sleep(max(0.0, _last + PACE - time.monotonic()))
        _last = time.monotonic()
        return call(*args)
    return patient(paced)


def now() -> datetime:
    return datetime.now(TAIPEI)


def mark(store: Store, key: str) -> None:
    store.save_rows("synced", [(key, now().isoformat(timespec="seconds"))])


def done(store: Store) -> set[str]:
    return {r["key"] for r in store.rows("SELECT key FROM synced")}


def build_universe(store: Store) -> None:
    """每年用前一年 12 月 5 個交易日合計成交金額最大的 60 檔普通股，包含後來下市的。"""
    known = {r["year"] for r in store.rows("SELECT DISTINCT year FROM universe")}
    years = [y for y in range(FIRST_YEAR, now().year + 1) if y not in known]
    if not years:
        return
    sampled = []  # 已入選的股票整個 12 月都有資料，只能加總抽到的日子，不然名單會偏向它們
    for day in [date(year - 1, 12, d) for year in years for d in (5, 10, 15, 20, 26)] + [now().date() - timedelta(days=1)]:
        while f"market prices {day}" not in done(store):
            rows = patient(sources.fetch_market_prices, day.isoformat())[0] if day.weekday() < 5 else []
            if rows:
                store.save_rows("daily", [(r[0], day.isoformat(), *r[1:]) for r in rows])
                mark(store, f"market prices {day}")
                print(f"官方收盤 {day}：{len(rows)} 檔", flush=True)
            else:  # 週末或國定假日，改用前一天
                day -= timedelta(days=1)
        sampled.append(day.isoformat())

    listed: dict[str, str] = {}  # 同一家公司可能從上櫃轉上市，用最後出現的市場
    for r in store.rows("SELECT DISTINCT symbol, day FROM daily ORDER BY day"):
        code, _, market = r["symbol"].partition(".")
        listed[code] = market
    for year in years:
        days = sorted({d for d in sampled[:-1] if d.startswith(f"{year - 1}-12-")})
        rows = store.rows(f"SELECT symbol, SUM(turnover) AS total FROM daily WHERE day IN ({', '.join('?' * len(days))}) GROUP BY symbol ORDER BY total DESC", days)
        codes = [c for c in (r["symbol"].split(".")[0] for r in rows) if re.fullmatch(r"[1-9]\d{3}", c) and not c.startswith("91")]
        store.save_rows("universe", [(year, f"{c}.{listed[c]}") for c in codes[:TOP]])


def download(store: Store, symbols: list[str]) -> None:
    """每檔的完整歷史，一檔一檔向 FinMind 查。"""
    ready = done(store)
    todo = [(s, k) for s in symbols for k in ("prices", "chips", "margin", "valuation", "revenue")
            if f"{k} {s}" not in ready and not (is_etf(s) and k in ("valuation", "revenue")) and (s != INDEX or k == "prices")]
    if todo:
        print(f"還要向 FinMind 查 {len(todo)} 次，大約 {len(todo) * PACE / 3600:.1f} 小時", flush=True)
    counts: dict[str, int] = {}
    for n, (symbol, kind) in enumerate(todo, 1):
        rows = finmind(sources.fetch_finmind, kind, symbol, START)
        store.save_rows("daily" if kind == "prices" else kind, [(symbol, *r) for r in rows])
        mark(store, f"{kind} {symbol}")
        counts[kind] = len(rows)
        if n == len(todo) or todo[n][0] != symbol:
            print(f"{symbols.index(symbol) + 1}/{len(symbols)} {symbol}：{counts}，還要 {(len(todo) - n) * PACE / 60:.0f} 分鐘", flush=True)
            counts = {}


def add_new_days(store: Store, symbols: list[str]) -> None:
    """上次之後的交易日，用整個市場的每日檔案補，不再問 FinMind。"""
    # 每檔下載時都有前一天為止的資料，所以從最早下載的那一天補起，中斷過或後來才加入的股票都不會缺日子
    if done_to := store.rows("SELECT at FROM synced WHERE key = 'days complete'"):
        first = date.fromisoformat(done_to[0]["at"]) + timedelta(days=1)
    else:
        first = date.fromisoformat(store.rows("SELECT MIN(at) AS at FROM synced WHERE key LIKE 'prices %'")[0]["at"][:10])
    wanted, months = set(symbols), {}
    for day in (first + timedelta(days=n) for n in range((now().date() - first).days)):
        text = day.isoformat()
        if text[:7] not in months:
            months[text[:7]] = {b[0]: b for b in patient(sources.fetch_official_month, INDEX, text[:7])}
            if not months[text[:7]]:  # 整個月都沒有大盤：這個月還沒開盤，或證交所這次沒給
                break
        if text not in months[text[:7]]:  # 休市；不記成已補齊，等後面有交易日補齊了才一起跨過
            continue
        files = {"daily": patient(sources.fetch_market_prices, text)[0]}
        for table, fetch in (("chips", sources.fetch_market_chips), ("margin", sources.fetch_market_margin), ("valuation", sources.fetch_market_valuation)):
            files[table] = patient(fetch, text)
        if not all(files.values()):
            print(f"{day} 的官方資料還沒公布完整，先補到前一天，之後重跑會接下去", flush=True)
            break
        for table, rows in files.items():
            store.save_rows(table, [(r[0], text, *r[1:]) for r in rows if r[0] in wanted])
        store.save_rows("daily", [(INDEX, text, None, *months[text[:7]][text][1:], None, None)])
        store.save_rows("synced", [("days complete", text)])
        print(f"補上 {day}", flush=True)
    store.save_rows("revenue", [r for r in patient(sources.fetch_latest_revenue) if r[0] in wanted])


def load_events(store: Store, codes: set[str]) -> list[tuple]:
    """官方的除權息、減資與分割結果，一年一年存。去年與今年每次重查；多了新股票才全部重查。"""
    with store.db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS events (symbol TEXT, day TEXT, cash REAL, ratio REAL)")
    ready = {(r["key"], r["at"]) for r in store.rows("SELECT key, at FROM synced WHERE key LIKE 'events %'")}
    for year in range(int(START[:4]), now().year + 1):
        key = (f"events {year}", str(len(codes)))
        if key in ready and year < now().year - 1:
            continue
        events = [e for e in patient(sources.fetch_events, year, codes) if e[0].split(".")[0] in codes]
        with store.db() as c:
            c.execute("DELETE FROM events WHERE day LIKE ?", (f"{year}-%",))
            c.executemany("INSERT INTO events VALUES (?, ?, ?, ?)", events)
            c.execute("INSERT OR REPLACE INTO synced VALUES (?, ?)", key)
        print(f"官方除權息與減資 {year}：{len(events)} 筆", flush=True)
    return [tuple(r.values()) for r in store.rows("SELECT symbol, day, cash, ratio FROM events")]


def build_bars(store: Store, symbols: list[str]) -> None:
    events = load_events(store, {s.split(".")[0] for s in symbols if s != INDEX})
    for symbol in symbols:
        raw = [tuple(r.values()) for r in store.rows("SELECT day, open, high, low, close, volume FROM daily WHERE symbol = ? ORDER BY day", (symbol,))]
        code = symbol.split(".")[0]  # 上櫃轉上市的股票，以前的事件在櫃買中心
        history = sources.adjust(raw, [e for e in events if e[0].split(".")[0] == code])
        store.save_history(symbol, history, now().isoformat(timespec="seconds"))
        for i, (old, new) in enumerate(zip(history.bars, history.bars[1:])):
            change = ((new[4] + history.dividends.get(new[0], 0)) / old[4] - 1) * 100
            if abs(change) > 10.6 and (i > 5 or raw[0][0] < "2016"):  # 漲跌限制是 10%，剛上市的前 5 天沒有限制
                print(f"  請檢查 {symbol} {old[0]} 到 {new[0]}：{old[4]} → {new[4]}（{change:+.1f}%）", flush=True)


def main(folder: str | Path = "data") -> None:
    store = Store(Path(folder) / "research.db")
    build_universe(store)
    # 入選年數多的先抓，中途就能先拿來試算
    picked = store.rows("SELECT symbol FROM universe GROUP BY symbol ORDER BY COUNT(*) DESC, symbol")
    symbols = list(dict.fromkeys(ALWAYS + [r["symbol"] for r in picked]))
    download(store, symbols)
    add_new_days(store, symbols)
    build_bars(store, symbols)
    mark(store, "research")
    print("研究資料已經是最新的", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:2])
