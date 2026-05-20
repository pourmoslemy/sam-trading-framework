from __future__ import annotations

from typing import Any

from adapters.exchanges._cex_adapter_base import CEXAdapterBase
from models.events import MarketStatsEvent, TradeTickEvent
from models.types import Exchange, OrderSide


class BinanceAdapter(CEXAdapterBase):
    """Binance adapter with optional config-driven proxy for REST and websocket traffic."""

    SYMBOL_MAP = {"BTC/USDT": "BTCUSDT", "ETH/USDT": "ETHUSDT", "SOL/USDT": "SOLUSDT"}
    EXCHANGE = Exchange.BINANCE
    WS_URL = "wss://stream.binance.com:9443/ws"
    ORDERBOOK_PATH = "/api/v3/depth"
    TRADES_PATH = "/api/v3/trades"
    TICKER_PATH = "/api/v3/ticker/24hr"
    ORDER_PLACE_PATH = "/api/v3/order"
    ORDER_CANCEL_PATH = "/api/v3/order"
    ORDER_QUERY_PATH = "/api/v3/order"

    def __init__(self, *args, proxy: str = "", **kwargs) -> None:
        super().__init__(*args, proxy=proxy, **kwargs)

    @property
    def exchange_name(self) -> str:
        return "binance"

    @property
    def base_url(self) -> str:
        return "https://api.binance.com"

    def _parse_trades(self, raw_data: dict[str, Any] | list[dict[str, Any]], symbol: str) -> list[TradeTickEvent]:
        trades_raw: list[dict[str, Any]]
        if isinstance(raw_data, list):
            trades_raw = raw_data
        else:
            payload = raw_data.get("trades") or raw_data.get("data") or []
            trades_raw = payload if isinstance(payload, list) else []

        out: list[TradeTickEvent] = []
        for t in trades_raw[:50]:
            try:
                price = float(t.get("price", 0.0))
                qty = float(t.get("qty", 0.0))
                side_raw = "sell" if bool(t.get("isBuyerMaker", False)) else "buy"
                if price <= 0 or qty <= 0:
                    continue
                out.append(
                    TradeTickEvent(
                        timestamp=self._now_utc(),
                        symbol=symbol,
                        exchange=self.EXCHANGE,
                        price=price,
                        quantity=qty,
                        side=OrderSide.SELL if side_raw == "sell" else OrderSide.BUY,
                        trade_id=str(t.get("id", "")) or None,
                    )
                )
            except (TypeError, ValueError):
                continue
        return out

    def _parse_market_stats(self, raw_data: dict[str, Any] | list[dict[str, Any]], symbol: str) -> MarketStatsEvent | None:
        payload = self._parse_rest_ticker(raw_data)
        if payload is None:
            return None
        return MarketStatsEvent(
            timestamp=self._now_utc(),
            symbol=symbol,
            exchange=self.EXCHANGE,
            volume_24h=payload["volume_24h"],
            high_24h=payload["high"],
            low_24h=payload["low"],
            last_price=payload["last_price"],
        )

    def _parse_rest_ticker(self, data: dict[str, Any] | list[dict[str, Any]]) -> dict[str, Any] | None:
        """Parse Binance 24hr ticker payload (dict for symbol-scoped, list for global)."""
        try:
            if isinstance(data, list):
                if not data:
                    return None
                data = data[0]

            return {
                "symbol": data.get("symbol"),
                "last_price": float(data.get("lastPrice", 0.0)),
                "bid": float(data.get("bidPrice", 0.0)),
                "ask": float(data.get("askPrice", 0.0)),
                "volume_24h": float(data.get("volume", 0.0)),
                "high": float(data.get("highPrice", 0.0)),
                "low": float(data.get("lowPrice", 0.0)),
                "timestamp": int(data.get("closeTime", 0)),
            }
        except (KeyError, ValueError, TypeError) as exc:
            self.logger.error("Failed to parse ticker: %s", exc)
            return None

    @staticmethod
    def _now_utc():
        from datetime import datetime, timezone

        return datetime.now(timezone.utc)
