"""
SAM/engines/l1_sword/config/l1_config.py

Immutable configuration for the L1 SWORD Engine.
All fields referenced by sword_l1_engine.py are present here.

Author: SAM Team
Version: 2.0.0
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Tuple


@dataclass(frozen=True, slots=True)
class L1Config:
    """
    Frozen configuration for SWORD L1 Engine.

    Every attribute accessed via `self._config.*` in sword_l1_engine.py
    MUST be declared here. Missing fields → AttributeError at runtime.
    """

    # ═══════════════════════════════════════════════════
    # ── Sampling ──────────────────────────────────────
    # ═══════════════════════════════════════════════════
    sample_interval_ms: float = 500.0
    """Cycle interval in milliseconds for _compute_cycle."""

    # ═══════════════════════════════════════════════════
    # ── EMA Smoothing Factors ─────────────────────────
    # ═══════════════════════════════════════════════════
    alpha_emv: float = 0.10
    """EMA alpha for EMV (Ease of Movement)."""

    alpha_vol: float = 0.06
    """EMA alpha for realized volatility."""

    alpha_vov: float = 0.04
    """EMA alpha for vol-of-vol."""

    alpha_trend: float = 0.08
    """EMA alpha for trend strength."""

    # ═══════════════════════════════════════════════════
    # ── Order Book Imbalance ──────────────────────────
    # ═══════════════════════════════════════════════════
    obi_levels: int = 5
    """Number of order-book levels for OBI calculation."""

    # ═══════════════════════════════════════════════════
    # ── Composite Weight Vectors ──────────────────────
    # ═══════════════════════════════════════════════════
    sfi_weights: Tuple[float, float, float] = (0.4, 0.3, 0.3)
    """Weights for Smart Flow Index composite."""

    liquidity_weights: Tuple[float, float, float] = (0.4, 0.3, 0.3)
    """Weights for Liquidity Score composite."""

    # ═══════════════════════════════════════════════════
    # ── Market Regime Thresholds ──────────────────────
    # ═══════════════════════════════════════════════════
    regime_threshold_trending: float = 0.6
    regime_threshold_volatile: float = 0.025
    regime_threshold_quiet: float = 0.005

    # ═══════════════════════════════════════════════════
    # ── Volatility Regime Thresholds ──────────────────
    # ═══════════════════════════════════════════════════
    vol_regime_low: float = 0.008
    vol_regime_high: float = 0.020
    vol_regime_extreme: float = 0.040

    # ═══════════════════════════════════════════════════
    # ── Quality / ADV Filter ──────────────────────────
    # ═══════════════════════════════════════════════════
    min_adv_threshold: float = 1000.0
    """Minimum average daily volume to consider data valid."""

    # ═══════════════════════════════════════════════════
    # ── Volatility Window ─────────────────────────────
    # ═══════════════════════════════════════════════════
    vol_window: int = 60
    """
    Size of the returns ring buffer for realized vol calculation.
    Used by: _ReturnsRing(self._config.vol_window)
    """

    # ═══════════════════════════════════════════════════
    # ── Warmup Thresholds ─────────────────────────────
    #    Referenced in: _compute_cycle() warmup gating
    # ═══════════════════════════════════════════════════
    min_warmup_trades: int = 1
    """
    Minimum cumulative trade count before promoting WARMUP → ACTIVE.
    Lower = faster warmup. For backtesting, 5-10 is reasonable.
    For live with thin markets, consider 20-50.
    """

    min_warmup_books: int = 1
    """
    Minimum number of cycles with valid book snapshots before
    promoting WARMUP → ACTIVE. Usually 3-5 is sufficient.
    """

    # ✅ Added: Aliases for compatibility with sword_l1_engine.py
    warmup_ticks: int = 1
    """Alias for min_warmup_trades (used by sword_l1_engine.py)."""

    warmup_books: int = 1
    """Alias for min_warmup_books (used by sword_l1_engine.py)."""

    # ═══════════════════════════════════════════════════
    # ── Signal Emission Controls ──────────────────────
    #    Referenced in: _evaluate_signal()
    # ═══════════════════════════════════════════════════
    signal_strength_threshold: float = 0.00001 
    """
    Minimum |strength| = |micro.ofi / vol.realized_vol| to emit.
    
    Tuning guide:
      0.0001  → very sensitive, many signals (noisy)
      0.001   → balanced default
      0.01    → conservative, fewer signals
      0.1     → very aggressive filter
    """
    imbalance_weight: float = 1.0
    velocity_weight: float = 0.5
    signal_min_interval: float = 0.0
    """
    Minimum seconds between consecutive signal emissions.
    
    Tuning guide:
      0.0  → no throttle (best for backtest)
      0.5  → max 2 signals/second
      5.0  → max 1 signal per 5 seconds (conservative live)
    """

    # ═══════════════════════════════════════════════════
    # ── Computed Properties ───────────────────────────
    # ═══════════════════════════════════════════════════
    @property
    def max_warmup_period(self) -> int:
        """
        Maximum warmup samples across all EMA components.
        Rule of thumb: ~3 time-constants for EMA convergence.
        """
        return max(
            math.ceil(3.0 / self.alpha_emv),
            math.ceil(3.0 / self.alpha_vol),
            math.ceil(3.0 / self.alpha_vov),
            math.ceil(3.0 / self.alpha_trend),
        )

    @property
    def sample_interval_s(self) -> float:
        """Convenience: sample interval in seconds."""
        return self.sample_interval_ms / 1000.0

    # ═══════════════════════════════════════════════════
    # ── Validation ────────────────────────────────────
    # ═══════════════════════════════════════════════════
    def __post_init__(self) -> None:
        """Validate all configuration constraints at construction time."""
        # ── Sampling ────────────────────────
        if self.sample_interval_ms <= 0:
            raise ValueError(
                f"sample_interval_ms must be positive, got {self.sample_interval_ms}"
            )

        # ── EMA alphas ─────────────────────
        for name, val in [
            ("alpha_emv", self.alpha_emv),
            ("alpha_vol", self.alpha_vol),
            ("alpha_vov", self.alpha_vov),
            ("alpha_trend", self.alpha_trend),
        ]:
            if not (0 < val <= 1):
                raise ValueError(f"{name} must be in (0, 1], got {val}")

        # ── OBI levels ─────────────────────
        if self.obi_levels < 1:
            raise ValueError(f"obi_levels must be >= 1, got {self.obi_levels}")

        # ── Weight vectors must sum to 1 ───
        for name, weights in [
            ("sfi_weights", self.sfi_weights),
            ("liquidity_weights", self.liquidity_weights),
        ]:
            if not math.isclose(sum(weights), 1.0, abs_tol=1e-6):
                raise ValueError(
                    f"{name} must sum to 1.0, got {sum(weights):.6f}"
                )

        # ── Non-negative constraints ───────
        if self.min_adv_threshold < 0:
            raise ValueError(
                f"min_adv_threshold must be non-negative, got {self.min_adv_threshold}"
            )

        # ── Vol window ─────────────────────
        if self.vol_window < 2:
            raise ValueError(
                f"vol_window must be >= 2, got {self.vol_window}"
            )

        # ── Warmup thresholds ──────────────
        if self.min_warmup_trades < 0:
            raise ValueError(
                f"min_warmup_trades must be non-negative, got {self.min_warmup_trades}"
            )
        if self.min_warmup_books < 0:
            raise ValueError(
                f"min_warmup_books must be non-negative, got {self.min_warmup_books}"
            )
        # ✅ Added validation for warmup_ticks and warmup_books
        if self.warmup_ticks < 0:
            raise ValueError(
                f"warmup_ticks must be non-negative, got {self.warmup_ticks}"
            )
        if self.warmup_books < 0:
            raise ValueError(
                f"warmup_books must be non-negative, got {self.warmup_books}"
            )

        # ── Signal thresholds ──────────────
        if  self.signal_strength_threshold < 0:

            raise ValueError(
                f"signal_threshold must be non-negative, got {self.signal_strength_threshold}"
            )
        if self.signal_min_interval < 0:
            raise ValueError(
                f"signal_min_interval must be non-negative, got {self.signal_min_interval}"
            )

    # ═══════════════════════════════════════════════════
    # ── Serialization ─────────────────────────────────
    # ═══════════════════════════════════════════════════
    def to_dict(self) -> Dict[str, object]:
        """Serialize to dictionary for YAML/JSON export."""
        return {
            # Sampling
            "sample_interval_ms": self.sample_interval_ms,
            # EMA
            "alpha_emv": self.alpha_emv,
            "alpha_vol": self.alpha_vol,
            "alpha_vov": self.alpha_vov,
            "alpha_trend": self.alpha_trend,
            # OBI
            "obi_levels": self.obi_levels,
            # Weights
            "sfi_weights": list(self.sfi_weights),
            "liquidity_weights": list(self.liquidity_weights),
            # Regime
            "regime_threshold_trending": self.regime_threshold_trending,
            "regime_threshold_volatile": self.regime_threshold_volatile,
            "regime_threshold_quiet": self.regime_threshold_quiet,
            # Vol regime
            "vol_regime_low": self.vol_regime_low,
            "vol_regime_high": self.vol_regime_high,
            "vol_regime_extreme": self.vol_regime_extreme,
            # Quality
            "min_adv_threshold": self.min_adv_threshold,
            # Vol window
            "vol_window": self.vol_window,
            # Warmup
            "min_warmup_trades": self.min_warmup_trades,
            "min_warmup_books": self.min_warmup_books,
            # ✅ Added to serialization
            "warmup_ticks": self.warmup_ticks,
            "warmup_books": self.warmup_books,
            # Signal
            "signal_threshold": self.signal_strength_threshold,
            "signal_min_interval": self.signal_min_interval,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "L1Config":
        """
        Deserialize from dictionary (YAML/JSON load).
        Handles list→tuple conversion for weight vectors.
        """
        cleaned = dict(data)  # shallow copy

        # Convert lists back to tuples for frozen dataclass
        for key in ("sfi_weights", "liquidity_weights"):
            if key in cleaned and isinstance(cleaned[key], list):
                cleaned[key] = tuple(cleaned[key])

        return cls(**cleaned)

    # ═══════════════════════════════════════════════════
    # ── Repr ──────────────────────────────────────────
    # ═══════════════════════════════════════════════════
    def __repr__(self) -> str:
        return (
            f"L1Config("
            f"Δt={self.sample_interval_ms}ms, "
            f"max_warmup={self.max_warmup_period}, "
            f"warmup_trades≥{self.min_warmup_trades}, "
            f"warmup_books≥{self.min_warmup_books}, "
            f"warmup_ticks={self.warmup_ticks}, "
            f"warmup_books_alias={self.warmup_books}, "
            f"signal_th={self.signal_strength_threshold}, "
            f"throttle={self.signal_min_interval}s, "
            f"vol_window={self.vol_window}, "
            f"α_emv={self.alpha_emv}, α_vol={self.alpha_vol}"
            f")"
        )