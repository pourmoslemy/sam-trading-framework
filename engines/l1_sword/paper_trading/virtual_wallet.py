from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from models.types import OrderSide


@dataclass(slots=True)
class WalletBalance:
    asset: str
    total: float
    available: float


@dataclass(slots=True)
class PositionState:
    symbol: str
    quantity: float
    average_entry_price: float


@dataclass(slots=True)
class WalletSnapshot:
    balances: dict[str, WalletBalance]
    positions: dict[str, PositionState]
    total_notional_usdt: float


class VirtualWallet:
    """In-memory paper wallet with deterministic fill application and validation."""

    def __init__(self, initial_balances: dict[str, float]) -> None:
        self._balances: Dict[str, WalletBalance] = {
            asset.upper(): WalletBalance(
                asset=asset.upper(),
                total=float(amount),
                available=float(amount),
            )
            for asset, amount in initial_balances.items()
        }
        self._positions: Dict[str, PositionState] = {}
        self._realized_pnl_by_quote: Dict[str, float] = {}

    def get_balance(self, asset: str) -> WalletBalance:
        key = asset.upper()
        if key not in self._balances:
            self._balances[key] = WalletBalance(asset=key, total=0.0, available=0.0)
        return self._balances[key]

    def get_position(self, symbol: str) -> PositionState:
        if symbol not in self._positions:
            return PositionState(symbol=symbol, quantity=0.0, average_entry_price=0.0)
        pos = self._positions[symbol]
        return PositionState(
            symbol=pos.symbol,
            quantity=pos.quantity,
            average_entry_price=pos.average_entry_price,
        )

    def validate_order(
        self,
        symbol: str,
        side: OrderSide,
        quantity: float,
        price: float,
    ) -> tuple[bool, str]:
        if quantity <= 0.0:
            return False, "quantity must be > 0"
        if price <= 0.0:
            return False, "price must be > 0"

        base, quote = _split_symbol(symbol)
        notional = quantity * price

        if side == OrderSide.BUY:
            quote_balance = self.get_balance(quote)
            if quote_balance.available + 1e-12 < notional:
                return False, f"insufficient {quote} balance"
            return True, "ok"

        base_balance = self.get_balance(base)
        if base_balance.available + 1e-12 < quantity:
            return False, f"insufficient {base} balance"
        return True, "ok"

    def apply_fill(
        self,
        symbol: str,
        side: OrderSide,
        quantity: float,
        price: float,
        fee: float,
    ) -> None:
        if quantity <= 0.0 or price <= 0.0:
            raise ValueError("quantity and price must be positive")
        if fee < 0.0:
            raise ValueError("fee must be non-negative")

        base, quote = _split_symbol(symbol)
        notional = quantity * price

        base_balance = self.get_balance(base)
        quote_balance = self.get_balance(quote)

        if side == OrderSide.BUY:
            total_quote_cost = notional + fee
            if quote_balance.available + 1e-12 < total_quote_cost:
                raise ValueError(f"insufficient {quote} balance for fill")

            quote_balance.total -= total_quote_cost
            quote_balance.available -= total_quote_cost
            base_balance.total += quantity
            base_balance.available += quantity

            current = self._positions.get(symbol)
            if current is None or current.quantity <= 0.0:
                self._positions[symbol] = PositionState(
                    symbol=symbol,
                    quantity=quantity,
                    average_entry_price=price,
                )
            else:
                total_qty = current.quantity + quantity
                avg = (current.average_entry_price * current.quantity + price * quantity) / total_qty
                current.quantity = total_qty
                current.average_entry_price = avg
            return

        if base_balance.available + 1e-12 < quantity:
            raise ValueError(f"insufficient {base} balance for fill")

        base_balance.total -= quantity
        base_balance.available -= quantity
        quote_balance.total += (notional - fee)
        quote_balance.available += (notional - fee)

        current = self._positions.get(symbol)
        if current is None or current.quantity <= 0.0:
            self._positions[symbol] = PositionState(symbol=symbol, quantity=0.0, average_entry_price=0.0)
            return

        close_qty = min(current.quantity, quantity)
        pnl = (price - current.average_entry_price) * close_qty - fee
        self._realized_pnl_by_quote[quote] = self._realized_pnl_by_quote.get(quote, 0.0) + pnl

        remaining = current.quantity - close_qty
        if remaining <= 1e-12:
            current.quantity = 0.0
            current.average_entry_price = 0.0
        else:
            current.quantity = remaining

    def realized_pnl(self, quote_asset: str) -> float:
        return self._realized_pnl_by_quote.get(quote_asset.upper(), 0.0)

    def snapshot(self, mark_prices: dict[str, float] | None = None) -> WalletSnapshot:
        balances = {
            k: WalletBalance(asset=v.asset, total=v.total, available=v.available)
            for k, v in self._balances.items()
        }
        positions = {
            k: PositionState(symbol=v.symbol, quantity=v.quantity, average_entry_price=v.average_entry_price)
            for k, v in self._positions.items()
        }
        total_notional = 0.0

        for asset, bal in balances.items():
            if asset == "USDT":
                total_notional += bal.total

        if mark_prices:
            for symbol, pos in positions.items():
                if pos.quantity <= 0.0:
                    continue
                mark = mark_prices.get(symbol)
                if mark is None:
                    continue
                base, quote = _split_symbol(symbol)
                if quote == "USDT":
                    total_notional += pos.quantity * mark
                elif quote in balances and quote == "IRT":
                    # Keep quote-currency valuation native; ignore conversion without FX.
                    pass

        return WalletSnapshot(
            balances=balances,
            positions=positions,
            total_notional_usdt=total_notional,
        )


def _split_symbol(symbol: str) -> tuple[str, str]:
    clean = symbol.strip().upper().replace("-", "/")
    if "/" in clean:
        base, quote = clean.split("/", 1)
        return base, quote
    if clean.endswith("USDT") and len(clean) > 4:
        return clean[:-4], "USDT"
    if clean.endswith("IRT") and len(clean) > 3:
        return clean[:-3], "IRT"
    raise ValueError(f"unsupported symbol format: {symbol}")
