"""買賣引擎（純計算）：假錢帳戶、AI 示範帳戶和 10 年回推共用，錢只從這裡算。

帳本（trades）加上除權息與分割（events）就能重建任何一天的帳戶，沒有第二份記錄。
"""

from __future__ import annotations

import math

from stockmate.market import is_etf, price_limits, sell_tax_rate

START_CASH = 100_000
ETF = "0050.TW"
TEN_PCT_ETFS = (ETF, "006208.TW")  # 其他 ETF 可能買國外股票或放大漲跌，一天的漲跌限制比 10% 寬或沒有
FEE_RATE = 0.001425
STOCKS_MAX_PCT = 20  # 個股最多占「放進股市的錢」的兩成
ETF_MONTHS = 12  # 一開始的錢分 12 個月買進，不會剛好全買在最高點


def amount(price: float, shares: int) -> int:
    return math.floor(price * shares + 1e-6)


def fee(price: float, shares: int) -> int:
    """手續費 0.1425%，最少 1 元。shortcut: 沒算券商折扣，也沒算整股常見的最低 20 元，等使用者要填自己的券商再加。"""
    return max(1, math.floor(amount(price, shares) * FEE_RATE + 1e-6))


def tax(symbol: str, price: float, shares: int) -> int:
    return math.floor(amount(price, shares) * sell_tax_rate(symbol) + 1e-6)


# ------------------------------------------------------------ 帳本 → 帳戶


def events(symbol: str, dividends: dict[str, float], splits: dict[str, float]) -> list[tuple]:
    """除息與分割（含配股）事件 (day, symbol, 'cash'|'split', 數值)。

    dividends 是換算成現在股數的金額（同一天有配股時也已經換算），這裡乘回當時每股真正發的錢，因為帳本記的是當時的股數。
    """
    out = [(day, symbol, "cash", cash * math.prod(r for d, r in splits.items() if d >= day)) for day, cash in dividends.items()]
    return sorted(out + [(day, symbol, "split", ratio) for day, ratio in splits.items()])  # 同一天先發現金再配股


def carry_stop(stop: float | None, kind: str, value: float) -> float | None:
    """除息那天股價會扣掉股利、分割那天股價會照比例變小，停損價要跟著動。"""
    if not stop:
        return stop
    return round(max(stop - value, 0.01) if kind == "cash" else stop / value, 2)


def apply_event(state: dict, event: tuple) -> None:
    _, symbol, kind, value = event
    p = state["positions"].get(symbol)
    if not p:
        return
    p["stop"] = carry_stop(p["stop"], kind, value)
    if kind == "cash":
        state["cash"] += math.floor(p["shares"] * value + 1e-6)
    else:
        # shortcut: 不到 1 股的零頭直接捨去（實際上公司會折成現金，通常幾元）
        p["shares"] = math.floor(p["shares"] * value + 1e-6)
        if not p["shares"]:
            del state["positions"][symbol]
            return
        p["avg"] = p["cost"] / p["shares"]


def apply_trade(state: dict, t: dict) -> None:
    positions, symbol, shares = state["positions"], t["symbol"], t["shares"]
    p = positions.get(symbol)
    if t["side"] == "buy":
        cost = amount(t["price"], shares) + t["fee"]
        if shares <= 0 or cost > state["cash"] + cost * 0.05:
            raise ValueError(f"帳本有錯：{t['day']} 買進 {symbol} 的錢不夠")
        state["cash"] = max(0, state["cash"] - cost)  # 資料來源事後小改股利時，重算會差幾元，不能讓整個帳戶打不開
        p = positions.setdefault(symbol, {"shares": 0, "cost": 0, "avg": 0.0, "stop": None, "since": t["day"]})
        p["shares"] += shares
        p["cost"] += cost
        p["stop"], p["last"] = t.get("stop") or p["stop"], t["day"]
    else:
        # 資料來源事後小改配股比例時，重算的股數會差一點點；差太多才是真的賣超過
        if shares <= 0 or not p or shares - p["shares"] > max(1, shares * 0.005):
            raise ValueError(f"帳本有錯：{t['day']} 賣出 {symbol} 的股數比持有的多")
        state["cash"] = max(0, state["cash"] + amount(t["price"], shares) - t["fee"] - t["tax"])
        shares = min(shares, p["shares"])
        p["cost"] -= p["cost"] * shares / p["shares"]
        p["shares"] -= shares
        if not p["shares"]:
            del positions[symbol]
            return
    p["avg"] = p["cost"] / p["shares"]


def state(trades: list[dict], events: list[tuple] = ()) -> dict:
    """照日期重播：{"cash", "positions": {symbol: {shares, cost, avg, stop, since, last}}}。

    除息日以前就持有的才領得到股利，所以同一天先算事件再算買賣。
    """
    s = {"cash": START_CASH, "positions": {}}
    steps = [(e[0], 0, e) for e in events] + [(t["day"], 1, t) for t in trades]
    for _, is_trade, item in sorted(steps, key=lambda x: x[:2]):
        (apply_trade if is_trade else apply_event)(s, item)
    return s


def total(state: dict, prices: dict[str, float]) -> float:
    return state["cash"] + sum(p["shares"] * prices[symbol] for symbol, p in state["positions"].items())


# ------------------------------------------------------------ 下單與成交


def fill(order: dict, bar) -> float | None:
    """成交價，沒成交時是 None。bar 是整天的 K 棒（開盤前就掛好的單），或是盤中的即時報價（只看現在的價格）。"""
    side, limit = order["side"], order["limit_price"]
    if hasattr(bar, "prev_close"):
        if bar.price is None or not bar.open:
            return None
        price = low = high = bar.open if limit is None else bar.price
        if bar.prev_close and (not is_etf(order["symbol"]) or order["symbol"] in TEN_PCT_ETFS):
            down, up = price_limits(order["symbol"], bar.prev_close)
            if price >= up if side == "buy" else price <= down:
                return None  # 漲停時買不到，跌停時賣不掉
    else:
        _, price, high, low, _, volume = bar
        if not volume or high == low:
            return None  # 沒有成交，或整天只有一個價格：多半是漲跌停鎖住，實際上買賣不到
    if limit is None:
        return price
    if side == "buy":
        return min(limit, price) if low <= limit else None
    return max(limit, price) if high >= limit else None


def settle(state: dict, order: dict, price: float, day: str, events: list[tuple] = ()) -> dict | None:
    """成交後要記進帳本的一筆。隔天開盤可能比較貴，錢不夠就少買幾股；連 1 股都不行時是 None。

    events 是決定下單以後到成交當天的除權息與分割：停損價要換算；自動下的單（沒有限價）股數也要換算。
    """
    symbol, shares, stop, buying = order["symbol"], order["shares"], order.get("stop"), order["side"] == "buy"
    for _, changed, kind, value in events:
        if changed == symbol:
            stop = carry_stop(stop, kind, value)
            if kind == "split" and order.get("limit_price") is None:
                shares = math.floor(shares * value + 1e-6)
    if buying:
        shares = min(shares, int(state["cash"] / price))
        while shares > 0 and amount(price, shares) + fee(price, shares) > state["cash"]:
            shares -= 1
    else:
        shares = min(shares, state["positions"].get(symbol, {"shares": 0})["shares"])
    if shares <= 0:
        return None
    return {"day": day, "symbol": symbol, "side": order["side"], "shares": shares, "price": price, "fee": fee(price, shares),
            "tax": 0 if buying else tax(symbol, price, shares), "stop": stop, "reason": order["reason"]}


def demo_orders(state: dict, day: str, prices: dict[str, float], plan_share: float, candidates: list[dict], rules_passed: bool,
                *, stocks_max_pct: float = STOCKS_MAX_PCT, max_stocks: int = 2, etf_months: int = ETF_MONTHS) -> list[dict]:
    """收盤後決定隔天開盤要下的單。

    plan_share：總資產的幾 % 放進股市。prices：當天收盤價，要包含持有的、0050 和候選股。
    candidates：[{"symbol", "verdict", "stop", "max_position_pct"}]，照優先順序排，也要包含持有的個股；
    stop 和 max_position_pct 只有 verdict 是 enter 的才需要。
    """
    out = []

    def add(symbol: str, side: str, shares: int, reason: str, stop: float | None = None) -> None:
        out.append({"symbol": symbol, "side": side, "shares": shares, "limit_price": None, "stop": stop, "reason": reason})

    worth = total(state, prices)
    held = {s: p for s, p in state["positions"].items() if s != ETF}
    verdicts = {c["symbol"]: c["verdict"] for c in candidates}
    for symbol, p in held.items():
        if p["stop"] and prices[symbol] <= p["stop"]:
            add(symbol, "sell", p["shares"], f"跌到買進時就定好的停損價 {p['stop']:g} 元，照計畫賣出，不讓賠的錢變多")
        elif verdicts.get(symbol) == "avoid":
            add(symbol, "sell", p["shares"], "長期走勢轉為下跌，照規則賣出")

    cash = state["cash"]
    stocks_pct = plan_share * stocks_max_pct / 100 if rules_passed else 0
    room = worth * stocks_pct / 100 - sum(p["shares"] * prices[s] for s, p in held.items())
    slots = max_stocks - len(held)
    for c in candidates if rules_passed else ():
        symbol = c["symbol"]
        if slots <= 0 or c["verdict"] != "enter" or symbol in held or symbol == ETF:
            continue
        price = prices[symbol]
        shares = int(min(worth * min(c["max_position_pct"], stocks_pct / max_stocks) / 100, room, cash) / price)
        if shares < 1:
            continue
        add(symbol, "buy", shares, f"條件都達到了。萬一看錯，跌到 {c['stop']:g} 元就賣，最多大約賠總資金的 1%", c["stop"])
        slots, room, cash = slots - 1, room - shares * price, cash - shares * price

    etf, target = state["positions"].get(ETF), worth * (plan_share - stocks_pct) / 100
    have = etf["shares"] * prices[ETF] if etf else 0
    budget = min(target / etf_months, target - have, cash)
    if (not etf or etf["last"][:7] != day[:7]) and budget >= max(prices[ETF], worth * 0.01):  # 一個月買一次，太小筆就等下個月
        add(ETF, "buy", int(budget / prices[ETF]),
            f"每個月固定買一次 0050（一次買進台灣最大的 50 家公司）。目標占總資金 {plan_share - stocks_pct:.0f}%，現在占 {have / worth * 100:.0f}%")
    return out
