"""
SAM/engines/l1_sword/compute/microstructure.py

Pure compute functions for market microstructure metrics.
Every function is O(1), stateless, and operates on the StateContainer's
numpy array via explicit index reads/writes.

Mathematical References:
    - EMV: Arms, R.W. (1971). "Volume Cycles in the Stock Market"
    - OBI: Cont, R., Kukanov, A., Stoikov, S. (2014). "The Price Impact of Order Book Events"
    - Microprice: Gatheral, J., Oomen, R. (2010). "Zero-Intelligence Realized Variance Estimation"
    - Spread normalization: standard BPS convention

Author: SAM Architecture Team
Version: 2.0.0 (L1 Market Physics Engine)
"""

import numpy as np
from typing import Tuple

# ─────────────────────────────────────────────────────────────
# Type alias for the state array (float64 vector ∈ ℝ^64)
# ─────────────────────────────────────────────────────────────
StateArray = np.ndarray  # shape=(64,), dtype=float64


# ═══════════════════════════════════════════════════════════════
# §1. SPREAD METRICS
# ═══════════════════════════════════════════════════════════════

def compute_spread(
    best_bid: float,
    best_ask: float,
) -> Tuple[float, float, float]:
    """
    Compute raw spread, mid-price, and normalized spread in basis points.

    Confirmed from SAM/models/events.py (existing contract):
        spread     = ask - bid
        mid_price  = 0.5 * (ask + bid)
        spread_bps = (spread / mid_price) * 10_000

    Mathematical guarantee:
        - If bid ≤ 0 or ask ≤ bid → returns (NaN, NaN, NaN)
          (defensive; upstream should never send crossed books)

    Complexity: O(1)

    Parameters
    ----------
    best_bid : float
        Best bid price from order book.
    best_ask : float
        Best ask price from order book.

    Returns
    -------
    Tuple[float, float, float]
        (spread, mid_price, spread_bps)
    """
    if best_bid <= 0.0 or best_ask <= best_bid:
        return (np.nan, np.nan, np.nan)

    spread: float = best_ask - best_bid
    mid_price: float = 0.5 * (best_ask + best_bid)
    spread_bps: float = (spread / mid_price) * 1e4

    return (spread, mid_price, spread_bps)


def compute_microprice(
    best_bid: float,
    best_ask: float,
    bid_size: float,
    ask_size: float,
) -> float:
    """
    Volume-weighted mid-price (microprice).

    Formula (Gatheral & Oomen, 2010):
        μ_price = (V_ask · P_bid + V_bid · P_ask) / (V_bid + V_ask)

    Intuition: If ask_size >> bid_size, there's more supply → price
    is weighted toward bid. Vice versa.

    Edge cases:
        - If both sizes are zero → fallback to simple mid-price.

    Complexity: O(1)

    Parameters
    ----------
    best_bid, best_ask : float
        Best bid/ask prices.
    bid_size, ask_size : float
        Volume at best bid/ask levels.

    Returns
    -------
    float
        Microprice estimate.
    """
    total_size = bid_size + ask_size
    if total_size <= 0.0:
        # Fallback: simple mid
        return 0.5 * (best_bid + best_ask) if best_ask > best_bid else np.nan

    return (ask_size * best_bid + bid_size * best_ask) / total_size


# ═══════════════════════════════════════════════════════════════
# §2. ORDER BOOK IMBALANCE (OBI)
# ═══════════════════════════════════════════════════════════════

def compute_obi(
    bid_size: float,
    ask_size: float,
) -> float:
    """
    Order Book Imbalance at Level 1 (top-of-book).

    Formula (Cont, Kukanov & Stoikov, 2014):

        OBI = (V_bid - V_ask) / (V_bid + V_ask)

    Properties:
        - OBI ∈ [-1, +1]
        - OBI > 0 → bid pressure (bullish)
        - OBI < 0 → ask pressure (bearish)
        - OBI = 0 → balanced book

    Dimensional analysis:
        - Numerator: Volume (shares)
        - Denominator: Volume (shares)
        - Result: dimensionless ratio ✓

    Complexity: O(1)

    Parameters
    ----------
    bid_size : float
        Aggregate volume at best bid.
    ask_size : float
        Aggregate volume at best ask.

    Returns
    -------
    float
        Order book imbalance ∈ [-1, +1]. Returns 0.0 if both sizes are 0.
    """
    total = bid_size + ask_size
    if total <= 0.0:
        return 0.0
    return (bid_size - ask_size) / total


def compute_multi_level_obi(
    bid_sizes: np.ndarray,
    ask_sizes: np.ndarray,
    depth_weights: np.ndarray,
) -> float:
    """
    Depth-weighted Order Book Imbalance across multiple price levels.

    Formula:
        Let w_k be the weight for level k (k=0 is top-of-book).

        OBI_ML = Σ_k w_k · (V_bid,k - V_ask,k) / Σ_k w_k · (V_bid,k + V_ask,k)

    This captures not just L1 pressure but the full depth profile.

    Default weight scheme (exponential decay):
        w_k = exp(-λ · k),  λ typically from config

    Complexity: O(L) where L = number of levels (typically 5-10, so effectively O(1))

    Parameters
    ----------
    bid_sizes : np.ndarray
        Volume at each bid level, shape (L,).
    ask_sizes : np.ndarray
        Volume at each ask level, shape (L,).
    depth_weights : np.ndarray
        Weight for each level, shape (L,). Should be pre-normalized or
        normalization happens here.

    Returns
    -------
    float
        Multi-level OBI ∈ [-1, +1].
    """
    weighted_diff = np.dot(depth_weights, bid_sizes - ask_sizes)
    weighted_sum = np.dot(depth_weights, bid_sizes + ask_sizes)

    if weighted_sum <= 0.0:
        return 0.0

    return float(np.clip(weighted_diff / weighted_sum, -1.0, 1.0))


# ═══════════════════════════════════════════════════════════════
# §3. EASE OF MOVEMENT (EMV)
# ═══════════════════════════════════════════════════════════════

def compute_emv(
    high: float,
    low: float,
    prev_high: float,
    prev_low: float,
    volume: float,
    adv_ema: float,
) -> float:
    """
    Ease of Movement (Arms, 1971) — normalized variant.

    Original EMV (for candle-based data):

        distance_moved = ((H + L)/2) - ((H_prev + L_prev)/2)
        box_ratio      = (V / ADV_ema) / (H - L)
        EMV            = distance_moved / box_ratio

    Simplified (algebraically equivalent):

        mid_move  = 0.5·(H + L) - 0.5·(H_prev + L_prev)
        range_now = H - L
        vol_ratio = V / ADV_ema

        EMV = mid_move · range_now / vol_ratio
            = mid_move · range_now · ADV_ema / V

    Dimensional analysis (critical fix from v1.1 review):
        - mid_move: price units (USD)
        - range_now: price units (USD)
        - ADV_ema: volume units (shares)
        - V: volume units (shares)
        - EMV = USD · USD · (shares / shares) = USD²
        ✓ Consistent (and further normalized by spread_bps in SFI)

    Normalization note:
        We normalize by ADV_ema (EMA of volume) instead of raw ADV to get
        a smoother denominator. When ADV_ema → 0, the market is illiquid
        and EMV → ∞, which we cap.

    Edge cases:
        - volume ≤ 0 → return 0.0 (no movement possible without volume)
        - range_now ≤ 0 → return 0.0 (no price range in tick)
        - adv_ema ≤ 0 → return 0.0 (insufficient history)

    Complexity: O(1)

    Parameters
    ----------
    high : float
        Current period high price.
    low : float
        Current period low price.
    prev_high : float
        Previous period high price.
    prev_low : float
        Previous period low price.
    volume : float
        Current period volume.
    adv_ema : float
        Exponential moving average of daily volume (ADV_ema).

    Returns
    -------
    float
        EMV value (positive = easy upward movement, negative = easy downward).
    """
    if volume <= 0.0 or adv_ema <= 0.0:
        return 0.0

    range_now = high - low
    if range_now <= 0.0:
        return 0.0

    mid_move = 0.5 * (high + low) - 0.5 * (prev_high + prev_low)
    vol_ratio = volume / adv_ema

    # Protect against extremely low volume ratio (< 1e-8)
    if vol_ratio < 1e-8:
        return 0.0

    return mid_move * range_now / vol_ratio


def compute_emv_from_ticks(
    mid_price: float,
    prev_mid_price: float,
    tick_high: float,
    tick_low: float,
    tick_volume: float,
    adv_ema: float,
) -> float:
    """
    EMV variant for tick/sub-second data where we don't have traditional
    OHLC candles but reconstruct from tick buffers.

    For tick-based sampling (Δt = 500ms windows):
        - mid_move = mid_price_now - mid_price_prev
        - range = tick_high - tick_low within the sampling window
        - volume = accumulated volume in the window

    Formula:
        EMV_tick = mid_move · range · ADV_ema / volume

    This is mathematically identical to compute_emv() but uses
    pre-computed mid-prices instead of raw H/L pairs.

    Complexity: O(1)

    Parameters
    ----------
    mid_price : float
        Current window mid price.
    prev_mid_price : float
        Previous window mid price.
    tick_high : float
        Highest trade/quote price in current window.
    tick_low : float
        Lowest trade/quote price in current window.
    tick_volume : float
        Total volume in current window.
    adv_ema : float
        EMA of average volume per window.

    Returns
    -------
    float
        EMV value for the tick window.
    """
    if tick_volume <= 0.0 or adv_ema <= 0.0:
        return 0.0

    tick_range = tick_high - tick_low
    if tick_range <= 0.0:
        return 0.0

    mid_move = mid_price - prev_mid_price
    vol_ratio = tick_volume / adv_ema

    if vol_ratio < 1e-8:
        return 0.0

    return mid_move * tick_range / vol_ratio


# ═══════════════════════════════════════════════════════════════
# §4. TRADE FLOW METRICS
# ═══════════════════════════════════════════════════════════════

def compute_net_trade_flow(
    buy_volume: float,
    sell_volume: float,
) -> float:
    """
    Net trade flow normalized to [-1, +1].

    Formula:
        NTF = (V_buy - V_sell) / (V_buy + V_sell)

    This is the trade-side analogue of OBI. While OBI measures
    passive liquidity pressure, NTF measures aggressive execution pressure.

    Complexity: O(1)

    Parameters
    ----------
    buy_volume : float
        Aggressive buy volume (taker buys) in the window.
    sell_volume : float
        Aggressive sell volume (taker sells) in the window.

    Returns
    -------
    float
        Net trade flow ∈ [-1, +1]. Returns 0.0 if no trades.
    """
    total = buy_volume + sell_volume
    if total <= 0.0:
        return 0.0
    return (buy_volume - sell_volume) / total


def compute_trade_intensity(
    trade_count: int,
    window_seconds: float,
    ema_intensity: float,
) -> float:
    """
    Normalized trade arrival intensity.

    Formula:
        λ_raw = trade_count / window_seconds     (trades per second)
        intensity = λ_raw / ema_intensity         (ratio to moving average)

    Intuition:
        - intensity > 1 → abnormally high activity
        - intensity < 1 → quiet period
        - intensity ≈ 1 → normal

    This is used as a scaling factor for urgency in the SFI computation.

    Complexity: O(1)

    Parameters
    ----------
    trade_count : int
        Number of trades in the sampling window.
    window_seconds : float
        Duration of the sampling window in seconds.
    ema_intensity : float
        EMA of historical trade intensity (trades/sec).

    Returns
    -------
    float
        Normalized intensity ratio. Returns 1.0 if ema is zero.
    """
    if window_seconds <= 0.0:
        return 1.0

    lambda_raw = trade_count / window_seconds

    if ema_intensity <= 0.0:
        return 1.0

    return lambda_raw / ema_intensity


# ═══════════════════════════════════════════════════════════════
# §5. LIQUIDITY SCORE
# ═══════════════════════════════════════════════════════════════

def compute_liquidity_score(
    spread_bps: float,
    obi: float,
    emv: float,
    adv_ema: float,
    spread_ref_bps: float,
) -> float:
    """
    Composite Liquidity Score combining spread tightness, book balance,
    and ease of movement.

    Formula (v1.2 — dimensionally corrected):

        spread_component  = 1 - clip(spread_bps / spread_ref_bps, 0, 1)
        balance_component = 1 - |OBI|
        emv_component     = clip(|EMV| / ADV_ema, 0, 1)  [normalized]

        Liquidity = (spread_component + balance_component + emv_component) / 3

    Properties:
        - Liquidity ∈ [0, 1]
        - High liquidity = tight spread + balanced book + easy movement
        - All components are dimensionless ✓

    Dimensional Analysis (v1.1 review fix applied):
        - spread_bps / spread_ref_bps: bps/bps = dimensionless ✓
        - |OBI|: dimensionless ✓
        - |EMV| / ADV_ema: USD²/shares → requires ADV to be in same
          units as EMV numerator. Actually EMV already has ADV_ema in its
          formula, so |EMV|/ADV_ema is further normalization. We use
          an empirical reference scale from config.

    Note: Weights are NOT hardcoded. They come from config (w_spread,
    w_balance, w_emv). The equal-weight version here is the default.
    For config-driven weights, use compute_liquidity_score_weighted().

    Complexity: O(1)

    Parameters
    ----------
    spread_bps : float
        Current spread in basis points.
    obi : float
        Order book imbalance ∈ [-1, +1].
    emv : float
        Ease of movement value.
    adv_ema : float
        EMA of average volume.
    spread_ref_bps : float
        Reference spread for normalization (e.g., median spread from config).

    Returns
    -------
    float
        Liquidity score ∈ [0, 1].
    """
    if spread_ref_bps <= 0.0:
        spread_component = 0.0
    else:
        spread_component = 1.0 - np.clip(spread_bps / spread_ref_bps, 0.0, 1.0)

    balance_component = 1.0 - abs(obi)

    # EMV normalization: use adv_ema as scale reference
    if adv_ema > 0.0:
        emv_component = np.clip(abs(emv) / adv_ema, 0.0, 1.0)
    else:
        emv_component = 0.0

    return float((spread_component + balance_component + emv_component) / 3.0)


def compute_liquidity_score_weighted(
    spread_bps: float,
    obi: float,
    emv: float,
    adv_ema: float,
    spread_ref_bps: float,
    w_spread: float,
    w_balance: float,
    w_emv: float,
) -> float:
    """
    Weighted Liquidity Score — config-driven weights (v1.1 review: no hardcoded weights).

    Formula:
        L = w_spread · spread_component + w_balance · balance_component + w_emv · emv_component

    Where weights are normalized: w_total = w_spread + w_balance + w_emv
    and L = sum(w_i · component_i) / w_total

    This addresses the v1.1 review criticism about hardcoded 0.4/0.3/0.3 weights.

    Complexity: O(1)

    Parameters
    ----------
    spread_bps, obi, emv, adv_ema, spread_ref_bps :
        Same as compute_liquidity_score.
    w_spread, w_balance, w_emv : float
        Config-driven weights for each component.

    Returns
    -------
    float
        Weighted liquidity score ∈ [0, 1].
    """
    w_total = w_spread + w_balance + w_emv
    if w_total <= 0.0:
        return 0.0

    if spread_ref_bps <= 0.0:
        spread_component = 0.0
    else:
        spread_component = 1.0 - np.clip(spread_bps / spread_ref_bps, 0.0, 1.0)

    balance_component = 1.0 - abs(obi)

    if adv_ema > 0.0:
        emv_component = np.clip(abs(emv) / adv_ema, 0.0, 1.0)
    else:
        emv_component = 0.0

    score = (
        w_spread * spread_component
        + w_balance * balance_component
        + w_emv * emv_component
    ) / w_total

    return float(np.clip(score, 0.0, 1.0))


# ═══════════════════════════════════════════════════════════════
# §6. EMA UPDATE (Pure Function Variant)
# ═══════════════════════════════════════════════════════════════

def ema_update(
    prev_ema: float,
    new_value: float,
    alpha: float,
) -> float:
    """
    Single-step Exponential Moving Average update.

    Formula:
        EMA_t = α · x_t + (1 - α) · EMA_{t-1}

    Confirmed from had_v28.1.py (lines 897-914) where:
        smoothed = smoothing_factor * prev + (1 - smoothing_factor) * raw
    Note: their convention uses (1-α) for the new value weight.
    We use the standard convention where α is the new-value weight.

    Properties:
        - Effective window ≈ 2/α - 1
        - Half-life = ln(2) / ln(1/(1-α)) ≈ ln(2)/α for small α

    Warmup rule (v1.1 review):
        N_warmup = ⌈3/α⌉

    Complexity: O(1)

    Parameters
    ----------
    prev_ema : float
        Previous EMA value (EMA_{t-1}).
    new_value : float
        New observation (x_t).
    alpha : float
        Smoothing factor ∈ (0, 1].

    Returns
    -------
    float
        Updated EMA value.
    """
    return alpha * new_value + (1.0 - alpha) * prev_ema

# ─────────────────────────────────────────────────────────────
# §7. COMPOSED MICROSTRUCTURE PIPELINE (Required by SwordEngine)
# ─────────────────────────────────────────────────────────────

def compute_microstructure(payload, state) -> None:
    """
    Aggregate microstructure metrics into StateContainer.
    Calls primitive functions (§1-§6) and updates state.micro in-place.

    Complexity: O(1)
    """
    # --- Access components ---
    book = state.book
    micro = state.micro

    # --- §1. Spread & Microprice ---
    spread, mid_price, spread_bps = compute_spread(
        book.best_bid_price,
        book.best_ask_price,
    )

    # Microprice (size-weighted)
    microprice = compute_microprice(
        book.best_bid_price,
        book.best_ask_price,
        book.best_bid_qty,
        book.best_ask_qty,
    )

    # --- §2. Imbalance (OBI) ---
    obi = compute_obi(book.best_bid_qty, book.best_ask_qty)

    # --- §3. Trade Flow ---
    net_flow = compute_net_trade_flow(
        payload.buy_volume,
        payload.sell_volume,
    )

    # --- §4. VWAP & Net Flow ---
    vwap = getattr(payload, 'vwap', None)
    if vwap is None or vwap <= 0.0:
        vwap = mid_price

    # --- Populate State ---
    micro.microprice = microprice
    micro.vwap = vwap
    micro.net_flow = net_flow * (book.best_bid_qty + book.best_ask_qty) if (book.best_bid_qty + book.best_ask_qty) > 0 else 0.0
    micro.net_flow_normalized = net_flow
    
    # ✅ FIX: Extract depth_imbalance first, then use it
    depth_imbalance = state.book.depth_imbalance
    micro.ofi = obi * (1.0 + depth_imbalance) if abs(depth_imbalance) < 1.0 else obi
    
    micro.kyle_lambda = 0.0  # Placeholder (can be computed if needed)
    micro.buy_volume = payload.buy_volume
    micro.sell_volume = payload.sell_volume
    micro.trade_count = payload.trade_count
    micro.spread_bps = spread_bps
    micro.mid_price = mid_price

    # Mark state as valid
    state.is_valid = (
        micro.microprice > 0.0 and 
        abs(micro.net_flow_normalized) > 0.01 and
        payload.trade_count > 10
    )
# ── §8. PHASE MANAGEMENT
    # ══════════════════════════════════════════════════════

    def _enter_desync(self) -> None:
        """
        Rule #1: Transition to DESYNC phase.
        Invalidate all state, schedule cooldown.
        """
        self._phase = _EnginePhase.DESYNC
        self._state.invalidate()
        self._buffer.reset()
        self._warmup_trade_count = 0
        self._warmup_book_count = 0
        self._desync_until = 0.0 + self._config.desync_cooldown_sec

    def _enter_warmup(self) -> None:
        """
        Reset warmup counters and enter WARMUP phase.
        State container is NOT fully reset — we keep book state
        for continuity, but mark state as invalid.
        Returns ring IS reset to avoid stale pre-DESYNC data.
        """
        self._phase = _EnginePhase.WARMUP
        self._state.invalidate()
        self._warmup_trade_count = 0
        self._warmup_book_count = 0
        self._returns_ring.reset()

    def _check_warmup_complete(self) -> None:
        """Transition WARMUP → ACTIVE when enough data is collected."""
        if self._phase is not _EnginePhase.WARMUP:
            return

        if (
            self._warmup_trade_count >= self._config.warmup_ticks
            and self._warmup_book_count >= self._config.warmup_books
        ):
            self._phase = _EnginePhase.ACTIVE
            self._state.is_valid = True
            logger.info(
                "[%s] ✓ WARMUP complete → ACTIVE | trades=%d books=%d",
                self.name, self._warmup_trade_count, self._warmup_book_count,
            )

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