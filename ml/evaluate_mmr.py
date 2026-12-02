"""Run the frozen Phase 4 MMR grid offline and write aggregate evidence."""

import argparse
from collections import Counter
from hashlib import sha256 as hash_bytes
import json
from pathlib import Path
import platform
from time import perf_counter_ns
from types import SimpleNamespace
from uuid import UUID

import numpy as np
import scipy
from starlette.datastructures import QueryParams

from backend.main import create_app
from backend.ranking import RankingExperiment, load_rows, validate_edges
from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates
from ml.audit_support import sha256
from ml.benchmark_recommendations import ARTIFACT, CATALOG, credits, elapsed, latency, load_catalog, read_json
from ml.evaluate import BOOTSTRAP_REPLICATES, BOOTSTRAP_SEED, queries
from ml.evaluate_artist_candidates import (
    BASELINE, METRICS, Rankings, SnapshotCatalog, bootstrap_weights, cohort_report, composition,
    gates, groups, legacy_ranks, query_values, verify_legacy,
)
from ml.inspect_spark import peak_process_bytes
from ml.mmr import artist_neighbors, pair_redundancy, rerank
from ml.recommend import K
from ml.run_stage7 import SUPPORT, verified_model
from ml.serving_artifact import Artifact

PROTOCOL = Path("benchmarks/recommendation_phase4/protocol.json")
PHASE2 = Path("benchmarks/recommendation_phase2/results.json")
DEFAULT_EXPORT = Path("artifacts/recommendation-phase2-phase3-depth100.npz")
POLICIES = {"uncapped": Policy(), "cap_primary_3": Policy(artist_cap=3),
            "strict_exclusion": Policy(exclude_seed_artists=True), "artist_overlap_penalty": Policy()}
CONTROL_VARIANTS = {
    "expanded": (100, "uncapped", 1.0), "cap_primary_3": (100, "cap_primary_3", 1.0),
    "strict_exclusion": (100, "strict_exclusion", 1.0),
}
PHASE2_KEYS = {"expanded": "expanded", "cap_primary_3": "cap_primary_3", "strict_exclusion": "exclude"}


class Experiment:
    def __init__(self, count):
        self.ranks = Rankings(count)
        self.global_ranks = np.zeros((count, K), dtype=np.int32)
        self.original_scores = np.zeros((count, K))
        self.times = []

    def record(self, row, selected, available_cross, milliseconds):
        size = len(selected)
        self.ranks.indices[row, :size] = [r.edge.index for r in selected]
        self.ranks.cross[row, :size] = [r.relation == "cross" for r in selected]
        self.ranks.pool_cross[row] = available_cross
        self.global_ranks[row, :size] = [r.edge.original_rank for r in selected]
        self.original_scores[row, :size] = [r.edge.score for r in selected]
        self.times.append(milliseconds)

    def diagnostics(self):
        return [
            dict(display_position=i + 1, returned=len(ranks),
                 median_original_global_rank=float(np.median(ranks)) if len(ranks) else None,
                 deepest_original_global_rank=int(ranks.max()) if len(ranks) else None,
                 mean_original_score=float(scores.mean()) if len(scores) else None)
            for i in range(K)
            for used in [self.global_ranks[:, i] > 0]
            for ranks, scores in [(self.global_ranks[used, i], self.original_scores[used, i])]
        ]


def verify_explicit_legacy(artifact, release, catalog, indices):
    raw = verify_legacy(artifact, release, catalog, indices)
    endpoint = next(r.endpoint for r in create_app().routes if r.path == "/v1/recommendations/{recording_id}")
    state = SimpleNamespace(artifact=artifact, release=release, catalog=SnapshotCatalog(catalog))
    default = SimpleNamespace(query_params=QueryParams())
    explicit = SimpleNamespace(query_params=QueryParams("ranking=most_similar"))
    for seed in map(UUID, indices):
        for k in (5, K):
            implicit_body = endpoint(seed, default, limit=k, state=state)
            explicit_body = endpoint(seed, explicit, limit=k, state=state, ranking="most_similar")
            if implicit_body != explicit_body or "ranking" in explicit_body:
                raise ValueError("Explicit Most Similar differs from legacy")
    return raw


def intervals(values, comparator, weights):
    delta = values - comparator
    low, high = np.percentile(weights @ delta, [2.5, 97.5], axis=0)
    return {key: dict(delta=float(delta[:, i].mean()), low=float(low[i]), high=float(high[i]))
            for i, key in enumerate(METRICS)}


def check_controls(controls, baseline, validation, primary):
    legacy = baseline["legacy"]["compact"]["metrics"]
    expected = {"legacy": legacy}
    expected.update({name: baseline["comparisons"]["v3_constrained/100/" + key]["validation"]["metrics"]
                     for name, key in PHASE2_KEYS.items()})
    for name, ranks in controls.items():
        actual = query_values(ranks, validation)[0].mean(axis=0)
        if not np.allclose(actual, [expected[name][key] for key in METRICS], rtol=1e-12, atol=1e-13):
            raise ValueError(f"Phase 2 control relevance differs for {name}")
        expected_census = (baseline["legacy"]["census"] if name == "legacy" else
                           baseline["comparisons"]["v3_constrained/100/" + PHASE2_KEYS[name]]["census"])
        if composition(ranks, primary) != expected_census:
            raise ValueError(f"Phase 2 control census differs for {name}")


def summarize(ranks, validation, primary, control_scores, weights, cohorts):
    values, cross = query_values(ranks, validation)
    census = composition(ranks, primary)
    return dict(
        census={**census, "recording_coverage": census["unique_recordings"] / census["seeds"]},
        validation=dict(metrics=dict(zip(METRICS, values.mean(axis=0).tolist())), cross_relevance=cross,
                        paired_vs={key: intervals(values, reference, weights)
                                   for key, reference in control_scores.items()}),
        cohorts=cohort_report(ranks, primary, cohorts, validation),
    )


def expansion_gate(result, reference):
    current = result["census"]
    base = reference["census"]
    differences = [result["validation"]["metrics"]["ndcg"] - reference["validation"]["metrics"]["ndcg"],
                   current["cross_rate"] - base["cross_rate"],
                   current["primary_diversity"] - base["primary_diversity"]]
    return (min(differences) >= 0 and max(differences) > 0
            and (current["short"] - base["short"]) / base["seeds"] <= .05)


def load_inputs(protocol, candidate_path):
    for file, digest in protocol["pins"].items():
        if sha256(Path(file)) != digest:
            raise ValueError(f"Pinned input changed: {file}")
    pins = read_json(Path("deploy/release.json"))["files"]
    model_hash = pins["model/manifest.json"]["sha256"]
    release, catalog = load_catalog(CATALOG, pins)
    if release["content_sha256"] != protocol["catalog_content_sha256"] or model_hash != protocol["stage7_model_manifest_sha256"]:
        raise ValueError("Catalog or model differs from the MMR protocol")
    artifact = Artifact(ARTIFACT, model_hash)
    print("Verifying the train-only database and frozen validation queries", flush=True)
    model, decision = verified_model()
    manifest = decision["frozen_manifest"]
    query_hash = protocol["validation_query_sha256"]
    if (manifest["training_database_sha256"] != protocol["training_database_sha256"]
            or manifest["query_artifact_sha256"]["validation"] != query_hash
            or not np.array_equal(model.ids, artifact.arrays["ids"])
            or not np.array_equal(model.counts, artifact.arrays["support"])):
        raise ValueError("Training or query pins differ")
    config = RankingExperiment(candidate_path, protocol["candidate_export_sha256"], Policy(), max(protocol["depths"]))
    arrays = load_rows(config, artifact, release, model_hash)
    validate_edges(arrays, artifact)
    return artifact, model, release, dict(sorted(catalog.items())), arrays, queries(
        SUPPORT / "validation-queries.jsonl", query_hash, model)


def evaluate(candidate_path):
    protocol = read_json(PROTOCOL)
    bootstrap = protocol["bootstrap"]
    if (protocol["schema_version"] != 1 or protocol["max_k"] != K
            or (bootstrap["seed"], bootstrap["replicates"]) != (BOOTSTRAP_SEED, BOOTSTRAP_REPLICATES)):
        raise ValueError("Unsupported experiment protocol")
    artifact, model, release, catalog, arrays, all_queries = load_inputs(protocol, candidate_path)
    phase1, phase2 = read_json(BASELINE), read_json(PHASE2)
    sample_manifest = json.dumps(phase1["sample_manifest"], sort_keys=True, separators=(",", ":")).encode()
    if hash_bytes(sample_manifest).hexdigest() != protocol["sample_manifest_sha256"]:
        raise ValueError("Frozen stratified seed manifest differs")
    indices = {key: model.index(key) for key in catalog}
    positions = {i: row for row, i in enumerate(indices.values())}
    if not np.array_equal(arrays["seeds"], list(positions)):
        raise ValueError("Export seed ordering or membership differs")
    identities = {i: Identity(catalog[key]["canonical_recording_id"], credits(catalog[key])) for key, i in indices.items()}
    support = model.counts
    cohorts = groups(catalog, {key: int(support[i]) for key, i in indices.items()})
    artist_ids = {a: i for i, a in enumerate(sorted({v.artists[0] for v in identities.values()}))}
    primary = np.full(len(model.ids), -1, dtype=np.int32)
    for i, identity in identities.items():
        primary[i] = artist_ids[identity.artists[0]]
    sample = [positions[indices[row["recording_id"]]] for row in phase1["sample_manifest"]]
    validation = [(positions[i], targets) for i, targets in all_queries if i in positions]
    actual = dict(catalog_seeds=len(catalog), sample_seeds=len(sample), validation_queries=len(validation),
                  validation_distinct_seeds=len({i for i, _ in validation}),
                  full_eligible_target_pairs=sum(len(targets) for _, targets in validation),
                  v3_target_pairs=sum(i in positions for _, targets in validation for i in targets))
    if actual != protocol["expected"]:
        raise ValueError("Validation denominators differ from the frozen protocol")
    print("Checking default and explicit Most Similar against the pinned V3 census", flush=True)
    raw = verify_explicit_legacy(artifact, release, catalog, indices)
    _, legacy = legacy_ranks(raw[K], indices, identities)
    cases = {(depth, name, weight): Experiment(len(catalog)) for depth in protocol["depths"]
             for name in protocol["ablations"] for weight in protocol["weights"]}
    pool_stats = {(d, n): dict(eligible=0, max_original_rank=0, unique=set(), reasons=Counter())
                  for d in protocol["depths"] for n in protocol["ablations"]}
    pair_times, pair_nnz = [], []
    anchor_rows = set(phase1["anchors"])
    examples = {}
    for row, (key, i) in enumerate(indices.items()):
        edges = tuple(Candidate(int(j), float(score), int(shared), int(rank)) for j, score, shared, rank in
                      zip(arrays["neighbors"][row], arrays["scores"][row], arrays["shared"][row],
                          arrays["original_ranks"][row]) if j >= 0)
        prepared = prepare(i, identities[i], edges, identities, support)
        mapping = {entry.edge.index: j for j, entry in enumerate(prepared)}
        started = perf_counter_ns()
        pair = pair_redundancy(model.matrix, support, [edge.index for edge in edges], protocol["min_pair_overlap"])
        pair_times.append(elapsed(started))
        pair_nnz.append(pair.nnz)
        for depth in protocol["depths"]:
            for name in protocol["ablations"]:
                selection = select_candidates(prepared, POLICIES[name], float(artifact.arrays["scores"][i, 0]), depth, limit=depth)
                pool = selection.rows
                locations = [mapping[item.edge.index] for item in pool]
                redundancy = pair[locations][:, locations]
                artist_edges = artist_neighbors(pool) if name == "artist_overlap_penalty" else None
                stats = pool_stats[depth, name]
                stats["eligible"] += len(pool)
                stats["unique"].update(entry.edge.index for entry in pool)
                stats["reasons"].update(selection.reasons)
                if pool:
                    stats["max_original_rank"] = max(stats["max_original_rank"], pool[-1].edge.original_rank)
                for weight in protocol["weights"]:
                    started = perf_counter_ns()
                    selected = rerank(pool, redundancy, weight, artist_edges=artist_edges,
                                      artist_floor=protocol["artist_overlap_floor"])
                    duration = elapsed(started)
                    if weight == 1 and selected != pool[:K]:
                        raise ValueError("Relevance endpoint failed to reproduce the fixed candidate prefix")
                    cases[depth, name, weight].record(row, selected, selection.pool_cross, duration)
                    if key in anchor_rows and depth == 100 and name == "uncapped":
                        examples[str(weight)] = [
                            dict(display_position=p + 1, title=catalog[model.ids[r.edge.index].decode()]["title"],
                                 original_score=r.edge.score, original_global_rank=r.edge.original_rank, relation=r.relation)
                            for p, r in enumerate(selected)]
        if (row + 1) % 1000 == 0:
            print(f"Reranked {row + 1}/{len(catalog)} seeds", flush=True)
    controls = {"legacy": legacy} | {name: cases[case].ranks for name, case in CONTROL_VARIANTS.items()}
    check_controls(controls, phase2, validation, primary)
    weights = bootstrap_weights(len(validation))
    control_scores = {name: query_values(ranks, validation)[0] for name, ranks in controls.items()}
    control_reports = {name: summarize(ranks, validation, primary, control_scores, weights, cohorts)
                       for name, ranks in controls.items()}
    reports = {}
    for (depth, name, weight), case in cases.items():
        result = summarize(case.ranks, validation, primary, control_scores, weights, cohorts)
        sample_hits = int((case.ranks.pool_cross[sample] >= protocol["gates"]["min_cross_artist_candidates"]).sum())
        timings = latency(case.times)
        checks = gates(result["census"], control_reports["legacy"]["census"], result["validation"],
                       control_scores["legacy"][:, 0].mean(), sample_hits, len(sample))
        checks["dominates_expansion"] = expansion_gate(result, control_reports["expanded"])
        checks["prepared_selector_p95"] = timings["p95_ms"] <= protocol["gates"]["prepared_selector_p95_ms"]
        checks["candidate_bytes"] = candidate_path.stat().st_size <= protocol["gates"]["candidate_bytes"]
        reports[f"{depth}/{name}/{weight:g}"] = dict(
            **result, gates=checks, sample_seeds_with_five_cross=sample_hits, display_positions=case.diagnostics(),
            selector_ms=timings)
    metadata = {f"{depth}/{name}": dict(eligible_edges=r["eligible"], deepest_global_rank=r["max_original_rank"],
                                       distinct_recordings=len(r["unique"]), pool_coverage=len(r["unique"]) / len(catalog),
                                       attrition=dict(r["reasons"]))
                for (depth, name), r in pool_stats.items()}
    qualified = [name for name, value in reports.items() if not name.endswith("/1") and all(value["gates"].values())]
    return dict(
        schema_version=1, protocol_sha256=sha256(PROTOCOL), frozen_inputs=actual, release=release,
        code_sha256={name: sha256(Path(name)) for name in ("ml/mmr.py", "ml/evaluate_mmr.py")},
        legacy_parity_cases=2 * len(catalog), perfect_relevance_endpoint_checks=len(catalog) * len(pool_stats),
        controls=control_reports, pools=metadata, experiments=reports, qualified=qualified, anchor_examples=examples,
        performance=dict(candidate_bytes=candidate_path.stat().st_size, max_graph_nonzeros=max(pair_nnz),
                         sparse_graph_ms=latency(pair_times), peak_process_bytes=peak_process_bytes()),
        environment=dict(os=platform.platform(), machine=platform.machine(), python=platform.python_version(),
                         numpy=np.__version__, scipy=scipy.__version__),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, default=DEFAULT_EXPORT)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh report path")
    result = json.dumps(evaluate(args.candidates), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(result + "\n")


if __name__ == "__main__":
    main()
