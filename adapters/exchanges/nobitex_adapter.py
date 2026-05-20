# adapters/exchanges/nobitex_adapter.py
"""
Nobitex Exchange Adapter - Conforming to BaseMarketAdapter
===========================================================
Production-ready async adapter with:
- BaseMarketAdapter inheritance
- Retry + Exponential Backoff
- Circuit Breaker Pattern
- DNS Caching + Connection Pooling
- EventBus Integration
- Multiple API version support

Author: SAM Trading System
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from dataclasses import dataclass
import aiohttp
from aiohttp import ClientTimeout, TCPConnector

from adapters.base_adapter import BaseMarketAdapter
from models.events import OrderBookEvent, TradeTickEvent, MarketStatsEvent
from models.types import APIVersion, Exchange
from adapters.exchanges.nobitex_websocket import NobitexWebSocket

if TYPE_CHECKING:
    from core.event_bus import EventBus

logger = logging.getLogger("sam.adapters.nobitex")


# ── CONFIGURATION ──

@dataclass
class NobitexConfig:
    """Configuration for Nobitex adapter."""

    symbol: str = "BTCIRT"
    api_version: APIVersion = APIVersion.V2
    poll_interval: float = 2.0
    timeout: float = 30.0
    max_retries: int = 5
    orderbook_depth: int = 20
    enable_orderbook: bool = True
    enable_trades: bool = True


# ── API ENDPOINTS ──

API_CONFIG = {
    APIVersion.V1: {
        "base_url": "https://api.nobitex.ir",
        "orderbook": "/v2/orderbook/{symbol}",
        "trades": "/v2/trades/{symbol}",
        "stats": "/market/stats",
    },
    APIVersion.V2: {
        "base_url": "https://apiv2.nobitex.ir",
        "orderbook": "/v2/orderbook/{symbol}",
        "trades": "/v2/trades/{symbol}",
        "stats": "/market/stats",
    },
}


# ── MAIN ADAPTER ──

class NobitexAdapter(BaseMarketAdapter):
    """
    Nobitex adapter implementing BaseMarketAdapter interface.
    Maintains backward compatibility while conforming to base class.
    """

    SYMBOL_MAP: Dict[str, str] = {
        "BTC/IRT": "BTCIRT",
        "ETH/IRT": "ETHIRT",
        "USDT/IRT": "USDTIRT",
    }

    def __init__(
        self,
        event_bus: "EventBus",
        symbols: Optional[List[str]] = None,
        config: Optional[NobitexConfig] = None,
        **kwargs,
    ):
        self._config = config or NobitexConfig()
        self._api_cfg = API_CONFIG[self._config.api_version]

        # Initialize base adapter - use request_timeout (not http_timeout)
        allowed_kwargs = {k: v for k, v in kwargs.items() 
                        if k not in ['request_timeout', 'max_retries', 'poll_interval', 'symbols', 'event_bus', 'ws_enabled', 'api_key', 'api_secret']}

        super().__init__(
            event_bus=event_bus,
            symbols=symbols,
            poll_interval=self._config.poll_interval,
            max_retries=self._config.max_retries,
            request_timeout=self._config.timeout,
            **allowed_kwargs
        )
        self._ws_enabled = bool(kwargs.get("ws_enabled", False))
        self._ws_client: NobitexWebSocket | None = None

        # Nobitex-specific state
        self._last_trade_ids: Dict[str, str] = {}
        self._sequence = 0

    # ── BaseMarketAdapter Required Properties ──

    @property
    def exchange_name(self) -> str:
        return "nobitex"

    @property
    def base_url(self) -> str:
        return self._api_cfg["base_url"]

    # ── BaseMarketAdapter Required Methods ──

    async def _fetch_orderbook(self, raw_symbol: str) -> Any:
        """Fetch raw orderbook data from Nobitex API."""
        endpoint = self._api_cfg["orderbook"].format(symbol=raw_symbol)
        return await self._request("GET", endpoint)

    async def _fetch_trades(self, raw_symbol: str) -> Any:
        """Fetch raw trades data from Nobitex API."""
        endpoint = self._api_cfg["trades"].format(symbol=raw_symbol)
        return await self._request("GET", endpoint, params={"limit": 100})

    async def _fetch_market_stats(self, raw_symbol: str) -> Any:
        """Fetch raw market stats from Nobitex API.
        
        Fetches all pairs at once; _parse_market_stats extracts the right one.
        """
        return await self._request("GET", self._api_cfg["stats"])



    def _parse_orderbook(
        self, raw_data: Dict[str, Any], symbol: str
    ) -> Optional[OrderBookEvent]:
        """Parse Nobitex orderbook response into OrderBookEvent."""
        if not raw_data or raw_data.get("status") != "ok":
            logger.warning(f"Invalid orderbook response for {symbol}")
            return None

                # ── Nobitex returns bids/asks SWAPPED (verified empirically) ──
        bids_raw = raw_data.get("asks", [])   # swap: their "asks" = real bids
        asks_raw = raw_data.get("bids", [])   # swap: their "bids" = real asks

        if not bids_raw or not asks_raw:
            logger.warning(f"Empty orderbook for {symbol}")
            return None

        try:
            # Convert to (price, qty) tuples, sort FIRST then trim
            bids: List[Tuple[float, float]] = sorted(
                [(float(p), float(q)) for p, q in bids_raw],
                key=lambda x: x[0],
                reverse=True,   # highest bid first
            )[: self._config.orderbook_depth]

            asks: List[Tuple[float, float]] = sorted(
                [(float(p), float(q)) for p, q in asks_raw],
                key=lambda x: x[0],
                reverse=False,  # lowest ask first
            )[: self._config.orderbook_depth]

            best_bid_price, best_bid_qty = bids[0]
            best_ask_price, best_ask_qty = asks[0]

            mid_price = (best_bid_price + best_ask_price) / 2.0
            spread = best_ask_price - best_bid_price
            spread_bps = (spread / best_bid_price * 10000) if best_bid_price > 0 else 0.0

            # Calculate depth imbalance
            total_bid_qty = sum(q for _, q in bids[:5])
            total_ask_qty = sum(q for _, q in asks[:5])
            depth_imbalance = (
                (total_bid_qty - total_ask_qty) / (total_bid_qty + total_ask_qty)
                if (total_bid_qty + total_ask_qty) > 0
                else 0.0
            )

            self._sequence += 1

            return OrderBookEvent(
                exchange=Exchange.NOBITEX,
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
            logger.error(f"Error parsing orderbook for {symbol}: {e}")
            return None

    def _parse_trades(
        self, raw_data: Dict[str, Any], symbol: str
    ) -> List[TradeTickEvent]:
        """Parse Nobitex trades response into list of TradeTickEvent."""
        if not raw_data or raw_data.get("status") != "ok":
            return []

        trades = raw_data.get("trades", [])
        if not trades:
            return []

        events: List[TradeTickEvent] = []
        last_trade_id = self._last_trade_ids.get(symbol)

        for trade in trades:
            try:
                trade_id = str(trade.get("id", ""))

                # Skip duplicates
                if trade_id == last_trade_id:
                    continue

                price = float(trade.get("price", 0))
                quantity = float(trade.get("volume", 0))

                if price <= 0 or quantity <= 0:
                    continue

                # Nobitex doesn't provide maker/taker info
                is_buyer_maker = False

                # Parse timestamp
                timestamp_raw = trade.get("time")
                if isinstance(timestamp_raw, (int, float)):
                    # Nobitex uses milliseconds (13-digit), convert to seconds
                    if timestamp_raw > 1_000_000_000_000:
                        timestamp_raw = timestamp_raw / 1000.0
                    timestamp = datetime.fromtimestamp(timestamp_raw, tz=timezone.utc)
                else:
                    timestamp = datetime.now(timezone.utc)
                event = TradeTickEvent(
                    exchange=Exchange.NOBITEX,
                    symbol=symbol,
                    price=price,
                    quantity=quantity,
                    side="buy" if not is_buyer_maker else "sell",
                    is_buyer_maker=is_buyer_maker,
                    trade_id=trade_id,
                    timestamp=timestamp,
                )

                events.append(event)
                self._last_trade_ids[symbol] = trade_id
            except Exception as e:
                logger.error(f"Error parsing trade for {symbol}: {e}")
                continue

        return events

    def _parse_market_stats(
        self, raw_data: Dict[str, Any], symbol: str
    ) -> Optional[MarketStatsEvent]:
        """Parse Nobitex market stats response into MarketStatsEvent."""
        if not raw_data or raw_data.get("status") != "ok":
            logger.warning(f"Invalid stats response for {symbol}")
            return None

        stats = raw_data.get("stats", {})

        # ── Build API key variants ──
        # Nobitex uses "rls" (Rial) not "irt" (Toman) in API keys
        # e.g. USDTIRT -> usdt-rls, BTCIRT -> btc-rls, BTCUSDT -> btc-usdt
        sym = symbol.upper()
        symbol_variants = []

        if sym.endswith("IRT"):
            base = sym[:-3].lower()  # USDTIRT -> usdt, BTCIRT -> btc
            symbol_variants = [
                f"{base}-rls",    # usdt-rls  ✅ actual API key
                f"{base}-irt",    # usdt-irt  (fallback)
            ]
        elif sym.endswith("USDT"):
            base = sym[:-4].lower()  # BTCUSDT -> btc
            symbol_variants = [
                f"{base}-usdt",   # btc-usdt  ✅ actual API key
            ]

        # Last resort: raw formats
        symbol_variants.extend([
            symbol.lower(),   # usdtirt
            symbol.upper(),   # USDTIRT
            symbol,
        ])

        pair_stats = None
        matched_key = None
        for variant in symbol_variants:
            if variant in stats:
                pair_stats = stats[variant]
                matched_key = variant
                break

        if not pair_stats:
            logger.warning(
                f"No stats found for {symbol}, "
                f"tried variants: {symbol_variants}"
            )
            return None

        logger.debug(f"Matched {symbol} -> API key '{matched_key}'")

        try:
            return MarketStatsEvent(
                exchange=Exchange.NOBITEX,
                symbol=symbol,
                volume_24h=float(pair_stats.get("volumeSrc", 0)),
                high_24h=float(pair_stats.get("dayHigh", 0)),
                low_24h=float(pair_stats.get("dayLow", 0)),
                last_price=float(pair_stats.get("latest", 0)),
                timestamp=datetime.now(timezone.utc),
            )
        except Exception as e:
            logger.error(f"Error parsing market stats for {symbol}: {e}")
            return None

    async def start(self):
        await super().start()
        if self._ws_enabled and self._ws_client is None:
            self._ws_client = NobitexWebSocket(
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
