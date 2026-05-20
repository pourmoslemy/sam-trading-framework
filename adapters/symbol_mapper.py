# adapters/symbol_mapper.py
"""
Symbol Mapping Module for SAM Trading System
================================================
Provides bidirectional mapping between internal symbol format
and exchange-specific symbol formats.

Internal format: "BTC/IRT", "ETH/IRT", "BTC/USDT"
Nobitex format: "BTCIRT", "ETHIRT", "USDTIRT"
Wallex format: "BTCTMN", "ETHUSDT"
"""

from __future__ import annotations

from typing import Dict, Optional


class SymbolMapper:
    """
    High-performance symbol mapper with static dictionaries.
    
    Features:
    - Bidirectional mapping (internal <-> exchange)
    - Supports multiple exchanges (Nobitex, Wallex, Binance)
    - Thread-safe read-only operation
    - No external dependencies
    """

    # ── SYMBOL MAPPINGS ──

    # Internal -> Exchange mappings
    INTERNAL_TO_NOBITEX: Dict[str, str] = {
        "BTC/IRT": "BTCIRT",
        "ETH/IRT": "ETHIRT",
        "USDT/IRT": "USDTIRT",
        "XRP/IRT": "XRPIRT",
        "LTC/IRT": "LTCIRT",
        "BCH/IRT": "BCHIRT",
    }

    INTERNAL_TO_WALLEX: Dict[str, str] = {
        "BTC/IRT": "BTCTMN",
        "ETH/IRT": "ETHUSDT",
        "BTC/USDT": "BTCUSDT",
        "ETH/USDT": "ETHUSDT",
    }

    INTERNAL_TO_BINANCE: Dict[str, str] = {
        "BTC/USDT": "BTCUSDT",
        "ETH/USDT": "ETHUSDT",
        "BNB/USDT": "BNBUSDT",
        "SOL/USDT": "SOLUSDT",
        "XRP/USDT": "XRPUSDT",
        "ADA/USDT": "ADAUSDT",
    }

    # Exchange -> Internal mappings (reverse)
    NOBITEX_TO_INTERNAL: Dict[str, str] = {v: k for k, v in INTERNAL_TO_NOBITEX.items()}
    WALLEX_TO_INTERNAL: Dict[str, str] = {v: k for k, v in INTERNAL_TO_WALLEX.items()}
    BINANCE_TO_INTERNAL: Dict[str, str] = {v: k for k, v in INTERNAL_TO_BINANCE.items()}

    # ── CLASS METHODS ──

    @classmethod
    def internal_to_exchange(
        cls, internal_symbol: str, exchange_name: str
    ) -> Optional[str]:
        """
        Convert internal symbol format to exchange-specific format.
        
        Args:
            internal_symbol: Internal format (e.g., "BTC/IRT")
            exchange_name: Exchange identifier ("nobitex", "wallex", "binance")
        
        Returns:
            Exchange-specific symbol or None if not found
        
        Examples:
            >>> SymbolMapper.internal_to_exchange("BTC/IRT", "nobitex")
            'BTCIRT'
            >>> SymbolMapper.internal_to_exchange("BTC/IRT", "wallex")
            'BTCTMN'
        """
        exchange_map = {
            "nobitex": cls.INTERNAL_TO_NOBITEX,
            "wallex": cls.INTERNAL_TO_WALLEX,
            "binance": cls.INTERNAL_TO_BINANCE,
        }

        mapping = exchange_map.get(exchange_name.lower())
        if mapping is None:
            raise ValueError(f"Unknown exchange: {exchange_name}")

        return mapping.get(internal_symbol)

    @classmethod
    def exchange_to_internal(
        cls, exchange_symbol: str, exchange_name: str
    ) -> Optional[str]:
        """
        Convert exchange-specific symbol format to internal format.
        
        Args:
            exchange_symbol: Exchange-specific symbol (e.g., "BTCIRT")
            exchange_name: Exchange identifier ("nobitex", "wallex", "binance")
        
        Returns:
            Internal format or None if not found
        
        Examples:
            >>> SymbolMapper.exchange_to_internal("BTCIRT", "nobitex")
            'BTC/IRT'
            >>> SymbolMapper.exchange_to_internal("BTCTMN", "wallex")
            'BTC/IRT'
        """
        exchange_map = {
            "nobitex": cls.NOBITEX_TO_INTERNAL,
            "wallex": cls.WALLEX_TO_INTERNAL,
            "binance": cls.BINANCE_TO_INTERNAL,
        }

        mapping = exchange_map.get(exchange_name.lower())
        if mapping is None:
            raise ValueError(f"Unknown exchange: {exchange_name}")

        return mapping.get(exchange_symbol)

    @classmethod
    def get_supported_symbols(cls, exchange_name: str) -> list[str]:
        """
        Get list of supported internal symbols for an exchange.
        
        Args:
            exchange_name: Exchange identifier
        
        Returns:
            List of internal symbol strings
        """
        exchange_map = {
            "nobitex": cls.INTERNAL_TO_NOBITEX,
            "wallex": cls.INTERNAL_TO_WALLEX,
            "binance": cls.INTERNAL_TO_BINANCE,
        }

        mapping = exchange_map.get(exchange_name.lower())
        if mapping is None:
            raise ValueError(f"Unknown exchange: {exchange_name}")

        return list(mapping.keys())

    @classmethod
    def is_supported(cls, exchange_name: str) -> bool:
        """
        Check if an exchange is supported by the mapper.
        
        Args:
            exchange_name: Exchange identifier
        
        Returns:
            True if supported, False otherwise
        """
        return exchange_name.lower() in {
            "nobitex",
            "wallex",
            "binance",
        }

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        """
        Normalize symbol to uppercase internal format.
        
        Args:
            symbol: Any symbol format
        
        Returns:
            Uppercase internal format
        
        Examples:
            >>> SymbolMapper.normalize_symbol("btc/irt")
            'BTC/IRT'
            >>> SymbolMapper.normalize_symbol("BTCIRT")
            'BTCIRT'  # No mapping available, returns as-is
        """
        # Try to convert from exchange format
        for exchange in ["nobitex", "wallex", "binance"]:
            if result := cls.exchange_to_internal(symbol.upper(), exchange):
                return result

        # Try direct uppercase conversion
        return symbol.upper()
