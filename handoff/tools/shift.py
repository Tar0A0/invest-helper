"""把時鐘撥回 12-23 晚上，用真實的 12-24 資料當成盤中報價，加速跑完一整個交易日和下一次開盤。不連網。"""
import sys, time, types, sqlite3, logging, threading
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from stockmate import service as S, sources, web
from stockmate.market import TAIPEI, INDEX
from stockmate.sources import History, Quote
from stockmate.store import Store
src = Store(Path(sys.argv[1])); data = Path(sys.argv[2])
T = lambda t: datetime.fromisoformat(t).replace(tzinfo=TAIPEI)
# (真實秒數長度, 起點, 倍速)
PLAN = [(70, T("2026-12-23T22:00"), 1), (450, T("2026-12-24T08:40"), 120), (60, T("2026-12-28T08:57"), 15)]
t0 = time.time()
def now():
    e = time.time() - t0
    for length, start, speed in PLAN:
        if e < length or length == PLAN[-1][0]: return start + timedelta(seconds=min(e, length) * speed)
        e -= length
def mono():
    return (now() - T("2026-12-20T00:00")).total_seconds()
S.now = now
S.time = types.SimpleNamespace(monotonic=mono, sleep=time.sleep, time=time.time)
S.notify = lambda title, text: print(f"NOTIFY {now():%m-%d %H:%M} {title}｜{text}", flush=True)
hist = {}
def full(s):
    if s not in hist:
        h = src.history(s)
        if not h.bars: raise ValueError("沒有這檔")
        d, o, hi, lo, c, v = h.bars[-1]
        assert d == "2026-12-24", (s, d)
        hist[s] = History(h.bars + [("2026-12-28", *(round(x * 1.01, 2) for x in (o, hi, lo, c)), v)], h.dividends, h.splits)
    return hist[s]
def fetch_history(s, years=10):
    h = full(s); n = now()
    return History([b for b in h.bars if T(b[0] + "T09:00") <= n], h.dividends, h.splits)
def quotes(symbols):
    n, out = now(), {}
    for s in symbols:
        try: bars = full(s).bars
        except (ValueError, AssertionError): continue
        k = max(i for i, b in enumerate(bars) if T(b[0] + "T09:00") <= n)
        d, o, hi, lo, c, v = bars[k]; f = min(1, max(0, (n - T(d + "T09:00")).total_seconds() / 16200))
        path = [(0, o), (.3, lo), (.7, hi), (1, c)]
        i = max(j for j in range(3) if path[j][0] <= f) if f < 1 else 2
        (a, x), (b, y) = path[i], path[i + 1]; p = round(x + (y - x) * (f - a) / (b - a), 2)
        seen = [q for g, q in path if g <= f] + [p]
        t = min(n, T(d + "T13:30")); out[s] = Quote(s, s, d, t.isoformat(), p, bars[k - 1][4], o, max(seen), min(seen), int(v * f))
    return out
ok = lambda day, clock: now() >= T(f"{day}T{clock}")
def prices(day):
    if day > "2026-12-24" or not ok(day, "14:35"): return [], {}, []
    rows = [tuple(r.values()) for r in src.rows("SELECT symbol,name,open,high,low,close,volume,turnover,change_pct FROM daily WHERE day=?", (day,))]
    if not rows:  # 沒存到官方檔案的那天，用日線湊出來
        for r in src.rows("SELECT a.symbol, a.open, a.high, a.low, a.close, a.volume, (SELECT close FROM bars b WHERE b.symbol=a.symbol AND b.day<a.day ORDER BY b.day DESC LIMIT 1) AS p FROM bars a WHERE a.day=? AND a.symbol!='^TWII'", (day,)):
            rows.append((r["symbol"], r["symbol"], r["open"], r["high"], r["low"], r["close"], r["volume"], r["close"] * r["volume"], round((r["close"] / r["p"] - 1) * 100, 2)))
        return rows, {"TW": {"up": 500, "down": 1000, "flat": 100, "limit_up": 3, "limit_down": 9}}, []
    b = {r["market"]: {k: r[k] for k in ("up","down","flat","limit_up","limit_down")} for r in src.rows("SELECT * FROM breadth WHERE day=?", (day,))}
    return rows, b, [tuple(r.values()) for r in src.rows("SELECT market,name,close,pct FROM sector_index WHERE day=?", (day,))]
def file(table, cols, clock):
    return lambda day: [tuple(r.values()) for r in src.rows(f"SELECT {cols} FROM {table} WHERE day=?", (day,))] if ok(day, clock) else []
sources.fetch_history, sources.fetch_quotes, sources.fetch_market_prices = fetch_history, quotes, prices
sources.fetch_market_chips, sources.fetch_market_margin, sources.fetch_market_valuation = file("chips","symbol,foreign_net,trust_net","18:05"), file("margin","symbol,balance","21:05"), file("valuation","symbol,per,pbr,yield","16:40")
sources.fetch_official_month = lambda s, m: []
sources.fetch_warnings = lambda: [tuple(r.values()) for r in src.rows("SELECT * FROM warnings")]
sources.fetch_exdates = lambda: [tuple(r.values()) for r in src.rows("SELECT * FROM exdates")]
sources.fetch_holidays = lambda y: {r["day"]: r["name"] for r in src.rows("SELECT * FROM holidays WHERE substr(day,1,4)=?", (str(y),))}
sources.fetch_companies = lambda: [tuple(r.values()) for r in src.rows("SELECT symbol,name,industry,market FROM companies")]
sources.fetch_latest_revenue = lambda: []
sources.fetch_finmind = lambda *a: []
sources.fetch_breadth = lambda s: {"at": now().isoformat(), "up": 900, "down": 700, "flat": 200, "limit_up": 1, "limit_down": 0}
logging.Formatter.formatTime = lambda self, r, f=None: f"{now():%m-%d %H:%M:%S}"
web.main(8132, data)
