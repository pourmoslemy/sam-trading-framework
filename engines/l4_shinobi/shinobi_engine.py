from __future__ import annotations

from .execution_engine import ShinobiExecutionEngine

# Backward-compatible alias for existing imports.
ShinobiEngine = ShinobiExecutionEngine

__all__ = ["ShinobiExecutionEngine", "ShinobiEngine"]
