"""
Non-production example strategy for public release.
This file does NOT represent SAM proprietary trading logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass
class ExampleSignal:
    side: str
    confidence: float
    reason: str


class ExampleMovingAverageCrossoverStrategy:
    """Dummy MA crossover strategy for integration demonstration only."""

    def __init__(self, short_window: int = 5, long_window: int = 20) -> None:
        if short_window <= 0 or long_window <= 0:
            raise ValueError("Window sizes must be positive")
        if short_window >= long_window:
            raise ValueError("short_window must be smaller than long_window")
        self.short_window = short_window
        self.long_window = long_window

    def on_market_data(self, closes: Sequence[float]) -> ExampleSignal | None:
        if len(closes) < self.long_window:
            return None

        short_ma = sum(closes[-self.short_window :]) / self.short_window
        long_ma = sum(closes[-self.long_window :]) / self.long_window

        if short_ma > long_ma:
            return ExampleSignal(side="buy", confidence=0.55, reason="short_ma_above_long_ma")
        if short_ma < long_ma:
            return ExampleSignal(side="sell", confidence=0.55, reason="short_ma_below_long_ma")
        return None


# Proprietary strategy not included in public release
