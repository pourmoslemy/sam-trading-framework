from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from core.event_bus import EventBus
from engines.l1_sword.risk.exposure_tracker import ExposureTracker
from engines.l1_sword.risk.position_limits import PositionLimits
from engines.l1_sword.risk.risk_events import RiskHaltEvent, RiskResumeEvent, RiskViolationEvent
from models.events import ExecutionIntentEvent


class RiskLevel(str, Enum):
    NORMAL = "NORMAL"
    ELEVATED = "ELEVATED"
    CRITICAL = "CRITICAL"
    HALTED = "HALTED"


@dataclass(slots=True)
class RiskDecision:
    allowed: bool
    reason: str | None
    risk_level: RiskLevel


class RiskManager:
    """Single-entry pre-trade risk gate with kill-switch semantics."""

    def __init__(
        self,
        *,
        limits: PositionLimits,
        exposure_tracker: ExposureTracker,
        event_bus: EventBus,
    ) -> None:
        self._limits = limits
        self._tracker = exposure_tracker
        self._event_bus = event_bus
        self._halted = False

    async def manual_halt(self, *, reason: str, timestamp: datetime) -> None:
        self._halted = True
        await self._event_bus.publish(
            "risk_halt",
            RiskHaltEvent(timestamp=timestamp, reason=reason, auto_triggered=False),
        )

    async def manual_resume(self, *, reason: str, timestamp: datetime) -> None:
        self._halted = False
        await self._event_bus.publish("risk_resume", RiskResumeEvent(timestamp=timestamp, reason=reason))

    async def pre_trade_check(
        self,
        intent: ExecutionIntentEvent,
        *,
        reference_price_usdt: Decimal,
        wallet_available_usdt: Decimal,
    ) -> RiskDecision:
        ts = intent.timestamp
        if self._halted:
            return await self._reject(intent, "manual_halt_active", RiskLevel.HALTED, ts)

        snap = await self._tracker.snapshot(ts)
        loss_ratio = self._loss_ratio(snap.daily_loss_usdt)
        risk_level = self._risk_level(loss_ratio)

        if risk_level == RiskLevel.HALTED:
            self._halted = True
            await self._event_bus.publish(
                "risk_halt",
                RiskHaltEvent(timestamp=ts, reason="max_daily_loss_reached", auto_triggered=True),
            )
            return await self._reject(intent, "max_daily_loss_reached", RiskLevel.HALTED, ts)

        order_notional = Decimal(str(intent.quantity)) * reference_price_usdt

        if order_notional > self._limits.max_single_order_usdt:
            return await self._reject(intent, "max_single_order_exceeded", risk_level, ts, order_notional)

        symbol_exposure = snap.symbol_exposure_usdt.get(intent.symbol, Decimal("0"))
        if symbol_exposure + order_notional > self._limits.max_position_usdt_per_symbol:
            return await self._reject(intent, "max_symbol_exposure_exceeded", risk_level, ts, order_notional)

        if snap.gross_exposure_usdt + order_notional > self._limits.max_total_exposure_usdt:
            return await self._reject(intent, "max_total_exposure_exceeded", risk_level, ts, order_notional)

        current_orders = await self._tracker.register_order_attempt(ts)
        if Decimal(current_orders) > self._limits.max_orders_per_minute:
            return await self._reject(intent, "max_orders_per_minute_exceeded", risk_level, ts, order_notional)

        if wallet_available_usdt < order_notional:
            return await self._reject(intent, "insufficient_wallet_balance", risk_level, ts, order_notional)

        return RiskDecision(allowed=True, reason=None, risk_level=risk_level)

    def _loss_ratio(self, daily_loss_usdt: Decimal) -> Decimal:
        if self._limits.max_daily_loss_usdt <= 0:
            return Decimal("0")
        return daily_loss_usdt / self._limits.max_daily_loss_usdt

    def _risk_level(self, loss_ratio: Decimal) -> RiskLevel:
        if loss_ratio >= Decimal("1"):
            return RiskLevel.HALTED
        if loss_ratio >= Decimal("0.8"):
            return RiskLevel.CRITICAL
        if loss_ratio >= Decimal("0.5"):
            return RiskLevel.ELEVATED
        return RiskLevel.NORMAL

    async def _reject(
        self,
        intent: ExecutionIntentEvent,
        reason: str,
        level: RiskLevel,
        ts: datetime,
        order_notional: Decimal = Decimal("0"),
    ) -> RiskDecision:
        await self._event_bus.publish(
            "risk_violation",
            RiskViolationEvent(
                timestamp=ts,
                symbol=intent.symbol,
                reason=reason,
                requested_notional_usdt=order_notional,
                risk_level=level.value,
                details={"side": intent.side, "quantity": intent.quantity},
            ),
        )
        return RiskDecision(allowed=False, reason=reason, risk_level=level)
