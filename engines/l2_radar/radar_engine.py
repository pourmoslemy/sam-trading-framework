import logging
from typing import Optional
import asyncio

from core.base_engine import BaseEngine
from models.events import SignalEvent, DecisionEvent
from models.events import MarketTickEvent
from core.event_bus import EventBus
class RadarEngine(BaseEngine):
    """
    L2 Radar Engine

    Converts microstructure signals into trading decisions.
    """

    def __init__(self, bus: EventBus):
        super().__init__(event_bus=bus, name="L2-RADAR")

    async def _initialize(self) -> None:
        """
        Radar initialization logic.
        For now, nothing to initialize.
        """
        return

    def on_event(self, event):

        if isinstance(event, SignalEvent):
            self._handle_signal(event)

    def _handle_signal(self, signal: SignalEvent):

        direction = "flat"
        strength = 0.0
        regime = "neutral"

        if signal.imbalance > 0.2:
            direction = "long"
            strength = abs(signal.imbalance)
            regime = "trending"

        elif signal.imbalance < -0.2:
            direction = "short"
            strength = abs(signal.imbalance)
            regime = "trending"

        decision = DecisionEvent(
            symbol=signal.symbol,
            direction=direction,
            strength=strength,
            regime=regime,
            reason="orderbook imbalance",
            reference_price=signal.microprice
        )

        self.publish(decision)
    async def _run(self):
        """
        Main async loop of Radar engine
        """
        while True:
            await asyncio.sleep(1)
    async def _shutdown(self) -> None:
        """Cleanup on shutdown."""
        pass
