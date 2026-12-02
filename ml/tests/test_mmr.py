import unittest

import numpy as np
from scipy.sparse import csr_array

from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates
from ml.mmr import artist_neighbors, pair_redundancy, rerank


class MMRTests(unittest.TestCase):
    def pool(self, scores, identities=None):
        if identities is None:
            identities = {i: Identity(str(i), (str(i),)) for i in range(len(scores) + 1)}
        candidates = tuple(Candidate(i, score, 3, i + 20) for i, score in enumerate(scores, 1))
        return prepare(0, identities[0], candidates, identities, np.full(len(scores) + 1, 5))

    def test_cosine_train_support_and_weak_edges(self):
        rows = csr_array([[1, 1, 1, 1, 1, 0, 0, 0],
                          [1, 1, 1, 0, 0, 1, 1, 1],
                          [0, 0, 0, 1, 1, 1, 1, 1]])
        self.assertEqual(pair_redundancy(rows, np.array([5, 6, 5]), [], 3).shape, (0, 0))
        result = pair_redundancy(rows, np.array([5, 6, 5]), [0, 1, 2], 3).toarray()
        np.testing.assert_allclose(result, [[0, 3 / np.sqrt(30), 0],
                                            [3 / np.sqrt(30), 0, 3 / np.sqrt(30)],
                                            [0, 3 / np.sqrt(30), 0]])

    def test_relevance_endpoint_and_ten_slot_bound(self):
        pool = self.pool([.5] * 12)
        empty = csr_array((12, 12))
        self.assertEqual(rerank(pool, empty, 1), pool[:10])
        self.assertEqual(rerank(tuple(reversed(pool)), empty, .25), pool[:10])
        self.assertEqual(rerank(pool[:2], csr_array((2, 2)), .8), pool[:2])
        self.assertEqual(rerank((), csr_array((0, 0)), .8), ())

    def test_partial_redundancy_uses_maximum_and_keeps_original_evidence(self):
        pool = self.pool([.9, .8, .7, .65])
        graph = csr_array([[0, .9, 0, 0], [.9, 0, .6, 0], [0, .6, 0, .4], [0, 0, .4, 0]])
        ordered = rerank(pool, graph, .5)
        self.assertEqual(ordered, (pool[0], pool[2], pool[3], pool[1]))
        self.assertEqual(rerank(pool, graph, 1), pool)

    def test_artist_penalty_feature_exclusion_and_canonical_aliases(self):
        identities = {0: Identity("seed", ("artist-a",)), 1: Identity("one", ("b", "artist-a")),
                      2: Identity("two", ("c", "b")), 3: Identity("three", ("d",)),
                      4: Identity("three", ("d",)), 5: Identity("seed", ("e",))}
        prepared = self.pool([.9, .85, .8, .7, .6], identities)
        pool = select_candidates(prepared, Policy(), .9, 5).rows
        self.assertEqual([row.edge.index for row in pool], [1, 2, 3])
        graph = csr_array((3, 3))
        self.assertEqual(rerank(pool, graph, .65), pool)
        self.assertEqual(rerank(pool, graph, .65, artist_edges=artist_neighbors(pool), artist_floor=.35),
                         (pool[0], pool[2], pool[1]))
        strict = select_candidates(prepared, Policy(exclude_seed_artists=True), .9, 5)
        self.assertEqual([row.edge.index for row in strict.rows], [2, 3])
        self.assertTrue(all(row.relation == "cross" for row in strict.rows))
