from __future__ import annotations

from adapters.exchanges._cex_adapter_base import CEXAdapterBase
from models.types import Exchange


class CoinbaseAdapter(CEXAdapterBase):
    SYMBOL_MAP = {"BTC/USDT": "BTC-USD", "ETH/USDT": "ETH-USD", "SOL/USDT": "SOL-USD"}
    EXCHANGE = Exchange.COINBASE
    WS_URL = "wss://ws-feed.exchange.coinbase.com"
    ORDERBOOK_PATH = "/products/{symbol}/book"
    TRADES_PATH = "/products/{symbol}/trades"
    TICKER_PATH = "/products/{symbol}/ticker"
    ORDER_PLACE_PATH = "/orders"
    ORDER_CANCEL_PATH = "/orders/cancel"
    ORDER_QUERY_PATH = "/orders/{order_id}"

    @property
    def exchange_name(self) -> str:
        return "coinbase"

    @property
    def base_url(self) -> str:
        return "https://api.exchange.coinbase.com"

    async def _fetch_orderbook(self, raw_symbol: str):
        return await self._request("GET", self.ORDERBOOK_PATH.format(symbol=raw_symbol), {"level": 2})

    async def _fetch_trades(self, raw_symbol: str):
        return await self._request("GET", self.TRADES_PATH.format(symbol=raw_symbol))

    async def _fetch_market_stats(self, raw_symbol: str):
        return await self._request("GET", self.TICKER_PATH.format(symbol=raw_symbol))
