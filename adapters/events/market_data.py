from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from models.events import BaseEvent


@dataclass(slots=True)
class OrderbookUpdated(BaseEvent):
    exchange: str = ""
    symbol: str = ""
    bids: list[tuple[float, float]] = field(default_factory=list)
    asks: list[tuple[float, float]] = field(default_factory=list)


@dataclass(slots=True)
class TradeExecuted(BaseEvent):
    exchange: str = ""
    symbol: str = ""
    price: float = 0.0
    quantity: float = 0.0
    side: str = ""


@dataclass(slots=True)
class TickerUpdated(BaseEvent):
    exchange: str = ""
    symbol: str = ""
    last_price: float = 0.0
    volume_24h: float = 0.0


@dataclass(slots=True)
class WebSocketHealthCheck(BaseEvent):
    exchange: str = ""
    connected: bool = False
    reconnect_count: int = 0
    message_rate: float = 0.0
    avg_latency_ms: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
