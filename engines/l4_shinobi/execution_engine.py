from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import uuid4

from core.base_engine import BaseEngine
from core.state_manager import StateManager
from core.state_schema import ShinobiSnapshot, execution_intent_from_payload, execution_intent_to_payload
from models.events import BaseEvent, EventType, ExecutionIntentEvent
from models.types import Exchange

try:
    from monitoring.runtime import runtime as monitoring_runtime
except Exception:
    monitoring_runtime = None

from .events import (
    ExecutionFailureEvent,
    ExecutionReportEvent,
    IntentRejectedEvent,
    OrderCompletedEvent,
)
from .fill_tracker import FillTracker
from .intent_validator import IntentValidator, TradabilityAdapter
from .order_router import RouterAdapter, SmartOrderRouter
from .slicers.iceberg import IcebergSlicer
from .slicers.twap import TWAPSlicer
from .slicers.vwap import VWAPSlicer
from .slippage_model import SlippageModel

logger = logging.getLogger("sam.l4_shinobi")


class ExecutableAdapter(TradabilityAdapter, RouterAdapter, Protocol):
    async def get_adv(self, symbol: str) -> float: ...

    async def get_volatility(self, symbol: str) -> float: ...

    async def submit_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        order_type: str,
        limit_price: float | None,
        metadata: dict[str, Any],
    ) -> dict[str, Any]: ...


@dataclass(slots=True)
class ShinobiConfig:
    default_slicer: str = "twap"
    twap_duration_seconds: int = 300
    twap_num_slices: int = 10
    vwap_participation_rate: float = 0.1
    iceberg_visible_quantity_ratio: float = 0.2
    impact_coefficient: float = 0.1
    spread_weight: float = 1.0
    liquidity_weight: float = 0.5
    latency_weight: float = 0.2
    max_spread_bps: float = 50.0
    max_participation_rate: float = 0.25


class ShinobiExecutionEngine(BaseEngine):
    """L4 SHINOBI: converts portfolio execution intents into routed child orders."""

    def __init__(
        self,
        event_bus,
        adapters: list[ExecutableAdapter],
        config: dict[str, Any] | None = None,
        state_manager: StateManager | None = None,
    ) -> None:
        super().__init__(event_bus=event_bus, name="L4-SHINOBI")
        cfg = self._parse_config(config or {})
        self._cfg = cfg
        self._adapters = adapters
        self._state_manager = state_manager
        self._validator = IntentValidator(max_spread_bps=cfg.max_spread_bps)
        self._router = SmartOrderRouter(liquidity_weight=cfg.liquidity_weight, latency_weight=cfg.latency_weight)
        self._slippage = SlippageModel(impact_coefficient=cfg.impact_coefficient, spread_weight=cfg.spread_weight)
        self._twap = TWAPSlicer(duration_seconds=cfg.twap_duration_seconds, num_slices=cfg.twap_num_slices)
        self._vwap = VWAPSlicer(participation_rate=cfg.vwap_participation_rate)
        self._iceberg = IcebergSlicer(visible_quantity_ratio=cfg.iceberg_visible_quantity_ratio)
        self._active_intents: dict[str, ExecutionIntentEvent] = {}
        self._child_orders: list[dict[str, Any]] = []
        self._fill_tracker_state: dict[str, dict[str, float]] = {}

    def _parse_config(self, raw: dict[str, Any]) -> ShinobiConfig:
        twap = raw.get("twap", {})
        vwap = raw.get("vwap", {})
        iceberg = raw.get("iceberg", {})
        slippage = raw.get("slippage", {})
        routing = raw.get("routing", {})
        risk = raw.get("risk", {})
        return ShinobiConfig(
            default_slicer=str(raw.get("default_slicer", "twap")).lower(),
            twap_duration_seconds=int(twap.get("duration_seconds", 300)),
            twap_num_slices=int(twap.get("num_slices", 10)),
            vwap_participation_rate=float(vwap.get("participation_rate", 0.1)),
            iceberg_visible_quantity_ratio=float(iceberg.get("visible_quantity_ratio", 0.2)),
            impact_coefficient=float(slippage.get("impact_coefficient", 0.1)),
            spread_weight=float(slippage.get("spread_weight", 1.0)),
            liquidity_weight=float(routing.get("liquidity_weight", 0.5)),
            latency_weight=float(routing.get("latency_weight", 0.2)),
            max_spread_bps=float(risk.get("max_spread_bps", 50)),
            max_participation_rate=float(risk.get("max_participation_rate", 0.25)),
        )

    async def _initialize(self) -> None:
        self.event_bus.subscribe(EventType.EXECUTION_INTENT, self._on_execution_intent)
        await self.restore_state()
        logger.info("[%s] initialized", self.name)

    async def _run(self) -> None:
        while self._is_running:
            await asyncio.sleep(0.1)

    async def _shutdown(self) -> None:
        logger.info("[%s] shutdown", self.name)

    async def _on_execution_intent(self, event: BaseEvent) -> None:
        if not isinstance(event, ExecutionIntentEvent):
            return
        if not self._adapters:
            await self._emit_failure(event, Exchange.SYNTHETIC, "no_adapters_available", retriable=False)
            return

        intent_id = self._intent_id(event)
        self._active_intents[intent_id] = event
        if monitoring_runtime is not None:
            try:
                await monitoring_runtime.journal.log_event("execution_intent_received", event.timestamp, event.symbol, {"intent_id": intent_id, "qty": event.quantity})
            except Exception:
                pass
        await self._snapshot_state(event.timestamp)

        adapter = self._adapters[0]
        validation = await self._validator.validate_intent(event, adapter)
        if not validation.valid:
            if monitoring_runtime is not None:
                try:
                    await monitoring_runtime.metrics.inc("order_rejection_count")
                    await monitoring_runtime.journal.log_event("intent_rejected", event.timestamp, event.symbol, {"intent_id": intent_id, "reason": validation.reason})
                except Exception:
                    pass
            await self.event_bus.publish(
                "intent_rejected",
                IntentRejectedEvent(
                    timestamp=event.timestamp,
                    symbol=event.symbol,
                    exchange=adapter.exchange,
                    reason=validation.reason,
                    intent_id=intent_id,
                    details={"strategy": event.strategy, "side": event.side, "qty": event.quantity},
                ),
            )
            self._active_intents.pop(intent_id, None)
            await self._snapshot_state(event.timestamp)
            return

        routed = await self._router.route(event.symbol, self._adapters, event.side, event.urgency)
        chosen = self._find_adapter(routed.exchange)
        if chosen is None:
            await self._emit_failure(event, Exchange.SYNTHETIC, "routed_exchange_not_available", retriable=True)
            return

        bid, ask, _, _ = await chosen.get_top_of_book(event.symbol)
        mid = (bid + ask) / 2.0 if bid > 0.0 and ask > 0.0 else max(event.reference_price, 0.0)
        spread_bps = ((ask - bid) / mid) * 10_000.0 if mid > 0.0 and ask > bid else 0.0
        adv = await chosen.get_adv(event.symbol)
        vol = await chosen.get_volatility(event.symbol)
        slip = self._slippage.estimate(event.quantity, adv, spread_bps, vol)

        child_orders = self._build_child_orders(event, spread_bps, adv, slip.urgency_adjustment)
        tracker = FillTracker(requested_qty=event.quantity)

        for child in child_orders:
            payload = {
                "intent_id": intent_id,
                "slice_index": child["slice_index"],
                "scheduled_offset_seconds": child["scheduled_offset_seconds"],
                "expected_slippage_bps": slip.expected_slippage_bps,
            }
            try:
                order_result = await self._submit_with_retry(chosen, event, routed.order_type, child["quantity"], payload)
                if monitoring_runtime is not None:
                    try:
                        await monitoring_runtime.journal.log_event("child_order_submission", event.timestamp, event.symbol, {"intent_id": intent_id, "qty": child["quantity"], "order_type": routed.order_type})
                    except Exception:
                        pass
                filled_qty = float(order_result.get("filled_qty", child["quantity"]))
                fill_price = float(order_result.get("avg_price", mid))
                child_order_id = str(order_result.get("order_id", f"child-{uuid4().hex[:12]}"))

                self._child_orders.append(
                    {
                        "order_id": child_order_id,
                        "symbol": event.symbol,
                        "qty": child["quantity"],
                        "filled_qty": filled_qty,
                        "status": "filled" if filled_qty >= child["quantity"] else "partial",
                    }
                )

                state = tracker.on_fill(child_order_id=child_order_id, qty=filled_qty, price=fill_price)
                self._fill_tracker_state[intent_id] = {
                    "requested_qty": state.requested_qty,
                    "filled_qty": state.filled_qty,
                    "remaining_qty": state.remaining_qty,
                    "avg_price": state.avg_price,
                }
                await self._snapshot_state(event.timestamp)

                if monitoring_runtime is not None:
                    try:
                        await monitoring_runtime.metrics.gauge("fill_ratio", float(state.filled_qty / state.requested_qty if state.requested_qty > 0 else 0.0))
                        await monitoring_runtime.metrics.gauge("slippage_bps", float(slip.expected_slippage_bps))
                        await monitoring_runtime.journal.log_event("fill", event.timestamp, event.symbol, {"intent_id": intent_id, "filled_qty": state.filled_qty, "remaining_qty": state.remaining_qty})
                    except Exception:
                        pass
                await self.event_bus.publish(
                    EventType.EXECUTION_REPORT,
                    ExecutionReportEvent(
                        timestamp=event.timestamp,
                        symbol=event.symbol,
                        exchange=chosen.exchange,
                        intent_id=intent_id,
                        child_order_id=child_order_id,
                        status="partial" if state.remaining_qty > 0 else "filled",
                        filled_qty=state.filled_qty,
                        remaining_qty=state.remaining_qty,
                        avg_price=state.avg_price,
                        vwap=state.vwap,
                        slippage_bps=slip.expected_slippage_bps,
                        order_type=routed.order_type,
                        side=event.side,
                        metadata={
                            "strategy": event.strategy,
                            "portfolio_context": event.metadata.get("portfolio_context", {}),
                            "target_weights": event.metadata.get("target_weights", {}),
                            "rebalance_urgency": event.metadata.get("rebalance_urgency", event.urgency),
                        },
                    ),
                )
            except Exception as exc:
                if monitoring_runtime is not None:
                    try:
                        await monitoring_runtime.metrics.inc("order_rejection_count")
                        await monitoring_runtime.journal.log_event("rejection_retry", event.timestamp, event.symbol, {"intent_id": intent_id, "error": str(exc)})
                    except Exception:
                        pass
                await self._emit_failure(event, chosen.exchange, str(exc), retriable=True)
                return

        final = tracker.state
        completion = final.filled_qty / event.quantity if event.quantity > 0.0 else 0.0
        shortfall = 0.0
        if mid > 0.0 and final.avg_price > 0.0:
            direction = 1.0 if event.side.lower() == "buy" else -1.0
            shortfall = direction * ((final.avg_price - mid) / mid) * 10_000.0

        if final.remaining_qty > 1e-12:
            residual = ExecutionIntentEvent(
                event_type=event.event_type,
                timestamp=event.timestamp,
                symbol=event.symbol,
                side=event.side,
                quantity=final.remaining_qty,
                strategy=event.strategy,
                limit_price=event.limit_price,
                direction=event.direction,
                urgency=event.urgency,
                reason=event.reason,
                reference_price=event.reference_price,
                metadata=dict(event.metadata),
            )
            self._active_intents[intent_id] = residual
        else:
            self._active_intents.pop(intent_id, None)
        await self._snapshot_state(event.timestamp)

        await self.event_bus.publish(
            "order_completed",
            OrderCompletedEvent(
                timestamp=event.timestamp,
                symbol=event.symbol,
                exchange=chosen.exchange,
                intent_id=intent_id,
                total_qty=event.quantity,
                filled_qty=final.filled_qty,
                avg_price=final.avg_price,
                vwap=final.vwap,
                completion_ratio=completion,
                implementation_shortfall_bps=shortfall,
                child_order_count=len(final.fills),
                metadata={"order_type": routed.order_type, "strategy": event.strategy},
            ),
        )

    def _build_child_orders(self, event: ExecutionIntentEvent, spread_bps: float, adv: float, urgency_adjustment: float) -> list[dict[str, float]]:
        strategy = (event.strategy or self._cfg.default_slicer).lower()
        urgency = max(0.0, min(1.0, event.urgency + urgency_adjustment))
        participation = event.quantity / max(adv, 1e-9)

        if strategy == "iceberg" or (strategy in {"auto", "adaptive", "default"} and participation > self._cfg.max_participation_rate):
            slices = self._iceberg.build_slices(event)
            return [
                {"slice_index": float(i), "quantity": s.visible_quantity, "scheduled_offset_seconds": 0.0}
                for i, s in enumerate(slices)
            ]

        if strategy == "vwap" or (strategy in {"auto", "adaptive", "default"} and urgency >= 0.5 and spread_bps <= self._cfg.max_spread_bps):
            profile = [0.05, 0.1, 0.18, 0.24, 0.20, 0.14, 0.09]
            duration = max(60, self._cfg.twap_duration_seconds)
            slices = self._vwap.build_schedule(event, volume_profile=profile, duration_seconds=duration)
            return [
                {
                    "slice_index": float(s.bucket),
                    "quantity": s.quantity,
                    "scheduled_offset_seconds": s.scheduled_timestamp_offset.total_seconds(),
                }
                for s in slices
            ]

        twap = self._twap.build_schedule(event)
        return [
            {
                "slice_index": float(s.slice_index),
                "quantity": s.quantity,
                "scheduled_offset_seconds": s.scheduled_timestamp_offset.total_seconds(),
            }
            for s in twap
        ]

    async def _submit_with_retry(
        self,
        adapter: ExecutableAdapter,
        event: ExecutionIntentEvent,
        order_type: str,
        quantity: float,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        attempts = 3
        last_error: Exception | None = None
        q = quantity
        for attempt in range(1, attempts + 1):
            try:
                limit_price = self._build_limit_price(event, order_type)
                return await adapter.submit_order(
                    symbol=event.symbol,
                    side=event.side,
                    quantity=q,
                    order_type=order_type,
                    limit_price=limit_price,
                    metadata=metadata,
                )
            except Exception as exc:
                last_error = exc
                q *= 0.5
                if monitoring_runtime is not None:
                    try:
                        await monitoring_runtime.metrics.inc("retry_count")
                    except Exception:
                        pass
                if attempt == attempts:
                    break
                await asyncio.sleep(0.05 * (2 ** (attempt - 1)))
        raise RuntimeError(f"submit_retry_failed:{last_error}")

    def _build_limit_price(self, event: ExecutionIntentEvent, order_type: str) -> float | None:
        if order_type == "MARKET":
            return None
        if event.limit_price is not None and event.limit_price > 0.0:
            return event.limit_price
        if event.reference_price > 0.0:
            shift = 0.0005
            return event.reference_price * (1.0 + shift if event.side.lower() == "buy" else 1.0 - shift)
        return None

    def _find_adapter(self, exchange: Exchange) -> ExecutableAdapter | None:
        for adapter in self._adapters:
            if adapter.exchange == exchange:
                return adapter
        return None

    def _intent_id(self, event: ExecutionIntentEvent) -> str:
        existing = event.metadata.get("intent_id")
        return str(existing) if existing else f"intent-{event.symbol}-{int(event.timestamp.timestamp())}"

    async def _snapshot_state(self, timestamp: datetime) -> None:
        if self._state_manager is None:
            return
        snapshot = ShinobiSnapshot(
            timestamp=timestamp,
            active_intents=[execution_intent_to_payload(i) for i in self._active_intents.values()],
            child_orders=list(self._child_orders),
            fill_tracker_state=dict(self._fill_tracker_state),
        )
        await self._state_manager.snapshot_shinobi(snapshot)

    async def restore_state(self) -> None:
        if self._state_manager is None:
            return
        snapshot = await self._state_manager.restore_shinobi()
        if snapshot is None:
            return
        self._active_intents = {}
        for payload in snapshot.active_intents:
            intent = execution_intent_from_payload(payload)
            self._active_intents[self._intent_id(intent)] = intent
        self._child_orders = list(snapshot.child_orders)
        self._fill_tracker_state = dict(snapshot.fill_tracker_state)

    async def resume_open_intents(self) -> None:
        pending = list(self._active_intents.values())
        for intent in pending:
            await self._on_execution_intent(intent)

    async def _emit_failure(self, event: ExecutionIntentEvent, exchange: Exchange, reason: str, retriable: bool) -> None:
        await self.event_bus.publish(
            "execution_failure",
            ExecutionFailureEvent(
                timestamp=event.timestamp,
                symbol=event.symbol,
                exchange=exchange,
                reason=reason,
                intent_id=self._intent_id(event),
                retriable=retriable,
                details={"strategy": event.strategy, "side": event.side},
            ),
        )
