from __future__ import annotations

import asyncio
import logging
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import numpy as np

from core.base_engine import BaseEngine
from core.event_bus import EventBus
from engines.l2_radar.topology_math import classify_regime, summarize_topology
from models.events import DecisionEvent, L1StateEvent, L2RegimeAlertEvent, SignalEvent
from models.types import Exchange

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _RadarSample:
    timestamp_value: Any
    event: L1StateEvent


@dataclass(frozen=True, slots=True)
class _TopologyResult:
    summary_payload: dict[str, Any]
    regime: str
    confidence: float
    betti_0: int
    betti_1: int
    persistence_threshold: float
    filtration_scale: float
    geometric_liquidity_map: list[dict[str, float]]
    invariants: dict[str, float]
    sc_logic_payload: dict[str, Any]



def _compute_topology_snapshot(
    feature_rows: list[tuple[float, ...]],
) -> _TopologyResult:
    matrix = np.asarray(feature_rows, dtype=np.float64)
    summary = summarize_topology(matrix)
    regime, confidence = classify_regime(summary)

    centroid = matrix.mean(axis=0)
    liquidity_map = [
        {
            "cluster_id": float(index),
            "mass": float(len(component)),
            "normalized_mass": float(len(component) / len(feature_rows)),
            "mean_spread_bps": float(matrix[component, 0].mean()),
            "mean_depth_imbalance": float(matrix[component, 1].mean()),
            "mean_flow": float(matrix[component, 4].mean()),
            "distance_from_centroid": float(
                np.linalg.norm(matrix[component].mean(axis=0) - centroid)
            ),
        }
        for index, component in enumerate(summary.connected_components)
    ]

    invariants = {
        "structural_fragmentation": float(summary.betti_numbers["beta_0"]),
        "cycle_intensity": float(summary.cycle_score),
        "topological_entropy": float(summary.entropy),
        "regime_score": float(summary.regime_score),
    }
    sc_logic_payload = {
        "predicates": {
            "connected_market": summary.betti_numbers["beta_0"] == 1,
            "cyclic_liquidity": summary.betti_numbers["beta_1"] > 0,
            "structural_break": summary.betti_numbers["beta_0"] >= 3,
            "transitional_flow": regime == "transitional",
        },
        "truth_values": {
            "beta_0": float(summary.betti_numbers["beta_0"]),
            "beta_1": float(summary.betti_numbers["beta_1"]),
            "entropy": float(summary.entropy),
            "cycle_score": float(summary.cycle_score),
        },
    }

    return _TopologyResult(
        summary_payload=summary.to_payload(),
        regime=regime,
        confidence=confidence,
        betti_0=summary.betti_numbers["beta_0"],
        betti_1=summary.betti_numbers["beta_1"],
        persistence_threshold=summary.persistence_threshold,
        filtration_scale=summary.filtration_scale,
        geometric_liquidity_map=liquidity_map,
        invariants=invariants,
        sc_logic_payload=sc_logic_payload,
    )


class VeriLogosEngine(BaseEngine):
    """
    L2 RADAR engine powered by VeriLogos topology and SC-Logic primitives.

    Responsibilities:
    1. Consume microstructure state from L1.
    2. Build a rolling topological view of local market geometry.
    3. Emit regime alerts when geometric structure changes materially.

    Downstream propagation contract:
    - L3_SHOGUN consumes `invariants` and `sc_logic_payload` as structural risk
      constraints. `structural_fragmentation` and `cycle_intensity` define
      whether risk sizing should be compressed, neutral, or expanded.
    - L4_SHINOBI consumes `geometric_liquidity_map` to route execution toward
      the densest local component and avoid disconnected liquidity islands.
      `distance_from_centroid` is the execution slippage proxy for that layer.
    - L5_DOJO consumes the same alert stream as portfolio geometry metadata.
      Persistent increases in `beta_0` indicate cross-regime diversification
      opportunities, while `topological_entropy` is a portfolio crowding input.
    """

    def __init__(
        self,
        event_bus: EventBus,
        *,
        symbol: str = "BTCUSDT",
        exchange: Exchange = Exchange.BINANCE,
        window_size: int = 64,
        min_samples: int = 12,
        window_span: timedelta = timedelta(seconds=90),
        regime_shift_threshold: float = 0.35,
        max_workers: int = 1,
    ) -> None:
        super().__init__(event_bus=event_bus, name="L2-RADAR")
        self.symbol = symbol
        self.exchange = exchange
        self.window_size = window_size
        self.min_samples = min_samples
        self.window_span = window_span
        self.regime_shift_threshold = regime_shift_threshold
        self._samples: deque[_RadarSample] = deque(maxlen=window_size)
        self._compute_lock = asyncio.Lock()
        self._executor: ProcessPoolExecutor | None = None
        self._last_regime = "neutral"
        self._last_invariants: dict[str, float] = {}
        self._max_workers = max_workers

    async def _initialize(self) -> None:
        self._executor = ProcessPoolExecutor(max_workers=self._max_workers)
        self.event_bus.subscribe("l1_state", self._on_l1_state)
        self.event_bus.subscribe("signal", self._on_signal)
        logger.info(
            "[%s] initialized | symbol=%s exchange=%s window_size=%d min_samples=%d",
            self.name,
            self.symbol,
            self.exchange.value,
            self.window_size,
            self.min_samples,
        )

    async def _run(self) -> None:
        while self._is_running:
            await asyncio.sleep(0.25)

    async def _shutdown(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    async def _on_signal(self, event: SignalEvent) -> None:
        if not isinstance(event, SignalEvent):
            return
        l1_event = L1StateEvent(
            symbol=event.symbol,
            exchange=self.exchange,
            timestamp=event.timestamp,
            microprice=event.microprice,
            mid_price=event.microprice,
            spread_bps=event.spread,
            depth_imbalance=event.imbalance,
            depth_ratio=event.depth_ratio if event.depth_ratio > 0.0 else 1.0,
            order_flow_imbalance=event.imbalance,
            net_trade_flow=event.strength if event.side == "buy" else -event.strength,
            realized_volatility=abs(event.strength),
            volatility_ema=event.confidence,
            trade_intensity=max(event.confidence, 0.0),
            metadata={
                **event.metadata,
                "source_event_type": event.event_type,
                "signal_reason": event.reason,
            },
        )
        await self._ingest_state(l1_event)

    async def _on_l1_state(self, event: L1StateEvent) -> None:
        if not isinstance(event, L1StateEvent):
            return
        await self._ingest_state(event)

    async def _ingest_state(self, event: L1StateEvent) -> None:
        if event.symbol != self.symbol:
            return

        self._samples.append(_RadarSample(timestamp_value=event.timestamp, event=event))
        self._evict_expired(event.timestamp)

        if len(self._samples) < self.min_samples:
            return

        if self._compute_lock.locked():
            return

        async with self._compute_lock:
            try:
                await self._evaluate_regime_shift(event)
            except Exception:
                logger.exception("[%s] topology evaluation failed", self.name)

    def _evict_expired(self, latest_timestamp: Any) -> None:
        while self._samples:
            oldest = self._samples[0].timestamp_value
            try:
                span = latest_timestamp - oldest
            except Exception:
                break
            if span <= self.window_span:
                break
            self._samples.popleft()

    async def _evaluate_regime_shift(self, trigger_event: L1StateEvent) -> None:
        feature_rows = [sample.event.feature_vector() for sample in self._samples]
        topology_result = await self._offload_topology(feature_rows)

        shift_score = self._compute_shift_score(topology_result.invariants)
        if shift_score < self.regime_shift_threshold and topology_result.regime == self._last_regime:
            return

        alert = L2RegimeAlertEvent(
            symbol=trigger_event.symbol,
            exchange=trigger_event.exchange,
            timestamp=trigger_event.timestamp,
            regime=topology_result.regime,
            previous_regime=self._last_regime,
            regime_shift_score=shift_score,
            confidence=topology_result.confidence,
            persistence_threshold=topology_result.persistence_threshold,
            filtration_scale=topology_result.filtration_scale,
            betti_0=topology_result.betti_0,
            betti_1=topology_result.betti_1,
            topology=topology_result.summary_payload,
            invariants=topology_result.invariants,
            geometric_liquidity_map=topology_result.geometric_liquidity_map,
            sc_logic_payload=topology_result.sc_logic_payload,
            metadata={
                "sample_size": len(feature_rows),
                "window_span_seconds": self._window_span_seconds(trigger_event.timestamp),
            },
        )
        await self.event_bus.publish("l2_regime_alert", alert)

        decision = self._build_decision_event(trigger_event, alert)
        await self.event_bus.publish("decision", decision)

        self._last_regime = topology_result.regime
        self._last_invariants = topology_result.invariants

    async def _offload_topology(self, feature_rows: list[tuple[float, ...]]) -> _TopologyResult:
        if self._executor is None:
            raise RuntimeError("ProcessPoolExecutor is not initialized")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, _compute_topology_snapshot, feature_rows)

    def _compute_shift_score(self, invariants: dict[str, float]) -> float:
        if not self._last_invariants:
            return 1.0
        keys = sorted(set(self._last_invariants) | set(invariants))
        deltas = [abs(invariants.get(key, 0.0) - self._last_invariants.get(key, 0.0)) for key in keys]
        return float(sum(deltas) / max(1, len(deltas)))

    def _build_decision_event(
        self,
        source_event: L1StateEvent,
        alert: L2RegimeAlertEvent,
    ) -> DecisionEvent:
        direction = "flat"
        if alert.regime == "trending":
            direction = "long" if source_event.depth_imbalance >= 0.0 else "short"
        elif alert.regime == "transitional":
            direction = "long" if source_event.order_flow_imbalance >= 0.0 else "short"

        strength = min(
            1.0,
            0.40 * abs(source_event.depth_imbalance)
            + 0.30 * abs(source_event.order_flow_imbalance)
            + 0.30 * alert.confidence,
        )
        return DecisionEvent(
            symbol=source_event.symbol,
            timestamp=source_event.timestamp,
            direction=direction,
            strength=strength,
            regime=alert.regime,
            reason=(
                "VeriLogos topology regime "
                f"{alert.previous_regime}->{alert.regime} | "
                f"beta0={alert.betti_0} beta1={alert.betti_1}"
            ),
            reference_price=source_event.microprice or source_event.mid_price,
            confidence=alert.confidence,
            betti_0=alert.betti_0,
            betti_1=alert.betti_1,
            metadata={
                "regime_shift_score": alert.regime_shift_score,
                "structural_fragmentation": alert.invariants.get("structural_fragmentation", 0.0),
                "cycle_intensity": alert.invariants.get("cycle_intensity", 0.0),
            },
        )

    def _window_span_seconds(self, latest_timestamp: Any) -> float:
        if not self._samples:
            return 0.0
        oldest_timestamp = self._samples[0].timestamp_value
        try:
            return float((latest_timestamp - oldest_timestamp).total_seconds())
        except Exception:
            return 0.0
