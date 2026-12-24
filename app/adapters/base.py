"""各行情來源共用的日線格式。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Quote:
    """標準化單筆 K 線報價結構，所有資料源轉接器皆須轉換為此格式。"""

    symbol: str
    quote_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    source: str = "yahoo"
