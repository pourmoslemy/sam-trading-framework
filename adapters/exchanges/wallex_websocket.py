from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from adapters.events import OrderbookUpdated, TickerUpdated, TradeExecuted
from adapters.exchanges.base_websocket import BaseWebSocket


class WallexWebSocket(BaseWebSocket):
    def __init__(
        self,
        *,
        event_bus,
        symbols: list[str],
        channels: list[str],
        url: str = "wss://api.wallex.ir/ws",
        max_attempts: int = 10,
        backoff_base: float = 2.0,
        max_delay: float = 60.0,
        connect_impl: Any | None = None,
    ) -> None:
        super().__init__(
            event_bus=event_bus,
            exchange="wallex",
            url=url,
            symbols=symbols,
            channels=channels,
            max_attempts=max_attempts,
            backoff_base=backoff_base,
            max_delay=max_delay,
            connect_impl=connect_impl,
        )

    def _build_subscribe_payload(self, channels: list[str]) -> dict[str, Any] | None:
        return {
            "type": "subscribe",
            "channels": channels,
        }

    async def handle_message(self, message: dict[str, Any]) -> None:
        channel = str(message.get("channel", ""))
        data = message.get("data", {})
        if not channel:
            return

        if channel.startswith("orderbook."):
            symbol = channel.split(".", 1)[1]
            bids = _levels(data.get("bids", data.get("bid", [])))
            asks = _levels(data.get("asks", data.get("ask", [])))
            evt = OrderbookUpdated(
                exchange="wallex",
                symbol=symbol,
                bids=bids,
                asks=asks,
                timestamp=_parse_ts(data.get("timestamp")),
            )
            await self._event_bus.publish("orderbook", evt)
            return

        if channel.startswith("trades."):
            symbol = channel.split(".", 1)[1]
            trades = data if isinstance(data, list) else data.get("latestTrades", [data]) if isinstance(data, dict) else [data]
            for t in trades:
                evt = TradeExecuted(
                    exchange="wallex",
                    symbol=symbol,
                    price=float(t.get("price", 0.0)),
                    quantity=float(t.get("quantity", t.get("qty", 0.0))),
                    side=str(t.get("side", t.get("type", "buy"))),
                    timestamp=_parse_ts(t.get("timestamp") or data.get("timestamp") if isinstance(data, dict) else None),
                )
                await self._event_bus.publish("trade", evt)
            return

        if channel.startswith("ticker."):
            symbol = channel.split(".", 1)[1]
            evt = TickerUpdated(
                exchange="wallex",
                symbol=symbol,
                last_price=float(data.get("last_price", data.get("lastPrice", 0.0))),
                volume_24h=float(data.get("volume_24h", data.get("volume", 0.0))),
                timestamp=_parse_ts(data.get("timestamp")),
            )
            await self._event_bus.publish("ticker", evt)


def _levels(raw: list[Any]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append((float(item[0]), float(item[1])))
        elif isinstance(item, dict):
            out.append((float(item.get("price", 0.0)), float(item.get("qty", item.get("quantity", 0.0)))))
    return out


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1_000_000_000_000:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    return datetime.now(timezone.utc)
