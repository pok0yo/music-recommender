import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from uuid import UUID

from ml.audit_support import sha256
from ml.evaluate_artist_candidates import Rankings
from ml.evaluate_release import additional_scores, holdout_rows


class ReleaseEvidenceTests(unittest.TestCase):
    def test_requested_slots_full_targets_and_first_hit(self):
        ranks = Rankings(1)
        ranks.indices[0, :2] = [9, 1]
        ranks.cross[0, 1] = True
        scores, cross = additional_scores(ranks, [(0, {1, 2})])
        self.assertEqual(scores[0, 1:].tolist(), [.5, .1, 1., .5])
        self.assertEqual(cross["per_known_cross_slot"], 1)
        self.assertEqual(cross["per_requested_slot"], .1)
        self.assertEqual(additional_scores(Rankings(1), [(0, {1, 2})])[0].tolist(), [[0.]*5])

    def test_seal_window_alias_and_unique_listener(self):
        a,b,c,alias = [str(UUID(int=i)) for i in range(1,5)]
        model = SimpleNamespace(index={a:0,b:1,c:2}.get)
        start,end = "2026-09-26T00:00:00Z","2026-10-15T00:00:00Z"
        protocol={"holdout":dict(start_utc=start,end_utc_exclusive=end,min_scorable_v3_queries=1,min_distinct_v3_seeds=1)}
        events=[{"at":start,"recording_id":alias},
                {"at":"2026-09-27T00:00:00Z","recording_id":a},
                {"at":"2026-09-27T00:00:00Z","recording_id":b},
                {"at":"2026-09-28T00:00:00Z","recording_id":c}]
        with TemporaryDirectory() as directory:
            path=Path(directory)/"private.jsonl"
            record=json.dumps({"listener_key":"fixture","events":events})+"\n"
            path.write_text(record)
            seal=dict(protocol_sha256="protocol",input_sha256=sha256(path),steward_attestation="Fixture only",
                      cohort="cohort-v2",untouched=True,start_utc=start,end_utc_exclusive=end)
            self.assertEqual(holdout_rows(path,seal,protocol,"protocol",model,{0:0},{alias:a}),
                             ([(0,{1,2})],{"total":1}))
            with self.assertRaises(ValueError):
                holdout_rows(path,seal,protocol,"wrong",model,{0:0},{alias:a})
            path.write_text(record*2)
            with self.assertRaisesRegex(ValueError,"one row"):
                holdout_rows(path,seal|{"input_sha256":sha256(path)},protocol,"protocol",model,{0:0},{alias:a})
            events[0]["at"]="2026-09-25T23:59:59Z"
            path.write_text(json.dumps({"listener_key":"fixture","events":events})+"\n")
            with self.assertRaisesRegex(ValueError,"outside"):
                holdout_rows(path,seal|{"input_sha256":sha256(path)},protocol,"protocol",model,{0:0},{alias:a})
