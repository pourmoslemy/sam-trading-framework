from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from models.types import Exchange


class RouterAdapter(Protocol):
    exchange: Exchange

    async def get_top_of_book(self, symbol: str) -> tuple[float, float, float, float]: ...

    async def get_taker_fee_bps(self, symbol: str) -> float: ...

    async def get_latency_ms(self) -> float: ...


@dataclass(slots=True)
class RoutingDecision:
    exchange: Exchange
    order_type: str
    score: float


class SmartOrderRouter:
    """Exchange-agnostic smart order router using spread/fee/liquidity/latency score."""

    def __init__(self, liquidity_weight: float = 0.5, latency_weight: float = 0.2) -> None:
        self.liquidity_weight = liquidity_weight
        self.latency_weight = latency_weight

    async def route(self, symbol: str, adapters: list[RouterAdapter], side: str, urgency: float) -> RoutingDecision:
        if not adapters:
            raise ValueError("No adapters available for routing")

        best: RoutingDecision | None = None
        for adapter in adapters:
            bid, ask, bid_qty, ask_qty = await adapter.get_top_of_book(symbol)
            if bid <= 0.0 or ask <= 0.0 or ask <= bid:
                continue
            mid = (bid + ask) / 2.0
            spread_bps = ((ask - bid) / mid) * 10_000.0
            fee_bps = await adapter.get_taker_fee_bps(symbol)
            liquidity = max(bid_qty + ask_qty, 1e-9)
            latency = max(await adapter.get_latency_ms(), 1e-9)

            score = -1.0 * (spread_bps + fee_bps) + self.liquidity_weight * liquidity - self.latency_weight * latency
            order_type = "MARKET" if urgency >= 0.8 else "LIMIT"
            decision = RoutingDecision(exchange=adapter.exchange, order_type=order_type, score=score)
            if best is None or decision.score > best.score:
                best = decision

        if best is None:
            first = adapters[0]
            return RoutingDecision(exchange=first.exchange, order_type="LIMIT", score=float("-inf"))
        return best
