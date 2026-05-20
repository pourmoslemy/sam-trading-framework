from __future__ import annotations

from dataclasses import dataclass

from models.types import OrderSide


@dataclass(slots=True)
class OrderRequest:
    symbol: str
    side: OrderSide
    quantity: float
    limit_price: float | None
    timestamp: float


@dataclass(slots=True)
class FillResult:
    symbol: str
    side: OrderSide
    requested_quantity: float
    filled_quantity: float
    fill_price: float
    expected_price: float
    slippage_bps: float
    remaining_quantity: float
    fee_paid: float
    status: str
    reason: str = ""


class OrderSimulator:
    """Orderbook-based deterministic fill simulator for paper trading."""

    def __init__(self, fee_bps: float = 10.0, fixed_slippage_bps: float = 0.0) -> None:
        self._fee_bps = max(fee_bps, 0.0)
        self._fixed_slippage_bps = max(fixed_slippage_bps, 0.0)

    def simulate(
        self,
        request: OrderRequest,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
    ) -> FillResult:
        if request.quantity <= 0.0:
            return FillResult(
                symbol=request.symbol,
                side=request.side,
                requested_quantity=request.quantity,
                filled_quantity=0.0,
                fill_price=0.0,
                expected_price=0.0,
                slippage_bps=0.0,
                remaining_quantity=request.quantity,
                fee_paid=0.0,
                status="rejected",
                reason="quantity must be > 0",
            )

        if not bids or not asks:
            return FillResult(
                symbol=request.symbol,
                side=request.side,
                requested_quantity=request.quantity,
                filled_quantity=0.0,
                fill_price=0.0,
                expected_price=0.0,
                slippage_bps=0.0,
                remaining_quantity=request.quantity,
                fee_paid=0.0,
                status="rejected",
                reason="empty orderbook",
            )

        if request.side == OrderSide.BUY:
            expected = asks[0][0]
            qty, avg_price = _walk_book(
                request.quantity,
                asks,
                is_buy=True,
                limit_price=request.limit_price,
            )
        else:
            expected = bids[0][0]
            qty, avg_price = _walk_book(
                request.quantity,
                bids,
                is_buy=False,
                limit_price=request.limit_price,
            )

        if qty <= 0.0:
            return FillResult(
                symbol=request.symbol,
                side=request.side,
                requested_quantity=request.quantity,
                filled_quantity=0.0,
                fill_price=0.0,
                expected_price=expected,
                slippage_bps=0.0,
                remaining_quantity=request.quantity,
                fee_paid=0.0,
                status="unfilled",
                reason="limit not crossed or no liquidity",
            )

        fill_price = _apply_fixed_slippage(avg_price, request.side, self._fixed_slippage_bps)
        slippage_bps = _slippage_bps(expected, fill_price, request.side)
        fee_paid = qty * fill_price * (self._fee_bps / 10_000.0)
        remaining = max(request.quantity - qty, 0.0)
        status = "filled" if remaining <= 1e-12 else "partial"

        return FillResult(
            symbol=request.symbol,
            side=request.side,
            requested_quantity=request.quantity,
            filled_quantity=qty,
            fill_price=fill_price,
            expected_price=expected,
            slippage_bps=slippage_bps,
            remaining_quantity=remaining,
            fee_paid=fee_paid,
            status=status,
        )


def _walk_book(
    target_qty: float,
    levels: list[tuple[float, float]],
    *,
    is_buy: bool,
    limit_price: float | None,
) -> tuple[float, float]:
    remaining = target_qty
    notional = 0.0
    filled = 0.0

    for price, size in levels:
        if size <= 0.0:
            continue
        if limit_price is not None:
            if is_buy and price > limit_price:
                break
            if (not is_buy) and price < limit_price:
                break

        take = min(remaining, size)
        if take <= 0.0:
            continue
        notional += take * price
        filled += take
        remaining -= take
        if remaining <= 1e-12:
            break

    if filled <= 0.0:
        return 0.0, 0.0
    return filled, notional / filled


def _apply_fixed_slippage(price: float, side: OrderSide, slippage_bps: float) -> float:
    if slippage_bps <= 0.0:
        return price
    ratio = slippage_bps / 10_000.0
    if side == OrderSide.BUY:
        return price * (1.0 + ratio)
    return price * (1.0 - ratio)


def _slippage_bps(expected_price: float, fill_price: float, side: OrderSide) -> float:
    if expected_price <= 0.0:
        return 0.0
    if side == OrderSide.BUY:
        return ((fill_price - expected_price) / expected_price) * 10_000.0
    return ((expected_price - fill_price) / expected_price) * 10_000.0
