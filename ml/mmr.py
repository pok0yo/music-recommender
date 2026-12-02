"""Pure offline MMR over bounded candidate pools and sparse pair evidence."""

import numpy as np
from scipy.sparse import csr_array

from ml.recommend import K


def pair_redundancy(matrix, counts, candidate_indices, min_overlap):
    """Build a CSR cosine graph within a single candidate pool."""
    if not 1 <= min_overlap or len(candidate_indices) > 100:
        raise ValueError("Expected a bounded candidate pool and positive overlap floor")
    rows = matrix[candidate_indices]
    overlap = (rows @ rows.T).tocoo()
    present = (overlap.row != overlap.col) & (overlap.data >= min_overlap)
    i, j, shared = overlap.row[present], overlap.col[present], overlap.data[present]
    support = counts[candidate_indices].astype(float)
    values = np.minimum(1.0, shared / np.sqrt(support[i] * support[j]))
    return csr_array((values, (i, j)), shape=overlap.shape)


def artist_neighbors(rows):
    """Represent credit overlaps as neighbor lists, separate from listener edges."""
    credits = [set(row.identity.artists) for row in rows]
    return tuple(np.asarray([j for j, other in enumerate(credits) if j != i and artists & other], dtype=np.intp)
                 for i, artists in enumerate(credits))


def rerank(rows, redundancy, weight, *, artist_edges=None, artist_floor=0.0, limit=K):
    """Greedily select a prefix, returning the original candidate objects."""
    if (not 0 <= weight <= 1 or not 0 <= artist_floor <= 1 or not 1 <= limit <= K
            or len(rows) > 100 or redundancy.shape != (len(rows), len(rows))):
        raise ValueError("Invalid MMR configuration")
    if not rows:
        return ()
    indices = np.asarray([row.edge.index for row in rows])
    relevance = np.asarray([row.edge.score for row in rows])
    relevance /= relevance.max()
    # Preorder by ascending MBID (the model index). np.argmax retains its first tie.
    order = np.argsort(indices, kind="stable")
    available = np.ones(len(rows), dtype=bool)
    maximum = np.zeros(len(rows))
    selected = []
    for _ in range(min(limit, len(rows))):
        objective = relevance if not selected else weight * relevance - (1 - weight) * maximum
        position = order[np.argmax(np.where(available[order], objective[order], -np.inf))]
        selected.append(rows[position])
        available[position] = False
        start, end = redundancy.indptr[position:position + 2]
        neighbors = redundancy.indices[start:end]
        maximum[neighbors] = np.maximum(maximum[neighbors], redundancy.data[start:end])
        if artist_edges is not None:
            neighbors = artist_edges[position]
            maximum[neighbors] = np.maximum(maximum[neighbors], artist_floor)
    return tuple(selected)
