from __future__ import annotations

from adapters.exchanges._cex_adapter_base import CEXAdapterBase
from models.types import Exchange


class OkxAdapter(CEXAdapterBase):
    SYMBOL_MAP = {"BTC/USDT": "BTC-USDT", "ETH/USDT": "ETH-USDT", "SOL/USDT": "SOL-USDT"}
    EXCHANGE = Exchange.OKX
    WS_URL = "wss://ws.okx.com:8443/ws/v5/public"
    ORDERBOOK_PATH = "/api/v5/market/books"
    TRADES_PATH = "/api/v5/market/trades"
    TICKER_PATH = "/api/v5/market/ticker"
    ORDER_PLACE_PATH = "/api/v5/trade/order"
    ORDER_CANCEL_PATH = "/api/v5/trade/cancel-order"
    ORDER_QUERY_PATH = "/api/v5/trade/order"

    @property
    def exchange_name(self) -> str:
        return "okx"

    @property
    def base_url(self) -> str:
        return "https://www.okx.com"

    async def _fetch_orderbook(self, raw_symbol: str):
        return await self._request("GET", self.ORDERBOOK_PATH, {"instId": raw_symbol, "sz": 20})

    async def _fetch_trades(self, raw_symbol: str):
        return await self._request("GET", self.TRADES_PATH, {"instId": raw_symbol})

    async def _fetch_market_stats(self, raw_symbol: str):
        return await self._request("GET", self.TICKER_PATH, {"instId": raw_symbol})
