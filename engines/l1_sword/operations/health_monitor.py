from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any, Protocol


class HealthStatus(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    CRITICAL = "CRITICAL"


class EventBusLike(Protocol):
    @property
    def pending_task_count(self) -> int: ...


class RiskLike(Protocol):
    @property
    def is_halted(self) -> bool: ...


@dataclass(slots=True)
class HealthMonitor:
    stale_market_threshold_sec: int = 30
    max_queue_depth: int = 1000
    max_memory_pct: float = 80.0

    _lock: asyncio.Lock = field(init=False)
    _last_market_ts: datetime | None = field(default=None, init=False)
    _db_errors: int = field(default=0, init=False)
    _ws_connected: bool = field(default=True, init=False)
    _forced_memory_pct: float | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._lock = asyncio.Lock()

    async def mark_market_data(self, ts: datetime) -> None:
        async with self._lock:
            self._last_market_ts = ts.astimezone(UTC)

    async def mark_db_error(self) -> None:
        async with self._lock:
            self._db_errors += 1

    async def set_ws_connected(self, connected: bool) -> None:
        async with self._lock:
            self._ws_connected = connected

    async def inject_memory_pct_for_test(self, value: float | None) -> None:
        async with self._lock:
            self._forced_memory_pct = value

    async def check_all(self, *, event_bus: EventBusLike, risk: RiskLike, now: datetime) -> HealthStatus:
        d = await self.diagnostics(event_bus=event_bus, risk=risk, now=now)
        if d["risk_halted"] or d["memory_pct"] >= 95.0 or d["queue_depth"] >= 5000:
            return HealthStatus.CRITICAL
        if (not d["ws_connected"]) or d["market_data_stale"] or d["queue_depth"] > self.max_queue_depth or d["memory_pct"] > self.max_memory_pct or d["db_errors"] > 0:
            return HealthStatus.DEGRADED
        return HealthStatus.HEALTHY

    async def diagnostics(self, *, event_bus: EventBusLike, risk: RiskLike, now: datetime) -> dict[str, Any]:
        async with self._lock:
            market_stale = True
            if self._last_market_ts is not None:
                market_stale = (now.astimezone(UTC) - self._last_market_ts) > timedelta(seconds=self.stale_market_threshold_sec)

            mem = self._forced_memory_pct if self._forced_memory_pct is not None else _memory_pct()
            return {
                "ws_connected": self._ws_connected,
                "market_data_stale": market_stale,
                "queue_depth": int(event_bus.pending_task_count),
                "memory_pct": float(mem),
                "db_errors": int(self._db_errors),
                "risk_halted": bool(risk.is_halted),
            }


def _memory_pct() -> float:
    try:
        rss_kb = 0.0
        with open("/proc/self/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss_kb = float(line.split()[1])
                    break
        mem_total_kb = 0.0
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_total_kb = float(line.split()[1])
                    break
        if mem_total_kb <= 0:
            return 0.0
        return (rss_kb / mem_total_kb) * 100.0
    except Exception:
        return 0.0
