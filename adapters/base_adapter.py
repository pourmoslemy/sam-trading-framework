import asyncio
import logging
import time
from datetime import datetime, timezone
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse
import aiohttp

from core.event_bus import EventBus
from core.circuit_breaker import CircuitBreaker
from core.rate_limiter import RateLimiter
from models.types import AdapterConnectionState


logger = logging.getLogger("sam.adapter")


class BaseMarketAdapter(ABC):
    """
    Modern base class for market adapters using fetch/parse pattern.
    
    Subclasses must implement:
    - exchange_name property
    - base_url property
    - _fetch_orderbook(raw_symbol)
    - _fetch_trades(raw_symbol)
    - _fetch_market_stats(raw_symbol)
    - _parse_orderbook(raw_data, symbol)
    - _parse_trades(raw_data, symbol)
    - _parse_market_stats(raw_data, symbol)
    """

    SYMBOL_MAP: Dict[str, str] = {}

    def __init__(
        self,
        event_bus: EventBus,
        symbols: Optional[List[str]] = None,
        poll_interval: float = 2.0,
        max_retries: int = 3,
        request_timeout: float = 10.0,
        proxy: str = "",
        rate_limit_calls: int = 10,
        rate_limit_period: float = 1.0,
        circuit_failure_threshold: int = 5,
        circuit_recovery_timeout: float = 60.0,
    ):
        self.event_bus = event_bus
        self.symbols: List[str] = symbols or list(self.SYMBOL_MAP.keys())
        self.poll_interval = poll_interval
        self.max_retries = max_retries
        self.request_timeout = request_timeout
        self._proxy = proxy.strip()

        self._session: Optional[aiohttp.ClientSession] = None
        self._circuit = CircuitBreaker(
            failure_threshold=circuit_failure_threshold,
            recovery_timeout=circuit_recovery_timeout,
        )
        self._rate_limiter = RateLimiter(
            max_calls=rate_limit_calls,
            period=rate_limit_period,
        )

        self._is_running = False
        self._tasks: Set[asyncio.Task] = set()
        self._health = AdapterConnectionState.DISCONNECTED
        self._error_count = 0
        self._total_requests = 0
        self._total_errors = 0
        self._last_success: Optional[datetime] = None
        self._latencies: List[float] = []

        self.logger = logging.getLogger(f"sam.adapter.{self.exchange_name}")

    @property
    @abstractmethod
    def exchange_name(self) -> str:
        """Return exchange identifier, e.g. 'nobitex'"""
        ...

    @property
    @abstractmethod
    def base_url(self) -> str:
        """Return base API URL"""
        ...

    @abstractmethod
    async def _fetch_orderbook(self, raw_symbol: str) -> Dict[str, Any]:
        """Fetch raw orderbook from exchange"""
        ...

    @abstractmethod
    async def _fetch_trades(self, raw_symbol: str) -> Dict[str, Any]:
        """Fetch raw trades from exchange"""
        ...

    @abstractmethod
    async def _fetch_market_stats(self, raw_symbol: str) -> Dict[str, Any]:
        """Fetch raw market stats from exchange"""
        ...

    @abstractmethod
    def _parse_orderbook(self, raw_data: Dict[str, Any], symbol: str) -> Dict[str, Any]:
        """Parse orderbook to unified format"""
        ...

    @abstractmethod
    def _parse_trades(self, raw_data: Dict[str, Any], symbol: str) -> List[Dict[str, Any]]:
        """Parse trades to unified format"""
        ...

    @abstractmethod
    def _parse_market_stats(self, raw_data: Dict[str, Any], symbol: str) -> Dict[str, Any]:
        """Parse market stats to unified format"""
        ...

    async def start(self):
        if self._is_running:
            return

        self.logger.info(f"[{self.exchange_name}] Starting adapter for {len(self.symbols)} symbols")

        timeout = aiohttp.ClientTimeout(total=self.request_timeout)
        connector = self._build_connector()
        self._session = aiohttp.ClientSession(timeout=timeout, connector=connector)

        self._is_running = True
        self._health = AdapterConnectionState.CONNECTING

        for symbol in self.symbols:
            task = asyncio.create_task(self._poll_symbol(symbol))
            self._tasks.add(task)

        self.logger.info(f"[{self.exchange_name}] Adapter started ({len(self._tasks)} tasks)")

    async def stop(self):
        if not self._is_running:
            return

        self.logger.info(f"[{self.exchange_name}] Stopping adapter")
        self._is_running = False

        for task in self._tasks:
            task.cancel()

        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        if self._session and not self._session.closed:
            await self._session.close()

        self._health = AdapterConnectionState.DISCONNECTED
        self.logger.info(f"[{self.exchange_name}] Adapter stopped")

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict] = None,
    ) -> Dict:
        """Make HTTP request with retry logic, rate limiting, and circuit breaker."""
        if not self._circuit.allow_request():
            raise RuntimeError("Circuit breaker open")

        await self._rate_limiter.acquire()

        url = f"{self.base_url}{path}"

        for attempt in range(self.max_retries):
            start = time.time()

            try:
                self._total_requests += 1

                async with self._session.request(
                    method,
                    url,
                    json=params if method == "POST" else None,
                    params=params if method == "GET" else None,
                    proxy=self._proxy if self._uses_http_proxy else None,
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json()

                    latency = time.time() - start
                    self._latencies.append(latency)

                    self._circuit.record_success()
                    self._last_success = datetime.now(timezone.utc)
                    self._health = AdapterConnectionState.CONNECTED

                    return data

            except Exception as e:
                self._total_errors += 1
                self._error_count += 1
                self._circuit.record_failure()

                if attempt == self.max_retries - 1:
                    self._health = AdapterConnectionState.DEGRADED
                    self.logger.error(f"[{self.exchange_name}] Request failed: {e}")
                    raise

                await asyncio.sleep(1)

    @property
    def _uses_http_proxy(self) -> bool:
        if not self._proxy:
            return False
        scheme = urlparse(self._proxy).scheme.lower()
        return scheme.startswith("http")

    @property
    def _uses_socks_proxy(self) -> bool:
        if not self._proxy:
            return False
        scheme = urlparse(self._proxy).scheme.lower()
        return scheme.startswith("socks")

    def _build_connector(self) -> aiohttp.BaseConnector | None:
        if not self._uses_socks_proxy:
            return None
        try:
            from aiohttp_socks import ProxyConnector
        except ImportError as exc:
            raise RuntimeError(
                "SOCKS proxy configured but 'aiohttp-socks' is not installed. "
                "Install with: pip install aiohttp-socks"
            ) from exc
        return ProxyConnector.from_url(self._proxy)

    async def _publish(self, topic: str, event: Any) -> None:
        """Protected wrapper for EventBus.publish()."""
        if event is None:
            return
        await self.event_bus.publish(topic, event)

    async def _poll_symbol(self, symbol: str):
        """Poll a symbol with parallel fetches for orderbook, trades, and stats."""
        while self._is_running:
            try:
                raw_symbol = self.SYMBOL_MAP.get(symbol, symbol)

                # Fetch all data in parallel
                orderbook_data, trades_data, stats_data = await asyncio.gather(
                    self._fetch_orderbook(raw_symbol),
                    self._fetch_trades(raw_symbol),
                    self._fetch_market_stats(raw_symbol),
                    return_exceptions=True,
                )

                # ── Parse and publish orderbook ──
                if not isinstance(orderbook_data, BaseException):
                    orderbook = self._parse_orderbook(orderbook_data, symbol)
                    if orderbook is not None:
                        await self._publish("orderbook", orderbook)
                else:
                    self.logger.debug(
                        f"[{self.exchange_name}] Orderbook fetch failed for {symbol}: {orderbook_data}"
                    )

                # ── Parse and publish trades ──
                if not isinstance(trades_data, BaseException):
                    trades = self._parse_trades(trades_data, symbol)
                    for trade in trades:
                        await self._publish("trade", trade)
                else:
                    self.logger.debug(
                        f"[{self.exchange_name}] Trades fetch failed for {symbol}: {trades_data}"
                    )

                # ── Parse and publish stats ──
                if not isinstance(stats_data, BaseException):
                    stats = self._parse_market_stats(stats_data, symbol)
                    if stats is not None:
                        await self._publish("market_stats", stats)
                else:
                    self.logger.debug(
                        f"[{self.exchange_name}] Stats fetch failed for {symbol}: {stats_data}"
                    )

            except asyncio.CancelledError:
                return
            except Exception as e:
                self.logger.error(f"[{self.exchange_name}] Poll error for {symbol}: {e}")

            await asyncio.sleep(self.poll_interval)


    def get_health_status(self) -> Dict[str, Any]:
        return {
            "exchange": self.exchange_name,
            "health": self._health.value,
            "is_running": self._is_running,
            "total_requests": self._total_requests,
            "total_errors": self._total_errors,
            "error_count": self._error_count,
            "last_success": self._last_success.isoformat() if self._last_success else None,
            "avg_latency": sum(self._latencies[-100:]) / len(self._latencies[-100:]) if self._latencies else 0,
            "circuit_state": "open" if not self._circuit.allow_request() else "closed",
        }
