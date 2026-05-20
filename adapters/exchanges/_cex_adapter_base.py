from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import urllib.parse
from datetime import datetime, timezone
from typing import Any

import aiohttp

from adapters.base_adapter import BaseMarketAdapter
from models.events import MarketStatsEvent, OrderBookEvent, TradeTickEvent
from models.types import Exchange, OrderSide


class CEXAdapterBase(BaseMarketAdapter):
    """Shared async implementation for centralized exchange adapters."""

    EXCHANGE: Exchange = Exchange.SYNTHETIC
    WS_URL: str = ""
    API_KEY_ENV: str = ""
    API_SECRET_ENV: str = ""

    ORDERBOOK_PATH: str = ""
    TRADES_PATH: str = ""
    TICKER_PATH: str = ""
    ORDER_PLACE_PATH: str = ""
    ORDER_CANCEL_PATH: str = ""
    ORDER_QUERY_PATH: str = ""

    def __init__(self, *args, api_key: str = "", api_secret: str = "", ws_enabled: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._api_key = api_key
        self._api_secret = api_secret
        self._ws_enabled = ws_enabled
        self._ws_task: asyncio.Task | None = None
        self._sequence = 0
        self._log = logging.getLogger(f"sam.adapter.{self.exchange_name}")

    async def start(self):
        await super().start()
        if self._ws_enabled and self.WS_URL:
            self._ws_task = asyncio.create_task(self._run_ws_loop(), name=f"ws-{self.exchange_name}")

    async def stop(self):
        if self._ws_task is not None:
            self._ws_task.cancel()
            await asyncio.gather(self._ws_task, return_exceptions=True)
            self._ws_task = None
        await super().stop()

    async def _run_ws_loop(self) -> None:
        while self._is_running:
            try:
                assert self._session is not None
                ws_kwargs = {"heartbeat": 20}
                if self._uses_http_proxy:
                    ws_kwargs["proxy"] = self._proxy
                async with self._session.ws_connect(self.WS_URL, **ws_kwargs) as ws:
                    await self._subscribe_ws(ws)
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            await self._handle_ws_text(msg.data)
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            break
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._log.warning("WS reconnecting after error: %s", exc)
                await asyncio.sleep(1.0)

    async def _subscribe_ws(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        for symbol in self.symbols:
            await ws.send_json({"type": "subscribe", "symbol": self.SYMBOL_MAP.get(symbol, symbol)})

    async def _handle_ws_text(self, text: str) -> None:
        # Kept intentionally minimal; REST polling remains canonical feed.
        _ = text

    def _hmac_signature(self, payload: str) -> str:
        digest = hmac.new(self._api_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return digest

    def _sanitized_headers(self) -> dict[str, str]:
        token = self._api_key[:4] + "***" if self._api_key else ""
        return {"X-API-KEY": token}

    async def _signed_request(self, method: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        q = urllib.parse.urlencode(sorted(params.items()))
        sig = self._hmac_signature(q)
        headers = {
            "X-API-KEY": self._api_key,
            "X-SIGNATURE": sig,
        }
        self._log.info("api_call method=%s path=%s headers=%s", method, path, self._sanitized_headers())
        return await self._request(method, path, params={**params, "signature": sig, "headers": headers})

    async def place_order(self, *, symbol: str, side: str, quantity: float, order_type: str, price: float | None = None) -> dict[str, Any]:
        payload = {
            "symbol": self.SYMBOL_MAP.get(symbol, symbol),
            "side": side.upper(),
            "type": order_type.upper(),
            "quantity": quantity,
        }
        if price is not None:
            payload["price"] = price
        return await self._signed_request("POST", self.ORDER_PLACE_PATH, payload)

    async def cancel_order(self, *, symbol: str, order_id: str) -> dict[str, Any]:
        payload = {"symbol": self.SYMBOL_MAP.get(symbol, symbol), "order_id": order_id}
        return await self._signed_request("POST", self.ORDER_CANCEL_PATH, payload)

    async def query_order(self, *, symbol: str, order_id: str) -> dict[str, Any]:
        payload = {"symbol": self.SYMBOL_MAP.get(symbol, symbol), "order_id": order_id}
        return await self._signed_request("GET", self.ORDER_QUERY_PATH, payload)

    async def _fetch_orderbook(self, raw_symbol: str) -> dict[str, Any]:
        return await self._request("GET", self.ORDERBOOK_PATH, {"symbol": raw_symbol})

    async def _fetch_trades(self, raw_symbol: str) -> dict[str, Any]:
        return await self._request("GET", self.TRADES_PATH, {"symbol": raw_symbol})

    async def _fetch_market_stats(self, raw_symbol: str) -> dict[str, Any]:
        return await self._request("GET", self.TICKER_PATH, {"symbol": raw_symbol})

    def _parse_orderbook(self, raw_data: dict[str, Any], symbol: str) -> OrderBookEvent | None:
        bids_raw = raw_data.get("bids") or raw_data.get("data", {}).get("bids") or []
        asks_raw = raw_data.get("asks") or raw_data.get("data", {}).get("asks") or []
        if not bids_raw or not asks_raw:
            return None

        bids = [(float(b[0]), float(b[1])) for b in bids_raw[:20]]
        asks = [(float(a[0]), float(a[1])) for a in asks_raw[:20]]
        best_bid_price, best_bid_qty = bids[0]
        best_ask_price, best_ask_qty = asks[0]
        mid = (best_bid_price + best_ask_price) / 2.0
        spread = best_ask_price - best_bid_price
        spread_bps = (spread / mid) * 10_000.0 if mid > 0 else 0.0
        self._sequence += 1
        return OrderBookEvent(
            timestamp=datetime.now(timezone.utc),
            symbol=symbol,
            exchange=self.EXCHANGE,
            sequence=self._sequence,
            best_bid_price=best_bid_price,
            best_bid_qty=best_bid_qty,
            best_ask_price=best_ask_price,
            best_ask_qty=best_ask_qty,
            bids=bids,
            asks=asks,
            mid_price=mid,
            spread=spread,
            spread_bps=spread_bps,
        )

    def _parse_trades(self, raw_data: dict[str, Any], symbol: str) -> list[TradeTickEvent]:
        trades_raw = raw_data.get("trades") or raw_data.get("data") or []
        out: list[TradeTickEvent] = []
        for t in trades_raw[:50]:
            price = float(t.get("price", t[0] if isinstance(t, list) and len(t) > 0 else 0.0))
            qty = float(t.get("qty", t.get("size", t[1] if isinstance(t, list) and len(t) > 1 else 0.0)))
            side_raw = str(t.get("side", "buy")).lower()
            if price <= 0 or qty <= 0:
                continue
            out.append(
                TradeTickEvent(
                    timestamp=datetime.now(timezone.utc),
                    symbol=symbol,
                    exchange=self.EXCHANGE,
                    price=price,
                    quantity=qty,
                    side=OrderSide.SELL if side_raw.startswith("s") else OrderSide.BUY,
                    trade_id=str(t.get("id", "")) or None,
                )
            )
        return out

    def _parse_market_stats(self, raw_data: dict[str, Any], symbol: str) -> MarketStatsEvent | None:
        payload = raw_data.get("ticker") or raw_data.get("data") or raw_data
        last = float(payload.get("last", payload.get("last_price", payload.get("close", 0.0))))
        high = float(payload.get("high", 0.0))
        low = float(payload.get("low", 0.0))
        vol = float(payload.get("volume", payload.get("vol", 0.0)))
        return MarketStatsEvent(
            timestamp=datetime.now(timezone.utc),
            symbol=symbol,
            exchange=self.EXCHANGE,
            volume_24h=vol,
            high_24h=high,
            low_24h=low,
            last_price=last,
        )
