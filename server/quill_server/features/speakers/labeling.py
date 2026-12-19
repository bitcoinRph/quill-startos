"""Who said each utterance: stored voices first, then clusters. Pure logic, no models, no database."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .matching import CLUSTER_DISTANCE, best_match, cluster, cosine, normalize

# Tracks whose audio holds several voices. The others (a Jitsi participant, the
# browser microphone) keep the name they were registered with.
MIXED_KINDS = ("system", "upload")


def speaker_label(cluster_index: int) -> str:
    """Per-meeting speaker names count from 1."""
    return f"Speaker {cluster_index + 1}"


@dataclass(frozen=True)
class Item:
    """One utterance with a voice embedding."""

    seq: int
    kind: str  # kind of the track it came from
    start_ms: int
    vector: np.ndarray


@dataclass(frozen=True)
class Decision:
    label: str | None  # speaker name for a mixed-voice track; None leaves the track's own name
    voice_id: str | None  # the stored voice it matched
    cluster: int | None  # 1-based speaker number within the meeting, for unmatched voices


def decide(
    items: Sequence[Item],
    voices: Sequence[tuple[str, str, np.ndarray]],
    threshold: float,
    distance: float = CLUSTER_DISTANCE,
) -> dict[int, Decision]:
    """Label a meeting's utterances.

    ``voices`` are the stored ``(id, name, vector)``. An utterance that matches one
    (cosine similarity at least ``threshold``) takes its name. The unmatched
    utterances of mixed tracks are clustered together and numbered
    ``Speaker 1``, ``Speaker 2`` in order of first appearance.
    """
    by_id = {vid: name for vid, name, _ in voices}
    candidates = [(vid, vec) for vid, _, vec in voices]
    out: dict[int, Decision] = {}
    unmatched: list[Item] = []
    for item in sorted(items, key=lambda i: (i.start_ms, i.seq)):
        match = best_match(normalize(item.vector), candidates, threshold)
        voice_id = match[0] if match else None
        if item.kind not in MIXED_KINDS:
            out[item.seq] = Decision(None, voice_id, None)
        elif voice_id is not None:
            out[item.seq] = Decision(by_id[voice_id], voice_id, None)
        else:
            unmatched.append(item)
    if unmatched:
        for item, index in zip(unmatched, cluster([i.vector for i in unmatched], distance)):
            out[item.seq] = Decision(speaker_label(index), None, index + 1)
    return out


@dataclass(frozen=True)
class Speaker:
    """One speaker the diarizer found in one stored file."""

    key: int
    group: int  # the file it was found in: two speakers of one file are two people, whatever their voices score
    first_ms: int
    vector: np.ndarray


def decide_speakers(
    speakers: Sequence[Speaker],
    voices: Sequence[tuple[str, str, np.ndarray]],
    threshold: float,
    distance: float = CLUSTER_DISTANCE,
) -> dict[int, Decision]:
    """Name diarized speakers: a stored voice if one matches, else ``Speaker N`` by first appearance.

    The diarizer has already decided who is who inside a file, so two speakers of one file never share a
    number. Speakers of different files (several tracks, or a track that was rejoined) are merged when their
    voices are within ``distance`` of one another.
    """
    by_id = {vid: name for vid, name, _ in voices}
    candidates = [(vid, vec) for vid, _, vec in voices]
    out: dict[int, Decision] = {}
    clusters: list[tuple[np.ndarray, set[int]]] = []  # (sum of member vectors, groups already in it)
    for sp in sorted(speakers, key=lambda s: (s.first_ms, s.key)):
        vec = normalize(sp.vector)
        match = best_match(vec, candidates, threshold)
        if match:
            out[sp.key] = Decision(by_id[match[0]], match[0], None)
            continue
        best: tuple[int, float] | None = None
        for index, (total, groups) in enumerate(clusters):
            similarity = cosine(normalize(total), vec)
            if sp.group not in groups and similarity >= 1 - distance and (best is None or similarity > best[1]):
                best = (index, similarity)
        if best is None:
            clusters.append((vec, {sp.group}))
            index = len(clusters) - 1
        else:
            index = best[0]
            clusters[index] = (clusters[index][0] + vec, clusters[index][1] | {sp.group})
        out[sp.key] = Decision(speaker_label(index), None, index + 1)
    return out
