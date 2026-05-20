from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class SlippageEstimate:
    expected_slippage_bps: float
    impact_bps: float
    spread_cost_bps: float
    urgency_adjustment: float


class SlippageModel:
    """Linear temporary impact + spread-cost slippage estimator."""

    def __init__(self, impact_coefficient: float = 0.1, spread_weight: float = 1.0) -> None:
        self.impact_coefficient = impact_coefficient
        self.spread_weight = spread_weight

    def estimate(self, order_size: float, adv: float, spread_bps: float, volatility: float) -> SlippageEstimate:
        safe_adv = max(adv, 1e-9)
        impact = self.impact_coefficient * (max(order_size, 0.0) / safe_adv)
        impact_bps = impact * 10_000.0

        spread_cost = (max(spread_bps, 0.0) / 2.0) * self.spread_weight
        expected = impact_bps + spread_cost

        urgency_adjustment = min(1.0, max(0.0, expected / max(10.0 + volatility * 100.0, 1.0)))
        return SlippageEstimate(
            expected_slippage_bps=expected,
            impact_bps=impact_bps,
            spread_cost_bps=spread_cost,
            urgency_adjustment=urgency_adjustment,
        )
