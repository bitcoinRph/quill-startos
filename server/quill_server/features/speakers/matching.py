"""Voice matching and clustering: plain numpy, no models, no database.

Embeddings are compared by cosine similarity. TitaNet-small separates voices
well: on the sherpa-onnx speaker test clips the same voice never scored below
0.58 against itself and different voices never above 0.39 (tests/test_speakers.py
repeats the measurement), so the default match threshold of 0.5 sits between.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

# Final clustering uses sherpa-onnx's FastClustering: complete-linkage on the
# cosine distance (1 - similarity), cutting where two clusters are further apart
# than this. Complete linkage merges two clusters only when every pair across
# them is close, so one distinct voice is never swallowed by a similar one.
# On the 14 test clips the right count comes out for any value from 0.5 to 0.8,
# but with only two clips of different people (cosine up to 0.39) 0.7 merges
# them, so the value sits at 0.6: cosine 0.4, between the highest score of two
# different voices (0.39) and the lowest of one voice (0.58).
CLUSTER_DISTANCE = 0.6
# FastClustering holds an n x n matrix. Beyond this many utterances (a very long
# meeting) the rest are placed by nearest centroid instead.
MAX_CLUSTERED = 3000


def normalize(vec: Sequence[float] | np.ndarray) -> np.ndarray:
    v = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 0 else v


def to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype="<f4").tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<f4").astype(np.float32)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity; vectors need not be normalized."""
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    return float(np.dot(a, b) / (na * nb)) if na > 0 and nb > 0 else 0.0


def mean_embedding(vectors: Sequence[np.ndarray]) -> np.ndarray:
    """The normalized mean of normalized embeddings (a voice profile)."""
    return normalize(np.mean([normalize(v) for v in vectors], axis=0))


def best_match(
    vec: np.ndarray, candidates: Sequence[tuple[str, np.ndarray]], threshold: float
) -> tuple[str, float] | None:
    """The candidate (id, vector) most similar to ``vec``, if it reaches ``threshold``."""
    best: tuple[str, float] | None = None
    for key, other in candidates:
        score = cosine(vec, other)
        if best is None or score > best[1]:
            best = (key, score)
    return best if best is not None and best[1] >= threshold else None


class LiveClusters:
    """Per-meeting speakers found so far: running centroids, nearest one wins."""

    def __init__(self) -> None:
        self._sums: list[np.ndarray] = []

    def __len__(self) -> int:
        return len(self._sums)

    def assign(self, vec: np.ndarray, threshold: float) -> int:
        """The index of the cluster ``vec`` joins; a new cluster when none is close enough."""
        match = best_match(vec, [(str(i), s) for i, s in enumerate(self._sums)], threshold)
        if match is None:
            self._sums.append(normalize(vec).copy())
            return len(self._sums) - 1
        i = int(match[0])
        self._sums[i] = self._sums[i] + normalize(vec)
        return i


def _first_appearance(labels: Sequence[int]) -> list[int]:
    order: dict[int, int] = {}
    return [order.setdefault(int(label), len(order)) for label in labels]


def cluster(vectors: Sequence[np.ndarray], distance: float = CLUSTER_DISTANCE, limit: int = MAX_CLUSTERED) -> list[int]:
    """Cluster ``vectors`` (given in time order). Labels count from 0 in order of first appearance."""
    n = len(vectors)
    if n <= 1:
        return [0] * n
    import sherpa_onnx

    data = np.stack([normalize(v) for v in vectors]).astype(np.float32)
    clusterer = sherpa_onnx.FastClustering(sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=distance))
    if n <= limit:
        return _first_appearance(clusterer(data))
    keep = np.linspace(0, n - 1, limit).astype(int)  # an even sample over the whole meeting
    labels = list(map(int, clusterer(data[keep])))
    centroids = {
        label: normalize(data[keep][[i for i, lab in enumerate(labels) if lab == label]].sum(axis=0))
        for label in set(labels)
    }
    sampled = dict(zip(keep.tolist(), labels))
    full = [sampled.get(i, -1) for i in range(n)]
    for i in range(n):
        if full[i] < 0:
            full[i] = max(centroids, key=lambda label: float(np.dot(data[i], centroids[label])))
    return _first_appearance(full)
