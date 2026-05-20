from __future__ import annotations

import asyncio
import logging
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from math import sqrt
from typing import Any

import numpy as np
from scipy.cluster.hierarchy import linkage, leaves_list
from scipy.spatial.distance import squareform

from core.base_engine import BaseEngine
from core.event_bus import EventBus
from engines.l3_shogun.events import PortfolioStateEvent, RiskGateEvent
from models.events import BaseEvent, DecisionEvent, EventType, ExecutionIntentEvent
from core.state_manager import StateManager
from core.state_schema import ShogunSnapshot

try:
    from monitoring.runtime import runtime as monitoring_runtime
except Exception:
    monitoring_runtime = None

logger = logging.getLogger("sam.l3_shogun")


@dataclass(slots=True)
class _SignalState:
    symbol: str
    timestamp: datetime
    strength: float
    confidence: float
    regime: str
    reference_price: float
    direction: str


class OnlineCovarianceEstimator:
    """EWMA online covariance estimator with graceful handling of sparse symbol data."""

    def __init__(self, decay: float = 0.94, max_history: int = 512) -> None:
        self.decay = decay
        self.max_history = max_history
        self._returns: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=max_history))

    def update(self, symbol: str, ret: float) -> None:
        self._returns[symbol].append(float(ret))

    def symbols(self) -> list[str]:
        return [s for s, r in self._returns.items() if len(r) >= 2]

    def covariance(self, symbols: list[str]) -> np.ndarray:
        n = len(symbols)
        if n == 0:
            return np.zeros((0, 0), dtype=np.float64)
        if n == 1:
            var = self._ewma_var(np.array(self._returns[symbols[0]], dtype=np.float64))
            return np.array([[var]], dtype=np.float64)

        min_len = min(len(self._returns[s]) for s in symbols)
        if min_len < 2:
            return np.eye(n, dtype=np.float64) * 1e-6

        mat = np.vstack([
            np.array(self._returns[s], dtype=np.float64)[-min_len:] for s in symbols
        ])

        weights = np.array([(1.0 - self.decay) * (self.decay ** k) for k in range(min_len - 1, -1, -1)], dtype=np.float64)
        weights /= max(weights.sum(), 1e-12)

        means = (mat * weights).sum(axis=1, keepdims=True)
        centered = mat - means
        cov = centered @ np.diag(weights) @ centered.T

        cov = np.nan_to_num(cov, nan=0.0, posinf=0.0, neginf=0.0)
        cov += np.eye(n, dtype=np.float64) * 1e-8
        return cov

    def volatilities(self, symbols: list[str]) -> dict[str, float]:
        cov = self.covariance(symbols)
        vols = np.sqrt(np.clip(np.diag(cov), 1e-12, None))
        return {symbol: float(vol) for symbol, vol in zip(symbols, vols)}

    def realized_portfolio_vol(self, weights: dict[str, float]) -> float:
        symbols = [s for s in weights if s in self._returns and len(self._returns[s]) >= 2]
        if not symbols:
            return 0.0
        cov = self.covariance(symbols)
        w = np.array([weights[s] for s in symbols], dtype=np.float64)
        variance = float(w.T @ cov @ w)
        return sqrt(max(variance, 0.0))

    def _ewma_var(self, x: np.ndarray) -> float:
        if x.size < 2:
            return 1e-6
        mean = x[0]
        var = 0.0
        for value in x[1:]:
            delta = value - mean
            mean = self.decay * mean + (1.0 - self.decay) * value
            var = self.decay * var + (1.0 - self.decay) * (delta * delta)
        return float(max(var, 1e-8))


class HRPAllocator:
    """Hierarchical Risk Parity allocator with quasi-diagonalization."""

    def allocate(self, covariance: np.ndarray, symbols: list[str]) -> dict[str, float]:
        n = len(symbols)
        if n == 0:
            return {}
        if n == 1:
            return {symbols[0]: 1.0}

        corr = self._correlation_from_cov(covariance)
        dist = np.sqrt(np.clip(0.5 * (1.0 - corr), 0.0, 1.0))

        condensed = squareform(dist, checks=False)
        link = linkage(condensed, method="single")
        order = leaves_list(link).tolist()
        ordered = [symbols[i] for i in order]

        weights = pdict = {symbol: 1.0 for symbol in ordered}
        clusters: list[list[str]] = [ordered]

        while clusters:
            cluster = clusters.pop(0)
            if len(cluster) <= 1:
                continue
            split = len(cluster) // 2
            left = cluster[:split]
            right = cluster[split:]

            var_left = self._cluster_variance(covariance, symbols, left)
            var_right = self._cluster_variance(covariance, symbols, right)
            alpha = 1.0 - var_left / max(var_left + var_right, 1e-12)

            for s in left:
                weights[s] *= alpha
            for s in right:
                weights[s] *= (1.0 - alpha)

            clusters.append(left)
            clusters.append(right)

        total = sum(weights.values())
        if total <= 0.0:
            return {s: 0.0 for s in symbols}
        return {s: weights[s] / total for s in symbols}

    def _correlation_from_cov(self, covariance: np.ndarray) -> np.ndarray:
        d = np.sqrt(np.clip(np.diag(covariance), 1e-12, None))
        outer = np.outer(d, d)
        corr = covariance / np.where(outer == 0.0, 1.0, outer)
        corr = np.nan_to_num(corr, nan=0.0, posinf=0.0, neginf=0.0)
        np.fill_diagonal(corr, 1.0)
        return np.clip(corr, -1.0, 1.0)

    def _cluster_variance(self, covariance: np.ndarray, symbols: list[str], cluster: list[str]) -> float:
        idx = [symbols.index(s) for s in cluster]
        sub_cov = covariance[np.ix_(idx, idx)]
        inv_diag = 1.0 / np.clip(np.diag(sub_cov), 1e-8, None)
        w = inv_diag / max(inv_diag.sum(), 1e-12)
        return float(w.T @ sub_cov @ w)


class LeverageController:
    """Target volatility leverage scaler with smooth adjustment and caps."""

    def __init__(self, target_vol: float = 0.15, max_leverage: float = 2.0, min_leverage: float = 0.0, smoothing: float = 0.2) -> None:
        self.target_vol = target_vol
        self.max_leverage = max_leverage
        self.min_leverage = min_leverage
        self.smoothing = smoothing
        self._current_leverage = 1.0

    def scale(self, weights: dict[str, float], realized_vol: float) -> tuple[dict[str, float], float]:
        if realized_vol <= 1e-8:
            desired = self.max_leverage
        else:
            desired = self.target_vol / realized_vol

        desired = max(self.min_leverage, min(self.max_leverage, desired))
        smooth = self._current_leverage + self.smoothing * (desired - self._current_leverage)
        smooth = max(self.min_leverage, min(self.max_leverage, smooth))
        self._current_leverage = smooth

        scaled = {s: w * smooth for s, w in weights.items()}
        return scaled, smooth


class RiskGate:
    """Multi-factor risk gate for portfolio concentration and drawdown safety."""

    def __init__(self, concentration_limit: float = 0.30, drawdown_halt: float = 0.15) -> None:
        self.concentration_limit = concentration_limit
        self.drawdown_halt = drawdown_halt

    def evaluate(
        self,
        *,
        regime: str,
        drawdown: float,
        weights: dict[str, float],
        signal_threshold: float,
        signals: dict[str, _SignalState],
    ) -> tuple[bool, str]:
        if regime.upper() == "CRISIS":
            return False, "crisis_regime"

        if drawdown > self.drawdown_halt:
            return False, "drawdown_circuit_breaker"

        for symbol, weight in weights.items():
            if abs(weight) > self.concentration_limit:
                return False, f"concentration_limit:{symbol}"

        if all(abs(sig.strength) < signal_threshold for sig in signals.values()):
            return False, "signal_strength_gate"

        return True, "pass"


class ShogunEngine(BaseEngine):
    """Institution-grade multi-asset allocator for L3 SHOGUN."""

    def __init__(self, event_bus: EventBus, config: dict[str, Any] | None = None, state_manager: StateManager | None = None) -> None:
        super().__init__(event_bus=event_bus, name="L3-SHOGUN")
        cfg = config or {}
        self._state_manager = state_manager

        self.target_portfolio_vol = float(cfg.get("target_portfolio_vol", 0.15))
        self.max_asset_weight = float(cfg.get("max_asset_weight", 0.35))
        self.min_asset_weight = float(cfg.get("min_asset_weight", 0.02))
        self.kelly_fraction = float(cfg.get("kelly_fraction", 0.5))
        self.correlation_limit = float(cfg.get("correlation_limit", 0.80))
        self.rebalance_threshold = float(cfg.get("rebalance_threshold", 0.08))
        self.max_leverage = float(cfg.get("max_leverage", 2.0))
        self.min_leverage = float(cfg.get("min_leverage", 0.0))
        self.drawdown_halt = float(cfg.get("drawdown_halt", 0.15))
        self.ewma_decay = float(cfg.get("ewma_decay", 0.94))

        self.signal_threshold_by_regime: dict[str, float] = {
            "TRENDING": float(cfg.get("min_signal_trending", 0.15)),
            "RANGING": float(cfg.get("min_signal_ranging", 0.20)),
            "VOLATILE": float(cfg.get("min_signal_volatile", 0.25)),
            "CRISIS": float(cfg.get("min_signal_crisis", 1.0)),
        }

        self._signals: dict[str, _SignalState] = {}
        self._prices: dict[str, float] = {}
        self._peak_equity = 1.0
        self._equity = 1.0
        self._weights: dict[str, float] = {}

        self._cov = OnlineCovarianceEstimator(decay=self.ewma_decay)
        self._hrp = HRPAllocator()
        self._leverage = LeverageController(
            target_vol=self.target_portfolio_vol,
            max_leverage=self.max_leverage,
            min_leverage=self.min_leverage,
        )
        self._risk_gate = RiskGate(
            concentration_limit=self.max_asset_weight,
            drawdown_halt=self.drawdown_halt,
        )

        self._strategy_scores: dict[str, float] = defaultdict(lambda: 1.0)

    async def _initialize(self) -> None:
        self.event_bus.subscribe(EventType.DECISION, self._on_decision)
        await self.restore_state()
        logger.info("[%s] phase-E allocator online", self.name)

    async def _run(self) -> None:
        while self._is_running:
            await asyncio.sleep(0.1)

    async def _shutdown(self) -> None:
        logger.info("[%s] shutdown", self.name)

    async def _on_decision(self, event: BaseEvent) -> None:
        if not isinstance(event, DecisionEvent):
            return

        self._ingest_decision(event)
        symbols = list(self._signals)
        if not symbols:
            return

        covariance = self._cov.covariance(symbols)
        raw_weights = self._hrp.allocate(covariance, symbols)
        blended_weights = self._blend_with_strategy_scores(raw_weights)

        regime = self._dominant_regime()
        overlay_mult = self._regime_multiplier(regime)
        overlayed = {s: w * overlay_mult for s, w in blended_weights.items()}

        normalized = self._normalize(overlayed)
        kelly_scaled = self._apply_fractional_kelly(normalized)

        realized_vol = self._cov.realized_portfolio_vol(kelly_scaled)
        leveraged_weights, leverage = self._leverage.scale(kelly_scaled, realized_vol)

        threshold = self.signal_threshold_by_regime.get(regime, 0.2)
        drawdown = self._drawdown()
        allowed, reason = self._risk_gate.evaluate(
            regime=regime,
            drawdown=drawdown,
            weights=leveraged_weights,
            signal_threshold=threshold,
            signals=self._signals,
        )

        if not allowed:
            await self._emit_risk_gate_event(event.timestamp, reason, list(leveraged_weights))
            if monitoring_runtime is not None:
                try:
                    await monitoring_runtime.metrics.inc("risk_gate_triggers")
                    await monitoring_runtime.journal.log_event("risk_gate", event.timestamp, event.symbol, {"reason": reason})
                except Exception:
                    pass
            if reason in {"crisis_regime", "drawdown_circuit_breaker"}:
                leveraged_weights = {s: 0.0 for s in leveraged_weights}
            else:
                return

        if self._needs_rebalance(self._weights, leveraged_weights):
            await self._emit_portfolio_state(event.timestamp, leveraged_weights, leverage, realized_vol)
            await self._emit_execution_intents(event.timestamp, leveraged_weights, regime, leverage)
            self._weights = leveraged_weights
            if monitoring_runtime is not None:
                try:
                    await monitoring_runtime.metrics.gauge("portfolio_exposure", float(sum(abs(v) for v in leveraged_weights.values())))
                    await monitoring_runtime.metrics.gauge("drawdown", float(drawdown))
                    await monitoring_runtime.journal.log_event("allocation_decision", event.timestamp, event.symbol, {"regime": regime, "leverage": leverage, "weights": dict(leveraged_weights)})
                except Exception:
                    pass
            await self._snapshot_state(event.timestamp, leverage, reason != "pass")



    async def _snapshot_state(self, timestamp: datetime, leverage: float, risk_gate_active: bool) -> None:
        if self._state_manager is None:
            return
        covariance_state = {symbol: list(series) for symbol, series in self._cov._returns.items()}
        snapshot = ShogunSnapshot(
            timestamp=timestamp,
            portfolio_weights=dict(self._weights),
            covariance_state=covariance_state,
            leverage=leverage,
            risk_gate_active=risk_gate_active,
        )
        await self._state_manager.snapshot_shogun(snapshot)

    async def restore_state(self) -> None:
        if self._state_manager is None:
            return
        snapshot = await self._state_manager.restore_shogun()
        if snapshot is None:
            return
        self._weights = dict(snapshot.portfolio_weights)
        self._cov._returns.clear()
        for symbol, returns in snapshot.covariance_state.items():
            for value in returns:
                self._cov.update(symbol, float(value))
        self._leverage._current_leverage = snapshot.leverage

    def _ingest_decision(self, event: DecisionEvent) -> None:
        signal = _SignalState(
            symbol=event.symbol,
            timestamp=event.timestamp,
            strength=float(event.strength),
            confidence=float(event.confidence),
            regime=str(event.regime).upper(),
            reference_price=float(event.reference_price),
            direction=str(event.direction),
        )
        self._signals[event.symbol] = signal

        price = max(signal.reference_price, 0.0)
        prev = self._prices.get(event.symbol)
        if prev is not None and prev > 0.0 and price > 0.0:
            ret = (price - prev) / prev
            self._cov.update(event.symbol, ret)
            self._equity *= (1.0 + ret)
            self._peak_equity = max(self._peak_equity, self._equity)
            self._update_strategy_score(event.symbol, ret)
        self._prices[event.symbol] = price

    def _update_strategy_score(self, symbol: str, ret: float) -> None:
        # EWMA Sharpe-style proxy for adaptive strategy blending.
        prev = self._strategy_scores[symbol]
        self._strategy_scores[symbol] = 0.97 * prev + 0.03 * ret / max(abs(ret), 1e-6)

    def _blend_with_strategy_scores(self, weights: dict[str, float]) -> dict[str, float]:
        adjusted = {}
        for symbol, w in weights.items():
            score = max(0.1, min(2.0, 1.0 + self._strategy_scores.get(symbol, 0.0) * 0.1))
            adjusted[symbol] = w * score
        return self._normalize(adjusted)

    def _apply_fractional_kelly(self, weights: dict[str, float]) -> dict[str, float]:
        scaled: dict[str, float] = {}
        vols = self._cov.volatilities(list(weights))
        for symbol, weight in weights.items():
            sig = self._signals[symbol]
            edge = sig.strength * sig.confidence
            variance = max(vols.get(symbol, 0.1) ** 2, 1e-8)
            kelly = max(0.0, min(0.25, edge / variance))
            scaled[symbol] = weight * self.kelly_fraction * kelly
        return self._normalize(scaled)

    def _dominant_regime(self) -> str:
        counts: dict[str, int] = defaultdict(int)
        for s in self._signals.values():
            counts[s.regime] += 1
        if not counts:
            return "RANGING"
        return max(counts.items(), key=lambda kv: kv[1])[0]

    def _regime_multiplier(self, regime: str) -> float:
        regime = regime.upper()
        if regime == "TRENDING_UP":
            return 1.2
        if regime == "RANGING":
            return 0.6
        if regime == "VOLATILE":
            return 0.4
        if regime == "CRISIS":
            return 0.0
        return 1.0

    def _drawdown(self) -> float:
        if self._peak_equity <= 0.0:
            return 0.0
        return max(0.0, (self._peak_equity - self._equity) / self._peak_equity)

    def _normalize(self, weights: dict[str, float]) -> dict[str, float]:
        clipped = {
            s: min(self.max_asset_weight, max(self.min_asset_weight, abs(w)))
            for s, w in weights.items()
            if w > 0.0
        }
        total = sum(clipped.values())
        if total <= 0.0:
            return {s: 0.0 for s in weights}
        return {s: clipped.get(s, 0.0) / total for s in weights}

    def _needs_rebalance(self, current: dict[str, float], target: dict[str, float]) -> bool:
        symbols = set(current) | set(target)
        delta = sum(abs(current.get(s, 0.0) - target.get(s, 0.0)) for s in symbols)
        return delta >= self.rebalance_threshold

    async def _emit_execution_intents(
        self,
        timestamp: datetime,
        weights: dict[str, float],
        regime: str,
        leverage: float,
    ) -> None:
        for symbol, target_weight in weights.items():
            signal = self._signals[symbol]
            current_weight = self._weights.get(symbol, 0.0)
            delta = target_weight - current_weight
            if abs(delta) < 1e-8:
                continue

            side = "buy" if signal.direction.lower() in {"long", "buy"} else "sell"
            if delta < 0:
                side = "sell" if side == "buy" else "buy"

            spread_bps = max(1.0, 15.0 * (1.0 - min(1.0, signal.confidence)))
            limit_price = self._adaptive_limit_price(signal.reference_price, side, spread_bps)
            urgency = min(1.0, abs(delta) * 4.0 + (1.0 - min(1.0, signal.confidence)) * 0.3)

            intent = ExecutionIntentEvent(
                event_type=EventType.EXECUTION_INTENT,
                timestamp=timestamp,
                symbol=symbol,
                side=side,
                quantity=abs(delta),
                strategy="shogun_hrp_ewma",
                limit_price=limit_price,
                urgency=urgency,
                reason=f"regime={regime} leverage={leverage:.3f}",
                reference_price=signal.reference_price,
                metadata={
                    "portfolio_context": {
                        "current_weights": dict(self._weights),
                        "target_weights": dict(weights),
                        "rebalance_urgency": urgency,
                        "leverage": leverage,
                    },
                    "adaptive_spread_bps": spread_bps,
                    "signal_decay": 1.0 - min(1.0, signal.confidence),
                },
            )
            await self.event_bus.publish(EventType.EXECUTION_INTENT, intent)
            if monitoring_runtime is not None:
                try:
                    await monitoring_runtime.journal.log_event("execution_intent", timestamp, symbol, {"side": side, "quantity": abs(delta), "urgency": urgency})
                except Exception:
                    pass
            logger.info(
                "[%s] intent symbol=%s side=%s qty=%.6f limit=%.6f urg=%.3f",
                self.name,
                symbol,
                side,
                abs(delta),
                limit_price,
                urgency,
            )

    def _adaptive_limit_price(self, reference_price: float, side: str, spread_bps: float) -> float:
        if reference_price <= 0.0:
            return 0.0
        frac = spread_bps / 10_000.0
        if side == "buy":
            return reference_price * (1.0 + frac)
        return reference_price * (1.0 - frac)

    async def _emit_portfolio_state(self, timestamp: datetime, weights: dict[str, float], leverage: float, portfolio_vol: float) -> None:
        event = PortfolioStateEvent(
            timestamp=timestamp,
            weights=dict(weights),
            target_weights=dict(weights),
            leverage=leverage,
            portfolio_volatility=portfolio_vol,
            metadata={
                "engine": self.name,
                "symbol_count": len(weights),
            },
        )
        await self.event_bus.publish("portfolio_state", event)

    async def _emit_risk_gate_event(self, timestamp: datetime, reason: str, symbols: list[str]) -> None:
        event = RiskGateEvent(
            timestamp=timestamp,
            reason=reason,
            blocked_symbols=symbols,
            metadata={"engine": self.name},
        )
        await self.event_bus.publish("risk_gate", event)
        logger.info("[%s] risk gate triggered reason=%s symbols=%s", self.name, reason, symbols)


class ShogunRiskEngine(BaseEngine):
    """Backward-compatible L2 risk-summary consumer for existing smoke pipeline tests."""

    def __init__(self, event_bus: EventBus) -> None:
        super().__init__(event_bus=event_bus, name="L3-SHOGUN-RISK")

    async def _initialize(self) -> None:
        self.event_bus.subscribe("l2_risk_summary", self.on_l2_risk_summary)

    async def _run(self) -> None:
        while self._is_running:
            await asyncio.sleep(0.1)

    async def _shutdown(self) -> None:
        return

    async def on_l2_risk_summary(self, event: Any) -> None:
        if not hasattr(event, "regime") or not hasattr(event, "per_symbol_risk"):
            return
        actions = self.compute_risk_actions(dict(getattr(event, "per_symbol_risk", {})))
        await self.event_bus.publish(
            "l3_risk_actions",
            {
                "timestamp": getattr(event, "timestamp", None),
                "regime": str(getattr(event, "regime", "unknown")),
                "global_risk_score": float(getattr(event, "global_risk_score", 0.0)),
                "actions": actions,
                "metadata": dict(getattr(event, "metadata", {})),
            },
        )

    def compute_risk_actions(self, per_symbol_risk: dict[str, float]) -> dict[str, str]:
        actions: dict[str, str] = {}
        for symbol, score in per_symbol_risk.items():
            if score >= 0.8:
                actions[symbol] = "decrease"
            elif score <= 0.2:
                actions[symbol] = "increase"
            else:
                actions[symbol] = "hold"
        return actions
