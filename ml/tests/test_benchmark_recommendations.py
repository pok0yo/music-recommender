import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from scipy.sparse import csr_array

from ml.benchmark_recommendations import (
    diagnostic, options, relation, relevance_at, select_seeds, serving_relevance, summarize_lists,
)
from ml.recommend import ItemCF


def track(*artists, canonical="recording"):
    return {
        "artist_credits": [{"artist_id": artist} for artist in artists],
        "canonical_recording_id": canonical,
    }


class BenchmarkTests(unittest.TestCase):
    def test_shared_secondary_credit_and_missing_metadata(self):
        catalog = {"a": track("a", "b", canonical="a"), "b": track("c", "b", canonical="b"),
                   "c": track("c", canonical="c"), "d": track("d", canonical="c")}
        self.assertEqual(relation(("a", "b"), catalog["b"]), "same")
        self.assertEqual(relation(("a", "b"), None), "unknown")
        metrics = summarize_lists([("a", ["b", "c", "d", "missing"]), ("c", [])], catalog, 4)
        self.assertEqual((metrics["same"], metrics["cross"], metrics["unknown"]), (1, 2, 1))
        self.assertEqual(metrics["same_artist_rate"], 1 / 4)
        self.assertEqual(metrics["same_artist_rate_known"], 1 / 3)
        self.assertEqual(metrics["primary_artist_diversity"], 2 / 3)
        self.assertEqual(metrics["duplicate_canonical_slots"], 1)
        self.assertEqual((metrics["short"], metrics["empty"]), (1, 1))

    def test_sample_stable_under_input_order_and_represents_available_strata(self):
        catalog = {"a": track("a"), "b": track("b"), "c": track("c", "a"), "d": track("d")}
        support = {"a": 5, "b": 99, "c": 5, "d": 500}
        selected, anchors = select_seeds(catalog, support, 4, 23, ["c", "c"])
        reordered, _ = select_seeds(dict(reversed(list(catalog.items()))), support, 4, 23, [])
        self.assertEqual(selected, reordered)
        self.assertEqual({row["recording_id"] for row in selected}, set(catalog))
        self.assertEqual(anchors, ["c"])
        self.assertEqual(select_seeds(catalog, support, 2, 23, [])[0], selected[:2])

    def test_diagnostic_reproduces_ranker_and_can_recover_catalog_below_cutoff(self):
        base = [1, 1, 1, 1, 1, 0, 0, 0]
        matrix = csr_array([base] * 12 + [[1, 1, 0, 0, 0, 1, 1, 1]])
        model = ItemCF(np.array([f"{i:02d}" for i in range(13)], dtype="S2"), matrix)
        mask = np.array([i in {0, 11, 12} for i in range(13)])
        ids, shared, scores, global_order, serving_order, _ = diagnostic(model, 0, 50, [10, 20], mask)
        expected_ids, expected_scores, expected_shared = model.rank_block([0], (50,))[50][0]
        top = global_order[:10]
        np.testing.assert_array_equal(ids[top], expected_ids)
        np.testing.assert_array_equal(shared[top], expected_shared)
        np.testing.assert_allclose(scores[top], expected_scores)
        self.assertEqual(ids[global_order].tolist(), list(range(1, 12)))
        self.assertEqual(ids[serving_order].tolist(), [11])

    def test_original_rank_hole_and_missing_slots_both_score_zero(self):
        score, recall, precision = relevance_at([-1, 5], {5, 6}, 5)
        self.assertAlmostEqual(score, (1 / np.log2(3)) / (1 + 1 / np.log2(3)))
        self.assertEqual((recall, precision), (.5, .2))
        self.assertGreater(relevance_at([5], {5, 6}, 5)[0], score)
        self.assertEqual(relevance_at([], {5, 6}, 5), (0, 0, 0))

    def test_holdout_uses_same_targets_for_model_and_metadata_filtered_rankings(self):
        artifact = SimpleNamespace(manifest={"k": 10}, arrays={"neighbors": np.array([
            [1, 2, -1, -1, -1], [-1] * 5, [-1] * 5,
        ])})
        decision = {"frozen_manifest": {"query_artifact_sha256": {"test": "frozen"}}}
        with patch("ml.benchmark_recommendations.queries", return_value=[(0, {1, 2}), (1, {2})]):
            result = serving_relevance(artifact, object(), np.array([True, False, True]),
                                       decision, [5, 20])
        self.assertEqual(set(result), {"5"})
        stats = result["5"]
        self.assertEqual((stats["queries"], stats["all_scorable_queries"]), (1, 2))
        self.assertEqual(stats["model"]["recall"], 1)
        self.assertEqual(stats["api_original_ranks"]["recall"], .5)
        self.assertGreater(stats["api_compacted"]["ndcg"], stats["api_original_ranks"]["ndcg"])


    def test_counts_deduplicate_and_remain_configurable(self):
        config = options(["--counts", "20", "5", "5", "--depths", "150", "--output", "out.json"])
        self.assertEqual(config.counts, [5, 20])
        self.assertEqual(config.depths, [150])


if __name__ == "__main__":
    unittest.main()
