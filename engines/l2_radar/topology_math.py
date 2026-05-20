from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any

import numpy as np

try:
    from scipy.spatial.distance import cdist
except Exception:  # pragma: no cover - fallback when scipy is unavailable
    cdist = None


EPSILON = 1e-12


@dataclass(frozen=True, slots=True)
class ProbabilisticMetricSpace:
    points: np.ndarray
    standardized_points: np.ndarray
    distance_matrix: np.ndarray
    affinity_matrix: np.ndarray
    sigma: float


@dataclass(frozen=True, slots=True)
class FiltrationSimplex:
    vertices: tuple[int, ...]
    dimension: int
    filtration_value: float


@dataclass(frozen=True, slots=True)
class PersistenceSummary:
    distance_matrix: np.ndarray
    affinity_matrix: np.ndarray
    diagrams: dict[int, np.ndarray]
    filtered_diagrams: dict[int, np.ndarray]
    betti_numbers: dict[str, int]
    persistence_threshold: float
    filtration_scale: float
    connected_components: list[list[int]]
    cycle_score: float
    entropy: float
    regime_score: float

    def to_payload(self) -> dict[str, Any]:
        return {
            "diagrams": {
                f"H{dimension}": diagram.tolist()
                for dimension, diagram in self.diagrams.items()
            },
            "filtered_diagrams": {
                f"H{dimension}": diagram.tolist()
                for dimension, diagram in self.filtered_diagrams.items()
            },
            "betti_numbers": dict(self.betti_numbers),
            "persistence_threshold": self.persistence_threshold,
            "filtration_scale": self.filtration_scale,
            "connected_components": self.connected_components,
            "cycle_score": self.cycle_score,
            "entropy": self.entropy,
            "regime_score": self.regime_score,
        }


class _UnionFind:
    __slots__ = ("parent", "rank")

    def __init__(self, size: int) -> None:
        self.parent = list(range(size))
        self.rank = [0] * size

    def find(self, item: int) -> int:
        parent = self.parent[item]
        if parent != item:
            self.parent[item] = self.find(parent)
        return self.parent[item]

    def union(self, left: int, right: int) -> bool:
        root_left = self.find(left)
        root_right = self.find(right)
        if root_left == root_right:
            return False
        if self.rank[root_left] < self.rank[root_right]:
            root_left, root_right = root_right, root_left
        self.parent[root_right] = root_left
        if self.rank[root_left] == self.rank[root_right]:
            self.rank[root_left] += 1
        return True


def _as_float_matrix(feature_matrix: np.ndarray | list[list[float]]) -> np.ndarray:
    matrix = np.asarray(feature_matrix, dtype=np.float64)
    if matrix.ndim != 2:
        raise ValueError("feature_matrix must be a 2D array")
    if matrix.shape[0] < 2:
        raise ValueError("at least two observations are required for topology")
    if not np.all(np.isfinite(matrix)):
        raise ValueError("feature_matrix contains non-finite values")
    return matrix


def _standardize_points(points: np.ndarray) -> np.ndarray:
    means = points.mean(axis=0, keepdims=True)
    std = points.std(axis=0, keepdims=True)
    std = np.where(std < EPSILON, 1.0, std)
    return (points - means) / std


def build_probabilistic_metric_space(
    feature_matrix: np.ndarray | list[list[float]],
    *,
    sigma: float | None = None,
    covariance_regularization: float = 1e-6,
) -> ProbabilisticMetricSpace:
    points = _as_float_matrix(feature_matrix)
    standardized = _standardize_points(points)

    covariance = np.cov(standardized, rowvar=False)
    if covariance.ndim == 0:
        covariance = np.array([[float(covariance)]], dtype=np.float64)
    covariance = covariance + np.eye(covariance.shape[0], dtype=np.float64) * covariance_regularization
    inverse_covariance = np.linalg.pinv(covariance)

    if cdist is not None:
        mahalanobis = cdist(
            standardized,
            standardized,
            metric="mahalanobis",
            VI=inverse_covariance,
        )
    else:  # pragma: no cover - only used when scipy is unavailable
        deltas = standardized[:, None, :] - standardized[None, :, :]
        mahalanobis = np.sqrt(
            np.einsum("...i,ij,...j->...", deltas, inverse_covariance, deltas, optimize=True)
        )

    upper = mahalanobis[np.triu_indices_from(mahalanobis, k=1)]
    resolved_sigma = float(sigma) if sigma is not None else float(np.median(upper[upper > EPSILON]))
    if not isfinite(resolved_sigma) or resolved_sigma <= EPSILON:
        resolved_sigma = 1.0

    affinity = np.exp(-(mahalanobis ** 2) / (2.0 * resolved_sigma ** 2))
    np.fill_diagonal(affinity, 1.0)
    return ProbabilisticMetricSpace(
        points=points,
        standardized_points=standardized,
        distance_matrix=mahalanobis,
        affinity_matrix=affinity,
        sigma=resolved_sigma,
    )


def build_vietoris_rips_filtration(
    distance_matrix: np.ndarray,
    *,
    max_dimension: int = 2,
) -> list[FiltrationSimplex]:
    matrix = np.asarray(distance_matrix, dtype=np.float64)
    size = matrix.shape[0]
    simplices: list[FiltrationSimplex] = [
        FiltrationSimplex(vertices=(vertex,), dimension=0, filtration_value=0.0)
        for vertex in range(size)
    ]

    for left in range(size):
        for right in range(left + 1, size):
            simplices.append(
                FiltrationSimplex(
                    vertices=(left, right),
                    dimension=1,
                    filtration_value=float(matrix[left, right]),
                )
            )

    if max_dimension >= 2:
        for i in range(size - 2):
            for j in range(i + 1, size - 1):
                for k in range(j + 1, size):
                    simplices.append(
                        FiltrationSimplex(
                            vertices=(i, j, k),
                            dimension=2,
                            filtration_value=float(
                                max(matrix[i, j], matrix[i, k], matrix[j, k])
                            ),
                        )
                    )

    simplices.sort(key=lambda simplex: (simplex.filtration_value, simplex.dimension, simplex.vertices))
    return simplices


def _simplex_boundary(
    simplex: FiltrationSimplex,
    simplex_index: dict[tuple[int, ...], int],
) -> int:
    if simplex.dimension == 0:
        return 0

    mask = 0
    vertices = simplex.vertices
    for position in range(len(vertices)):
        face = vertices[:position] + vertices[position + 1 :]
        mask ^= 1 << simplex_index[face]
    return mask


def _highest_bit_index(mask: int) -> int:
    return mask.bit_length() - 1


def reduce_boundary_matrix(
    filtration: list[FiltrationSimplex],
) -> tuple[dict[int, int], list[int]]:
    simplex_index = {simplex.vertices: index for index, simplex in enumerate(filtration)}
    reduced_columns = [0] * len(filtration)
    pivot_owner: dict[int, int] = {}
    birth_to_death: dict[int, int] = {}

    for column_index, simplex in enumerate(filtration):
        column = _simplex_boundary(simplex, simplex_index)
        while column:
            pivot = _highest_bit_index(column)
            owner = pivot_owner.get(pivot)
            if owner is None:
                break
            column ^= reduced_columns[owner]
        reduced_columns[column_index] = column
        if column:
            pivot = _highest_bit_index(column)
            pivot_owner[pivot] = column_index
            birth_to_death[pivot] = column_index

    return birth_to_death, reduced_columns


def persistence_diagrams(
    filtration: list[FiltrationSimplex],
) -> dict[int, np.ndarray]:
    birth_to_death, reduced_columns = reduce_boundary_matrix(filtration)
    diagrams: dict[int, list[tuple[float, float]]] = {}

    for index, simplex in enumerate(filtration):
        if reduced_columns[index] != 0:
            continue
        birth = simplex.filtration_value
        death_index = birth_to_death.get(index)
        death = filtration[death_index].filtration_value if death_index is not None else np.inf
        diagrams.setdefault(simplex.dimension, []).append((birth, death))

    return {
        dimension: np.asarray(intervals, dtype=np.float64)
        for dimension, intervals in diagrams.items()
    }


def filter_persistence_noise(
    diagrams: dict[int, np.ndarray],
    persistence_threshold: float,
) -> dict[int, np.ndarray]:
    filtered: dict[int, np.ndarray] = {}
    for dimension, diagram in diagrams.items():
        if diagram.size == 0:
            filtered[dimension] = diagram
            continue
        births = diagram[:, 0]
        deaths = diagram[:, 1]
        persistence = np.where(np.isfinite(deaths), deaths - births, np.inf)
        keep = persistence >= persistence_threshold
        filtered[dimension] = diagram[keep]
    return filtered


def betti_numbers_at_scale(
    diagrams: dict[int, np.ndarray],
    filtration_scale: float,
) -> dict[str, int]:
    result = {"beta_0": 0, "beta_1": 0}
    for dimension in (0, 1):
        diagram = diagrams.get(dimension)
        if diagram is None or diagram.size == 0:
            continue
        alive = (diagram[:, 0] <= filtration_scale) & (diagram[:, 1] > filtration_scale)
        result[f"beta_{dimension}"] = int(np.count_nonzero(alive))
    return result


def connected_components_from_threshold(
    distance_matrix: np.ndarray,
    filtration_scale: float,
) -> list[list[int]]:
    size = distance_matrix.shape[0]
    union_find = _UnionFind(size)
    for i in range(size - 1):
        for j in range(i + 1, size):
            if distance_matrix[i, j] <= filtration_scale:
                union_find.union(i, j)

    components: dict[int, list[int]] = {}
    for vertex in range(size):
        root = union_find.find(vertex)
        components.setdefault(root, []).append(vertex)
    return list(components.values())


def summarize_topology(
    feature_matrix: np.ndarray | list[list[float]],
    *,
    persistence_threshold: float | None = None,
    filtration_quantile: float = 0.35,
) -> PersistenceSummary:
    metric_space = build_probabilistic_metric_space(feature_matrix)
    filtration = build_vietoris_rips_filtration(metric_space.distance_matrix, max_dimension=2)
    diagrams = persistence_diagrams(filtration)

    distances = metric_space.distance_matrix[np.triu_indices_from(metric_space.distance_matrix, k=1)]
    positive_distances = distances[distances > EPSILON]
    if positive_distances.size == 0:
        resolved_scale = 0.0
        resolved_threshold = 0.0
    else:
        resolved_scale = float(np.quantile(positive_distances, filtration_quantile))
        default_threshold = float(np.quantile(positive_distances, 0.50))
        resolved_threshold = default_threshold if persistence_threshold is None else float(persistence_threshold)

    filtered_diagrams = filter_persistence_noise(diagrams, resolved_threshold)
    betti = betti_numbers_at_scale(filtered_diagrams, resolved_scale)
    components = connected_components_from_threshold(metric_space.distance_matrix, resolved_scale)

    h1 = filtered_diagrams.get(1, np.empty((0, 2), dtype=np.float64))
    persistence_lengths = (
        np.where(np.isfinite(h1[:, 1]), h1[:, 1] - h1[:, 0], resolved_scale)
        if h1.size
        else np.empty(0, dtype=np.float64)
    )
    cycle_score = float(persistence_lengths.sum()) if persistence_lengths.size else 0.0

    finite_affinity = metric_space.affinity_matrix[np.triu_indices_from(metric_space.affinity_matrix, k=1)]
    finite_affinity = finite_affinity[finite_affinity > EPSILON]
    if finite_affinity.size:
        weights = finite_affinity / finite_affinity.sum()
        entropy = float(-(weights * np.log(weights)).sum())
    else:
        entropy = 0.0

    regime_score = float(
        cycle_score
        + betti["beta_0"] * 0.25
        - betti["beta_1"] * 0.10
        + entropy * 0.05
    )

    return PersistenceSummary(
        distance_matrix=metric_space.distance_matrix,
        affinity_matrix=metric_space.affinity_matrix,
        diagrams=diagrams,
        filtered_diagrams=filtered_diagrams,
        betti_numbers=betti,
        persistence_threshold=resolved_threshold,
        filtration_scale=resolved_scale,
        connected_components=components,
        cycle_score=cycle_score,
        entropy=entropy,
        regime_score=regime_score,
    )


def classify_regime(summary: PersistenceSummary) -> tuple[str, float]:
    beta_0 = summary.betti_numbers["beta_0"]
    beta_1 = summary.betti_numbers["beta_1"]
    cycle_score = summary.cycle_score
    entropy = summary.entropy

    if beta_0 >= 3 and cycle_score < summary.persistence_threshold:
        return "fragmented", min(1.0, 0.30 + 0.10 * beta_0)
    if beta_1 >= 2 or cycle_score >= summary.persistence_threshold * 2.0:
        return "transitional", min(1.0, 0.45 + 0.08 * beta_1 + cycle_score * 0.01)
    if beta_0 == 1 and entropy < 2.0:
        return "trending", min(1.0, 0.55 + max(0.0, 0.20 - entropy * 0.05))
    return "mean_reverting", min(1.0, 0.50 + entropy * 0.03)
