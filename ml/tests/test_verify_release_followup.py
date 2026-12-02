from copy import deepcopy
from hashlib import sha256
import unittest

from ml.verify_release_followup import PHASE5, PHASE6, read, verify_matched, verify_replay


class ReleaseFollowupTests(unittest.TestCase):
    def setUp(self):
        phase5 = PHASE5 / "protocol.json"
        self.resources = read(phase5)["resources"]
        self.protocol_sha = sha256(phase5.read_bytes()).hexdigest()
        self.snapshot = read(PHASE5 / "profile.json")["snapshot"]
        self.catalog = self.snapshot["expanded"]["catalog"]
        self.size = self.snapshot["expanded"]["candidate_bytes"]

    def check_matched(self, profiles):
        return verify_matched(profiles, self.protocol_sha, self.resources, self.catalog, self.size)

    def test_snapshot_cannot_satisfy_postgres_gates(self):
        with self.assertRaisesRegex(ValueError, "PostgreSQL"):
            self.check_matched(self.snapshot)

    def test_relative_and_absolute_budgets_are_independent(self):
        profiles = deepcopy(self.snapshot)
        for row in profiles.values():
            row["storage"] = "postgresql"
        profiles["legacy"]["warm_http_ms"].update(median_ms=2, p95_ms=4, max_ms=6)
        profiles["expanded"]["warm_http_ms"].update(median_ms=3, p95_ms=6, max_ms=8)
        self.assertEqual(self.check_matched(profiles)["gates"], {
            "artifact_bytes": True, "selector_p95": True,
            "endpoint_absolute_p95": True, "endpoint_relative_p95": False,
        })
        profiles["expanded"]["warm_http_ms"]["n"] -= 1
        with self.assertRaisesRegex(ValueError, "sample count"):
            self.check_matched(profiles)

    def test_replay_requires_full_parity_and_complete_gates(self):
        protocol = read(PHASE6 / "protocol.json")
        audit = read(PHASE6 / "audit.json")
        reference = read(PHASE5 / "results.json")
        frozen = reference["evidence"]["validation"]
        controls = {k: deepcopy(frozen["policies"][k]) for k in ("legacy", "expanded", "strict_exclusion")}
        gates = dict(cross_gain=False, diversity_gain=False, validation_ndcg=True,
                     sample_cross_supply=True, short_lists=True, meaningful_vs_expansion=False,
                     fallback=True, resources=True)
        seeds = audit["audit"]["rows"]
        plans = {}
        for name, weights in protocol["grid"].items():
            for weight in weights:
                row = deepcopy(controls["expanded"])
                row.update(gates=dict(gates), selector_ms=dict(n=seeds, median_ms=.1, p95_ms=.2, max_ms=.3),
                           display_positions=[{"display_position": i} for i in range(1, 11)])
                plans[f"{name}/{weight:g}"] = row
        coverage = {"candidate_pairs": seeds}
        for name in protocol["grid"]:
            coverage[f"{name}_known"] = seeds
            coverage[f"{name}_positive"] = 1
        replay = dict(protocol_sha256=audit["protocol_sha256"],
                      code_sha256=audit["dependencies"]["ml/evaluate_metadata.py"],
                      source=audit["audit"], queries=frozen["scorable"], legacy_parity_cases=2 * seeds,
                      fallback_checks=len(plans) * seeds, qualified=[], phase4_qualification=[],
                      candidate_bytes=self.size, peak_process_bytes=100, feature_coverage=coverage,
                      policies=controls | plans)
        self.assertTrue(verify_replay(replay, protocol, audit, reference)["control_parity"])
        replay["policies"]["expanded"]["census"]["short"] += 1
        with self.assertRaisesRegex(ValueError, "expanded census"):
            verify_replay(replay, protocol, audit, reference)
        replay["policies"]["expanded"]["census"]["short"] -= 1
        policy = replay["policies"]["artist/0.1"]
        intervals = policy["validation"]["paired"].pop("expanded")
        with self.assertRaisesRegex(ValueError, "paired metrics incomplete"):
            verify_replay(replay, protocol, audit, reference)
        policy["validation"]["paired"]["expanded"] = intervals
        policy["selector_ms"].update(p95_ms=3, max_ms=4)
        with self.assertRaisesRegex(ValueError, "resource gate disagrees"):
            verify_replay(replay, protocol, audit, reference)
        del policy["gates"]["resources"]
        with self.assertRaisesRegex(ValueError, "gate results incomplete"):
            verify_replay(replay, protocol, audit, reference)
