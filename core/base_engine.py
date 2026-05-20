from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Callable, Any

from core.event_bus import EventBus
from models.types import EngineStatus

logger = logging.getLogger(__name__)


class BaseEngine(ABC):
    """کلاس پایه تمام موتورهای SAMURAI."""

    def __init__(self, event_bus: EventBus, name: str) -> None:
        self.event_bus = event_bus
        self.name = name
        self.status = EngineStatus.IDLE
        self._is_running = False
        self.logger = logging.getLogger(f"{__name__}.{name}")
        self._task = None

    async def _subscribe(self, topic: str, handler) -> None:
        """Subscribe to string-based topic"""
        await self.event_bus.subscribe(topic, handler)
        self.logger.debug(f"[{self.name}] subscribed to topic: {topic}")

    async def start(self) -> None:
        self.status = EngineStatus.INITIALIZING
        try:
            await self._initialize()
            self._is_running = True
            self.status = EngineStatus.RUNNING

            logger.info(f"{self.name} started with status {self.status}")
            await self._run()
        except Exception:
            logger.exception(f"{self.name} encountered an error during start")
            self.status = EngineStatus.ERROR
        finally:
            await self._shutdown()
            
            try:
                await self.event_bus.drain(timeout=5.0)
            except Exception as e:
                logger.warning(f"{self.name} EventBus drain failed: {e}")
            
            self._is_running = False
            self.status = EngineStatus.STOPPED

    async def stop(self) -> None:
        """Stop the engine and drain EventBus"""
        self.logger.info(f"[{self.name}] Stopping...")
        self._is_running = False
        
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        
        try:
            await self.event_bus.drain()
        except Exception as e:
            self.logger.error(f"Error draining EventBus: {e}")
        
        self.logger.info(f"[{self.name}] Stopped.")

    @abstractmethod
    async def _initialize(self) -> None:
        """راه‌اندازی منابع لازم قبل از اجرای موتور."""
        pass

    @abstractmethod
    async def _run(self) -> None:
        """حلقه اصلی اجرا برای موتور."""
        pass

    @abstractmethod
    async def _shutdown(self) -> None:
        """آزادسازی منابع و توقف امن موتور."""
        pass
