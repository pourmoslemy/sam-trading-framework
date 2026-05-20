from __future__ import annotations

from dataclasses import dataclass

from models.events import ExecutionIntentEvent


@dataclass(slots=True)
class IcebergSlice:
    visible_quantity: float
    hidden_remaining: float
    refresh_threshold: float
    price_offset_bps: float


class IcebergSlicer:
    """Iceberg slicer that exposes only partial size per child order."""

    def __init__(self, visible_quantity_ratio: float = 0.2, refresh_threshold: float = 0.2, price_offset_bps: float = 0.5) -> None:
        self.visible_quantity_ratio = max(0.01, min(1.0, visible_quantity_ratio))
        self.refresh_threshold = max(0.0, min(1.0, refresh_threshold))
        self.price_offset_bps = max(0.0, price_offset_bps)

    def build_slices(self, intent: ExecutionIntentEvent) -> list[IcebergSlice]:
        visible = max(intent.quantity * self.visible_quantity_ratio, 0.0)
        if visible <= 0.0:
            return []

        slices: list[IcebergSlice] = []
        remaining = intent.quantity
        while remaining > 1e-12:
            qty = min(visible, remaining)
            remaining -= qty
            slices.append(
                IcebergSlice(
                    visible_quantity=qty,
                    hidden_remaining=max(remaining, 0.0),
                    refresh_threshold=self.refresh_threshold,
                    price_offset_bps=self.price_offset_bps,
                )
            )
        return slices
