from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any

from models.events import ExecutionIntentEvent


@dataclass(slots=True)
class ShogunSnapshot:
    timestamp: datetime
    portfolio_weights: dict[str, float] = field(default_factory=dict)
    covariance_state: dict[str, list[float]] = field(default_factory=dict)
    leverage: float = 0.0
    risk_gate_active: bool = False

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["timestamp"] = self.timestamp.isoformat()
        return payload

    @staticmethod
    def from_payload(payload: dict[str, Any]) -> "ShogunSnapshot":
        return ShogunSnapshot(
            timestamp=datetime.fromisoformat(payload["timestamp"]),
            portfolio_weights=dict(payload.get("portfolio_weights", {})),
            covariance_state={k: list(v) for k, v in payload.get("covariance_state", {}).items()},
            leverage=float(payload.get("leverage", 0.0)),
            risk_gate_active=bool(payload.get("risk_gate_active", False)),
        )


@dataclass(slots=True)
class ShinobiSnapshot:
    timestamp: datetime
    active_intents: list[dict[str, Any]] = field(default_factory=list)
    child_orders: list[dict[str, Any]] = field(default_factory=list)
    fill_tracker_state: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "active_intents": self.active_intents,
            "child_orders": self.child_orders,
            "fill_tracker_state": self.fill_tracker_state,
        }

    @staticmethod
    def from_payload(payload: dict[str, Any]) -> "ShinobiSnapshot":
        return ShinobiSnapshot(
            timestamp=datetime.fromisoformat(payload["timestamp"]),
            active_intents=list(payload.get("active_intents", [])),
            child_orders=list(payload.get("child_orders", [])),
            fill_tracker_state=dict(payload.get("fill_tracker_state", {})),
        )


def execution_intent_to_payload(intent: ExecutionIntentEvent) -> dict[str, Any]:
    return {
        "event_type": intent.event_type,
        "timestamp": intent.timestamp.isoformat(),
        "symbol": intent.symbol,
        "side": intent.side,
        "quantity": intent.quantity,
        "strategy": intent.strategy,
        "limit_price": intent.limit_price,
        "direction": intent.direction,
        "size": intent.size,
        "urgency": intent.urgency,
        "reason": intent.reason,
        "reference_price": intent.reference_price,
        "metadata": dict(intent.metadata),
    }


def execution_intent_from_payload(payload: dict[str, Any]) -> ExecutionIntentEvent:
    return ExecutionIntentEvent(
        event_type=str(payload.get("event_type", "execution_intent")),
        timestamp=datetime.fromisoformat(payload["timestamp"]),
        symbol=str(payload.get("symbol", "")),
        side=str(payload.get("side", "")),
        quantity=float(payload.get("quantity", 0.0)),
        strategy=str(payload.get("strategy", "")),
        limit_price=payload.get("limit_price"),
        direction=str(payload.get("direction", "")),
        size=float(payload.get("size", 0.0)),
        urgency=float(payload.get("urgency", 0.0)),
        reason=str(payload.get("reason", "")),
        reference_price=float(payload.get("reference_price", 0.0)),
        metadata=dict(payload.get("metadata", {})),
    )
