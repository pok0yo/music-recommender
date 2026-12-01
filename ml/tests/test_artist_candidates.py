from collections import Counter
import json
from types import SimpleNamespace
import unittest
from uuid import UUID

import numpy as np
from scipy.sparse import csr_array

from ml.artist_candidates import Candidate, Identity, Policy, prepare, retrieve, select_candidates, select_prefixes
from ml.evaluate_artist_candidates import (
    Rankings, bootstrap_weights, composition, gates, legacy_ranks, query_values, validation_report, verify_legacy,
)
from ml.recommend import ItemCF


def ids(*values):
    return tuple(str(UUID(int=value)) for value in values)


A, B, C, D, E = ids(100, 101, 102, 103, 104)
RECORDINGS = ids(*range(1, 13))


def edge(index, score=.5, shared=3):
    return Candidate(index, score, shared, index + 1)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.seed = Identity(RECORDINGS[0], (A, B))
        self.identity = {
            0: self.seed,
            1: Identity(RECORDINGS[1], (C, B)),
            2: Identity(RECORDINGS[2], (C,)),
            3: Identity(RECORDINGS[3], (D, C)),
            4: Identity(RECORDINGS[3], (E,)),
            5: Identity(RECORDINGS[5], ()),
            6: Identity(RECORDINGS[0], (E,)),
            8: Identity(RECORDINGS[8], (A,)),
            9: Identity(RECORDINGS[9], (D,)),
        }
        self.support = np.array([10] * 9 + [4])

    def evaluate(self, candidates, policy, strongest=.5, limit=10, seed=None):
        pool = prepare(0, seed or self.seed, candidates, self.identity, self.support)
        return select_candidates(pool, policy, strongest, max(1, len(pool)), limit)

    def test_collaborator_exclusion_unknown_and_exact_seed_alias(self):
        result = self.evaluate([edge(i) for i in range(9)], Policy(True))
        self.assertEqual([r.edge.index for r in result.rows], [2, 3])
        self.assertEqual(result.pool_cross, 2)
        self.assertEqual(result.reasons, {"seed_or_canonical": 2, "seed_artist_overlap": 2,
                                          "duplicate_canonical": 1, "unknown_artist": 1, "missing_metadata": 1})
        unknown_seed = self.evaluate([edge(2)], Policy(True), seed=Identity(RECORDINGS[0], ()))
        self.assertEqual(unknown_seed.rows, ())
        self.assertEqual(unknown_seed.reasons, {"unknown_artist": 1})

    def test_cap_accounting_and_first_viable_canonical_alias(self):
        edges = [edge(2), edge(3), edge(4)]
        primary = self.evaluate(edges, Policy(artist_cap=1))
        all_credits = self.evaluate(edges, Policy(artist_cap=1, cap_accounting="all"))
        self.assertEqual([r.edge.index for r in primary.rows], [2, 3])
        self.assertEqual([r.edge.index for r in all_credits.rows], [2, 4])
        self.assertEqual(all_credits.reasons, {"artist_cap": 1})
        charged = Counter(a for row in all_credits.rows for a in row.identity.artists)
        self.assertLessEqual(max(charged.values()), 1)

    def test_support_and_score_floors_and_empty_result(self):
        edges = [edge(1, .5, 2), edge(2, .25), edge(3, .249), edge(4, .2, 11), edge(9, .2), edge(99)]
        result = self.evaluate(edges, Policy(min_score_ratio=.5))
        self.assertEqual([row.edge for row in result.rows], [edges[1]])
        self.assertEqual(result.reasons, {"unsupported_edge": 4, "score_floor": 1})
        self.assertEqual(self.evaluate(edges[:1], Policy()).rows, ())
        self.assertEqual(self.evaluate([], Policy()).pool_cross, 0)
        weak_seed = self.support.copy()
        weak_seed[0] = 4
        result = select_candidates(prepare(0, self.seed, [edge(2)], self.identity, weak_seed), Policy(), .5, 1)
        self.assertEqual(result.reasons, {"unsupported_edge": 1})

    def test_prefix_supply_beyond_display_and_attrition_are_stable(self):
        pool = prepare(0, self.seed, [edge(2), edge(3), edge(4), edge(7)], self.identity, self.support)
        results = select_prefixes(pool, Policy(), .5, [4, 1], limit=1)
        self.assertEqual(results[1].pool_cross, 1)
        self.assertEqual(results[4].pool_cross, 2)
        self.assertEqual(results[4].rows, results[1].rows)
        self.assertEqual(results[1].reasons, {})
        self.assertEqual(results[4].reasons, {"duplicate_canonical": 1, "missing_metadata": 1})

    def test_ties_use_model_mbid_order_and_v3_rows_keep_global_rank(self):
        vectors = [[1, 1, 1, 1, 1, 0, 0, 0]] * 4 + [[1, 1, 0, 0, 0, 1, 1, 1]]
        model = ItemCF(np.array(RECORDINGS[:5], dtype="S36"), csr_array(vectors))
        global_rows, v3_rows = retrieve(model, 0, 50, np.array([True, False, False, True, True]), 2)
        self.assertEqual([(r.index, r.original_rank) for r in global_rows], [(1, 1), (2, 2)])
        self.assertEqual([(r.index, r.original_rank) for r in v3_rows], [(3, 3)])
        self.assertEqual(v3_rows[0].shared, 5)
        self.assertAlmostEqual(v3_rows[0].score, 5 / 55)
        with self.assertRaises(ValueError):
            retrieve(model, -1, 50, np.ones(5, dtype=bool), 2)


class EvaluationTests(unittest.TestCase):
    def test_paired_metrics_keep_original_denominator_and_rank_holes(self):
        original, compact = Rankings(1), Rankings(1)
        original.indices[0, 1], original.cross[0, 1] = 1, True
        compact.indices[0, 0], compact.cross[0, 0] = 1, True
        validation = [(0, {1, 7})]
        before, _ = query_values(original, validation)
        after, cross = query_values(compact, validation)
        result = validation_report(after, before, bootstrap_weights(1), cross)
        self.assertGreater(result["paired_vs_legacy_compact"]["ndcg"]["low"], 0)
        self.assertEqual(result["metrics"]["precision"], .1)
        self.assertEqual(result["metrics"]["recall"], .5)
        self.assertEqual(cross["per_known_cross_slot"], 1.)
        self.assertEqual(cross["per_requested_slot"], .1)
        self.assertEqual(composition(compact, np.arange(3))["primary_diversity"], 1.)

    def test_rate_and_abstention_gates_are_independent(self):
        base = dict(cross_rate=.20, primary_diversity=.25, short=10, seeds=100)
        result = dict(cross_rate=.35, primary_diversity=.35, short=16)
        validation = {"metrics": {"ndcg": .18}}
        gate = gates(result, base, validation, np.float64(.2), 90, 100)
        self.assertEqual(json.loads(json.dumps(gate)),
                         dict(cross_gain=True, diversity_gain=True, short_lists=False,
                              validation_ndcg=False, sample_cross_supply=True))

    def test_legacy_direct_route_keeps_original_rank_and_counts_omission(self):
        seed, missing, visible = RECORDINGS[:3]
        arrays = {"ids": np.array([seed, missing, visible], dtype="S36"),
                  "neighbors": np.array([[1, 2, *([-1] * 8)], [-1] * 10, [-1] * 10])}

        def recommend(recording_id):
            rows = [dict(recording_mbid=i, shared_training_listeners=3,
                         seed_training_listeners=5, candidate_training_listeners=5)
                    for i in (missing, visible)] if recording_id == seed else []
            return dict(items=rows)

        artifact = SimpleNamespace(arrays=arrays, recommend=recommend,
                                   manifest={"model_id": "fixture", "schema_version": 1})
        catalog = {i: {"recording_id": i} for i in (seed, visible)}
        release = {"catalog_version": "fixture", "data_mode": "demo"}
        indices = {seed: 0, visible: 2}
        raw = verify_legacy(artifact, release, catalog, indices)
        original, compact = legacy_ranks(raw[10], indices, {0: Identity(seed, (A,)), 2: Identity(visible, (B,))})
        self.assertEqual(original.indices[0, :2].tolist(), [-1, 2])
        self.assertEqual(compact.indices[0, :2].tolist(), [2, -1])


if __name__ == "__main__":
    unittest.main()
