from __future__ import annotations

from collections import defaultdict, deque

import numpy as np


class CorrelationModel:
    """Rolling correlation controller to reduce concentration in linked assets."""

    def __init__(self, window: int = 50, correlation_limit: float = 0.80) -> None:
        self.window = max(5, window)
        self.correlation_limit = correlation_limit
        self._returns: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=self.window))

    def update_returns(self, symbol: str, ret: float) -> None:
        self._returns[symbol].append(float(ret))

    def correlation_matrix(self, symbols: list[str]) -> np.ndarray:
        if not symbols:
            return np.zeros((0, 0), dtype=np.float64)

        min_len = min((len(self._returns[s]) for s in symbols), default=0)
        if min_len < 2:
            return np.eye(len(symbols), dtype=np.float64)

        matrix = np.array([
            list(self._returns[s])[-min_len:] for s in symbols
        ], dtype=np.float64)

        corr = np.corrcoef(matrix)
        corr = np.nan_to_num(corr, nan=0.0, posinf=0.0, neginf=0.0)
        np.fill_diagonal(corr, 1.0)
        return corr

    def detect_clusters(self, symbols: list[str]) -> list[set[str]]:
        corr = self.correlation_matrix(symbols)
        clusters: list[set[str]] = []

        visited: set[int] = set()
        for i in range(len(symbols)):
            if i in visited:
                continue
            cluster = {symbols[i]}
            stack = [i]
            visited.add(i)
            while stack:
                j = stack.pop()
                for k in range(len(symbols)):
                    if k in visited:
                        continue
                    if corr[j, k] > self.correlation_limit:
                        visited.add(k)
                        stack.append(k)
                        cluster.add(symbols[k])
            clusters.append(cluster)
        return clusters

    def apply_correlation_constraints(self, weights: dict[str, float]) -> dict[str, float]:
        symbols = list(weights)
        if len(symbols) < 2:
            return weights

        corr = self.correlation_matrix(symbols)
        adjusted = dict(weights)

        for i, sym_i in enumerate(symbols):
            for j in range(i + 1, len(symbols)):
                sym_j = symbols[j]
                if corr[i, j] > self.correlation_limit:
                    penalty = min(0.5, (corr[i, j] - self.correlation_limit) + 0.1)
                    adjusted[sym_i] *= (1.0 - penalty)
                    adjusted[sym_j] *= (1.0 - penalty)

        total = sum(max(0.0, w) for w in adjusted.values())
        if total <= 0.0:
            return {s: 0.0 for s in symbols}
        return {s: max(0.0, adjusted[s]) / total for s in symbols}
