from __future__ import annotations


class KellyScaler:
    """Fractional Kelly scaler with hard caps for institutional risk control."""

    def __init__(self, kelly_fraction: float = 0.5, max_kelly: float = 0.25) -> None:
        self.kelly_fraction = kelly_fraction
        self.max_kelly = max_kelly

    def kelly_fraction_raw(self, edge: float, variance: float) -> float:
        if variance <= 1e-12:
            return 0.0
        return edge / variance

    def scale_weight(self, base_weight: float, edge: float, volatility: float) -> float:
        variance = max(volatility * volatility, 1e-12)
        raw_kelly = self.kelly_fraction_raw(edge=edge, variance=variance)
        bounded_kelly = max(0.0, min(self.max_kelly, raw_kelly))
        return base_weight * self.kelly_fraction * bounded_kelly
