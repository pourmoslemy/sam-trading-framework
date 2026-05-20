from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class PortfolioStateEvent:
    timestamp: datetime
    weights: dict[str, float]
    leverage: float
    portfolio_volatility: float
    target_weights: dict[str, float] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RiskGateEvent:
    timestamp: datetime
    reason: str
    blocked_symbols: list[str]
    metadata: dict[str, Any] = field(default_factory=dict)
