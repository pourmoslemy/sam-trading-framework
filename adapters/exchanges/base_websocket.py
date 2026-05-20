from __future__ import annotations

import abc
import asyncio
import json
import logging
from collections import deque
from time import perf_counter
from typing import Any

from adapters.events import WebSocketHealthCheck
from core.event_bus import EventBus

logger = logging.getLogger("sam.adapters.websocket")


class BaseWebSocket(abc.ABC):
    """Async websocket client with reconnect, heartbeat, and metrics hooks."""

    def __init__(
        self,
        *,
        event_bus: EventBus,
        exchange: str,
        url: str,
        symbols: list[str],
        channels: list[str],
        max_attempts: int = 10,
        backoff_base: float = 2.0,
        max_delay: float = 60.0,
        heartbeat_interval: float = 20.0,
        connect_impl: Any | None = None,
    ) -> None:
        self._event_bus = event_bus
        self._exchange = exchange
        self._url = url
        self._symbols = symbols
        self._channels = channels
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base
        self._max_delay = max_delay
        self._heartbeat_interval = heartbeat_interval
        self._connect_impl = connect_impl

        self._ws: Any | None = None
        self._listen_task: asyncio.Task[Any] | None = None
        self._health_task: asyncio.Task[Any] | None = None
        self._stop_event = asyncio.Event()
        self._connected = False
        self._reconnect_count = 0
        self._message_counter = 0
        self._latency_ms_window: deque[float] = deque(maxlen=1000)
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        if self._listen_task and not self._listen_task.done():
            return
        self._stop_event.clear()
        self._listen_task = asyncio.create_task(self._run_loop(), name=f"ws-{self._exchange}-listen")
        self._health_task = asyncio.create_task(self._health_publisher(), name=f"ws-{self._exchange}-health")

    async def disconnect(self) -> None:
        self._stop_event.set()
        if self._listen_task:
            self._listen_task.cancel()
            await asyncio.gather(self._listen_task, return_exceptions=True)
        if self._health_task:
            self._health_task.cancel()
            await asyncio.gather(self._health_task, return_exceptions=True)
        await self._close_ws()

    async def subscribe(self, channels: list[str]) -> None:
        if self._ws is None:
            return
        payload = self._build_subscribe_payload(channels)
        if payload is None:
            return
        await self._safe_send(payload)

    async def _run_loop(self) -> None:
        attempt = 0
        while not self._stop_event.is_set():
            try:
                should_reconnect = await self._open_and_listen()
                attempt = 0
                if not should_reconnect:
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                attempt += 1
                self._reconnect_count += 1
                logger.warning(
                    "websocket_reconnect exchange=%s attempt=%s error=%s",
                    self._exchange,
                    attempt,
                    exc,
                )
                if attempt > self._max_attempts:
                    logger.error("websocket_giveup exchange=%s", self._exchange)
                    return
                delay = min(self._backoff_base ** attempt, self._max_delay)
                await asyncio.sleep(delay)

    async def _open_and_listen(self) -> bool:
        connect_fn = self._connect_impl
        if connect_fn is None:
            import websockets  # type: ignore

            connect_fn = websockets.connect

        logger.info("websocket_connected exchange=%s url=%s", self._exchange, self._url)

        async with connect_fn(self._url, ping_interval=self._heartbeat_interval, ping_timeout=self._heartbeat_interval) as ws:
            self._ws = ws
            self._connected = True
            await self.subscribe(self._compose_channels())
            async for raw in ws:
                t0 = perf_counter()
                msg = self._parse_raw(raw)
                if msg is None:
                    continue
                self._message_counter += 1
                await self.handle_message(msg)
                self._latency_ms_window.append((perf_counter() - t0) * 1000.0)

        self._connected = False
        await self._close_ws()
        logger.info("websocket_disconnected exchange=%s", self._exchange)
        # Clean stream completion: do not force reconnect loop by default.
        return False

    async def _close_ws(self) -> None:
        async with self._lock:
            ws = self._ws
            self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        self._connected = False

    async def _safe_send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            return
        await self._ws.send(json.dumps(payload, separators=(",", ":")))

    def _parse_raw(self, raw: Any) -> dict[str, Any] | None:
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            if isinstance(raw, str):
                return json.loads(raw)
            if isinstance(raw, dict):
                return raw
            return None
        except Exception as exc:
            logger.warning("parse_error exchange=%s error=%s", self._exchange, exc)
            return None

    async def _health_publisher(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(60.0)
            avg_latency = (
                sum(self._latency_ms_window) / len(self._latency_ms_window)
                if self._latency_ms_window
                else 0.0
            )
            evt = WebSocketHealthCheck(
                exchange=self._exchange,
                connected=self._connected,
                reconnect_count=self._reconnect_count,
                message_rate=float(self._message_counter / 60.0),
                avg_latency_ms=avg_latency,
            )
            self._message_counter = 0
            await self._event_bus.publish("websocket_health", evt)

    def _compose_channels(self) -> list[str]:
        out: list[str] = []
        for symbol in self._symbols:
            for channel in self._channels:
                out.append(f"{channel}.{symbol}")
        return out

    @abc.abstractmethod
    async def handle_message(self, message: dict[str, Any]) -> None:
        ...

    @abc.abstractmethod
    def _build_subscribe_payload(self, channels: list[str]) -> dict[str, Any] | None:
        ...
