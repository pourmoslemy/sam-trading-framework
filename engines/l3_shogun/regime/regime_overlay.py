from __future__ import annotations


class RegimeOverlay:
    """Macro exposure overlay driven by L2 regime classification."""

    MULTIPLIERS = {
        "TRENDING_UP": 1.2,
        "RANGING": 0.6,
        "VOLATILE": 0.4,
        "CRISIS": 0.0,
    }

    def apply(self, weights: dict[str, float], regime: str) -> dict[str, float]:
        multiplier = self.MULTIPLIERS.get(regime.upper(), 1.0)
        adjusted = {symbol: weight * multiplier for symbol, weight in weights.items()}

        total = sum(adjusted.values())
        if total <= 0.0:
            return {symbol: 0.0 for symbol in adjusted}
        return {symbol: value / total for symbol, value in adjusted.items()}

    def exposure_multiplier(self, regime: str) -> float:
        return self.MULTIPLIERS.get(regime.upper(), 1.0)
