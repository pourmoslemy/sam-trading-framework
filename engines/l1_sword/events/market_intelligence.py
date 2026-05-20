"""
SAM/engines/l1_sword/events/market_intelligence.py

MarketIntelligenceEvent — Pure market-physics output of the L1 SWORD engine.

Design Philosophy:
  - ZERO decision fields (no edge_direction, no confidence, no severity)
  - Pure physical observables that any downstream engine can interpret
  - Frozen Pydantic model (consistent with SAM's BaseEvent contract)
  - Topic: "market_intelligence"

This replaces SignalEvent as SWORD's primary output. SignalEvent remains
available for backward compatibility but should be deprecated.

Author: SAM Team
Version: 1.2.0
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# ─────────────────────────────────────────────
# Market State Vector (10-dimensional)
# ─────────────────────────────────────────────
class MarketStateVector(BaseModel):
    """10-dimensional physical state vector of the market.

    Each dimension is a pure observable — no interpretation, no decision.
    Downstream engines (Radar, Shogun) consume this vector to make decisions.

    Dimensions:
      1. spread_bps      : Bid-ask spread in basis points
      2. depth_imbalance  : Order book depth imbalance ∈ [-1, 1]
      3. obi              : Order Book Imbalance (multi-level) ∈ [-1, 1]
      4. microprice_delta : Microprice - Midprice (information asymmetry signal)
      5. net_trade_flow   : Buy volume - Sell volume (signed flow)
      6. trade_intensity  : Trades per second (arrival rate)
      7. volatility       : Realized volatility (EMA-smoothed)
      8. vov              : Volatility of Volatility (meta-stability)
      9. trend_strength   : Directional strength ∈ [-1, 1]
     10. sfi              : Smart Flow Index composite ∈ [-1, 1]
    """

    model_config = ConfigDict(frozen=True)

    spread_bps: float = Field(
        ..., description="Bid-ask spread in basis points"
    )
    depth_imbalance: float = Field(
        ..., description="L1 depth imbalance ∈ [-1, 1]"
    )
    obi: float = Field(
        ..., description="Multi-level Order Book Imbalance ∈ [-1, 1]"
    )
    microprice_delta: float = Field(
        ..., description="Microprice - Midprice (information asymmetry)"
    )
    net_trade_flow: float = Field(
        ..., description="Buy volume - Sell volume (signed flow)"
    )
    trade_intensity: float = Field(
        ..., description="Trade arrival rate (trades/sec)"
    )
    volatility: float = Field(
        ..., description="Realized volatility (EMA-smoothed)"
    )
    vov: float = Field(
        ..., description="Volatility of Volatility"
    )
    trend_strength: float = Field(
        ..., description="Directional trend strength ∈ [-1, 1]"
    )
    sfi: float = Field(
        ..., description="Smart Flow Index composite ∈ [-1, 1]"
    )


# ─────────────────────────────────────────────
# Regime Classification (derived from SFI)
# ─────────────────────────────────────────────
class RegimeClassification(BaseModel):
    """Non-prescriptive regime classification.

    This provides a *descriptive* label of the market state,
    NOT a trading recommendation. Downstream engines decide how to act.
    """

    model_config = ConfigDict(frozen=True)

    label: Literal["trending", "mean_reverting", "volatile", "quiet"] = Field(
        ..., description="Descriptive market regime label"
    )
    sfi_raw: float = Field(
        ..., description="Raw SFI score before thresholding"
    )
    volatility_regime: Literal["low", "normal", "high", "extreme"] = Field(
        ..., description="Volatility regime classification"
    )
    is_tradeable: bool = Field(
        ...,
        description=(
            "Whether market conditions meet minimum quality thresholds "
            "(sufficient liquidity, non-stale data, warmup complete)"
        ),
    )


# ─────────────────────────────────────────────
# Data Quality Metadata
# ─────────────────────────────────────────────
class DataQuality(BaseModel):
    """Metadata about the quality and freshness of the data feeding this sample.

    Downstream engines can use this to discount or ignore stale/low-quality signals.
    """

    model_config = ConfigDict(frozen=True)

    is_warmed_up: bool = Field(
        ..., description="True if EMA warmup period has elapsed"
    )
    ob_is_stale: bool = Field(
        ..., description="True if no OB update was received in this sample window"
    )
    trade_count: int = Field(
        ..., description="Number of trade ticks in this sample window"
    )
    sample_window_ms: float = Field(
        ..., description="Actual elapsed time of this sample window in ms"
    )
    tick_buffer_overflow: bool = Field(
        default=False,
        description="True if tick buffer overflowed in this window",
    )


# ─────────────────────────────────────────────
# Main Event: MarketIntelligenceEvent
# ─────────────────────────────────────────────
class MarketIntelligenceEvent(BaseModel):
    """Primary output event of the L1 SWORD engine.

    Published on topic: "market_intelligence"

    This event carries:
      1. Raw market observables (prices, volumes)
      2. 10-dimensional MarketStateVector (computed physics)
      3. Regime classification (descriptive, not prescriptive)
      4. Data quality metadata

    It does NOT carry:
      - edge_direction (that's L2 Radar's job)
      - edge_confidence (that's L2 Radar's job)
      - severity (that's L3 Shogun's job)
      - position sizing (that's L4 Shinobi's job)

    Contract with BaseEvent:
      We inherit from BaseModel directly rather than BaseEvent to avoid
      import coupling. The engine wraps this in BaseEvent-compatible
      publishing via the standard `event_bus.publish("market_intelligence", event)`.
      When SAM's BaseEvent is refactored to support generic payloads,
      this can be nested inside it.
    """

    model_config = ConfigDict(frozen=True)

    # ── Identity ────────────────────────────
    event_type: Literal["market_intelligence"] = "market_intelligence"
    timestamp: datetime = Field(..., description="Event timestamp propagated from source data")
    exchange: str = Field(..., description="Exchange identifier")
    symbol: str = Field(..., description="Trading pair symbol (e.g., 'BTC-USDT')")

    # ── Raw Observables ─────────────────────
    mid_price: float = Field(..., description="Current mid price")
    best_bid: float = Field(..., description="Best bid price")
    best_ask: float = Field(..., description="Best ask price")
    best_bid_qty: float = Field(..., description="Best bid quantity")
    best_ask_qty: float = Field(..., description="Best ask quantity")
    vwap: float = Field(..., description="Volume-weighted average price (this window)")
    total_volume: float = Field(..., description="Total trade volume (this window)")
    buy_volume: float = Field(..., description="Buy-initiated volume (this window)")
    sell_volume: float = Field(..., description="Sell-initiated volume (this window)")

    # ── Computed Physics ────────────────────
    state_vector: MarketStateVector = Field(
        ..., description="10-dimensional market state vector"
    )

    # ── Regime ──────────────────────────────
    regime: RegimeClassification = Field(
        ..., description="Current market regime classification"
    )

    # ── Quality ─────────────────────────────
    quality: DataQuality = Field(
        ..., description="Data quality metadata for this sample"
    )
