"""
Abstract Base Data Feeder
Location: SAM/core/base_data_feeder.py
"""
from abc import ABC, abstractmethod
from core.event_bus import EventBus


class BaseDataFeeder(ABC):
    """Abstract base for all data feeders (synthetic or real)."""
    
    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._running = False
    
    @abstractmethod
    async def start(self) -> None:
        """Start feeding data."""
        pass
    
    @abstractmethod
    def stop(self) -> None:
        """Stop feeding data."""
        pass
