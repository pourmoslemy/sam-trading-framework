from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal


@dataclass(slots=True)
class PerformanceSnapshot:
    timestamp: datetime
    equity: Decimal
    cumulative_pnl: Decimal
    sharpe_7d: Decimal
    sharpe_30d: Decimal
    max_drawdown_pct: Decimal
    current_drawdown_pct: Decimal
    win_rate: Decimal
    profit_factor: Decimal
    trade_count: int


class PerformanceTracker:
    """Deterministic 5-minute performance statistics with lock-protected state."""

    def __init__(self, snapshot_interval_sec: int = 300) -> None:
        self._lock = asyncio.Lock()
        self._snapshot_interval_sec = snapshot_interval_sec
        self._wallet_balance = Decimal("0")
        self._unrealized = Decimal("0")
        self._equity_points: list[tuple[datetime, Decimal]] = []
        self._returns_5m: list[tuple[datetime, Decimal]] = []
        self._wins = 0
        self._losses = 0
        self._gross_profit = Decimal("0")
        self._gross_loss = Decimal("0")
        self._trade_count = 0
        self._initial_equity: Decimal | None = None
        self._latest_snapshot: PerformanceSnapshot | None = None

    async def on_trade(self, *, timestamp: datetime, realized_pnl: Decimal, wallet_balance: Decimal) -> None:
        async with self._lock:
            self._wallet_balance = wallet_balance
            self._trade_count += 1
            if realized_pnl > 0:
                self._wins += 1
                self._gross_profit += realized_pnl
            elif realized_pnl < 0:
                self._losses += 1
                self._gross_loss += abs(realized_pnl)
            await self._push_equity_point(timestamp)

    async def on_mark_update(self, *, timestamp: datetime, unrealized_pnl: Decimal, wallet_balance: Decimal) -> None:
        async with self._lock:
            self._wallet_balance = wallet_balance
            self._unrealized = unrealized_pnl
            await self._push_equity_point(timestamp)

    async def compute_snapshot(self, timestamp: datetime | None = None) -> PerformanceSnapshot:
        async with self._lock:
            ts = timestamp or datetime.now(UTC)
            equity = self._wallet_balance + self._unrealized
            if self._initial_equity is None:
                self._initial_equity = equity

            cumulative = equity - self._initial_equity
            max_dd, curr_dd = self._drawdowns()
            sharpe7 = self._rolling_sharpe(days=7, now=ts)
            sharpe30 = self._rolling_sharpe(days=30, now=ts)
            win_rate = Decimal("0") if self._trade_count == 0 else Decimal(self._wins) / Decimal(self._trade_count)
            pf = Decimal("0") if self._gross_loss == 0 else self._gross_profit / self._gross_loss

            snap = PerformanceSnapshot(
                timestamp=ts,
                equity=equity,
                cumulative_pnl=cumulative,
                sharpe_7d=sharpe7,
                sharpe_30d=sharpe30,
                max_drawdown_pct=max_dd,
                current_drawdown_pct=curr_dd,
                win_rate=win_rate,
                profit_factor=pf,
                trade_count=self._trade_count,
            )
            self._latest_snapshot = snap
            return snap

    async def get_latest_snapshot(self) -> PerformanceSnapshot | None:
        async with self._lock:
            return self._latest_snapshot

    async def _push_equity_point(self, ts: datetime) -> None:
        equity = self._wallet_balance + self._unrealized
        if self._initial_equity is None:
            self._initial_equity = equity

        self._equity_points.append((ts, equity))
        self._equity_points = self._equity_points[-20_000:]

        if len(self._equity_points) < 2:
            return

        prev_ts, prev_equity = self._equity_points[-2]
        delta = (ts - prev_ts).total_seconds()
        if delta >= self._snapshot_interval_sec and prev_equity != 0:
            ret = (equity - prev_equity) / prev_equity
            self._returns_5m.append((ts, ret))
            self._returns_5m = self._returns_5m[-20_000:]

    def _drawdowns(self) -> tuple[Decimal, Decimal]:
        if not self._equity_points:
            return Decimal("0"), Decimal("0")

        peak = self._equity_points[0][1]
        max_dd = Decimal("0")
        curr_dd = Decimal("0")
        for _, eq in self._equity_points:
            if eq > peak:
                peak = eq
            if peak > 0:
                dd = (peak - eq) / peak
                if dd > max_dd:
                    max_dd = dd
                curr_dd = dd
        return max_dd, curr_dd

    def _rolling_sharpe(self, *, days: int, now: datetime) -> Decimal:
        window_start = now - timedelta(days=days)
        vals = [r for ts, r in self._returns_5m if ts >= window_start]
        if len(vals) < 2:
            return Decimal("0")

        mu = sum(vals, Decimal("0")) / Decimal(len(vals))
        var = sum((v - mu) * (v - mu) for v in vals) / Decimal(len(vals) - 1)
        if var <= 0:
            return Decimal("0")
        sigma = var.sqrt()
        return Decimal("0") if sigma == 0 else mu / sigma
