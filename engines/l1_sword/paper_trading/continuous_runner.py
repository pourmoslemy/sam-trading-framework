from __future__ import annotations

import asyncio
import signal
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

import uvicorn

from adapters.adapter_manager import AdapterManager
from core.event_bus import EventBus
from engines.l1_sword.analytics.live_dashboard import DashboardContext, create_app
from engines.l1_sword.analytics.performance_tracker import PerformanceTracker
from engines.l1_sword.operations.daily_reporter import DailyReporter
from engines.l1_sword.operations.health_monitor import HealthMonitor, HealthStatus


@dataclass(slots=True)
class RunnerConfig:
    websocket_max_retries: int = 3
    websocket_backoff_base_sec: int = 2
    dashboard_port: int = 8080


class _RiskStateProxy:
    def __init__(self) -> None:
        self._halted = False

    @property
    def is_halted(self) -> bool:
        return self._halted

    async def state(self) -> dict[str, Any]:
        return {"halted": self._halted}


class ContinuousPaperRunner:
    """24/7 stability orchestration runner with deterministic supervision loops."""

    def __init__(
        self,
        *,
        adapter_manager: AdapterManager,
        trade_provider: Any,
        config: RunnerConfig | None = None,
    ) -> None:
        self._cfg = config or RunnerConfig()
        self._event_bus = EventBus()
        self._adapter_manager = adapter_manager
        self._performance = PerformanceTracker(snapshot_interval_sec=300)
        self._health = HealthMonitor(stale_market_threshold_sec=30, max_queue_depth=1000, max_memory_pct=80)
        self._reporter = DailyReporter(output_dir="reports")
        self._risk_proxy = _RiskStateProxy()
        self._trade_provider = trade_provider

        self._stop_event = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._dashboard_server: uvicorn.Server | None = None
        self._started_at: datetime | None = None

    async def start(self) -> None:
        self._started_at = datetime.now(UTC)
        self._install_signal_handlers()

        app = create_app(
            DashboardContext(
                health_provider=self,
                performance_provider=self._performance,
                risk_provider=self._risk_proxy,
                trade_provider=self._trade_provider,
            )
        )
        self._dashboard_server = await self._start_dashboard(app, self._cfg.dashboard_port)

        await self._adapter_manager.start_all()

        self._tasks = [
            asyncio.create_task(self._health_loop(), name="stability-health-loop"),
            asyncio.create_task(self._snapshot_loop(), name="stability-snapshot-loop"),
            asyncio.create_task(self._daily_report_loop(), name="stability-daily-report-loop"),
        ]

        await self._stop_event.wait()
        await self._graceful_shutdown()

    async def stop(self) -> None:
        self._stop_event.set()

    async def _graceful_shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        await self._adapter_manager.stop_all()

        if self._dashboard_server is not None:
            self._dashboard_server.should_exit = True

    async def _start_dashboard(self, app, port: int) -> uvicorn.Server:
        cfg = uvicorn.Config(app=app, host="0.0.0.0", port=port, log_level="info")
        server = uvicorn.Server(cfg)
        asyncio.create_task(server.serve(), name="stability-dashboard")
        return server

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop_event.set)
            except NotImplementedError:
                pass

    async def _health_loop(self) -> None:
        retries = 0
        while not self._stop_event.is_set():
            status = await self.check_all()
            if status == HealthStatus.CRITICAL:
                retries += 1
                if retries > self._cfg.websocket_max_retries:
                    await self.stop()
                    return
                delay = self._cfg.websocket_backoff_base_sec ** retries
                await asyncio.sleep(delay)
            else:
                retries = 0
                await asyncio.sleep(60)

    async def _snapshot_loop(self) -> None:
        while not self._stop_event.is_set():
            await self._performance.compute_snapshot(datetime.now(UTC))
            await asyncio.sleep(300)

    async def _daily_report_loop(self) -> None:
        while not self._stop_event.is_set():
            now = datetime.now(UTC)
            target = datetime.combine(now.date(), time(0, 5), tzinfo=UTC)
            if now >= target:
                target = target + timedelta(days=1)
            await asyncio.sleep((target - now).total_seconds())

            snap = await self._performance.compute_snapshot(datetime.now(UTC))
            uptime = int((datetime.now(UTC) - (self._started_at or datetime.now(UTC))).total_seconds())
            await self._reporter.generate(
                timestamp=datetime.now(UTC),
                performance=snap,
                risk_blocks=0,
                halt_events=0,
                avg_slippage_bps=0.0,
                avg_latency_ms=0.0,
                uptime_seconds=uptime,
            )

    async def check_all(self) -> HealthStatus:
        return await self._health.check_all(event_bus=self._event_bus, risk=self._risk_proxy, now=datetime.now(UTC))

    async def diagnostics(self) -> dict[str, Any]:
        return await self._health.diagnostics(event_bus=self._event_bus, risk=self._risk_proxy, now=datetime.now(UTC))
