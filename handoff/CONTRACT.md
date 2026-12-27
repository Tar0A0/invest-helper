# 股伴 rebuild: team contract

Worktree: `D:/anti-scam-invest-rebuild` (branch `rebuild`). Approved plan: `handoff/PLAN.md` (read it first).
Old version (read-only reference; the user may run it on port 8000): `D:/anti-scam-invest`.

## Rules for everybody
- Python 3.12 **standard library only**, vanilla JS, no build step, no new dependency. `encoding="utf-8"` everywhere. Run Python with `-X utf8`.
- All code is written new. Do not copy old files. The old code and `D:/anti-scam-invest/tests/test_stockmate.py` are a list of *behaviours and known traps*, use them as a spec.
- Edit only the files you own. If you need a change in somebody else's file or in this contract, say so in your final report; if it blocks you, message the lead (`main`).
- NEVER write to, or run the app against, `D:/anti-scam-invest/**`. NEVER touch `data/market.db`, `data/stockmate.db` there (copy first if you need one, into the scratchpad). Never stop a process you did not start. Port 8000 is the user's; use 8131+ .
- No git commands that change state (add/commit/checkout/stash). The lead commits.
- Do not print `.env`. Do not send user name, email or project name to any service. Generic browser User-Agent. No API sign-ups, no tokens.
- Smallest complete change (ponytail): no speculative options, no wrappers for later, comments only for the non-obvious why (in Traditional Chinese, like the old code), `# shortcut: <limit>，<when to upgrade>` where a known limit is accepted. Never cut validation at trust boundaries, error handling, data safety, accessibility.
- Everything the user reads is Traditional Chinese (Taiwan), plain words for someone who never bought a stock. No jargon without an immediate plain explanation. Never promise profit.
- Non-trivial logic leaves tests in `tests/` (unittest, no network, temp dirs). Your tests file is yours alone. Test runs must finish in seconds. For independent slow things run them in parallel, but max ~3 requests/s per host, and TWSE (`www.twse.com.tw`) max 1 request per 2 s.
- Temp files: outside the project folder. Delete nothing you did not create.
- Final report to lead: what is done, what you verified and how (real numbers), what is NOT done or uncertain, contract deviations. Short.

## Ownership
| file | owner |
|---|---|
| `stockmate/__init__.py`, `market.py`, `sources.py`, `store.py`, `tests/test_data.py`, `data/research.db` | data |
| `stockmate/rules.py`, `forecast.py`, `engine.py`, `study.py`, `study.json`, `tests/test_analysis.py` | analysis |
| `stockmate/lessons.json`, `plan.py`, `tests/test_teaching.py` | teaching |
| `stockmate/service.py`, `web.py`, `coach.py`, `llm.py`, `notify.py`, `__main__.py`, `啟動股伴.bat`, `tests/test_app.py`, `tests/ai_exam.py` | backend |
| `stockmate/static/*` | ui |
| `README.md`, integration | lead |

## Symbols, units, time
- Symbol: `2330.TW` (listed), `8069.TWO` (OTC), index `^TWII`. Regex `\^TWII|\d{4,6}[A-Z]?\.(TW|TWO)`.
- Days are ISO strings in Taipei time. Percent values are percent numbers (1.8 means 1.8%). Volumes are shares (股) except `margin.balance` (張). Money NT$.
- `Bar = (day, open, high, low, close, volume)`; prices split-adjusted, NOT dividend-adjusted.

## market.py
`TAIPEI, INDEX, is_trading_day(day, holidays), next_trading_day(day, holidays), session(now, holidays, index_date=None) -> {"state": "open|closed", "label"}`, `last_settled_day(now, holidays)` (bar complete after 14:05), `is_etf(symbol)`, `sell_tax_rate(symbol)`, `tick(symbol, price)`, `round_down_to_tick(symbol, price)`, `price_limits(symbol, prev_close) -> (down, up)` (10%, tick rounded).

## sources.py (network + parsing; parsing functions separate and tested)
- `fetch_quotes(symbols) -> dict[str, Quote]` (TWSE MIS; Quote: symbol,name,day,time,price|None,prev_close,open,high,low,volume)
- `fetch_history(symbol, years=10) -> History(bars, dividends: dict[day, cash], splits: dict[day, ratio])` Yahoo. Raises ValueError when the symbol is unknown.
- `fetch_official_month(symbol, "YYYY-MM") -> list[Bar]` fills days that Yahoo misses.
- `fetch_fundamentals(symbol, start="2016-12-01") -> dict(chips=[(day, foreign_net, trust_net)], margin=[(day, balance)], valuation=[(day, per|None, pbr|None, yield|None)], revenue=[(month "YYYY-MM", amount)], earnings=[(quarter_end_day, eps)])` FinMind, one request per dataset. ETFs simply give empty lists for what does not exist. FinMind limit is 300 requests/hour per IP: raise `QuotaError(OSError)` on 402/403/429 so that callers wait; a burst of 4xx gets the IP banned, so never retry these immediately.
- Whole-market daily files for one day, TWSE + TPEX merged: `fetch_market_prices(day) -> (rows [(symbol, name, open, high, low, close, volume, turnover, change_pct)], breadth {"TW": {...}, "TWO": {...}}, sector_index [(market, name, close, pct)])`, `fetch_market_chips(day)`, `fetch_market_margin(day)`, `fetch_market_valuation(day)` (same row shapes as above with symbol first). Return empty when not published yet; raise on a changed format.
- `fetch_latest_revenue() -> [(symbol, month, amount)]` (whole market).
- `fetch_breadth() -> {"at": iso, "up": n, "down": n, "flat": n} | None`: number of listed stocks up/down DURING the session, if a public source exists (look at mis.twse.com.tw / www.twse.com.tw). If none exists say so in the report.
- `fetch_companies() -> [(symbol, name, industry_name, market)]` incl. ETFs (industry "ETF"). Industry names in Chinese, not codes.
- `fetch_warnings()`, `fetch_exdates() -> [(symbol, day, kind, cash|None, stock_rate|None)]` (stock_rate: new shares per held share, 0.05 = 每千股配 50 股), `fetch_holidays(year)`.

## store.py
`Store(path, old=None)`; `.db()` context manager (short connection, WAL, commit/rollback), `.rows(sql, args) -> list[dict]`, `.save_history(symbol, History, at)` (replace all: Yahoo restates after splits), `.history(symbol) -> History`, `.save_rows(table, rows)` (INSERT OR REPLACE), `.inputs(symbol) -> Inputs` for analysis (below). A new DB gets the old user's watchlist, holdings and predictions from `old` (`market.db`, opened `mode=ro`; if that is missing the default watchlist: 0050 元大台灣50, 006208 富邦台50, 2330 台積電, 2317 鴻海). Never write to the old file.

```sql
bars(symbol, day, open, high, low, close, volume, PK(symbol, day)) WITHOUT ROWID
dividends(symbol, day, amount, PK)      splits(symbol, day, ratio, PK)
chips(symbol, day, foreign_net, trust_net, PK)      margin(symbol, day, balance, PK)
valuation(symbol, day, per, pbr, yield, PK)          revenue(symbol, month, amount, PK)     earnings(symbol, day, eps, PK)
synced(key PK, at)                       -- e.g. 'history 2330.TW', 'fundamentals 2330.TW', 'market prices 2026-12-24'
companies(symbol PK, name, industry, market)
daily(symbol, day, name, open, high, low, close, volume, turnover, change_pct, PK(symbol, day))   -- whole market, last 40 days kept
breadth(day, market, up, down, flat, limit_up, limit_down, PK(day, market))
sector_index(day, market, name, close, pct, PK(day, market, name))
warnings(symbol, kind 'notice|punish', start, end, text, PK(symbol, kind, start))
exdates(symbol, day, kind, cash, stock_rate, PK(symbol, day))      holidays(day PK, name)
forecasts(symbol, day, days, close, est_pct, up_pct, low, high, due, actual, PK(symbol, day, days))   -- est_pct/up_pct NULL for imported old rows
analyses(symbol, day, stage 'close|night', data JSON, PK(symbol))     -- latest automatic analysis for every analysed stock (own + top 200)
jobs(name, day, at, note, PK(name, day))   -- which automatic step is finished for which trading day (catch-up after the PC was off)
digests(day PK, text, unknown)           alerts(key PK)
watchlist(id INTEGER PK, symbol UNIQUE, name)
holdings(symbol PK, day, price, stop)    -- the user's REAL purchases, only for reminders
settings(key PK, value JSON)             -- 'plan_answers', 'lessons' {id: {"score":, "at":}}
orders(id INTEGER PK, account 'me|demo', symbol, side 'buy|sell', shares, limit_price|NULL (NULL = open price), stop|NULL (copied to trades.stop when filled), placed_at, day, status 'waiting|filled|expired|cancelled', reason, trade_id)
trades(id INTEGER PK, account, day, at, symbol, side, shares, price, fee, tax, stop, reason, review JSON)  -- append-only ledger
equity(account 'me|demo|etf', day, cash, total, PK(account, day))
universe(year, symbol, PK)               -- only in research.db
```
`data/research.db` = same schema, holds the 10-year research data.

`Inputs` (dataclass in store.py): `symbol, bars, dividends, splits, chips: dict[day,(foreign,trust)], margin: dict[day,balance], valuation: dict[day,(per,pbr,yield)], revenue: list[(available_day, yoy_pct)] (available = 10th of the month after `month`, moved to the next day so it is never seen early), earnings: list[(available_day, quarter_end, eps)] (legal deadlines: Q1 05-15, Q2 08-14, Q3 11-14, Q4 next 03-31), market: list[Bar] (index)`.

## rules.py (pure)
`Series(inputs)` with indicators; `verdict(i) -> 'enter|wait|avoid'`; `checks(i) -> [{"key","ok","title","detail","need","why"}]`; `stop_price`, `max_position_pct` (loss at stop ≤ 1% of total money, never > 10% for one stock). Day i only uses data available on day i.

## forecast.py (pure)
- `FEATURES: list[(key, group_label_zh)]`, `features(series, i) -> list[float]` (missing = 0 after standardising, ETFs and top-200 stocks without long histories must work).
- `past_moves(series) -> {"5": pct|None, "20":, "60":, "250":, "up_days20":, "down_days20":, "vs_market20": pct_points, "worst_drop_pct":}`
- `estimate(series, model) -> [{"days": 5|20|60, "est_pct", "up_pct", "low", "high", "low_pct", "high_pct", "reasons": [{"label","pct"}], "trusted": bool}]` reasons = the 3 largest contributions, already in plain Chinese with direction, e.g. "營收比去年多 12%".

## engine.py (pure; used by the 10-year replay, the demo account and the practice account)
- `fee(price, shares)` 0.1425% min 1 NT$ (odd-lot minimum; brokers differ), `tax(symbol, price, shares)`.
- `state(trades, events) -> {"cash", "positions": {symbol: {"shares","cost","avg","stop","since"}}}` from the ledger + dividends/splits/stock dividends; start cash 100000. No other source of truth.
- `fill(order, bar|quote) -> price|None` limit rules (buy fills when low ≤ limit at min(limit, open), sell mirrored; limit NULL = open).
- `demo_orders(state, day, prices, plan_share, candidates, rules_passed) -> list[order]`: monthly 0050 purchases for the ETF part, stocks only if `rules_passed` and ≤ 20% in total, max 2, sell on stop/avoid. Decided after the close, filled at the NEXT day's open.

## study.py
`python -m stockmate.study [data_dir]` reads `research.db` (tops it up from `assistant.db` + Yahoo when present), writes `<data_dir>/study.json` (default: the shipped `stockmate/study.json`). Exits with a clear message when research.db is missing.
```jsonc
{"to": "2026-12-24", "from": "2017-..", "stocks": 170, "delisted": 12,
 "model": {"5": {"mean":[..],"sd":[..],"coef":[..],"intercept":..,"resid":[101 quantiles, standardised]}, "20": {...}, "60": {...}},
 "forecast_test": {"5": {"from":"2019-01-..","n":..,"direction_pct":..,"always_up_pct":..,"mae_pct":..,"zero_mae_pct":..,"mean_mae_pct":..,"hit_pct":..,"t":..,"passed":false}, "20":{}, "60":{}},
 "rules": {"conditions":[{"key","title","design_excess_pct","verify_excess_pct","verify_t","used":true}], "design":{"from","to","enter":{"days","mean_pct","up_pct","excess_pct","t"},"all":{...}}, "verify":{same}, "passed": false},
 "replay": {"from","to","stocks_used":false,"demo":{"return_pct","drawdown_pct","trades"},"etf":{"return_pct","drawdown_pct"},"rules":{"return_pct","drawdown_pct"},"curve":[["2017-01-03",0,0,0], ...max 200 points: day, demo %, only-0050 %, stock-rules-only %]},
 "etf": {"worst_drop_pct": 34.0, "worst_from":"..","worst_to":"..","years": 10, "avg_year_pct": ..}}
```
Protocol (fixed before looking at results): universe per year = the 60 most traded common stocks of the previous December (incl. later delisted); conditions chosen on 2017–2021 only; 2022–now looked at once; decisions after the close, filled next open, costs included; significance clustered by date. `passed` for forecasts: MAE lower than both naive guesses AND direction better than always-up with t ≥ 2. `passed` for rules: verify-period replay of the rules beats only-0050 on return, or has clearly better return per drawdown, stated precisely in code BEFORE running.

## plan.py (pure)
`QUESTIONS` (the 5 questions with id, text, type, options/limits, help) and `make_plan(answers, etf) -> {"ready": bool, "headline", "steps":[{"title","text"}], "stock_pct", "keep_cash", "monthly_etf", "lump_etf", "single_stock_max", "stocks_max_pct": 20|0, "worst_case": {"pct","amount"}, "math":[str], "cautions":[str]}`. Validates answers (ValueError with a Chinese message). Question ids: `savings` (NT$ now), `monthly` (NT$ per month that can be invested), `buffer` (yes/no six months of living costs, NOT counted in savings), `years` ("0-3","3-5","5-10","10+"), `loss` (10|20|30|50 percent acceptable drop).

## lessons.json
`[{"id":"what-is-stock","title","minutes":3,"goal","cards":[{"title","text","example"?}],"quiz":[{"q","options":[3],"answer":0-2,"why"}],"practice":{"label","href"},"sources":[{"title","url"}]}]` 8 lessons in the plan's order. Text may contain these placeholders, filled by the server: `{{p0050}} {{p2330}} {{lot2330}}` (1000 shares) `{{odd2330}}` (10 shares) `{{fee10000}} {{drop0050}}` (10-year worst fall in %) `{{year0050}}` (average yearly return %). hrefs use the UI routes below.

## HTTP API (JSON; errors are `{"error": "中文訊息"}` with 4xx/5xx). Only 127.0.0.1/localhost Host + Origin.
- `GET /api/live` → `{"version","session":{"state","label"},"errors":[str],"quotes":{symbol:{price,prev_close,pct,day,time,name}},"watchlist":[{"symbol","name","verdict"|null,"as_of","warning":null|"notice"|"punish"}],"breadth":{"day","at","live":bool,"up","down","flat","limit_up","limit_down"}|null,"holdings":{symbol:{day,price,stop,rights}},"stamp": "changes whenever /api/today would change", "work": str|null (what is running automatically now, e.g. "正在分析 200 檔股票，已完成 120 檔")}`
- `GET /api/today` → `{"day","stage","task":{"title","why","label","href"},"breadth":{...,"text":"漲的比跌的多，1.6 倍"},"index":{"close","pct"},"mine":[ROW],"top":[ROW×5],"bottom":[ROW×5],"analysed":200,"trusted":{"5":bool,"20":bool,"60":bool},"accuracy":{"20":{"direction_pct","always_up_pct","mae_pct","zero_mae_pct","hit_pct"}},"events":[str],"digest":{"day","text","unknown":[str]}|null,"digest_error":str|null,"demo":{"day","actions":[{"text","reason"}],"next":str}}`; ROW = `{"symbol","name","price","pct" (today),"past20","est":{"5":ESTIMATE,"20":..,"60":..},"verdict","warning"}`, ESTIMATE = the forecast.estimate item
- `GET /api/stock?symbol=` → `{"symbol","name","as_of","market","industry","kind":"etf|stock|index","warning":{...}|null,"exdate":{...}|null,"held":{...}|null,"watched":bool, "steps":[{"key":"what","title","verdict_text","facts":[{"label","value","note","tone":"good|bad|plain"}],"text"}, "earn", "price", "move", "decide" ], "past":{...past_moves}, "forecast":[ESTIMATE...], "accuracy":{...}, "record":{"5":{"made","checked","direction_pct","hit_pct"},..}, "verdict","checks":[...], "stop","stop_pct","max_position_pct","suggest":{"shares","cost","text"}|null, "learning_only":bool, "bars":[[day,o,h,l,c,v,ma20,ma60]...≤250]}`
- `GET /api/search?q=` → `[{"symbol","name","industry"}]` ≤ 8
- `GET /api/lessons` → `{"lessons":[lesson with placeholders filled + "score":null|0-3]}`; `POST /api/lesson {"id","score"}`
- `GET /api/plan` → `{"questions":QUESTIONS,"answers":null|{...},"plan":null|PLAN}`; `POST /api/plan {"answers"}` → same as GET
- `GET /api/practice` → `{"accounts":{"me"|"demo"|"etf":{"total","cash","profit_pct","since"}},"positions":[{"symbol","name","shares","avg","price","value","profit_pct","stop"}] (me),"demo_positions":[...],"orders":[{"id","symbol","name","side","shares","limit","status","day","reason"}],"trades":[{"account","day","symbol","name","side","shares","price","fee","tax","reason","review":{"good":[str],"risk":[str]}|null}],"curve":[[day,me,demo,etf] percent]}`
- `POST /api/order {"symbol","side","shares","limit"}` → `{"id","text"}`; `POST /api/order/cancel {"id"}`
- `GET /api/sectors` → `{"day","sectors":[{"name","market","pct","up","down"}]}`, `GET /api/sector?name=&market=` → `[{"symbol","name","close","pct","turnover"}]`
- `GET /api/proof` → study.json without `model` + `"record"` (live forecast scores)
- `POST /api/watch|unwatch {"symbol"}`, `POST /api/buy {"symbol","price"}` (real purchase reminder), `POST /api/sold {"symbol"}`
- `POST /api/ask {"question","symbol"?}` → NDJSON stream `{"t":text}`… then `{"done":true,"unknown":[…]}` or `{"error"}`

UI routes: `#today`, `#learn`, `#learn/<id>`, `#practice`, `#practice/<symbol>` (order form prefilled), `#look`, `#look/<symbol>`, `#plan`.

## Automatic schedule (backend)
Open session: quotes ~20 s, breadth, practice orders filled, stop alerts. ≥14:05 bars; ≥14:30 market prices → analysis (own, 0050, 006208, top 200 by turnover) stage `close`; evening when chips and margin of the day are published (poll every 30 min from 16:30) → stage `night`, then demo orders for the next day, digest by the local AI. Next open: demo fills. Due day: forecasts checked. Weekly: study in a separate process; the new model replaces the old only if its test MAE is not worse. Every step is keyed in `jobs` by trading day; missed days are caught up at start.

## Addenda (lead)
- plan.QUESTIONS items: `{"id","type":"money","min","max","text","help"}` or `{"id","type":"choice","options":[{"value","label"}],"text","help"}`. Answers must keep the JSON type: money and `loss` numbers, `buffer` "yes"/"no", `years` string.
- Lesson placeholders are filled with bare numbers (thousands separators, no unit); `{{fee10000}}` = 14; `{{year0050}}` = average yearly return.
- plan.make_plan: `single_stock_max` is 0 for somebody without savings.
- Odd lots: orders from 08:30, first match 09:00 (since 2026-12-07).
- From ui, binding for backend: (1) `accuracy` in /api/today and /api/stock has all three keys "5","20","60". (2) steps: every step has verdict_text, facts, text; the UI ignores `facts` of `move` (drawn from past, forecast, accuracy, record, bars) and `decide` must not repeat checks/stop/max_position/suggest in its facts. (3) Too little history: `est` = {} or missing horizons, `forecast` = []; before the first analysis `day`/`stage` null and lists empty. (4) warning {"kind","start","end","text"}, exdate {"day","kind","cash","stock_rate"}, held {"day","price","stop","rights"}, accounts.*.since = ISO day. (5) `stamp` also changes when any order fills, expires or is cancelled. (6) static/*.js are ES modules: Content-Type text/javascript, Cache-Control no-cache. Simple POSTs may return {"ok":true}, optional "text" is shown to the user.
- research.db: `bars` are provisional (Yahoo) until data reports "bars final"; Yahoo misses splits / has wrong bars around old OTC ex-dates, so final bars come from FinMind raw prices + official ex-right tables.

## Notes from analysis (binding for backend)
- The current `stockmate/study.json` is provisional (key `"partial"`): for development only. The final one comes tonight; same shape. ETFs and the index have their own scores in `forecast_test[h]["etf"]`: use those as `accuracy`/`trusted` for 0050, 006208.
- `forecast.estimate(series, study["model"])` returns [] below 61 bars. Estimates include dividends: score due forecasts with `forecast.realised(series, day, days)`, never raw closes.
- History needed: bars 121 (half-year feature) / 251 (one-year), `verdict` None below 140 bars; chips ≥ 15 of the last 20 trading days; margin 21 trading days; valuation one row within 5 trading days; revenue 15 months of amounts (18 for its change). Missing features count as average. A stock (not ETF) with missing data for a condition is never "enter".
- engine: build events with `engine.events(symbol, dividends, splits)`; fill with `fill`, then `settle(state, order, price, day)` returns the ledger row and trims shares to the cash left. Orders placed before the open: pass the day's bar; with a live quote a limit order only sees the current price. Order dict: {symbol, side, shares, limit_price, stop, reason}.
- `demo_orders`: plan_share 0-100, stocks at most 20% of that share; `prices` must include 0050, everything held and every candidate; candidates `{symbol, verdict, stop, max_position_pct}` sorted by 20-day turnover, including held stocks. The "only 0050" account is the same call with `**study.ETF_ONLY`.
- `max_position_pct` is for single stocks, never apply it to 0050. The 10-year replay assumes a 100% stock-market share: say so where it is compared with a smaller plan.
- `study.py <folder>` first runs `research.main(folder)`, so the weekly run needs `research.db` in that folder; without it skip the weekly step and say so once.

## Notes from data (binding for backend)
- `fetch_breadth(symbols)` takes the list of listed stocks: 11 requests, ~10 s; every ~5 minutes is enough, not every 20 s. Never tried in an open market yet.
- Evening files: institutional trades 18:00, again 20:00 with block trades; margin ~21:00. Fetch chips again when margin appears.
- Ex-dates on a typhoon/closed day take effect on the NEXT trading day: do not compare `exdates.day` with the exact day only.
- kind 權 with stock_rate 0 = cash capital increase: the holder's shares do not change. Imported predictions may have empty `due`.
- `price_limits` is 10% for everything; foreign and leveraged ETFs have wider or no limits, so do not reject orders for them on that ground wrongly.
- `fetch_latest_revenue` also returns the same month of last year. research.db has an extra table `events`; `research.main(folder)` adds only new days.

## API addition for the redesign (lead)
- ROW in /api/today (mine, top, bottom) and items of `watchlist` in /api/live get `"spark": [closes of the last 30 trading days, oldest first]` ([] when unknown).
