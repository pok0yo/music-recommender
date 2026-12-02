from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import UUID

import numpy as np
from fastapi import HTTPException
from pydantic import TypeAdapter
from starlette.datastructures import QueryParams

from backend.main import MODEL_SHA, create_app
from backend.ranking import RankingExperiment, load_experiment
from backend.schemas import RankedRecommendationResponse, RecommendationResponse
from backend.tests.test_api import FixtureArtifact, FixtureCatalog, track
from ml.artist_candidates import Policy


IDS = [str(UUID(int=i)) for i in range(1, 5)]
RELEASE = dict(catalog_version="ranking-test", model_manifest_sha256=MODEL_SHA,
               recording_count=len(IDS), data_mode="demo")
RESPONSE = TypeAdapter(RecommendationResponse | RankedRecommendationResponse)


class RankingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "candidates.npz"
        self.catalog = FixtureCatalog()
        self.catalog.records = {i: track(i) for i in IDS}
        self.catalog.records[IDS[1]]["artist_credits"].insert(0, dict(name="Lead", artist_id=IDS[1], joinphrase=" & "))
        self.catalog.records[IDS[2]]["artist_credits"] = [dict(name="Independent", artist_id=IDS[2], joinphrase="")]
        self.catalog.records[IDS[3]]["canonical_recording_id"] = IDS[0]
        self.artifact = FixtureArtifact()
        self.artifact.manifest = dict(model_id="fixture-only", schema_version=1, **{"lambda": 50})
        self.artifact.arrays = {"ids": np.asarray(IDS, dtype="S36"), "support": np.full(4, 10, dtype=np.int32),
                                "scores": np.full((4, 10), .3 * 3 / 53)}

    def fixture(self, **changes):
        manifest = dict(schema=1, depth=3, strategy="v3_constrained", catalog_version=RELEASE["catalog_version"],
                        model_sha256=MODEL_SHA, index_basis="pinned serving artifact ids.npy")
        arrays = dict(manifest=json.dumps(manifest), seeds=np.arange(4, dtype=np.int32),
                      neighbors=np.array([[1, 2, 3], [-1, -1, -1], [-1, -1, -1], [-1, -1, -1]], dtype=np.int32),
                      shared=np.array([[3, 3, 3], [0, 0, 0], [0, 0, 0], [0, 0, 0]], dtype=np.int32),
                      original_ranks=np.array([[1, 2, 3], [0, 0, 0], [0, 0, 0], [0, 0, 0]], dtype=np.int32),
                      scores=np.array([[.3 * 3 / 53] * 3, [0.] * 3, [0.] * 3, [0.] * 3]))
        np.savez(self.path, **(arrays | changes))
        return RankingExperiment(self.path, sha256(self.path.read_bytes()).hexdigest(), Policy(True), 3)

    def load(self, config, **release_changes):
        return load_experiment("discover", config, self.artifact, RELEASE | release_changes, self.catalog, MODEL_SHA)

    def test_mode_ranks_counts_and_genuine_exhaustion(self):
        projection = self.load(self.fixture())
        self.assertEqual([(row["recording_mbid"], row["original_rank"]) for row in projection[IDS[0]]], [(IDS[2], 2)])
        app = create_app()
        endpoint = next(route.endpoint for route in app.routes if route.path.startswith("/v1/recommendations/"))
        state = SimpleNamespace(artifact=self.artifact, release=RELEASE, catalog=self.catalog,
                                experimental_rankings={"discover": projection})
        request = SimpleNamespace(query_params=QueryParams("ranking=discover"))
        ranked = endpoint(UUID(IDS[0]), request, limit=10, state=state, ranking="discover")
        payload = RESPONSE.validate_python(ranked).model_dump()
        self.assertEqual(payload["ranking"], "discover")
        self.assertEqual(payload["seed"]["available_recommendations"], 1)
        self.assertEqual(payload["results"][0]["rank"], 1)
        self.assertEqual(payload["results"][0]["available_recommendations"], 0)
        self.assertNotIn("original_rank", payload["results"][0])
        self.assertEqual(payload["status"], "limited")
        self.assertEqual(endpoint(UUID(IDS[2]), request, limit=10, state=state, ranking="discover")["status"], "no_connections")
        with self.assertRaises(HTTPException) as unavailable:
            endpoint(UUID(IDS[0]), request, limit=10, state=state, ranking="balanced")
        self.assertEqual(unavailable.exception.status_code, 409)
        legacy = SimpleNamespace(query_params=QueryParams())
        explicit = SimpleNamespace(query_params=QueryParams("ranking=most_similar"))
        self.assertEqual(endpoint(UUID(IDS[0]), legacy, limit=10, state=state),
                         endpoint(UUID(IDS[0]), explicit, limit=10, state=state, ranking="most_similar"))
        repeat = SimpleNamespace(query_params=QueryParams("ranking=discover&ranking=balanced"))
        with self.assertRaises(HTTPException) as invalid:
            endpoint(UUID(IDS[0]), repeat, limit=10, state=state, ranking="balanced")
        self.assertEqual(invalid.exception.status_code, 422)

    def test_digest_catalog_model_shape_and_inventory_fail_closed(self):
        valid = self.fixture()
        for config, release_changes in ((replace(valid, digest="0"*64), {}),
                                        (valid, {"catalog_version": "wrong"}),
                                        (valid, {"model_manifest_sha256": "f"*64}),
                                        (valid, {"recording_count": 3})):
            with self.subTest(config=config, release_changes=release_changes), self.assertRaises(ValueError):
                self.load(config, **release_changes)
        for changes in ({"user_history": np.zeros(1)}, {"seeds": np.arange(4, dtype=np.int64)},
                        {"scores": np.ones((4, 3), dtype=object)}, {"neighbors": np.full((4, 3), 99, dtype=np.int32)},
                        {"shared": np.zeros((4, 3), dtype=np.int32)},
                        {"original_ranks": np.ones((4, 3), dtype=np.int32)}):
            with self.subTest(fields=list(changes)), self.assertRaises(ValueError):
                self.load(self.fixture(**changes))

    def test_openapi_enum_and_disabled_status(self):
        schema = create_app().openapi()["paths"]["/v1/recommendations/{recording_id}"]["get"]
        ranking = next(parameter for parameter in schema["parameters"] if parameter["name"] == "ranking")
        self.assertEqual(ranking["schema"]["enum"], ["most_similar", "balanced", "discover"])
        self.assertEqual(ranking["schema"]["default"], "most_similar")
        self.assertIn("409", schema["responses"])
