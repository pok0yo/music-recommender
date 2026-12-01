"""Offline candidate retrieval and pure, deterministic artist-aware selection."""

from collections import Counter
from dataclasses import dataclass
from typing import Literal

import numpy as np

from ml.recommend import K


@dataclass(frozen=True, slots=True)
class Identity:
    canonical_id: str
    artists: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Candidate:
    index: int
    score: float
    shared: int
    original_rank: int


@dataclass(frozen=True, slots=True)
class PreparedCandidate:
    edge: Candidate
    identity: Identity | None
    relation: Literal["same", "cross", "unknown"]
    unavailable: str | None = None


@dataclass(frozen=True, slots=True)
class Policy:
    exclude_seed_artists: bool = False
    artist_cap: int | None = None
    cap_accounting: Literal["primary", "all"] = "primary"
    min_score_ratio: float = 0.0

    def __post_init__(self):
        if self.artist_cap is not None and self.artist_cap < 1:
            raise ValueError("Artist cap must be positive")
        if self.cap_accounting not in ("primary", "all"):
            raise ValueError("Unknown artist cap accounting")
        if not 0 <= self.min_score_ratio <= 1:
            raise ValueError("Score ratio must be between zero and one")


@dataclass(frozen=True, slots=True)
class Selection:
    rows: tuple[PreparedCandidate, ...]
    pool_cross: int
    reasons: dict[str, int]


def retrieve(model, seed, shrinkage, members, depth, min_shared=3):
    """Rank all supported edges once and take both prefixes, using the frozen MBID order."""
    if depth < 1 or not 0 <= seed < len(model.ids):
        raise ValueError("Expected positive depth and seed in the model catalog")
    overlap = (model.matrix[[seed]] @ model.transpose).tocsr()
    keep = (overlap.indices != seed) & (overlap.data >= min_shared)
    indices, counts = overlap.indices[keep], overlap.data[keep]
    cosine = counts / np.sqrt(float(model.counts[seed]) * model.counts[indices])
    scores = cosine * counts / (counts + shrinkage)
    order = np.lexsort((indices, -scores))
    constrained = np.flatnonzero(members[indices[order]])[:depth]

    def edges(positions):
        return tuple(Candidate(int(indices[p]), float(scores[p]), int(counts[p]), int(r) + 1)
                     for r, p in zip(positions, order[positions]))

    return edges(np.arange(min(depth, len(order)))), edges(constrained)


def prepare(seed_index, seed, pool, identities, supports, min_item=5, min_shared=3):
    """Decorate a ranked prefix with serving identities and validate eligibility once."""
    prepared = []
    seed_artists = set(seed.artists)
    for edge in pool:
        identity = identities.get(edge.index)
        unavailable = None
        if edge.index == seed_index or (identity and identity.canonical_id == seed.canonical_id):
            unavailable = "seed_or_canonical"
        elif (not 0 <= edge.index < len(supports)
              or supports[seed_index] < min_item or supports[edge.index] < min_item
              or not min_shared <= edge.shared <= min(supports[seed_index], supports[edge.index])
              or not 0 < edge.score <= 1):
            unavailable = "unsupported_edge"
        elif identity is None:
            unavailable = "missing_metadata"
        relation = "unknown"
        if seed_artists and identity and identity.artists:
            relation = "same" if seed_artists.intersection(identity.artists) else "cross"
        prepared.append(PreparedCandidate(edge, identity, relation, unavailable))
    return tuple(prepared)


def select_prefixes(pool, policy, strongest_score, depths, limit=K):
    """Walk a score/MBID ordered pool once and report exact attrition at each depth.

    The strongest score is the first *global* eligible edge, even if it has no
    V3 metadata. Pool counts include viable candidates beyond the display limit.
    """
    depths = sorted(set(depths))
    if not depths or depths[0] < 1 or limit < 1:
        raise ValueError("Positive candidate depths and display limit are required")
    floor = strongest_score * policy.min_score_ratio
    selected, consumed, artist_counts, reasons = [], set(), Counter(), Counter()
    cross = offset = 0
    result = {}
    for depth in depths:
        end = min(depth, len(pool))
        for row in pool[offset:end]:
            if row.unavailable:
                reasons[row.unavailable] += 1
                continue
            if policy.exclude_seed_artists and row.relation != "cross":
                reasons["seed_artist_overlap" if row.relation == "same" else "unknown_artist"] += 1
                continue
            if row.edge.score < floor:
                reasons["score_floor"] += 1
                continue
            identity = row.identity
            if identity.canonical_id in consumed:
                reasons["duplicate_canonical"] += 1
                continue
            if policy.artist_cap is not None:
                artists = identity.artists[:1] if policy.cap_accounting == "primary" else identity.artists
                if any(artist_counts[artist] >= policy.artist_cap for artist in artists):
                    reasons["artist_cap"] += 1
                    continue
                artist_counts.update(artists)
            consumed.add(identity.canonical_id)
            cross += row.relation == "cross"
            if len(selected) < limit:
                selected.append(row)
        offset = end
        result[depth] = Selection(tuple(selected), cross, dict(reasons))
    return result


def select_candidates(pool, policy, strongest_score, depth, limit=K):
    """Return the display list and post-policy cross-artist supply for one depth."""
    return select_prefixes(pool, policy, strongest_score, [depth], limit)[depth]
