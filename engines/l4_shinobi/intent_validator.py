from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from models.events import ExecutionIntentEvent


class TradabilityAdapter(Protocol):
    async def is_symbol_tradable(self, symbol: str) -> bool: ...

    async def get_min_notional(self, symbol: str) -> float: ...

    async def get_available_balance(self, symbol: str, side: str) -> float: ...

    async def get_top_of_book(self, symbol: str) -> tuple[float, float, float, float]: ...


@dataclass(slots=True)
class ValidationResult:
    valid: bool
    reason: str = ""


class IntentValidator:
    """Pre-trade validation for execution intents."""

    def __init__(self, max_spread_bps: float = 50.0) -> None:
        self.max_spread_bps = max_spread_bps

    async def validate_intent(self, intent: ExecutionIntentEvent, adapter: TradabilityAdapter) -> ValidationResult:
        if intent.quantity <= 0.0:
            return ValidationResult(valid=False, reason="non_positive_quantity")

        tradable = await adapter.is_symbol_tradable(intent.symbol)
        if not tradable:
            return ValidationResult(valid=False, reason="symbol_not_tradable")

        min_notional = await adapter.get_min_notional(intent.symbol)
        ref_price = intent.limit_price or intent.reference_price
        if ref_price <= 0.0:
            bid, ask, _, _ = await adapter.get_top_of_book(intent.symbol)
            ref_price = (bid + ask) / 2.0 if bid > 0.0 and ask > 0.0 else 0.0

        notional = intent.quantity * max(ref_price, 0.0)
        if min_notional > 0.0 and notional < min_notional:
            return ValidationResult(valid=False, reason="below_min_notional")

        available = await adapter.get_available_balance(intent.symbol, intent.side)
        if available < intent.quantity:
            return ValidationResult(valid=False, reason="insufficient_balance")

        bid, ask, _, _ = await adapter.get_top_of_book(intent.symbol)
        if bid <= 0.0 or ask <= 0.0 or ask <= bid:
            return ValidationResult(valid=False, reason="invalid_book")

        mid = (bid + ask) / 2.0
        spread_bps = ((ask - bid) / mid) * 10_000.0 if mid > 0.0 else float("inf")
        if spread_bps > self.max_spread_bps:
            return ValidationResult(valid=False, reason="spread_too_wide")

        return ValidationResult(valid=True, reason="ok")
