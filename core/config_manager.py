"""
SAM Project — Configuration Manager
Location: SAM/core/config_manager.py
✅ FIX #4: Complete singleton ConfigManager
"""
import logging
from typing import Optional
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class L1Config(BaseModel):
    """L1 SWORD Engine Configuration"""
    warmup_bars: int = Field(default=20, ge=1)
    min_spread_bps: float = Field(default=1.0, ge=0.0)
    max_spread_bps: float = Field(default=100.0, ge=0.0)
    volatility_window: int = Field(default=20, ge=5)
    signal_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    
    class Config:
        frozen = True


class ConfigManager:
    """Singleton Configuration Manager"""
    _instance: Optional['ConfigManager'] = None
    _l1_config: Optional[L1Config] = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    def load_l1_config(self, **overrides) -> L1Config:
        """Load or return cached L1 configuration"""
        if self._l1_config is None:
            self._l1_config = L1Config(**overrides)
            logger.info(f"L1Config loaded: {self._l1_config}")
        return self._l1_config
    
    def reload_l1_config(self, **overrides) -> L1Config:
        """Force reload L1 configuration"""
        self._l1_config = L1Config(**overrides)
        logger.info(f"L1Config reloaded: {self._l1_config}")
        return self._l1_config
