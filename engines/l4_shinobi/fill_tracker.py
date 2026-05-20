from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class FillRecord:
    child_order_id: str
    qty: float
    price: float


@dataclass(slots=True)
class FillTrackerState:
    requested_qty: float
    filled_qty: float = 0.0
    notional: float = 0.0
    fills: list[FillRecord] = field(default_factory=list)

    @property
    def remaining_qty(self) -> float:
        return max(self.requested_qty - self.filled_qty, 0.0)

    @property
    def avg_price(self) -> float:
        if self.filled_qty <= 0.0:
            return 0.0
        return self.notional / self.filled_qty

    @property
    def vwap(self) -> float:
        return self.avg_price


class FillTracker:
    """Track child-order fills and aggregate execution metrics."""

    def __init__(self, requested_qty: float) -> None:
        self._state = FillTrackerState(requested_qty=requested_qty)

    def on_fill(self, child_order_id: str, qty: float, price: float) -> FillTrackerState:
        clamped_qty = max(min(qty, self._state.remaining_qty), 0.0)
        self._state.filled_qty += clamped_qty
        self._state.notional += clamped_qty * price
        self._state.fills.append(FillRecord(child_order_id=child_order_id, qty=clamped_qty, price=price))
        return self._state

    def completed(self) -> bool:
        return self._state.remaining_qty <= 1e-12

    @property
    def state(self) -> FillTrackerState:
        return self._state
