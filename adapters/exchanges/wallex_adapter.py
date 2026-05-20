# adapters/exchanges/wallex_adapter.py
"""
Wallex Exchange Adapter - Conforming to BaseMarketAdapter
===========================================================
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from adapters.base_adapter import BaseMarketAdapter
from core.event_bus import EventBus
from models.events import OrderBookEvent, TradeTickEvent, MarketStatsEvent
from models.types import Exchange
from adapters.exchanges.wallex_websocket import WallexWebSocket

logger = logging.getLogger("sam.adapters.wallex")

WALLEX_API = {
    "base_url": "https://api.wallex.ir",
    "orderbook": "/v1/depth",
    "trades": "/v1/trades",
    "ticker": "/v1/markets",
}


class WallexAdapter(BaseMarketAdapter):
    """Wallex exchange adapter implementing BaseMarketAdapter interface."""

    SYMBOL_MAP: Dict[str, str] = {
        "BTC/IRT": "BTCTMN",
        "ETH/IRT": "ETHUSDT",
        "BTC/USDT": "BTCUSDT",
        "ETH/USDT": "ETHUSDT",
    }

    def __init__(
        self,
        event_bus: EventBus,
        symbols: Optional[List[str]] = None,
        poll_interval: float = 2.0,
        request_timeout: float = 10.0,
        max_retries: int = 3,
        **kwargs,
    ):
        kwargs.pop('request_timeout', None)
        kwargs.pop('max_retries', None)
        kwargs.pop('poll_interval', None)
        kwargs.pop('symbols', None)
        kwargs.pop('event_bus', None)
        kwargs.pop('ws_enabled', None)
        kwargs.pop('api_key', None)
        kwargs.pop('api_secret', None)

        super().__init__(
            event_bus=event_bus,
            symbols=symbols,
            poll_interval=poll_interval,
            max_retries=max_retries,
            request_timeout=request_timeout,
            **kwargs,
        )
        self._ws_enabled = bool(kwargs.get("ws_enabled", False))
        self._ws_client: WallexWebSocket | None = None

        self._last_trade_ids: Dict[str, Optional[str]] = {
            s: None for s in self.symbols
        }
        self._sequence = 0

    @property
    def exchange_name(self) -> str:
        return "wallex"

    @property
    def base_url(self) -> str:
        return WALLEX_API["base_url"]

    async def _fetch_orderbook(self, raw_symbol: str) -> Dict[str, Any]:
        """Fetch raw orderbook from Wallex API."""
        return await self._request("GET", f"{WALLEX_API['orderbook']}", params={"symbol": raw_symbol})

    async def _fetch_trades(self, raw_symbol: str) -> Dict[str, Any]:
        """Fetch raw trades from Wallex API."""
        params = {"symbol": raw_symbol}
        if self._last_trade_ids.get(raw_symbol):
            params["since"] = self._last_trade_ids[raw_symbol]
        return await self._request("GET", f"{WALLEX_API['trades']}", params=params)

    async def _fetch_market_stats(self, raw_symbol: str) -> Dict[str, Any]:
        """Fetch raw market stats from Wallex API."""
        return await self._request("GET", WALLEX_API["ticker"])

    def _parse_orderbook(
        self, raw_data: Dict[str, Any], symbol: str
    ) -> Optional[OrderBookEvent]:
        """Parse Wallex orderbook response into OrderBookEvent."""
        if not raw_data or "result" not in raw_data:
            self.logger.warning(f"Invalid orderbook response for {symbol}")
            return None

        result = raw_data["result"]
        bids_raw = result.get("bid", [])
        asks_raw = result.get("ask", [])

        if not bids_raw or not asks_raw:
            self.logger.warning(f"Empty orderbook for {symbol}")
            return None

        try:
            bids: List[tuple[float, float]] = [
                (float(p), float(q)) for p, q in bids_raw[:20]
            ]
            asks: List[tuple[float, float]] = [
                (float(p), float(q)) for p, q in asks_raw[:20]
            ]

            best_bid_price, best_bid_qty = bids[0]
            best_ask_price, best_ask_qty = asks[0]

            mid_price = (best_bid_price + best_ask_price) / 2.0
            spread = best_ask_price - best_bid_price
            spread_bps = (spread / best_bid_price * 10000) if best_bid_price > 0 else 0.0

            # Calculate depth imbalance from top 5 levels
            total_bid_qty = sum(q for _, q in bids[:5])
            total_ask_qty = sum(q for _, q in asks[:5])
            depth_imbalance = (
                (total_bid_qty - total_ask_qty) / (total_bid_qty + total_ask_qty)
                if (total_bid_qty + total_ask_qty) > 0
                else 0.0
            )

            self._sequence += 1

            return OrderBookEvent(
                exchange=Exchange.WALLEX,
                symbol=symbol,
                best_bid_price=best_bid_price,
                best_bid_qty=best_bid_qty,
                best_ask_price=best_ask_price,
                best_ask_qty=best_ask_qty,
                bids=bids,
                asks=asks,
                mid_price=mid_price,
                spread=spread,
                spread_bps=spread_bps,
                depth_imbalance=depth_imbalance,
                sequence=self._sequence,
                timestamp=datetime.now(timezone.utc),
            )
        except Exception as e:
            self.logger.error(f"Error parsing orderbook for {symbol}: {e}")
            return None

    def _parse_trades(
        self, raw_data: Dict[str, Any], symbol: str
    ) -> List[TradeTickEvent]:
        """Parse Wallex trades response into list of TradeTickEvent."""
        if not raw_data or "result" not in raw_data:
            return []

        trades_raw = raw_data["result"].get("latestTrades", [])
        if not trades_raw:
            return []

        events: List[TradeTickEvent] = []

        for trade in trades_raw:
            try:
                trade_id = str(trade.get("id", ""))

                # Skip duplicates
                if trade_id == self._last_trade_ids.get(symbol):
                    continue

                price = float(trade.get("price", 0))
                quantity = float(trade.get("quantity", 0))

                if price <= 0 or quantity <= 0:
                    continue

                # Wallex uses "type" field: "buy" or "sell"
                # is_buyer_maker=True means the buyer was the maker (sell order matched)
                is_buyer_maker = trade.get("type") == "sell"

                timestamp = datetime.now(timezone.utc)

                event = TradeTickEvent(
                    exchange=Exchange.WALLEX,
                    symbol=symbol,
                    raw_symbol=raw_data.get("symbol", symbol),
                    price=price,
                    quantity=quantity,
                    side="sell" if is_buyer_maker else "buy",
                    is_buyer_maker=is_buyer_maker,
                    trade_id=trade_id,
                    timestamp=timestamp,
                )

                events.append(event)
                self._last_trade_ids[symbol] = trade_id
            except Exception as e:
                self.logger.error(f"Error parsing trade for {symbol}: {e}")
                continue

        return events

    def _parse_market_stats(
        self, raw_data: Dict[str, Any], symbol: str
    ) -> Optional[MarketStatsEvent]:
        """Parse Wallex market stats response into MarketStatsEvent."""
        if not raw_data or "result" not in raw_data:
            return None

        symbols_data = raw_data["result"].get("symbols", {})

        # Try multiple symbol variants
        symbol_variants = [symbol, symbol.lower(), symbol.replace("/", "")]
        symbol_data = None

        for variant in symbol_variants:
            if variant in symbols_data:
                symbol_data = symbols_data[variant]
                break

        if not symbol_data or "stats" not in symbol_data:
            self.logger.warning(f"No stats found for {symbol}")
            return None

        stats = symbol_data["stats"]

        try:
            return MarketStatsEvent(
                exchange=Exchange.WALLEX,
                symbol=symbol,
                raw_symbol=symbol,
                last_price=float(stats.get("lastPrice", 0)),
                best_bid=float(stats.get("bidPrice", 0)),
                best_ask=float(stats.get("askPrice", 0)),
                open_price=float(stats.get("dayOpen", 0)),
                high_price=float(stats.get("dayHigh", 0)),
                low_price=float(stats.get("dayLow", 0)),
                day_open=float(stats.get("dayOpen", 0)),
                day_high=float(stats.get("dayHigh", 0)),
                day_low=float(stats.get("dayLow", 0)),
                day_close=float(stats.get("dayClose", 0)),
                day_volume=float(stats.get("volume", 0)),
                day_change_pct=float(stats.get("dayChange", 0)),
                timestamp=datetime.now(timezone.utc),
            )
        except Exception as e:
            self.logger.error(f"Error parsing market stats for {symbol}: {e}")
            return None

    async def start(self):
        await super().start()
        if self._ws_enabled and self._ws_client is None:
            self._ws_client = WallexWebSocket(
                event_bus=self.event_bus,
                symbols=self.symbols,
                channels=["orderbook", "trades", "ticker"],
            )
            await self._ws_client.connect()

    async def stop(self):
        if self._ws_client is not None:
            await self._ws_client.disconnect()
            self._ws_client = None
        await super().stop()
