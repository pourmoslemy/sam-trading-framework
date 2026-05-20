from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from engines.l1_sword.paper_trading.order_simulator import FillResult, OrderRequest, OrderSimulator
from engines.l1_sword.paper_trading.trade_journal import TradeJournal, TradeRecord
from engines.l1_sword.paper_trading.virtual_wallet import VirtualWallet
from engines.l1_sword.risk.risk_manager import RiskDecision, RiskManager
from models.events import ExecutionIntentEvent
from models.types import OrderSide


@dataclass(slots=True)
class ExecutionOutcome:
    risk: RiskDecision
    fill: FillResult | None


class PaperExecutionGateway:
    """Risk-first paper execution path: Intent -> RiskManager -> OrderSimulator."""

    def __init__(
        self,
        *,
        risk_manager: RiskManager,
        wallet: VirtualWallet,
        simulator: OrderSimulator,
        trade_journal: TradeJournal,
    ) -> None:
        self._risk = risk_manager
        self._wallet = wallet
        self._sim = simulator
        self._journal = trade_journal

    async def execute(
        self,
        intent: ExecutionIntentEvent,
        *,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
    ) -> ExecutionOutcome:
        side = OrderSide(intent.side.lower())
        ref_price = self._reference_price(side, bids, asks)
        quote_asset = _quote_asset(intent.symbol)
        wallet_avail = Decimal(str(self._wallet.get_balance(quote_asset).available))

        decision = await self._risk.pre_trade_check(
            intent,
            reference_price_usdt=ref_price,
            wallet_available_usdt=wallet_avail,
        )
        if not decision.allowed:
            return ExecutionOutcome(risk=decision, fill=None)

        req = OrderRequest(
            symbol=intent.symbol,
            side=side,
            quantity=float(intent.quantity),
            limit_price=intent.limit_price,
            timestamp=intent.timestamp.timestamp(),
        )
        fill = self._sim.simulate(req, bids=bids, asks=asks)
        if fill.filled_quantity <= 0.0:
            return ExecutionOutcome(risk=decision, fill=fill)

        self._wallet.apply_fill(
            intent.symbol,
            side,
            quantity=fill.filled_quantity,
            price=fill.fill_price,
            fee=fill.fee_paid,
        )

        ts = intent.timestamp
        await self._risk._tracker.apply_fill(
            symbol=intent.symbol,
            side=side.value,
            quantity=Decimal(str(fill.filled_quantity)),
            price_usdt=Decimal(str(fill.fill_price)),
            fee_usdt=Decimal(str(fill.fee_paid)),
            ts=ts,
        )

        realized = self._wallet.realized_pnl(quote_asset)
        await self._journal.append(
            TradeRecord(
                timestamp=ts.timestamp(),
                symbol=intent.symbol,
                side=side,
                quantity=fill.filled_quantity,
                fill_price=fill.fill_price,
                expected_price=fill.expected_price,
                slippage_bps=fill.slippage_bps,
                fee_paid=fill.fee_paid,
                realized_pnl=realized,
                metadata={"strategy": intent.strategy, "reason": intent.reason},
            )
        )

        return ExecutionOutcome(risk=decision, fill=fill)

    def _reference_price(
        self,
        side: OrderSide,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
    ) -> Decimal:
        if side == OrderSide.BUY:
            return Decimal(str(asks[0][0])) if asks else Decimal("0")
        return Decimal(str(bids[0][0])) if bids else Decimal("0")


def _quote_asset(symbol: str) -> str:
    s = symbol.upper().replace("-", "/")
    if "/" in s:
        return s.split("/", 1)[1]
    if s.endswith("USDT"):
        return "USDT"
    if s.endswith("IRT"):
        return "IRT"
    return "USDT"
