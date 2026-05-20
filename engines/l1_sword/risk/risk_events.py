from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from models.events import BaseEvent


@dataclass(slots=True)
class RiskViolationEvent(BaseEvent):
    symbol: str = ""
    reason: str = ""
    requested_notional_usdt: Decimal = Decimal("0")
    risk_level: str = "NORMAL"
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RiskHaltEvent(BaseEvent):
    reason: str = ""
    auto_triggered: bool = False


@dataclass(slots=True)
class RiskResumeEvent(BaseEvent):
    reason: str = ""

