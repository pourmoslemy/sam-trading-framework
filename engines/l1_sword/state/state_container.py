"""
SAM/engines/l1_sword/state/state_container.py

NumPy-backed State Container for L1 SWORD Engine.

Design:
  - Single contiguous float64 array (64 elements)
  - IntEnum-based O(1) indexing
  - Cache-friendly, portable to Rust/C++ via raw pointer
  - NO Python dict, NO object creation in hot path

Author: SAM Team
Version: 1.2.0
"""

from __future__ import annotations

import numpy as np
from typing import Optional, List, Tuple


from models.types import StateIndex


# StateIndex centralized in models/types.py
# StateIndex imported from models.types

# Total state array size
STATE_SIZE = 64


class StateContainer:
    """High-performance state container backed by a NumPy array.

    All state is stored in a single float64[64] array for:
      - O(1) read/write via integer indexing
      - Cache-line-friendly memory layout
      - Easy serialization (just save the array)
      - Portable to Rust (same memory layout as [f64; 64])

    Usage:
        state = StateContainer()
        state.write(StateIndex.VOLATILITY, 0.0234)
        vol = state.read(StateIndex.VOLATILITY)
    """

    __slots__ = ("_data", "_book_bids", "_book_asks")

    def __init__(self) -> None:
        # Initialize with NaN so we can detect unset values
        self._data: np.ndarray = np.full(STATE_SIZE, np.nan, dtype=np.float64)

        # Set flags to initial values
        self._data[StateIndex.WARMUP_FLAG] = 1.0   # start in warmup
        self._data[StateIndex.DESYNC_FLAG] = 0.0
        self._data[StateIndex.SAMPLE_COUNT] = 0.0

        # Multi-level book data (not in the flat array — variable size)
        self._book_bids: Optional[List[Tuple[float, float]]] = None
        self._book_asks: Optional[List[Tuple[float, float]]] = None

    def read(self, index: StateIndex) -> float:
        """Read a value from the state array. O(1)."""
        return float(self._data[index])

    def write(self, index: StateIndex, value: float) -> None:
        """Write a value to the state array. O(1)."""
        self._data[index] = value

    def set_book_levels(
        self,
        bids: List[Tuple[float, float]],
        asks: List[Tuple[float, float]],
    ) -> None:
        """Cache multi-level orderbook data for OBI computation.

        This is stored outside the flat array because the number of
        levels is variable. The reference is simply overwritten each time.
        """
        self._book_bids = bids
        self._book_asks = asks

    def get_book_levels(
        self,
    ) -> Tuple[Optional[List[Tuple[float, float]]], Optional[List[Tuple[float, float]]]]:
        """Retrieve cached multi-level orderbook data."""
        return self._book_bids, self._book_asks

    def snapshot(self) -> np.ndarray:
        """Return a copy of the full state array (for logging/debugging)."""
        return self._data.copy()

    def restore(self, data: np.ndarray) -> None:
        """Restore state from a saved snapshot."""
        if data.shape != (STATE_SIZE,) or data.dtype != np.float64:
            raise ValueError(
                f"Expected float64[{STATE_SIZE}], got {data.dtype}[{data.shape}]"
            )
        self._data[:] = data

    def reset(self) -> None:
        """Reset all state to NaN (fresh start)."""
        self._data[:] = np.nan
        self._data[StateIndex.WARMUP_FLAG] = 1.0
        self._data[StateIndex.DESYNC_FLAG] = 0.0
        self._data[StateIndex.SAMPLE_COUNT] = 0.0
        self._book_bids = None
        self._book_asks = None

    def __repr__(self) -> str:
        non_nan = int(np.count_nonzero(~np.isnan(self._data)))
        return f"StateContainer({non_nan}/{STATE_SIZE} values set)"
