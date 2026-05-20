from __future__ import annotations

from adapters.exchanges._cex_adapter_base import CEXAdapterBase
from models.types import Exchange


class KrakenAdapter(CEXAdapterBase):
    SYMBOL_MAP = {"BTC/USDT": "XBTUSDT", "ETH/USDT": "ETHUSDT", "SOL/USDT": "SOLUSDT"}
    EXCHANGE = Exchange.KRAKEN
    WS_URL = "wss://ws.kraken.com"
    ORDERBOOK_PATH = "/0/public/Depth"
    TRADES_PATH = "/0/public/Trades"
    TICKER_PATH = "/0/public/Ticker"
    ORDER_PLACE_PATH = "/0/private/AddOrder"
    ORDER_CANCEL_PATH = "/0/private/CancelOrder"
    ORDER_QUERY_PATH = "/0/private/QueryOrders"

    @property
    def exchange_name(self) -> str:
        return "kraken"

    @property
    def base_url(self) -> str:
        return "https://api.kraken.com"

    async def _fetch_orderbook(self, raw_symbol: str):
        return await self._request("GET", self.ORDERBOOK_PATH, {"pair": raw_symbol, "count": 20})

    async def _fetch_trades(self, raw_symbol: str):
        return await self._request("GET", self.TRADES_PATH, {"pair": raw_symbol})

    async def _fetch_market_stats(self, raw_symbol: str):
        return await self._request("GET", self.TICKER_PATH, {"pair": raw_symbol})
