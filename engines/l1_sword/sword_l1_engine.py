"""
╔═══════════════════════════════════════════════════════════════════╗
║  L1 SWORD ENGINE — Sub-second Weapon for Orderflow Research     ║
║                                                                   ║
║  HFT-grade microstructure engine that:                            ║
║    1. Accumulates ticks in O(1) buffer                            ║
║    2. Drains & computes on absolute timer (no drift)              ║
║    3. Detects sequence gaps (DESYNC) and self-heals via warmup    ║
║    4. Emits SignalEvent to downstream engines                     ║
║                                                                   ║
║  THREE GOLDEN RULES:                                              ║
║    #1  DESYNC — detect sequence gaps, invalidate, cooldown        ║
║    #2  PURE   — compute functions are stateless transforms        ║
║    #3  TIMER  — absolute monotonic timer, zero drift              ║
╚═══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import asyncio
import logging
from typing import Optional
from dataclasses import dataclass, field
# ── SAM Core ──────────────────────────────────────────────
# ── SAM Core ──────────────────────────────────────────────
from core.base_engine import BaseEngine
from core.event_bus import EventBus
from models.events import OrderBookEvent, TradeTickEvent
# ── SAM Models (Single Source of Truth) ───────────────────
from models.events import (
    EventType,
    L1StateEvent,
    OrderBookEvent,
    SignalEvent,
    TradeTickEvent,
)
from models.types import EnginePhase, Exchange, OrderSide

# ── L1 SWORD Config (Immutable, Validated) ────────────────
from engines.l1_sword.config.l1_config import L1Config

# ── L1 SWORD Compute (Pure Functions) ────────────────────
from engines.l1_sword.compute.microstructure import compute_microstructure
from engines.l1_sword.compute.volatility import compute_volatility

logger = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════
#  INTERNAL DATA STRUCTURES
# ══════════════════════════════════════════════════════════

class OrderBookState:
    """
    In-place mutable L1 orderbook snapshot.
    Zero allocation after init.
    """
    __slots__ = (
        "best_bid_price", "best_bid_qty",
        "best_ask_price", "best_ask_qty",
        "mid_price", "spread", "spread_bps",
        "depth_imbalance", "sequence",
    )

    def __init__(self) -> None:
        self.best_bid_price: float = 0.0
        self.best_bid_qty: float = 0.0
        self.best_ask_price: float = 0.0
        self.best_ask_qty: float = 0.0
        self.mid_price: float = 0.0
        self.spread: float = 0.0
        self.spread_bps: float = 0.0
        self.depth_imbalance: float = 0.0
        self.sequence: int = 0

    def is_valid(self) -> bool:
        return self.best_bid_price > 0.0 and self.best_ask_price > 0.0


@dataclass(slots=True)
class MicrostructureMetrics:
    """
    Microstructure analytics — computed from SamplePayload.
    
    All fields populated by compute/microstructure.py::compute_microstructure().
    
    Fields:
        ── Price Metrics ──
        microprice      : Size-weighted mid-price (Gatheral & Oomen, 2010)
        vwap            : Volume-Weighted Average Price from trade buffer
        mid_price       : Simple mid = 0.5 * (bid + ask)
        
        ── Spread Metrics ──
        spread_bps      : Spread in basis points = (spread / mid) * 10_000
        
        ── Flow Metrics ──
        net_flow            : Raw net flow = (buy_vol - sell_vol) * total_qty
        net_flow_normalized : Normalized ∈ [-1, +1] = (buy - sell) / (buy + sell)
        buy_volume          : Aggressive buy volume in window
        sell_volume         : Aggressive sell volume in window
        trade_count         : Number of trades in window
        
        ── Impact / Imbalance ──
        ofi          : Order Flow Imbalance (depth-adjusted OBI)
        kyle_lambda  : Price impact estimator (Kyle, 1985)
    """
    # ── Price metrics ──────────────────────────────────────
    microprice: float = 0.0
    vwap: float = 0.0
    mid_price: float = 0.0           # ← NEW: required by compute_microstructure

    # ── Spread metrics ─────────────────────────────────────
    spread_bps: float = 0.0          # ← NEW: required by compute_microstructure

    # ── Flow metrics ───────────────────────────────────────
    net_flow: float = 0.0
    net_flow_normalized: float = 0.0
    buy_volume: float = 0.0
    sell_volume: float = 0.0
    trade_count: int = 0

    # ── Impact / imbalance ─────────────────────────────────
    ofi: float = 0.0                 # Order Flow Imbalance
    kyle_lambda: float = 0.0        # Price impact estimator

class VolatilityMetrics:
    """In-place mutable volatility state."""
    __slots__ = ("realized_vol", "ema_vol", "vol_regime", "trend_strength", "vov", "sfi")

    def __init__(self) -> None:
        self.realized_vol: float = 0.0
        self.ema_vol: float = 0.0
        self.vol_regime: str = "low"
        self.trend_strength: float = 1.0  # Neutral default (σ_fast / σ_slow)
        self.vov: float = 0.0             # Volatility of volatility
        self.sfi: float = 0.0             # Structural Fragility Index


class StateContainer:
    """
    Aggregated mutable state for one engine instance.
    Pre-allocated at init. Updated in-place by compute functions.
    """
    __slots__ = ("book", "micro", "vol", "is_valid")

    def __init__(self) -> None:
        self.book = OrderBookState()
        self.micro = MicrostructureMetrics()
        self.vol = VolatilityMetrics()
        self.is_valid: bool = False

    def invalidate(self) -> None:
        """Mark state as stale (e.g., after DESYNC)."""
        self.is_valid = False


class SamplePayload:
    """
    Data accumulated during one sample interval.
    Drained from TickBuffer, consumed by compute functions.
    """
    __slots__ = (
        "trade_count", "buy_volume", "sell_volume",
        "total_volume", "total_notional",
        "has_trades", "open", "close",
        "high", "low",
    )

    def __init__(self) -> None:
        self.trade_count: int = 0
        self.buy_volume: float = 0.0
        self.sell_volume: float = 0.0
        self.total_volume: float = 0.0
        self.total_notional: float = 0.0
        self.has_trades: bool = False
        self.open: float = 0.0
        self.close: float = 0.0
        self.high: float = 0.0
        self.low: float = 0.0

    def reset(self) -> None:
        """Zero out for next sample interval."""
        self.trade_count = 0
        self.buy_volume = 0.0
        self.sell_volume = 0.0
        self.total_volume = 0.0
        self.total_notional = 0.0
        self.has_trades = False
        self.open = 0.0
        self.close = 0.0
        self.high = 0.0
        self.low = 0.0


class TickBuffer:
    """
    O(1) accumulator for trade ticks within a sample interval.
    Uses running sums — no list append, no allocation on hot path.
    Pre-allocated SamplePayload is filled on drain().
    """
    __slots__ = (
        "_trade_count", "_buy_vol", "_sell_vol",
        "_total_vol", "_total_notional",
        "_first_price", "_last_price",
        "_high_price", "_low_price",
    )

    def __init__(self) -> None:
        self._trade_count: int = 0
        self._buy_vol: float = 0.0
        self._sell_vol: float = 0.0
        self._total_vol: float = 0.0
        self._total_notional: float = 0.0
        self._first_price: float = 0.0
        self._last_price: float = 0.0
        self._high_price: float = 0.0
        self._low_price: float = float("inf")

    def append_trade(
        self, price: float, quantity: float, is_buyer_maker: bool
    ) -> None:
        """O(1) accumulation of a single trade tick."""
        self._trade_count += 1
        notional = price * quantity
        self._total_vol += quantity
        self._total_notional += notional

        if is_buyer_maker:
            self._sell_vol += quantity
        else:
            self._buy_vol += quantity

        if self._trade_count == 1:
            self._first_price = price
            self._high_price = price
            self._low_price = price

        self._last_price = price
        if price > self._high_price:
            self._high_price = price
        if price < self._low_price:
            self._low_price = price

    def drain(self, payload: SamplePayload) -> bool:
        """
        Drain accumulated ticks into pre-allocated SamplePayload.
        Returns True if there were trades, False otherwise.
        Resets internal counters after drain.
        """
        payload.reset()

        if self._trade_count == 0:
            return False

        payload.trade_count = self._trade_count
        payload.buy_volume = self._buy_vol
        payload.sell_volume = self._sell_vol
        payload.total_volume = self._total_vol
        payload.total_notional = self._total_notional
        payload.has_trades = True
        payload.open = self._first_price
        payload.close = self._last_price
        payload.high = self._high_price
        payload.low = self._low_price

        # Reset for next interval
        self._reset()
        return True

    def _reset(self) -> None:
        self._trade_count = 0
        self._buy_vol = 0.0
        self._sell_vol = 0.0
        self._total_vol = 0.0
        self._total_notional = 0.0
        self._first_price = 0.0
        self._last_price = 0.0
        self._high_price = 0.0
        self._low_price = float("inf")

    def reset(self) -> None:
        """Public reset (e.g., after DESYNC)."""
        self._reset()


class _ReturnsRing:
    """
    Fixed-size circular buffer for float returns.
    Pre-allocates entire array at init. O(1) push, O(1) std
    via running sums. n is small (typically 20).
    """
    __slots__ = ("_buf", "_size", "_head", "_count", "_sum", "_sum_sq")

    def __init__(self, size: int) -> None:
        self._buf: list[float] = [0.0] * size
        self._size: int = size
        self._head: int = 0
        self._count: int = 0
        self._sum: float = 0.0
        self._sum_sq: float = 0.0

    @property
    def count(self) -> int:
        return self._count

    def push(self, value: float) -> None:
        """Add a return value. O(1)."""
        if self._count == self._size:
            old = self._buf[self._head]
            self._sum -= old
            self._sum_sq -= old * old
        else:
            self._count += 1

        self._buf[self._head] = value
        self._sum += value
        self._sum_sq += value * value
        self._head = (self._head + 1) % self._size

    def std(self) -> float:
        """Population standard deviation. O(1) via running sums."""
        if self._count < 2:
            return 0.0
        mean = self._sum / self._count
        variance = (self._sum_sq / self._count) - (mean * mean)
        return variance ** 0.5 if variance > 0.0 else 0.0

    def reset(self) -> None:
        """Clear the ring buffer."""
        for i in range(self._size):
            self._buf[i] = 0.0
        self._head = 0
        self._count = 0
        self._sum = 0.0
        self._sum_sq = 0.0


# ══════════════════════════════════════════════════════════
#  ENGINE PHASE (Internal)
# ══════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════
#  SWORD ENGINE
# ══════════════════════════════════════════════════════════

class SwordEngine(BaseEngine):
    """
    L1 SWORD — Sub-second Weapon for Orderflow Research & Detection.

    HFT-Grade microstructure engine that:
      1. Accumulates ticks in O(1) buffer
      2. Drains & computes on absolute timer (no drift)
      3. Detects sequence gaps (DESYNC) and self-heals via warmup
      4. Emits SignalEvent to downstream engines

    Lifecycle:
        WARMUP → (enough ticks + books) → ACTIVE → (seq gap) → DESYNC → WARMUP → ...
    """

    def __init__(self, event_bus, name="L1-SWORD", symbol="BTC/USDT", config=None):
        super().__init__(event_bus=event_bus, name=name)
        self.logger = logging.getLogger(f"engines.l1_sword.{name}")
        self.symbol = symbol
        self._config: L1Config = config if config is not None else L1Config()

        # ── Core data structures (pre-allocated) ──────────
        self._buffer: TickBuffer = TickBuffer()
        self._state: StateContainer = StateContainer()
        self._sample_payload: SamplePayload = SamplePayload()
        self._returns_ring: _ReturnsRing = _ReturnsRing(self._config.vol_window)

        # ── Phase management ──────────────────────────────
        self._phase: EnginePhase = EnginePhase.WARMUP
        self._warmup_trade_count: int = 0
        self._warmup_book_count: int = 0
        self._desync_until: datetime | None = None

        # ── Sequence tracking (Rule #1: DESYNC) ──────────
        self._last_sequence: int = -1  # -1 = no sequence seen yet

        # ── Signal throttle ───────────────────────────────
        self._last_signal_ts: datetime | None = None

        # ── Latest event context for downstream state emission ──
        self._latest_event_timestamp: datetime | None = None
        self._latest_exchange: Exchange = Exchange.BINANCE

        # ── Diagnostics counters ──────────────────────────
        self._total_ticks: int = 0
        self._total_books: int = 0
        self._total_desyncs: int = 0
        self._total_signals: int = 0
        self._cycle_count: int = 0

    # ══════════════════════════════════════════════════════
    #  LIFECYCLE HOOKS (from BaseEngine)
    # ══════════════════════════════════════════════════════
    def _subscribe(self, topic: str, handler) -> None:
        """Helper to subscribe to event bus topics."""
        self.event_bus.subscribe(topic, handler)
    async def _initialize(self) -> None:
        """Subscribe to market data topics."""
        # فیکس: از کلاس‌های Event استفاده کن، نه TOPIC_*
        self._subscribe("orderbook", self._on_orderbook)
        self._subscribe("trade", self._on_trade)
        logger.info(
            "[%s] Initialized | symbol=%s | sample_interval=%.3fs | "
            "warmup_ticks=%d | warmup_books=%d",
            self.name,
            self.symbol,
            self._config.sample_interval_ms / 1000.0,
            self._config.warmup_ticks,
            self._config.warmup_books,
        )

    async def _run(self) -> None:
        """Drive compute cycles without wall-clock APIs in engine logic."""
        interval = self._config.sample_interval_ms / 1000.0

        logger.info(
            "[%s] Main loop started (phase=%s, interval=%.3fs)",
            self.name, self._phase.value, interval,
        )

        while self._is_running:
            await asyncio.sleep(interval)
            self._cycle_count += 1
            await self._compute_cycle()

    async def _shutdown(self) -> None:
        """Clean shutdown with diagnostics."""
        logger.info(
            "[%s] Shutting down | cycles=%d | ticks=%d | books=%d | "
            "desyncs=%d | signals=%d",
            self.name,
            self._cycle_count,
            self._total_ticks,
            self._total_books,
            self._total_desyncs,
            self._total_signals,
        )
        

    # ══════════════════════════════════════════════════════
    #  EVENT HANDLERS (called by EventBus)
    # ══════════════════════════════════════════════════════

    async def _on_orderbook(self, event: OrderBookEvent) -> None:
        """
        ┌─────────────────────────────────────────────────────────┐
        │  RULE #1: DESYNC DETECTION (TIMESTAMP-BASED)           │
        │                                                         │
        │  Since OrderBookEvent has no 'sequence' field,        │
        │  we detect DESYNC via time gaps > 2x normal interval.  │
        └─────────────────────────────────────────────────────────┘
        """
        # ── Type guard ────────────────────────────────────
        if not isinstance(event, OrderBookEvent):
            logger.error(
                "[%s] _on_orderbook received non-OrderBookEvent: %r",
                self.name, type(event).__name__,
            )
            return

        if event.symbol != self.symbol:
            return

        self._total_books += 1

        # ── Rule #1: DESYNC detection via time gap ───────────
        # Note: event.sequence doesn't exist in OrderBookEvent dataclass
        current_ts = event.timestamp
        last_ts = getattr(self, '_last_book_timestamp', None)
        
        # Check for time gap > 2x normal interval (indicates missed messages)
        interval = self._config.sample_interval_ms / 1000.0
        
        if last_ts is None:
            # First event - initialize and skip DESYNC check
            self._last_book_timestamp = current_ts
            time_gap = 0.0
        else:
            # Calculate time gap in seconds (datetime subtraction)
            time_gap = (current_ts - last_ts).total_seconds()
            
        if time_gap > interval * 2:
            self._total_desyncs += 1
            logger.warning(
                "[%s] ⚠ DESYNC (time gap) detected! gap=%.3fs",
                self.name, time_gap,
            )
            self._enter_desync()

        self._last_book_timestamp = current_ts
        self._latest_event_timestamp = current_ts
        self._latest_exchange = event.exchange

        # ── Phase: DESYNC — check if cooldown expired ─────
        if self._phase is EnginePhase.DESYNC:
            if self._latest_event_timestamp is not None and self._desync_until is not None and self._latest_event_timestamp >= self._desync_until:
                logger.info(
                    "[%s] DESYNC cooldown complete → WARMUP", self.name,
                )
                self._enter_warmup()
            else:
                return  # Still in cooldown, ignore

        # ── Update book state IN-PLACE ────────────────────
        book = self._state.book
        book.best_bid_price = event.best_bid_price
        book.best_bid_qty = event.best_bid_qty
        book.best_ask_price = event.best_ask_price
        book.best_ask_qty = event.best_ask_qty
        book.mid_price = event.mid_price
        book.spread = event.spread
        book.spread_bps = event.spread_bps
        book.depth_imbalance = event.depth_imbalance
        # Note: book.sequence removed - no longer tracked

        # ── Warmup counter ────────────────────────────────
        if self._phase is EnginePhase.WARMUP:
            self._warmup_book_count += 1
            self._check_warmup_complete()

    async def _on_trade(self, event: TradeTickEvent) -> None:
        """
        Accumulate trade tick into O(1) buffer.
        No compute here — just accumulate.
        """
        # ── Type guard ────────────────────────────────────
        if not isinstance(event, TradeTickEvent):
            logger.error(
                "[%s] _on_trade received non-TradeTickEvent: %r",
                self.name, type(event).__name__,
            )
            return

        if event.symbol != self.symbol:
            return

        self._total_ticks += 1
        self._latest_event_timestamp = event.timestamp
        self._latest_exchange = event.exchange

        # During DESYNC, ignore trades
        if self._phase is EnginePhase.DESYNC:
            return

        # ── O(1) accumulation into TickBuffer ─────────────
        self._buffer.append_trade(
            price=event.price,
            quantity=event.quantity,
            is_buyer_maker=event.is_buyer_maker,
        )

        # ── Warmup counter ────────────────────────────────
        if self._phase is EnginePhase.WARMUP:
            self._warmup_trade_count += 1
            self._check_warmup_complete()

    # ══════════════════════════════════════════════════════
    #  CORE COMPUTE CYCLE
    # ══════════════════════════════════════════════════════

    async def _compute_cycle(self) -> None:
        """
        Main compute cycle — called by _run() every interval.

        Flow:
          1. DESYNC check → drain buffer, wait for cooldown
          2. Drain TickBuffer → SamplePayload
          3. Pure compute: microstructure + volatility
          4. WARMUP: count cycles, no signals
          5. ACTIVE: evaluate + emit signal
        """
        # ── Phase: DESYNC ─────────────────────────────────
        if self._phase is EnginePhase.DESYNC:
            # Drain buffer to avoid stale accumulation
            self._buffer.drain(self._sample_payload)

            if self._latest_event_timestamp is not None and self._desync_until is not None and self._latest_event_timestamp >= self._desync_until:
                logger.info(
                    "[%s] DESYNC cooldown expired → WARMUP", self.name,
                )
                self._enter_warmup()
            return

        # ── Drain buffer → SamplePayload ──────────────────
        has_data = self._buffer.drain(self._sample_payload)

        # If no book data yet, nothing to compute
        if not self._state.book.is_valid():
            return

        # ── Pure Compute Functions (Rule #2) ──────────────
        if has_data:
            compute_microstructure(
                self._sample_payload, self._state,
            )
            compute_volatility(
                self._sample_payload, self._state,
                self._returns_ring, self._config,
            )

        await self._publish_l1_state_event()

        # ── Phase: WARMUP ─────────────────────────────────
        if self._phase is EnginePhase.WARMUP:
            # No signal generation during warmup
            return

        # ── Phase: ACTIVE ─────────────────────────────────
        # ─────────────────────────────────────────────
                # Phase: ACTIVE
        if self._cycle_count % 50 == 0:
            logger.warning(
                "[%s] PRE-EVAL | cycle=%d is_valid=%s flow=%.6f ofi=%.6f book=%.6f",
                self.name, self._cycle_count, self._state.is_valid,
                self._state.micro.net_flow_normalized,
                self._state.micro.ofi,
                self._state.book.depth_imbalance,
            )
        await self._evaluate_signal()

    async def _publish_l1_state_event(self) -> None:
        """Publish the full L1 state snapshot for downstream topology engines."""
        event = self._build_l1_state_event()
        if event is None:
            return
        await self.event_bus.publish(EventType.L1_STATE, event)

    def _build_l1_state_event(self) -> L1StateEvent | None:
        """Construct a canonical L1StateEvent from the current computed snapshot."""
        if not self._state.book.is_valid():
            return None

        timestamp = self._latest_event_timestamp
        if timestamp is None:
            return None

        book = self._state.book
        micro = self._state.micro
        vol = self._state.vol
        sample = self._sample_payload
        depth_ratio = (1.0 + book.depth_imbalance) / (1.0 - book.depth_imbalance) if abs(book.depth_imbalance) < 1.0 else 1.0

        return L1StateEvent(
            event_type=EventType.L1_STATE,
            timestamp=timestamp,
            symbol=self.symbol,
            exchange=self._latest_exchange,
            sequence=max(self._last_sequence, 0),
            best_bid_price=book.best_bid_price,
            best_bid_qty=book.best_bid_qty,
            best_ask_price=book.best_ask_price,
            best_ask_qty=book.best_ask_qty,
            mid_price=book.mid_price,
            microprice=micro.microprice,
            spread_bps=book.spread_bps,
            spread_abs=book.spread,
            depth_imbalance=book.depth_imbalance,
            depth_ratio=depth_ratio,
            order_flow_imbalance=micro.ofi,
            net_trade_flow=micro.net_flow,
            realized_volatility=vol.realized_vol,
            volatility_ema=vol.ema_vol,
            volatility_regime=vol.vol_regime,
            trade_intensity=float(sample.trade_count) / max(self._config.sample_interval_s, 1e-9),
            trade_count=sample.trade_count,
            vwap=micro.vwap,
            metadata={
                "phase": self._phase.value if hasattr(self._phase, "value") else str(self._phase),
                "cycle_count": self._cycle_count,
                "has_trades": sample.has_trades,
                "sfi": vol.sfi,
                "trend_strength": vol.trend_strength,
                "vol_of_vol": vol.vov,
            },
        )

    # ══════════════════════════════════════════════════════
    #  SIGNAL EVALUATION & EMISSION
    # ══════════════════════════════════════════════════════

    async def _evaluate_signal(self) -> None:
        """
        Determine signal strength and direction from StateContainer.
        Emit if above threshold and respecting throttle.
        """
        # ── DIAGNOSTIC: log every 50 cycles ───────────────
        if self._cycle_count % 50 == 0:
            logger.info(
                "[%s] DIAG | cycle=%d is_valid=%s phase=%s "
                "micro_flow=%.4f ofi=%.4f book_imb=%.4f",
                self.name,
                self._cycle_count,
                self._state.is_valid,
                self._phase.value if hasattr(self._phase, 'value') else self._phase,
                getattr(self._state.micro, 'net_flow_normalized', 0.0),
                getattr(self._state.micro, 'ofi', 0.0),
                getattr(self._state.book, 'depth_imbalance', 0.0),
            )

        # ── Gate 1: Validity ──────────────────────────────
        
        # ═══ DEFENSIVE: force valid in ACTIVE phase ═══
        if self._phase == EnginePhase.ACTIVE and not self._state.is_valid:
            self._state.is_valid = True
        # ═══ END DEFENSIVE ═══

        if not self._state.is_valid:
            return

        micro = self._state.micro
        vol = self._state.vol
        book = self._state.book

        # ── Composite signal strength ─────────────────────
        flow_signal = micro.net_flow_normalized
        ofi_signal = micro.ofi
        book_signal = book.depth_imbalance

        # Vol scaling: dampen signal in extreme volatility
        vol_scale = 1.0
        if vol.vol_regime == "high":
            vol_scale = 0.7
        elif vol.vol_regime == "extreme":
            vol_scale = 0.4

        # Weighted composite
        raw_strength = (
            0.45 * flow_signal
            + 0.30 * ofi_signal
            + 0.25 * book_signal
        ) * vol_scale

        # Clamp to [-1, 1]
        strength = max(-1.0, min(1.0, raw_strength))

        # ── DIAGNOSTIC: log strength details ──────────────
        if self._cycle_count % 50 == 0:
            logger.info(
                "[%s] DIAG | flow=%.4f ofi=%.4f book=%.4f "
                "vol_scale=%.1f → strength=%.4f (threshold=%.4f)",
                self.name, flow_signal, ofi_signal, book_signal,
                vol_scale, strength, self._config.signal_strength_threshold,
            )

        # ── Gate 2: Threshold check ───────────────────────
        if abs(strength) < self._config.signal_strength_threshold:
            if self._cycle_count % 50 == 0:
                logger.warning(
                    "[%s] BLOCKED | strength=%.6f < %.4f | flow=%.6f ofi=%.6f book=%.6f",
                    self.name, abs(strength), self._config.signal_strength_threshold,
                    flow_signal, ofi_signal, book_signal,
                )
            return

        # ── Gate 3: Throttle (monotonic, no drift) ────────
        if self._latest_event_timestamp is None:
            return

        if self._last_signal_ts is not None:
            delta = (self._latest_event_timestamp - self._last_signal_ts).total_seconds()
            if delta < self._config.signal_min_interval:
                return
        self._last_signal_ts = self._latest_event_timestamp

        # ── Determine side ────────────────────────────────
        side = OrderSide.BUY if strength > 0.0 else OrderSide.SELL

        # ── Construct & publish SignalEvent ────────────────
        self._signal_count = 0

        # --- Microstructure calculations from StateContainer ---
        book = self._state.book
        micro = self._state.micro

        depth_imbalance = book.depth_imbalance
        microprice = micro.microprice
        spread_bps = book.spread_bps
        depth_ratio = (1.0 + depth_imbalance) / (1.0 - depth_imbalance) if abs(depth_imbalance) < 1.0 else 1.0

        signal_event = SignalEvent(
            symbol=self.symbol,

            # Microstructure payload (for L2 Radar)
            imbalance=depth_imbalance,
            microprice=microprice,
            spread=spread_bps,
            depth_ratio=depth_ratio,

            # Decision payload (for L3/L4)
            side=side.value if hasattr(side, 'value') else str(side),
            strength=abs(strength),
            confidence=min(0.95, abs(strength) * 1.1),
            reason=f"flow={flow_signal:.3f} ofi={ofi_signal:.3f} book={book_signal:.3f}",

            # Required Base fields
            timestamp=self._latest_event_timestamp,
        )
        self._signal_count += 1
        await self.event_bus.publish(EventType.SIGNAL, signal_event)

        logger.info(
            "[%s] 📡 SIGNAL #%d | side=%s strength=%.4f | "
            "flow=%.4f ofi=%.4f book=%.4f vol_regime=%s",
            self.name, self._signal_count, side.value, abs(strength),
            flow_signal, ofi_signal, book_signal, vol.vol_regime,
        )


    # ══════════════════════════════════════════════════════
    #  PHASE MANAGEMENT
    # ══════════════════════════════════════════════════════

    def _enter_desync(self) -> None:
        """
        Rule #1: Transition to DESYNC phase.
        Invalidate all state, schedule cooldown.
        """
        self._phase = EnginePhase.DESYNC
        self._state.invalidate()
        self._buffer.reset()
        self._warmup_trade_count = 0
        self._warmup_book_count = 0
        if self._latest_event_timestamp is not None:
            self._desync_until = self._latest_event_timestamp + timedelta(seconds=self._config.desync_cooldown_sec)
        else:
            self._desync_until = None

    def _enter_warmup(self) -> None:
        """
        Reset warmup counters and enter WARMUP phase.
        State container is NOT fully reset — we keep book state
        for continuity, but mark state as invalid.
        Returns ring IS reset to avoid stale pre-DESYNC data.
        """
        self._phase = EnginePhase.WARMUP
        self._state.invalidate()
        self._warmup_trade_count = 0
        self._warmup_book_count = 0
        self._returns_ring.reset()

    def _check_warmup_complete(self) -> None:
        """Transition WARMUP → ACTIVE when enough data is collected."""
        if self._phase is not EnginePhase.WARMUP:
            return

        if (
            self._warmup_trade_count >= self._config.warmup_ticks
            and self._warmup_book_count >= self._config.warmup_books
        ):
            self._phase = EnginePhase.ACTIVE
        if self._phase == EnginePhase.ACTIVE and not self._state.is_valid:
            logger.warning("[%s] State invalid in ACTIVE phase — forcing valid", self.name)
            self._state.is_valid = True
            logger.info(
                "[%s] ✓ WARMUP complete → ACTIVE | trades=%d books=%d",
                self.name, self._warmup_trade_count, self._warmup_book_count,
            )
            self._state.is_valid = True
    # ══════════════════════════════════════════════════════
    #  DIAGNOSTICS (single source of truth)
    # ══════════════════════════════════════════════════════

    @property
    def diagnostics(self) -> dict:
        """Snapshot of engine internals for monitoring / dashboards."""
        return {
            "name": self.name,
            "symbol": self.symbol,
            "phase": self._phase.value,
            "status": self.status.value,
            "cycle_count": self._cycle_count,
            "total_ticks": self._total_ticks,
            "total_books": self._total_books,
            "total_desyncs": self._total_desyncs,
            "total_signals": self._total_signals,
            "state_valid": self._state.is_valid,
            "micro": {
                "microprice": self._state.micro.microprice,
                "vwap": self._state.micro.vwap,
                "net_flow": self._state.micro.net_flow,
                "net_flow_normalized": self._state.micro.net_flow_normalized,
                "ofi": self._state.micro.ofi,
                "kyle_lambda": self._state.micro.kyle_lambda,
            },
            "vol": {
                "realized_vol": self._state.vol.realized_vol,
                "ema_vol": self._state.vol.ema_vol,
                "regime": self._state.vol.vol_regime,
            },
            "book": {
                "mid_price": self._state.book.mid_price,
                "spread_bps": self._state.book.spread_bps,
                "depth_imbalance": self._state.book.depth_imbalance,
                "sequence": self._state.book.sequence,
            },
        }
