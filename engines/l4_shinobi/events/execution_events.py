from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from models.events import BaseEvent, EventType
from models.types import Exchange


@dataclass(slots=True)
class IntentRejectedEvent(BaseEvent):
    symbol: str = ""
    exchange: Exchange = Exchange.SYNTHETIC
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    intent_id: str = ""
    event_type: str = "intent_rejected"


@dataclass(slots=True)
class ExecutionFailureEvent(BaseEvent):
    symbol: str = ""
    exchange: Exchange = Exchange.SYNTHETIC
    reason: str = ""
    intent_id: str = ""
    child_order_id: str = ""
    retriable: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    event_type: str = "execution_failure"


@dataclass(slots=True)
class ExecutionReportEvent(BaseEvent):
    symbol: str = ""
    exchange: Exchange = Exchange.SYNTHETIC
    intent_id: str = ""
    child_order_id: str = ""
    status: str = ""
    filled_qty: float = 0.0
    remaining_qty: float = 0.0
    avg_price: float = 0.0
    vwap: float = 0.0
    slippage_bps: float = 0.0
    order_type: str = ""
    side: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    event_type: str = EventType.EXECUTION_REPORT


@dataclass(slots=True)
class OrderCompletedEvent(BaseEvent):
    symbol: str = ""
    exchange: Exchange = Exchange.SYNTHETIC
    intent_id: str = ""
    total_qty: float = 0.0
    filled_qty: float = 0.0
    avg_price: float = 0.0
    vwap: float = 0.0
    completion_ratio: float = 0.0
    implementation_shortfall_bps: float = 0.0
    child_order_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    event_type: str = "order_completed"
