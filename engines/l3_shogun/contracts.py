from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class L2RiskSummary:
    """Exchange-agnostic risk summary emitted by L2 and consumed by L3."""

    timestamp: datetime
    regime: str
    per_symbol_risk: dict[str, float]
    global_risk_score: float
    metadata: dict[str, Any] = field(default_factory=dict)
