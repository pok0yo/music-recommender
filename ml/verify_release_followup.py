"""Check aggregate Phase 6 replay and matched Phase 5 PostgreSQL evidence."""
import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path


PHASE5 = Path("benchmarks/recommendation_phase5")
PHASE6 = Path("benchmarks/recommendation_phase6")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_policy_evidence(key, policy, frozen, seeds):
    census = policy["census"]
    validation = policy["validation"]
    require(census["seeds"] == seeds, f"{key} ranking census incomplete")
    require(set(policy["cohorts"]) == set(frozen["cohorts"]) and all(
        row["queries"] == frozen["cohorts"][name]["queries"]
        for name, row in policy["cohorts"].items()
    ), f"{key} cohort denominators differ")
    require(set(validation["metrics"]) == set(frozen["validation"]["metrics"])
            and set(validation["paired"]) == set(frozen["validation"]["paired"])
            and all(set(intervals) == set(validation["metrics"])
                    and all(set(row) == {"delta", "low", "high"} and row["low"] <= row["high"]
                            for row in intervals.values())
                    for intervals in validation["paired"].values()),
            f"{key} paired metrics incomplete")
    require(set(validation["cross_relevance"]) == set(frozen["validation"]["cross_relevance"]),
            f"{key} cross-artist relevance incomplete")
    require([row["display_position"] for row in policy["display_positions"]] == list(range(1, 11)),
            f"{key} display diagnostics incomplete")
    return timings(policy["selector_ms"], seeds)


def verify_replay(replay, protocol, audit, reference):
    expect = reference["evidence"]["validation"]
    require(replay["protocol_sha256"] == audit["protocol_sha256"], "Phase 6 protocol differs")
    require(replay["code_sha256"] == audit["dependencies"]["ml/evaluate_metadata.py"], "Evaluator differs")
    require(replay["source"] == audit["audit"], "Catalog audit differs")
    require(replay["queries"] == expect["scorable"], "Validation query count differs")
    seeds = audit["audit"]["rows"]
    require(replay["legacy_parity_cases"] == 2 * seeds, "Legacy parity census incomplete")
    plans = {f"{name}/{weight:g}" for name, weights in protocol["grid"].items() for weight in weights}
    controls = {"legacy", "expanded", "strict_exclusion"}
    require(set(replay["policies"]) == plans | controls, "Frozen policy grid differs")
    require(replay["fallback_checks"] == len(plans) * seeds, "Fallback census incomplete")
    size = replay["candidate_bytes"]
    require(type(size) is int and size > 0, "Candidate byte count missing or invalid")
    require(type(replay["peak_process_bytes"]) is int and replay["peak_process_bytes"] > 0,
            "Peak process memory missing or invalid")
    coverage = replay["feature_coverage"]
    require(type(coverage["candidate_pairs"]) is int and coverage["candidate_pairs"] > 0
            and all(0 <= coverage[f"{signal}_positive"] <= coverage[f"{signal}_known"]
                    <= coverage["candidate_pairs"] for signal in protocol["grid"]),
            "Feature coverage counters differ")
    for key in sorted(controls):
        actual, frozen = replay["policies"][key], expect["policies"][key]
        for field in ("census", "validation", "cohorts"):
            require(actual[field] == frozen[field], f"{key} {field} differs from Phase 5")
    gates = {
        "cross_gain", "diversity_gain", "validation_ndcg", "sample_cross_supply",
        "short_lists", "meaningful_vs_expansion", "fallback", "resources",
    }
    qualified = set()
    for key in sorted(plans):
        policy = replay["policies"][key]
        checks = policy["gates"]
        require(set(checks) == gates and all(type(x) is bool for x in checks.values()),
                f"{key} gate results incomplete")
        selector = verify_policy_evidence(key, policy, expect["policies"]["legacy"], seeds)
        require(checks["resources"] == (selector <= 2 and size <= 20_000_000),
                f"{key} resource gate disagrees with measurements")
        if all(checks.values()):
            qualified.add(key)
    require(set(replay["qualified"]) == qualified, "Qualification disagrees with gates")
    require(replay["phase4_qualification"] == [], "Phase 4 qualification differs")
    return {"control_parity": True, "qualified": sorted(qualified), "validation_queries": replay["queries"]}


def timings(values, count):
    require(values["n"] == count, "Profile sample count differs")
    result = [values[key] for key in ("median_ms", "p95_ms", "max_ms")]
    require(all(type(x) in (int, float) and isfinite(x) and x >= 0 for x in result)
            and result == sorted(result), "Invalid timing summary")
    return result[1]


def verify_matched(profiles, protocol_sha, resources, catalog, candidate_bytes):
    warm = {}
    for key in ("legacy", "expanded"):
        profile = profiles[key]
        require(profile["policy"] == key and profile["storage"] == "postgresql",
                "Both policies need a matched PostgreSQL profile")
        require(profile["protocol_sha256"] == protocol_sha and profile["catalog"] == catalog,
                "Profile release or protocol differs")
        require(profile["candidate_bytes"] == (candidate_bytes if key == "expanded" else 0),
                "Candidate size differs from the frozen export")
        for field in ("cold_model_load_ms", "first_http_ms", "peak_process_bytes"):
            measured = profile[field]
            require(type(measured) in (int, float) and isfinite(measured) and measured > 0,
                    f"Missing or invalid {field}")
        warm[key] = timings(profile["warm_http_ms"], resources["http_recorded_per_policy"])
    require(warm["legacy"] > 0, "Legacy p95 must be positive")
    cold = profiles["expanded"]["cold_candidate_preparation_ms"]
    require(type(cold) in (int, float) and isfinite(cold) and cold > 0, "Missing cold candidate timing")
    selector = timings(profiles["expanded"]["prepared_selector_ms"], catalog["recording_count"])
    delta = warm["expanded"] - warm["legacy"]
    relative = delta / warm["legacy"]
    return {
        "warm_p95_ms": warm,
        "warm_p95_delta_ms": delta,
        "warm_p95_relative_increase": relative,
        "gates": {
            "artifact_bytes": candidate_bytes <= resources["max_candidate_bytes"],
            "selector_p95": selector <= resources["max_prepared_selector_p95_ms"],
            "endpoint_absolute_p95": delta <= resources["max_endpoint_p95_delta_ms"],
            "endpoint_relative_p95": relative <= resources["max_endpoint_p95_relative_increase"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--matched", type=Path, help="Directory with legacy.json and expanded.json")
    args = parser.parse_args()
    if not (args.replay or args.matched):
        parser.error("Supply --replay, --matched, or both")
    report = {}
    if args.replay:
        report["replay"] = verify_replay(read(args.replay), read(PHASE6 / "protocol.json"),
                                         read(PHASE6 / "audit.json"), read(PHASE5 / "results.json"))
    if args.matched:
        path = PHASE5 / "protocol.json"
        snapshot = read(PHASE5 / "profile.json")["snapshot"]["expanded"]
        report["matched"] = verify_matched(
            {key: read(args.matched / f"{key}.json") for key in ("legacy", "expanded")},
            sha256(path.read_bytes()).hexdigest(), read(path)["resources"], snapshot["catalog"],
            snapshot["candidate_bytes"],
        )
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
