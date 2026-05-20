from __future__ import annotations

import asyncio
import importlib
import logging
from pathlib import Path
from typing import Any

import yaml

from adapters.base_adapter import BaseMarketAdapter
from core.event_bus import EventBus

try:
    from monitoring.runtime import runtime as monitoring_runtime
except Exception:
    monitoring_runtime = None

logger = logging.getLogger("sam.adapter_manager")


_DEFAULT_CLASS_MAP: dict[str, str] = {
    "binance": "adapters.exchanges.binance_adapter.BinanceAdapter",
    "coinbase": "adapters.exchanges.coinbase_adapter.CoinbaseAdapter",
    "kraken": "adapters.exchanges.kraken_adapter.KrakenAdapter",
    "bybit": "adapters.exchanges.bybit_adapter.BybitAdapter",
    "okx": "adapters.exchanges.okx_adapter.OkxAdapter",
    "nobitex": "adapters.exchanges.nobitex_adapter.NobitexAdapter",
    "wallex": "adapters.exchanges.wallex_adapter.WallexAdapter",
}


class AdapterManager:
    """Dynamic multi-exchange adapter manager with routing and graceful degradation."""

    def __init__(self, event_bus: EventBus):
        self.event_bus = event_bus
        self._adapters: dict[str, BaseMarketAdapter] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._symbol_routes: dict[str, list[str]] = {}

    def add_adapter(self, adapter: BaseMarketAdapter) -> None:
        name = adapter.exchange_name
        if name in self._adapters:
            raise ValueError(f"Adapter '{name}' already registered")
        self._adapters[name] = adapter
        for s in getattr(adapter, "symbols", []):
            self._symbol_routes.setdefault(s, []).append(name)
        logger.info("Registered adapter: %s", name)
        if monitoring_runtime is not None:
            try:
                asyncio.create_task(monitoring_runtime.metrics.inc("adapter_registered"))
            except Exception:
                pass

    def load_from_config(self, config_path: str) -> None:
        cfg = self._load_config(config_path)
        exchanges = cfg.get("exchanges", [])
        for item in exchanges:
            if not item.get("enabled", True):
                continue
            name = str(item["name"]).lower()
            class_path = str(item.get("class", _DEFAULT_CLASS_MAP.get(name, "")))
            if not class_path:
                raise ValueError(f"No adapter class mapping for exchange: {name}")
            adapter_cls = self._import_class(class_path)

            kwargs = {
                "event_bus": self.event_bus,
                "symbols": list(item.get("symbols", [])),
                "poll_interval": float(item.get("poll_interval", 1.0)),
                "max_retries": int(item.get("max_retries", 3)),
                "request_timeout": float(item.get("request_timeout", 10.0)),
                "rate_limit_calls": int(item.get("rate_limit_calls", 10)),
                "rate_limit_period": float(item.get("rate_limit_period", 1.0)),
                "api_key": str(item.get("api_key", "")),
                "api_secret": str(item.get("api_secret", "")),
                "ws_enabled": bool(item.get("ws_enabled", False)),
                "proxy": str(item.get("proxy", "")),
            }
            try:
                adapter = adapter_cls(**kwargs)
            except TypeError:
                # Legacy adapters may not accept auth/ws fields.
                kwargs.pop("api_key", None)
                kwargs.pop("api_secret", None)
                kwargs.pop("ws_enabled", None)
                kwargs.pop("proxy", None)
                adapter = adapter_cls(**kwargs)
            self.add_adapter(adapter)

    async def start_all(self) -> None:
        if not self._adapters:
            logger.warning("No adapters registered")
            return
        for name, adapter in self._adapters.items():
            task = asyncio.create_task(adapter.start(), name=f"adapter-{name}")
            self._tasks[name] = task
            if monitoring_runtime is not None:
                try:
                    asyncio.create_task(monitoring_runtime.metrics.inc("adapter_start"))
                except Exception:
                    pass

    async def stop_all(self) -> None:
        await asyncio.gather(*(a.stop() for a in self._adapters.values()), return_exceptions=True)
        self._tasks.clear()

    def route_symbol(self, symbol: str) -> list[BaseMarketAdapter]:
        names = self._symbol_routes.get(symbol, [])
        return [self._adapters[n] for n in names if n in self._adapters]

    def get_health_status(self) -> dict[str, dict[str, Any]]:
        status = {name: a.get_health_status() for name, a in self._adapters.items()}
        if monitoring_runtime is not None:
            try:
                for item in status.values():
                    latency = float(item.get("avg_latency", 0.0)) * 1000.0
                    asyncio.create_task(monitoring_runtime.metrics.record("adapter_latency_ms", latency))
            except Exception:
                pass
        return status

    def get_adapter(self, name: str) -> BaseMarketAdapter | None:
        return self._adapters.get(name)

    @property
    def adapter_count(self) -> int:
        return len(self._adapters)

    @property
    def active_adapters(self) -> list[str]:
        return list(self._adapters.keys())

    @staticmethod
    def _import_class(path: str):
        module_name, class_name = path.rsplit(".", 1)
        module = importlib.import_module(module_name)
        return getattr(module, class_name)

    @staticmethod
    def _load_config(path: str) -> dict[str, Any]:
        with Path(path).open("r", encoding="utf-8") as f:
            return yaml.safe_load(f)
