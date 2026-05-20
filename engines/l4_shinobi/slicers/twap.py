from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import random

from models.events import ExecutionIntentEvent


@dataclass(slots=True)
class ChildOrderPlan:
    slice_index: int
    quantity: float
    scheduled_timestamp_offset: timedelta


class TWAPSlicer:
    """Time-Weighted Average Price order slicer."""

    def __init__(self, duration_seconds: int = 300, num_slices: int = 10, randomize_timing: bool = False, jitter_seconds: float = 2.0) -> None:
        self.duration_seconds = max(1, int(duration_seconds))
        self.num_slices = max(1, int(num_slices))
        self.randomize_timing = randomize_timing
        self.jitter_seconds = max(0.0, jitter_seconds)

    def build_schedule(self, intent: ExecutionIntentEvent) -> list[ChildOrderPlan]:
        base_size = intent.quantity / float(self.num_slices)
        interval = self.duration_seconds / float(self.num_slices)

        plans: list[ChildOrderPlan] = []
        consumed = 0.0
        for i in range(self.num_slices):
            qty = base_size if i < self.num_slices - 1 else max(intent.quantity - consumed, 0.0)
            consumed += qty
            offset_seconds = interval * i
            if self.randomize_timing:
                offset_seconds += random.uniform(-self.jitter_seconds, self.jitter_seconds)
                offset_seconds = max(0.0, offset_seconds)
            plans.append(
                ChildOrderPlan(
                    slice_index=i,
                    quantity=qty,
                    scheduled_timestamp_offset=timedelta(seconds=offset_seconds),
                )
            )
        return plans
