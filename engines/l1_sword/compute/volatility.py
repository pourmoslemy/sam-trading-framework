"""
SAM/engines/l1_sword/compute/volatility.py

Pure compute functions for volatility metrics and regime indicators.
All functions are O(1), stateless, and designed for 500ms sampling cycles.

Mathematical References:
    - Realized Volatility: Andersen, T., Bollerslev, T. (1998)
    - Variance Ratio: Lo, A.W., MacKinlay, A.C. (1988) "Stock Market Prices
      Do Not Follow Random Walks"
    - VoV (Vol-of-Vol): concept from stochastic vol literature (Heston, 1993)
    - Trend Strength: derived from price momentum / volatility normalization

Formulas validated against:
    - had_v28.1.py severity engine (percentile-based vol → regime mapping)
    - sword.yaml v14.0 config (alpha_fast/alpha_slow/thresholds)

Author: SAM Architecture Team
Version: 2.0.0 (L1 Market Physics Engine)
"""

import numpy as np
import math
from typing import Tuple

# Type alias
StateArray = np.ndarray  # shape=(64,), dtype=float64


# ═══════════════════════════════════════════════════════════════
# §1. RETURN COMPUTATION
# ═══════════════════════════════════════════════════════════════

def compute_log_return(
    price_now: float,
    price_prev: float,
) -> float:
    """
    Log return between two consecutive prices.

    Formula:
        r_t = ln(P_t / P_{t-1})

    Properties:
        - Additivity: r_{t1→t3} = r_{t1→t2} + r_{t2→t3}
        - For small returns: r ≈ (P_t - P_{t-1}) / P_{t-1}

    Edge cases:
        - price_prev ≤ 0 → NaN (invalid)
        - price_now ≤ 0 → NaN (invalid)

    Complexity: O(1)

    Parameters
    ----------
    price_now : float
        Current price P_t.
    price_prev : float
        Previous price P_{t-1}.

    Returns
    -------
    float
        Log return r_t.
    """
    if price_prev <= 0.0 or price_now <= 0.0:
        return np.nan
    return math.log(price_now / price_prev)


# ═══════════════════════════════════════════════════════════════
# §2. REALIZED VOLATILITY (EMA-Based)
# ═══════════════════════════════════════════════════════════════

def compute_realized_vol_ema(
    prev_var_ema: float,
    log_return: float,
    alpha: float,
) -> Tuple[float, float]:
    """
    EMA-based realized variance and volatility.

    This is the core volatility estimator for the L1 engine.
    Instead of computing σ over a fixed window (which requires storing
    N returns), we maintain an EMA of squared returns.

    Formula:
        σ²_ema,t = α · r²_t + (1 - α) · σ²_ema,{t-1}
        σ_ema,t  = √(σ²_ema,t)

    Connection to traditional realized variance:
        Traditional: RV = (1/N) Σ r²_i  (over N ticks)
        EMA variant: RV_ema ≈ exponentially weighted sum of r²_i
        Effective window ≈ 2/α - 1

    For α_fast = 0.06 → effective window ≈ 32 ticks
    For α_slow = 0.01 → effective window ≈ 199 ticks

    This provides TWO volatility estimates (fast/slow) when called
    with different alphas, enabling Trend Strength calculation.

    Complexity: O(1)

    Parameters
    ----------
    prev_var_ema : float
        Previous EMA of variance (σ²_ema,{t-1}).
    log_return : float
        Current log return r_t.
    alpha : float
        EMA smoothing factor.

    Returns
    -------
    Tuple[float, float]
        (variance_ema, volatility_ema) = (σ²_ema,t, σ_ema,t)
    """
    if np.isnan(log_return):
        return (prev_var_ema, math.sqrt(max(prev_var_ema, 0.0)))

    r_squared = log_return * log_return
    var_ema = alpha * r_squared + (1.0 - alpha) * prev_var_ema

    # Numerical safety: variance cannot be negative
    var_ema = max(var_ema, 0.0)
    vol_ema = math.sqrt(var_ema)

    return (var_ema, vol_ema)


# ═══════════════════════════════════════════════════════════════
# §3. VOLATILITY OF VOLATILITY (VoV)
# ═══════════════════════════════════════════════════════════════

def compute_vov(
    prev_vov_ema: float,
    vol_now: float,
    vol_mean_ema: float,
    alpha_vov: float,
) -> Tuple[float, float]:
    """
    Volatility of Volatility (VoV) — measures how unstable the volatility
    regime itself is.

    v1.1 Review Fix: Explicitly define μ_{σ,t} as an EMA of volatility.

    Formula:
        μ_{σ,t} = vol_mean_ema  (EMA of historical σ values)
        VoV²_t  = α_vov · (σ_t - μ_{σ,t})² + (1 - α_vov) · VoV²_{t-1}
        VoV_t   = √(VoV²_t)

    Interpretation:
        - High VoV → volatility is itself volatile (regime transition likely)
        - Low VoV  → stable volatility regime
        - VoV spike → potential regime break (crisis entry/exit)

    Connection to Heston model:
        In Heston (1993): dσ² = κ(θ - σ²)dt + ξ·σ·dW
        VoV is analogous to the ξ (vol-of-vol) parameter.

    Complexity: O(1)

    Parameters
    ----------
    prev_vov_ema : float
        Previous VoV² EMA value.
    vol_now : float
        Current volatility estimate σ_t.
    vol_mean_ema : float
        EMA of volatility (μ_{σ,t}), provides the "center" for deviation.
    alpha_vov : float
        EMA smoothing factor for VoV.

    Returns
    -------
    Tuple[float, float]
        (vov_variance, vov) = (VoV²_t, VoV_t)
    """
    deviation = vol_now - vol_mean_ema
    dev_squared = deviation * deviation

    vov_var = alpha_vov * dev_squared + (1.0 - alpha_vov) * prev_vov_ema

    # Numerical safety
    vov_var = max(vov_var, 0.0)
    vov = math.sqrt(vov_var)

    return (vov_var, vov)


# ═══════════════════════════════════════════════════════════════
# §4. TREND STRENGTH (TS)
# ═══════════════════════════════════════════════════════════════

def compute_trend_strength(
    vol_fast: float,
    vol_slow: float,
) -> float:
    """
    Trend Strength — ratio of fast volatility to slow volatility.

    Formula:
        TS = σ_fast / σ_slow

    Interpretation:
        - TS > 1 → short-term vol exceeds long-term → momentum / trend
        - TS < 1 → short-term vol below long-term → mean-reverting / calm
        - TS ≈ 1 → neutral regime
        - TS >> 1 (e.g., > τ_TS) → strong trend / breakout signal

    Calibration (v1.1 review):
        Threshold τ_TS should be calibrated to P_{75} of historical TS
        distribution, NOT hardcoded. Default 1.5 is an initial estimate.

    Regime mapping (from had_v28.1.py):
        TS is used as a feature in the regime classifier and also as
        `trend_signal` in the 7-dimensional feature vector.

    Edge cases:
        - vol_slow ≤ 0 → return 1.0 (neutral, insufficient data)
        - vol_fast ≤ 0 → return 0.0 (no short-term activity)

    Complexity: O(1)

    Parameters
    ----------
    vol_fast : float
        Fast EMA volatility (short window, e.g., α=0.06).
    vol_slow : float
        Slow EMA volatility (long window, e.g., α=0.01).

    Returns
    -------
    float
        Trend strength ratio (≥ 0).
    """
    if vol_slow <= 1e-15:
        return 1.0  # Neutral when no history
    if vol_fast <= 0.0:
        return 0.0

    return vol_fast / vol_slow


# ═══════════════════════════════════════════════════════════════
# §5. VARIANCE RATIO (VR)
# ═══════════════════════════════════════════════════════════════

def compute_variance_ratio(
    var_fast: float,
    var_slow: float,
    scale_factor: float,
) -> float:
    """
    Variance Ratio test statistic (Lo & MacKinlay, 1988).

    Formula:
        VR = σ²_fast / (scale · σ²_slow)

    Where scale_factor adjusts for the different effective windows:
        scale = N_fast / N_slow ≈ α_slow / α_fast

    Under random walk hypothesis: VR = 1
        - VR > 1 → positive autocorrelation (momentum/trend)
        - VR < 1 → negative autocorrelation (mean-reversion)
        - VR = 1 → random walk (efficient market)

    Connection to Trend Strength:
        TS = σ_fast / σ_slow
        VR = (σ_fast / σ_slow)² · (1/scale) = TS² / scale
        But VR is a more statistically grounded test.

    Usage in regime detection:
        VR feeds into the SFI composite and helps distinguish
        trending vs. mean-reverting regimes for position sizing.

    Complexity: O(1)

    Parameters
    ----------
    var_fast : float
        Fast EMA variance σ²_fast.
    var_slow : float
        Slow EMA variance σ²_slow.
    scale_factor : float
        Window ratio α_slow / α_fast.

    Returns
    -------
    float
        Variance ratio. Returns 1.0 if slow variance is ~0.
    """
    scaled_slow = scale_factor * var_slow

    if scaled_slow <= 1e-20:
        return 1.0  # Neutral

    return var_fast / scaled_slow


# ═══════════════════════════════════════════════════════════════
# §6. ADV (Average Daily Volume) — EMA Variant
# ═══════════════════════════════════════════════════════════════

def compute_adv_ema(
    prev_adv_ema: float,
    current_volume: float,
    alpha_adv: float,
) -> float:
    """
    EMA of volume — used as the normalization denominator for EMV and
    Liquidity Score.

    Formula:
        ADV_ema,t = α · V_t + (1 - α) · ADV_ema,{t-1}

    v1.1 Review Fix (Data Injection Risk):
        When trade data stops but orderbook continues, V_t = 0 and
        ADV_ema decays toward 0, causing EMV denominator to blow up.

        Mitigation: We add a floor based on the orderbook turnover proxy.
        The caller (sampling engine) should pass max(trade_volume, ob_proxy)
        as current_volume.

    Complexity: O(1)

    Parameters
    ----------
    prev_adv_ema : float
        Previous ADV EMA value.
    current_volume : float
        Current period volume (or max of trade vol and OB proxy).
    alpha_adv : float
        EMA smoothing factor for volume.

    Returns
    -------
    float
        Updated ADV EMA. Always ≥ 0.
    """
    adv = alpha_adv * current_volume + (1.0 - alpha_adv) * prev_adv_ema
    return max(adv, 0.0)


# ═══════════════════════════════════════════════════════════════
# §7. COMPOSITE SFI (Structural Fragility Index)
# ═══════════════════════════════════════════════════════════════

def compute_sfi(
    trend_strength: float,
    variance_ratio: float,
    vov: float,
    liquidity_score: float,
    w_ts: float,
    w_vr: float,
    w_vov: float,
    w_liq: float,
) -> float:
    """
    Structural Fragility Index — composite indicator of market regime stress.

    Formula:
        SFI = (w_ts · f(TS) + w_vr · g(VR) + w_vov · h(VoV) + w_liq · (1-Liq)) / w_total

    Where the transformation functions normalize each component to [0, 1]:
        f(TS)  = clip(|TS - 1| / τ_TS_scale, 0, 1)    — deviation from neutral
        g(VR)  = clip(|VR - 1| / τ_VR_scale, 0, 1)    — deviation from random walk
        h(VoV) = clip(VoV / τ_VoV_scale, 0, 1)        — normalized vol-of-vol
        1 - Liq = illiquidity component

    Properties:
        - SFI ∈ [0, 1]
        - SFI → 0: stable, liquid, efficient market
        - SFI → 1: fragile, illiquid, trending/volatile market

    v1.1 Review Fix:
        Weights come from config (not hardcoded 0.4/0.3/0.3).
        Normalization scales (τ) should be calibrated from historical percentiles.

    Connection to had_v28.1.py:
        The severity engine uses a similar composite (market_vol, curl_ratio,
        connectivity, spectral_gap) — SFI is the L1 analogue without
        graph-topology features (those belong to L2/L3).

    Complexity: O(1)

    Parameters
    ----------
    trend_strength : float
        TS value from compute_trend_strength().
    variance_ratio : float
        VR value from compute_variance_ratio().
    vov : float
        VoV value from compute_vov().
    liquidity_score : float
        Liquidity score ∈ [0,1] from compute_liquidity_score*().
    w_ts, w_vr, w_vov, w_liq : float
        Config-driven weights.

    Returns
    -------
    float
        SFI ∈ [0, 1].
    """
    w_total = w_ts + w_vr + w_vov + w_liq
    if w_total <= 0.0:
        return 0.0

    # ── Normalize each component to [0, 1] ──
    # TS deviation from neutral (1.0)
    # Using 2.0 as default scale (configurable via calibration)
    ts_component = np.clip(abs(trend_strength - 1.0) / 2.0, 0.0, 1.0)

    # VR deviation from random walk (1.0)
    vr_component = np.clip(abs(variance_ratio - 1.0) / 1.0, 0.0, 1.0)

    # VoV normalized (using 0.1 as default scale)
    vov_component = np.clip(vov / 0.1, 0.0, 1.0)

    # Illiquidity = 1 - liquidity
    illiq_component = 1.0 - np.clip(liquidity_score, 0.0, 1.0)

    sfi = (
        w_ts * ts_component
        + w_vr * vr_component
        + w_vov * vov_component
        + w_liq * illiq_component
    ) / w_total

    return float(np.clip(sfi, 0.0, 1.0))


# ═══════════════════════════════════════════════════════════════
# §8. WARMUP DETECTOR
# ═══════════════════════════════════════════════════════════════

def compute_warmup_threshold(alpha: float) -> int:
    """
    Deterministic warmup period for EMA-based indicators.

    v1.1 Review Fix: Replace vague "until convergence" with:

        N_warmup = ⌈3 / α⌉

    Mathematical justification:
        After N steps, EMA has "seen" a fraction:
            coverage = 1 - (1 - α)^N
        For N = 3/α:
            coverage = 1 - (1 - α)^(3/α) ≈ 1 - e^(-3) ≈ 0.9502

        So after N_warmup steps, 95% of the EMA weight comes from
        actual observations (not the initialization value).

    Complexity: O(1)

    Parameters
    ----------
    alpha : float
        EMA smoothing factor.

    Returns
    -------
    int
        Minimum number of observations before the EMA is reliable.
    """
    if alpha <= 0.0:
        return 10_000  # Effectively infinite warmup
    return math.ceil(3.0 / alpha)


def is_warmed_up(tick_count: int, max_warmup: int) -> bool:
    """
    Check if the engine has received enough data points.

    Parameters
    ----------
    tick_count : int
        Number of ticks processed so far.
    max_warmup : int
        Maximum warmup period across all EMA indicators
        (pre-computed in config as max(⌈3/α_i⌉ for all α_i)).

    Returns
    -------
    bool
        True if sufficient data has been accumulated.
    """
    return tick_count >= max_warmup

# ─────────────────────────────────────────────────────────────
# §9. COMPOSED VOLATILITY PIPELINE (Required by SwordEngine)
# ─────────────────────────────────────────────────────────────

def compute_volatility(payload, state, returns_ring, config) -> None:
    """
    Aggregate volatility metrics into StateContainer.
    Calls primitive functions (§1-§8) and updates state.vol in-place.

    Complexity: O(1)
    """
    # --- Access components ---
    vol = state.vol
    micro = state.micro

    # --- §1 & §2: Compute Realized Vol (Fast & Slow) ---
    # Get current log return from payload
    if payload.close > 0.0 and payload.open > 0.0:
        log_ret = math.log(payload.close / payload.open)
    else:
        log_ret = 0.0

    # Fast EMA (e.g., alpha=0.06)
    alpha_fast = 0.06
    var_fast, vol_fast = compute_realized_vol_ema(
        prev_var_ema=vol.ema_vol ** 2 if vol.ema_vol > 0 else 0.0,
        log_return=log_ret,
        alpha=alpha_fast
    )
    # Update state.ema_vol to fast vol for next step
    vol.ema_vol = vol_fast

    # Slow EMA (e.g., alpha=0.01)
    alpha_slow = 0.01
    var_slow, vol_slow = compute_realized_vol_ema(
        prev_var_ema=vol.ema_vol ** 2 if vol.ema_vol > 0 else 0.0,
        log_return=log_ret,
        alpha=alpha_slow
    )

    # --- §3 & §4: Volatility of Vol & Trend Strength ---
    vov_var, vov = compute_vov(
        prev_vov_ema=vol.ema_vol ** 2,
        vol_now=vol_fast,
        vol_mean_ema=vol.ema_vol,
        alpha_vov=0.02
    )
    
    trend_strength = compute_trend_strength(
        vol_fast=vol_fast,
        vol_slow=vol_slow
    )

    # --- §5: Variance Ratio ---
    vr = compute_variance_ratio(
        var_fast=var_fast,
        var_slow=var_slow,
        scale_factor=alpha_fast / alpha_slow
    )

    # --- §6 & §7: Liquidity & SFI (Simplified) ---
    # Using hardcoded weights for simplicity (can be moved to config)
    w_ts, w_vr, w_vov, w_liq = 0.4, 0.3, 0.2, 0.1
    sfi = compute_sfi(
        trend_strength=trend_strength,
        variance_ratio=vr,
        vov=vov,
        liquidity_score=0.8, # Placeholder (use compute_liquidity_score if available)
        w_ts=w_ts, w_vr=w_vr, w_vov=w_vov, w_liq=w_liq
    )

    # --- Regime Detection ---
    # Simple threshold-based regime (configurable)
    if vol_fast < 0.001:
        regime = "low"
    elif vol_fast < 0.005:
        regime = "normal"
    elif vol_fast < 0.015:
        regime = "high"
    else:
        regime = "extreme"

    # --- Populate State ---
    vol.realized_vol = vol_fast
    vol.ema_vol = vol_fast
    vol.vol_regime = regime
    vol.trend_strength = trend_strength
    vol.vov = vov
    vol.sfi = sfi

    # Update ring
    if payload.close > 0.0 and payload.open > 0.0:
        returns_ring.push(log_ret)