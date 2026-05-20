class SymbolMapper:
    """Central symbol normalization for multi-exchange support."""

    CANONICAL_MAP = {
        "BTC/USDT": "BTCUSDT",
        "BTCUSDT": "BTCUSDT",
        "btc-usdt": "BTCUSDT",
    }

    @classmethod
    def normalize(cls, symbol: str) -> str:
        return cls.CANONICAL_MAP.get(symbol, symbol)
