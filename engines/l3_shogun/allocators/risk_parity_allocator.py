from __future__ import annotations

from models.portfolio_models import RiskBudget


class RiskParityAllocator:
    """Compute capital weights from inverse-volatility risk parity."""

    def __init__(self, risk_budget: RiskBudget) -> None:
        self.risk_budget = risk_budget

    def allocate(self, volatilities: dict[str, float]) -> dict[str, float]:
        if not volatilities:
            return {}

        inv_vol = {
            symbol: 1.0 / max(vol, 1e-8)
            for symbol, vol in volatilities.items()
        }
        total_inv = sum(inv_vol.values())
        if total_inv <= 0.0:
            return {symbol: 0.0 for symbol in volatilities}

        weights = {
            symbol: value / total_inv
            for symbol, value in inv_vol.items()
        }
        return self._apply_constraints(weights)

    def _apply_constraints(self, weights: dict[str, float]) -> dict[str, float]:
        clipped = {
            symbol: min(self.risk_budget.max_asset_weight, max(self.risk_budget.min_asset_weight, weight))
            for symbol, weight in weights.items()
        }
        total = sum(clipped.values())
        if total <= 0.0:
            return {symbol: 0.0 for symbol in clipped}
        return {symbol: value / total for symbol, value in clipped.items()}
