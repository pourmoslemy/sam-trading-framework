from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from models.events import ExecutionIntentEvent


@dataclass(slots=True)
class VWAPSlice:
    bucket: int
    quantity: float
    scheduled_timestamp_offset: timedelta


class VWAPSlicer:
    """Volume-Weighted Average Price order slicer."""

    def __init__(self, participation_rate: float = 0.1) -> None:
        self.participation_rate = max(0.0, min(1.0, participation_rate))

    def build_schedule(self, intent: ExecutionIntentEvent, volume_profile: list[float], duration_seconds: int) -> list[VWAPSlice]:
        if not volume_profile:
            volume_profile = [1.0]

        sanitized = [max(v, 0.0) for v in volume_profile]
        total = sum(sanitized)
        if total <= 0.0:
            sanitized = [1.0 for _ in volume_profile]
            total = float(len(sanitized))

        capped_qty = intent.quantity * self.participation_rate if self.participation_rate > 0.0 else intent.quantity
        interval = max(1.0, duration_seconds / max(len(sanitized), 1))

        schedule: list[VWAPSlice] = []
        consumed = 0.0
        for i, frac in enumerate(sanitized):
            qty = capped_qty * (frac / total)
            if i == len(sanitized) - 1:
                qty = max(capped_qty - consumed, 0.0)
            consumed += qty
            schedule.append(
                VWAPSlice(
                    bucket=i,
                    quantity=qty,
                    scheduled_timestamp_offset=timedelta(seconds=interval * i),
                )
            )
        return schedule
