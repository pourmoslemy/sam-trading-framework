from __future__ import annotations

from adapters.exchanges._cex_adapter_base import CEXAdapterBase
from models.types import Exchange


class BybitAdapter(CEXAdapterBase):
    SYMBOL_MAP = {"BTC/USDT": "BTCUSDT", "ETH/USDT": "ETHUSDT", "SOL/USDT": "SOLUSDT"}
    EXCHANGE = Exchange.BYBIT
    WS_URL = "wss://stream.bybit.com/v5/public/spot"
    ORDERBOOK_PATH = "/v5/market/orderbook"
    TRADES_PATH = "/v5/market/recent-trade"
    TICKER_PATH = "/v5/market/tickers"
    ORDER_PLACE_PATH = "/v5/order/create"
    ORDER_CANCEL_PATH = "/v5/order/cancel"
    ORDER_QUERY_PATH = "/v5/order/realtime"

    @property
    def exchange_name(self) -> str:
        return "bybit"

    @property
    def base_url(self) -> str:
        return "https://api.bybit.com"
