"""
SAM Project — Fire-and-Forget EventBus (Topic-Based)
=====================================================
Central nervous system of the SAMURAI architecture.

All inter-engine communication flows through this bus.
Publishers are NEVER blocked by slow subscribers.

Architecture: Fire-and-Forget with isolated handler execution.
Topic-based routing: publish("market.orderbook", event) → handlers.
"""

import asyncio
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable, Dict, List, Set

from models.events import BaseEvent

try:
    from monitoring.runtime import runtime as monitoring_runtime
except Exception:
    monitoring_runtime = None

logger = logging.getLogger("sam.event_bus")

# Type alias for async event handlers
EventHandler = Callable[[BaseEvent], Awaitable[None]]


class EventBus:
    """
    Asynchronous, fire-and-forget, **topic-based** event bus.

    Key guarantees:
        1. publish() returns IMMEDIATELY — publishers are never blocked.
        2. Each handler runs in its own background task.
        3. Handler exceptions are isolated — one failure never affects others.
        4. Background tasks are retained in a set to prevent GC collection.
    """

    def __init__(self) -> None:
        # topic (str) -> list of async handlers
        self._subscribers: Dict[str, List[EventHandler]] = defaultdict(list)
        self._background_tasks: Set[asyncio.Task] = set()

    # ───────────────── subscribe / unsubscribe ─────────────────

    def subscribe(self, topic: str, handler: EventHandler) -> None:
        """Register *handler* for *topic*."""
        self._subscribers[topic].append(handler)
        logger.debug(
            "Subscribed handler '%s' to topic '%s'",
            handler.__qualname__,
            topic,
        )
        if monitoring_runtime is not None:
            try:
                asyncio.create_task(monitoring_runtime.metrics.inc("event_subscriptions"))
            except Exception:
                pass

    def unsubscribe(self, topic: str, handler: EventHandler) -> None:
        """Remove a previously registered handler."""
        handlers = self._subscribers.get(topic, [])
        if handler in handlers:
            handlers.remove(handler)
            logger.debug(
                "Unsubscribed handler '%s' from topic '%s'",
                handler.__qualname__,
                topic,
            )

    # ───────────────── publish ─────────────────

    async def publish(self, topic: str, event: BaseEvent) -> None:
        """
        Fire-and-forget: dispatch *event* to every handler of *topic*.

        Each handler executes in an independent ``asyncio.Task`` so that
        a slow or failing subscriber never blocks the publisher.
        """
        if not isinstance(event, BaseEvent):
            raise TypeError(
                f"EventBus.publish() expects a BaseEvent instance, "
                f"got {type(event).__name__}. "
                f"Signature: publish(topic: str, event: BaseEvent)"
            )

        handlers = self._subscribers.get(topic, [])

        if monitoring_runtime is not None:
            try:
                asyncio.create_task(monitoring_runtime.metrics.inc("events_published"))
                asyncio.create_task(monitoring_runtime.metrics.gauge("event_throughput_eps", float(len(self._background_tasks) + 1)))
                if hasattr(event, "timestamp") and event.timestamp is not None:
                    asyncio.create_task(monitoring_runtime.metrics.gauge("market_data_last_ts", float(event.timestamp.timestamp())))
            except Exception:
                pass

        if not handlers:
            logger.debug("No subscribers for topic '%s'", topic)
            return

        for handler in handlers:
            task = asyncio.create_task(
                self._safe_execute(handler, event, topic),
                name=f"{topic}->{handler.__qualname__}",
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    # ───────────────── internal helpers ─────────────────

    async def _safe_execute(
        self,
        handler: EventHandler,
        event: BaseEvent,
        topic: str,
    ) -> None:
        """Run one handler; catch and log any exception."""
        start = asyncio.get_running_loop().time()
        try:
            await handler(event)
        except Exception:
            logger.exception(
                "Handler '%s' failed on topic '%s' (event=%s)",
                handler.__qualname__,
                topic,
                type(event).__name__,
            )
        finally:
            if monitoring_runtime is not None:
                try:
                    elapsed_ms = (asyncio.get_running_loop().time() - start) * 1000.0
                    asyncio.create_task(monitoring_runtime.metrics.record("processing_latency_ms", elapsed_ms))
                except Exception:
                    pass

    # ───────────────── drain / diagnostics ─────────────────

    async def drain(self, timeout: float = 5.0) -> None:
        """Wait for all pending background tasks to finish."""
        if not self._background_tasks:
            return

        pending = len(self._background_tasks)
        logger.info(
            "Draining %d pending event task(s) (timeout=%.1fs)...",
            pending,
            timeout,
        )

        done, not_done = await asyncio.wait(
            self._background_tasks,
            timeout=timeout,
        )

        if not_done:
            logger.warning(
                "Drain timeout: %d task(s) still running after %.1fs — cancelling",
                len(not_done),
                timeout,
            )
            for task in not_done:
                task.cancel()

    @property
    def pending_task_count(self) -> int:
        """Number of handler tasks still running."""
        return len(self._background_tasks)

    @property
    def subscriber_count(self) -> int:
        """Total number of registered handlers across all topics."""
        return sum(len(h) for h in self._subscribers.values())

    @property
    def topics(self) -> List[str]:
        """List of topics that have at least one subscriber."""
        return [t for t, h in self._subscribers.items() if h]
