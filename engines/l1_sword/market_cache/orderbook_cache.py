from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

from adapters.events import OrderbookUpdated


@dataclass(slots=True)
class OrderBookSnapshot:
    symbol: str
    bids: list[tuple[float, float]] = field(default_factory=list)
    asks: list[tuple[float, float]] = field(default_factory=list)
    timestamp: datetime | None = None


class OrderBookCache:
    """Async lock-protected in-memory orderbook cache for paper simulator reads."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._snapshots: dict[str, OrderBookSnapshot] = {}

    async def on_orderbook(self, event: OrderbookUpdated) -> None:
        async with self._lock:
            self._snapshots[event.symbol] = OrderBookSnapshot(
                symbol=event.symbol,
                bids=list(event.bids),
                asks=list(event.asks),
                timestamp=event.timestamp,
            )

    async def get(self, symbol: str) -> OrderBookSnapshot | None:
        async with self._lock:
            snap = self._snapshots.get(symbol)
            if snap is None:
                return None
            return OrderBookSnapshot(
                symbol=snap.symbol,
                bids=list(snap.bids),
                asks=list(snap.asks),
                timestamp=snap.timestamp,
            )
