"""Yahoo Finance 真實市場資料轉接器（免 API Key）。"""

from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import quote as url_quote
from urllib.request import Request, urlopen

from app.adapters.base import Quote

DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) StockMate/1.0"
TAIPEI_TZ = timezone(timedelta(hours=8))


def _finite_positive_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val > 0 else None


def _finite_nonneg_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return int(val) if math.isfinite(val) and val >= 0 else None


def parse_yahoo_chart_payload(symbol: str, payload: dict[str, Any]) -> list[Quote]:
    """解析 Yahoo Finance `/v8/finance/chart` JSON 回應並轉為標準化 Quote 清單（含 meta 最新報價補齊）。"""
    chart = payload.get("chart") or {}
    if chart.get("error"):
        err = chart["error"]
        raise ValueError(f"Yahoo Finance 回傳錯誤：{err.get('description') or err}")

    results = chart.get("result") or []
    if not results:
        return []

    first = results[0]
    timestamps = first.get("timestamp") or []
    quote_block = ((first.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote_block.get("open") or []
    highs = quote_block.get("high") or []
    lows = quote_block.get("low") or []
    closes = quote_block.get("close") or []
    volumes = quote_block.get("volume") or []

    # 依時間戳記去重（若同一交易日同時含收盤與盤中最新點，保留較後面那筆）
    by_ts: dict[int, Quote] = {}
    # 記錄各台北交易日原始 timestamp 與非空 open，供 meta 補齊／更新同日 K 棒使用
    raw_day_ts: dict[date, int] = {}
    raw_day_open: dict[date, float] = {}
    for idx, ts in enumerate(timestamps):
        if ts is None:
            continue
        ts_int = int(ts)
        q_time = datetime.fromtimestamp(ts_int, tz=timezone.utc)
        tpe_day = q_time.astimezone(TAIPEI_TZ).date()
        raw_day_ts.setdefault(tpe_day, ts_int)

        o = opens[idx] if idx < len(opens) else None
        h = highs[idx] if idx < len(highs) else None
        l_val = lows[idx] if idx < len(lows) else None
        c = closes[idx] if idx < len(closes) else None
        v = volumes[idx] if idx < len(volumes) else None

        parsed_o = _finite_positive_float(o)
        if parsed_o is not None:
            raw_day_open.setdefault(tpe_day, parsed_o)

        # 跳過休市或尚未成交完成的殘缺 K 棒
        if any(x is None for x in (o, h, l_val, c)):
            continue

        by_ts[ts_int] = Quote(
            symbol=symbol,
            quote_time=q_time,
            open=round(float(o), 4),
            high=round(float(h), 4),
            low=round(float(l_val), 4),
            close=round(float(c), 4),
            volume=max(0, int(v)) if v is not None else 0,
            source="yahoo",
        )

    quotes = [by_ts[k] for k in sorted(by_ts.keys())]

    # 補齊或更新 meta.regularMarketPrice / regularMarketTime（解決日線陣列落後一天或盤中尚未更新問題）
    meta = first.get("meta") or {}
    rm_ts = _finite_nonneg_int(meta.get("regularMarketTime"))
    rm_price = _finite_positive_float(meta.get("regularMarketPrice"))
    if rm_ts and rm_price is not None:
        rm_dt = datetime.fromtimestamp(rm_ts, tz=timezone.utc)
        rm_tpe_day = rm_dt.astimezone(TAIPEI_TZ).date()
        rm_high = _finite_positive_float(meta.get("regularMarketDayHigh"))
        rm_low = _finite_positive_float(meta.get("regularMarketDayLow"))
        rm_vol = _finite_nonneg_int(meta.get("regularMarketVolume"))

        # 查找最後一筆同台北交易日 K 棒
        same_day_idx: int | None = None
        for idx in range(len(quotes) - 1, -1, -1):
            if quotes[idx].quote_time.astimezone(TAIPEI_TZ).date() == rm_tpe_day:
                same_day_idx = idx
                break

        if same_day_idx is not None:
            # 同一台北交易日：保留原 quote_time 與 open，原地更新最新 OHLCV（避免資料庫同日產生兩筆重複日線）
            existing = quotes[same_day_idx]
            open_p = existing.open
            high_candidates = [existing.high, open_p, rm_price]
            low_candidates = [existing.low, open_p, rm_price]
            if rm_high is not None:
                high_candidates.append(rm_high)
            if rm_low is not None:
                low_candidates.append(rm_low)
            high_p = round(max(high_candidates), 4)
            low_p = round(min(low_candidates), 4)
            close_p = round(rm_price, 4)
            vol = rm_vol if (rm_vol is not None and rm_vol > 0) else existing.volume
            quotes[same_day_idx] = Quote(
                symbol=symbol,
                quote_time=existing.quote_time,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=vol,
                source="yahoo",
            )
        elif not quotes or rm_tpe_day > quotes[-1].quote_time.astimezone(TAIPEI_TZ).date():
            # 更新的台北交易日：補上今日 K 棒
            open_p = raw_day_open.get(rm_tpe_day, rm_price)
            high_candidates = [open_p, rm_price]
            low_candidates = [open_p, rm_price]
            if rm_high is not None:
                high_candidates.append(rm_high)
            if rm_low is not None:
                low_candidates.append(rm_low)
            high_p = round(max(high_candidates), 4)
            low_p = round(min(low_candidates), 4)
            bar_time = (
                datetime.fromtimestamp(raw_day_ts[rm_tpe_day], tz=timezone.utc)
                if rm_tpe_day in raw_day_ts
                else rm_dt
            )
            if not quotes or bar_time > quotes[-1].quote_time:
                quotes.append(
                    Quote(
                        symbol=symbol,
                        quote_time=bar_time,
                        open=round(open_p, 4),
                        high=high_p,
                        low=low_p,
                        close=round(rm_price, 4),
                        volume=rm_vol if rm_vol is not None else 0,
                        source="yahoo",
                    )
                )

    return quotes


def parse_yahoo_events_payload(symbol: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """解析 Yahoo Finance `/v8/finance/chart` 回應中的除息（dividends）與除權／分割（splits）事件。"""
    chart = payload.get("chart") or {}
    if chart.get("error"):
        err = chart["error"]
        raise ValueError(f"Yahoo Finance 回傳錯誤：{err.get('description') or err}")

    results = chart.get("result") or []
    if not results:
        return []

    first = results[0] or {}
    events = first.get("events") or {}
    if not isinstance(events, dict):
        return []

    deduped: dict[tuple[str, str], dict[str, Any]] = {}

    def _iter_event_items(block: Any) -> list[tuple[Any, dict[str, Any]]]:
        if isinstance(block, dict):
            return [(k, v) for k, v in block.items() if isinstance(v, dict)]
        if isinstance(block, list):
            return [(None, v) for v in block if isinstance(v, dict)]
        return []

    def _extract_ts(raw_key: Any, item: dict[str, Any]) -> int | None:
        ts = _finite_nonneg_int(item.get("date"))
        if ts is not None:
            return ts
        if isinstance(raw_key, str) and raw_key.isdigit():
            return int(raw_key)
        return _finite_nonneg_int(raw_key)

    for raw_key, item in _iter_event_items(events.get("dividends")):
        ts = _extract_ts(raw_key, item)
        amount = _finite_positive_float(item.get("amount"))
        if ts is None or amount is None:
            continue
        ex_date = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TAIPEI_TZ).strftime("%Y-%m-%d")
        deduped[(ex_date, "DIVIDEND")] = {
            "symbol": symbol,
            "ex_date": ex_date,
            "action_type": "DIVIDEND",
            "amount": round(amount, 4),
            "ratio_text": None,
        }

    for raw_key, item in _iter_event_items(events.get("splits")):
        ts = _extract_ts(raw_key, item)
        numerator = _finite_positive_float(item.get("numerator"))
        denominator = _finite_positive_float(item.get("denominator"))
        if ts is None or numerator is None or denominator is None:
            continue
        ex_date = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TAIPEI_TZ).strftime("%Y-%m-%d")
        raw_ratio = item.get("splitRatio")
        ratio_text = str(raw_ratio).strip() if raw_ratio is not None and str(raw_ratio).strip() else f"{numerator:g}:{denominator:g}"
        deduped[(ex_date, "SPLIT")] = {
            "symbol": symbol,
            "ex_date": ex_date,
            "action_type": "SPLIT",
            "amount": round(numerator / denominator, 6),
            "ratio_text": ratio_text,
        }

    return [deduped[k] for k in sorted(deduped.keys())]


class YahooFinanceAdapter:
    """真實市場轉接器：透過 Yahoo Finance 公開圖表端點抓取歷史與最新日線報價。"""

    def __init__(
        self,
        *,
        timeout_sec: float = 10.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.timeout_sec = timeout_sec
        self._opener = opener or urlopen

    def fetch_history(self, symbol: str, *, range_str: str = "5y") -> tuple[list[Quote], list[dict[str, Any]]]:
        """一次取得還原分割後的日線與除權息事件；遇網路瞬斷重試一次。"""
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{url_quote(symbol, safe='')}"
            f"?range={range_str}&interval=1d&events=div,splits"
        )
        req = Request(url, headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"})
        for attempt in (0, 1):
            try:
                with self._opener(req, timeout=self.timeout_sec) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except HTTPError:
                raise
            except OSError:
                if attempt:
                    raise
                time.sleep(0.5)
        return parse_yahoo_chart_payload(symbol, payload), parse_yahoo_events_payload(symbol, payload)
