from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal


@dataclass(slots=True)
class SymbolExposure:
    symbol: str
    quantity: Decimal
    mark_price_usdt: Decimal

    @property
    def notional_usdt(self) -> Decimal:
        return abs(self.quantity * self.mark_price_usdt)


@dataclass(slots=True)
class ExposureSnapshot:
    timestamp: datetime
    symbol_exposure_usdt: dict[str, Decimal]
    gross_exposure_usdt: Decimal
    realized_pnl_usdt: Decimal
    unrealized_pnl_usdt: Decimal
    orders_this_minute: int
    daily_loss_usdt: Decimal


class ExposureTracker:
    """Thread-safe risk exposure accounting with daily UTC reset."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._positions: dict[str, Decimal] = {}
        self._avg_entry_usdt: dict[str, Decimal] = {}
        self._marks_usdt: dict[str, Decimal] = {}
        self._realized_pnl_usdt = Decimal("0")
        self._daily_realized_pnl_usdt = Decimal("0")
        self._orders_this_minute = 0
        self._minute_bucket: tuple[int, int, int, int, int] | None = None
        self._day_bucket: tuple[int, int, int] | None = None

    async def register_order_attempt(self, ts: datetime) -> int:
        async with self._lock:
            self._roll_time_windows(ts)
            self._orders_this_minute += 1
            return self._orders_this_minute

    async def apply_fill(
        self,
        *,
        symbol: str,
        side: str,
        quantity: Decimal,
        price_usdt: Decimal,
        fee_usdt: Decimal,
        ts: datetime,
    ) -> None:
        async with self._lock:
            self._roll_time_windows(ts)
            q = self._positions.get(symbol, Decimal("0"))
            avg = self._avg_entry_usdt.get(symbol, Decimal("0"))
            signed = quantity if side.lower() == "buy" else -quantity
            new_q = q + signed

            if q == 0 or (q > 0 and signed > 0) or (q < 0 and signed < 0):
                total_qty = abs(q) + abs(signed)
                if total_qty > 0:
                    weighted_cost = (abs(q) * avg) + (abs(signed) * price_usdt)
                    self._avg_entry_usdt[symbol] = weighted_cost / total_qty
            else:
                close_qty = min(abs(q), abs(signed))
                pnl = (price_usdt - avg) * close_qty
                if q < 0:
                    pnl = -pnl
                pnl -= fee_usdt
                self._realized_pnl_usdt += pnl
                self._daily_realized_pnl_usdt += pnl
                if new_q == 0:
                    self._avg_entry_usdt[symbol] = Decimal("0")
                else:
                    self._avg_entry_usdt[symbol] = price_usdt

            self._positions[symbol] = new_q
            self._marks_usdt[symbol] = price_usdt

    async def update_mark(self, symbol: str, mark_price_usdt: Decimal, ts: datetime) -> None:
        async with self._lock:
            self._roll_time_windows(ts)
            self._marks_usdt[symbol] = mark_price_usdt

    async def snapshot(self, ts: datetime) -> ExposureSnapshot:
        async with self._lock:
            self._roll_time_windows(ts)
            symbol_exp: dict[str, Decimal] = {}
            gross = Decimal("0")
            unreal = Decimal("0")
            for symbol, qty in self._positions.items():
                mark = self._marks_usdt.get(symbol, self._avg_entry_usdt.get(symbol, Decimal("0")))
                exp = abs(qty * mark)
                symbol_exp[symbol] = exp
                gross += exp
                avg = self._avg_entry_usdt.get(symbol, Decimal("0"))
                unreal += (mark - avg) * qty

            daily_loss = Decimal("0")
            if self._daily_realized_pnl_usdt < 0:
                daily_loss = -self._daily_realized_pnl_usdt

            return ExposureSnapshot(
                timestamp=ts,
                symbol_exposure_usdt=symbol_exp,
                gross_exposure_usdt=gross,
                realized_pnl_usdt=self._realized_pnl_usdt,
                unrealized_pnl_usdt=unreal,
                orders_this_minute=self._orders_this_minute,
                daily_loss_usdt=daily_loss,
            )

    def _roll_time_windows(self, ts: datetime) -> None:
        ts_utc = ts.astimezone(UTC)
        minute_bucket = (ts_utc.year, ts_utc.month, ts_utc.day, ts_utc.hour, ts_utc.minute)
        day_bucket = (ts_utc.year, ts_utc.month, ts_utc.day)

        if self._minute_bucket != minute_bucket:
            self._minute_bucket = minute_bucket
            self._orders_this_minute = 0

        if self._day_bucket != day_bucket:
            self._day_bucket = day_bucket
            self._daily_realized_pnl_usdt = Decimal("0")
