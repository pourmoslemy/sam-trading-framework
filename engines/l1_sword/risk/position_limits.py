from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(slots=True)
class PositionLimits:
    max_position_usdt_per_symbol: Decimal
    max_total_exposure_usdt: Decimal
    max_single_order_usdt: Decimal
    max_orders_per_minute: Decimal
    max_daily_loss_usdt: Decimal

    @classmethod
    def from_config(cls, cfg: dict[str, object]) -> "PositionLimits":
        section = cfg.get("risk", cfg)
        if not isinstance(section, dict):
            raise TypeError("risk config must be dict")
        return cls(
            max_position_usdt_per_symbol=_to_decimal(section.get("max_position_usdt_per_symbol", "200")),
            max_total_exposure_usdt=_to_decimal(section.get("max_total_exposure_usdt", "500")),
            max_single_order_usdt=_to_decimal(section.get("max_single_order_usdt", "100")),
            max_orders_per_minute=_to_decimal(section.get("max_orders_per_minute", "20")),
            max_daily_loss_usdt=_to_decimal(section.get("max_daily_loss_usdt", "50")),
        )



def _to_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))
