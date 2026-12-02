"""Evaluate Phase 2 offline against pinned V3 and frozen validation queries."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import platform
import sys
from time import perf_counter_ns
from types import SimpleNamespace
from uuid import UUID

import numpy as np
import scipy
from starlette.datastructures import QueryParams

from backend.main import create_app
from ml.artist_candidates import Identity, Policy, prepare, retrieve, select_candidates, select_prefixes
from ml.audit_support import sha256
from ml.benchmark_recommendations import ARTIFACT, CATALOG, credits, elapsed, latency, load_catalog, read_json
from ml.evaluate import BOOTSTRAP_REPLICATES, BOOTSTRAP_SEED, queries
from ml.inspect_spark import peak_process_bytes
from ml.recommend import K
from ml.run_stage7 import SUPPORT, verified_model
from ml.serving_artifact import Artifact

BASELINE = Path("benchmarks/recommendation_baseline/baseline.json")
DEPTHS = (50, 100, 200, 500)
STRATEGIES = ("global_first", "v3_constrained")
METRICS = ("ndcg", "recall", "precision")
PHASE_ONE_COMMIT = "b374d1f80f1bee0ed3b7b921a8b5fa1564d47e6f"


def policy_grid():
    policies = {"expanded": Policy(), "exclude": Policy(exclude_seed_artists=True)}
    for accounting in ("primary", "all"):
        for cap in (1, 2, 3):
            policies[f"cap_{accounting}_{cap}"] = Policy(artist_cap=cap, cap_accounting=accounting)
            policies[f"exclude_cap_{accounting}_{cap}"] = Policy(True, cap, accounting)
        for floor in (.25, .5):
            policies[f"cap_{accounting}_2_ratio_{floor}"] = Policy(False, 2, accounting, floor)
    for floor in (.25, .5):
        policies[f"exclude_ratio_{floor}"] = Policy(exclude_seed_artists=True, min_score_ratio=floor)
        policies[f"exclude_cap_all_2_ratio_{floor}"] = Policy(True, 2, "all", floor)
    return policies


class SnapshotCatalog:
    def __init__(self, catalog):
        self.rows = catalog

    def get(self, recording_id):
        return self.rows.get(recording_id)

    def get_many(self, recordings):
        return {i: self.rows[i] for i in recordings if i in self.rows}


def verify_legacy(artifact, release, catalog, indices):
    """Call the real route with a pinned snapshot and verify IDs, ranks and counts."""
    endpoint = next(r.endpoint for r in create_app().routes if r.path == "/v1/recommendations/{recording_id}")
    state = SimpleNamespace(artifact=artifact, release=release, catalog=SnapshotCatalog(catalog))
    request = SimpleNamespace(query_params=QueryParams())
    raw = {}
    for k in (5, K):
        raw[k] = []
        for recording_id, location in indices.items():
            items = [artifact.arrays["ids"][i].decode() for i in artifact.arrays["neighbors"][location, :k] if i >= 0]
            expected = [(i, candidate) for i, candidate in enumerate(items, 1) if candidate in catalog]
            body = endpoint(UUID(recording_id), request, limit=k, state=state)
            status = "no_connections" if not items else "ok" if len(expected) == k else "limited"
            if ([(row["rank"], row["recording_id"]) for row in body["results"]] != expected
                    or body["status"] != status or body["requested_limit"] != k
                    or body["model_result_count"] != len(items)
                    or body["omitted_metadata_count"] != len(items) - len(expected)):
                raise ValueError(f"Legacy endpoint parity failed for {recording_id} at K={k}")
            raw[k].append(items)
    return raw


def groups(catalog, supports):
    catalog_credit = {recording: credits(track) for recording, track in catalog.items()}
    discographies = Counter(artists[0] for artists in catalog_credit.values())
    support = np.asarray([supports[recording] for recording in catalog])
    size = np.asarray([discographies[artists[0]] for artists in catalog_credit.values()])
    multi = np.asarray([len(artists) > 1 for artists in catalog_credit.values()])
    return {
        "support_5_19": support < 20, "support_20_99": (support >= 20) & (support < 100),
        "support_100_plus": support >= 100, "discography_1_5": size < 6,
        "discography_6_30": (size >= 6) & (size < 31), "discography_31_plus": size >= 31,
        "single_credit": ~multi, "multiple_credits": multi,
    }


class Rankings:
    def __init__(self, n):
        self.indices = np.full((n, K), -1, dtype=np.int32)
        self.cross = np.zeros((n, K), dtype=bool)
        self.pool_cross = np.zeros(n, dtype=np.int32)
        self.reasons = Counter()
        self.max_selected_original_rank = 0

    def record(self, i, selection):
        rows = selection.rows
        self.indices[i, :len(rows)] = [row.edge.index for row in rows]
        self.cross[i, :len(rows)] = [row.relation == "cross" for row in rows]
        self.pool_cross[i] = selection.pool_cross
        self.reasons.update(selection.reasons)
        if rows:
            self.max_selected_original_rank = max(self.max_selected_original_rank, rows[-1].edge.original_rank)


def composition(ranks, primary, keep=slice(None), k=K):
    indices = ranks.indices[keep]
    visible = indices >= 0
    distinct_artists = np.sort(np.where(visible, primary[indices], -1), axis=1)
    distinct = distinct_artists >= 0
    distinct[:, 1:] &= distinct_artists[:, 1:] != distinct_artists[:, :-1]
    lengths = visible.sum(axis=1)
    slots = int(lengths.sum())
    cross = int(ranks.cross[keep].sum())
    return dict(seeds=len(indices), slots=slots, cross=cross, cross_rate=cross / slots if slots else None,
                primary_diversity=int(distinct.sum()) / slots if slots else None,
                unique_recordings=int(len(np.unique(indices[visible]))),
                unique_primary_artists=int(len(np.unique(distinct_artists[distinct]))),
                short=int((lengths < k).sum()), empty=int((lengths == 0).sum()))


def query_values(ranks, validation):
    """Return per-query metrics on identical original targets, plus cross-artist counters."""
    discounts = 1 / np.log2(np.arange(2, K + 2))
    values = np.empty((len(validation), len(METRICS)))
    cross_targets, cross_slots = 0, 0
    for i, (row, targets) in enumerate(validation):
        hits = np.asarray([item in targets for item in ranks.indices[row]])
        count = int(hits.sum())
        cross_targets += int((hits & ranks.cross[row]).sum())
        cross_slots += int(ranks.cross[row].sum())
        values[i] = (hits @ discounts / discounts[:min(K, len(targets))].sum(),
                     count / len(targets), count / K)
    return values, dict(cross_artist_hits=cross_targets, known_cross_artist_returned=cross_slots,
                        per_known_cross_slot=cross_targets / cross_slots if cross_slots else None,
                        per_requested_slot=cross_targets / (len(validation) * K))


def legacy_ranks(raw, indices, identities):
    original, compact = Rankings(len(indices)), Rankings(len(indices))
    for row, (seed, ids) in enumerate(zip(indices.values(), raw)):
        selected = [(pos, indices[recording_id]) for pos, recording_id in enumerate(ids) if recording_id in indices]
        seed_artists = set(identities[seed].artists)
        for display, (pos, index) in enumerate(selected):
            cross = not seed_artists.intersection(identities[index].artists)
            original.indices[row, pos], original.cross[row, pos] = index, cross
            compact.indices[row, display], compact.cross[row, display] = index, cross
    return original, compact


def bootstrap_weights(size):
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    return np.asarray([np.bincount(rng.integers(size, size=size), minlength=size)
                       for _ in range(BOOTSTRAP_REPLICATES)], dtype=float) / size


def validation_report(values, comparator, weights, cross_precision):
    paired = values - comparator
    intervals = np.percentile(weights @ paired, (2.5, 97.5), axis=0)
    return dict(metrics=dict(zip(METRICS, values.mean(axis=0).tolist())),
                queries_with_hit=int((values[:, 1] > 0).sum()),
                paired_vs_legacy_compact={key: dict(delta=float(paired[:, i].mean()),
                                                    low=float(intervals[0, i]), high=float(intervals[1, i]))
                                          for i, key in enumerate(METRICS)},
                cross_relevance=cross_precision)


def gates(stats, baseline, validation, legacy_ndcg, sample_hits, sample_size):
    def delta(key):
        return stats[key] - baseline[key] if stats[key] is not None else -1.0

    return dict(cross_gain=delta("cross_rate") >= .10, diversity_gain=delta("primary_diversity") >= .05,
                validation_ndcg=validation["metrics"]["ndcg"] >= .95 * float(legacy_ndcg),
                sample_cross_supply=sample_hits >= .90 * sample_size,
                short_lists=(stats["short"] - baseline["short"]) / baseline["seeds"] <= .05)


def export_reference(path, candidates, identities, depth, release, model_hash):
    """Serialize an immutable V3-only experiment, with original ranks for diagnostics."""
    n = len(candidates)
    ids = np.full((n, depth), -1, dtype=np.int32)
    scores = np.zeros((n, depth), dtype=np.float64)
    counts, ranks = np.zeros_like(ids), np.zeros_like(ids)
    seeds = np.fromiter(identities, dtype=np.int32, count=n)
    for row, pool in enumerate(candidates):
        for col, item in enumerate(pool[:depth]):
            ids[row, col], scores[row, col], counts[row, col], ranks[row, col] = (
                item.index, item.score, item.shared, item.original_rank)
    manifest = dict(schema=1, depth=depth, strategy="v3_constrained",
                    catalog_version=release["catalog_version"], model_sha256=model_hash,
                    index_basis="pinned serving artifact ids.npy")
    with path.open("xb") as stream:
        np.savez(stream, manifest=json.dumps(manifest), seeds=seeds, neighbors=ids, scores=scores,
                 shared=counts, original_ranks=ranks)
    return dict(bytes=path.stat().st_size, sha256=sha256(path), **manifest)


def benchmark(export_path):
    frozen = read_json(BASELINE)
    pins = read_json(Path("deploy/release.json"))["files"]
    model_hash = pins["model/manifest.json"]["sha256"]
    artifact = Artifact(ARTIFACT, model_hash)
    release, catalog = load_catalog(CATALOG, pins)
    catalog = dict(sorted(catalog.items()))
    if release != frozen["catalog"] or model_hash != frozen["artifact"]["manifest_sha256"]:
        raise ValueError("Phase 1 serving pins differ")
    print("Verifying the model and frozen validation split", flush=True)
    model, decision = verified_model()
    manifest = decision["frozen_manifest"]
    if (manifest["training_database_sha256"] != frozen["dataset"]["training_index_sha256"]
            or not np.array_equal(model.ids, artifact.arrays["ids"])
            or not np.array_equal(model.counts, artifact.arrays["support"])):
        raise ValueError("Phase 1 training inputs differ")
    indices = {i: model.index(i) for i in catalog}
    supports = {i: int(model.counts[p]) for i, p in indices.items()}
    identities = {p: Identity(catalog[i]["canonical_recording_id"], credits(catalog[i])) for i, p in indices.items()}
    member = np.zeros(len(model.ids), dtype=bool)
    member[list(identities)] = True
    positions = {seed: row for row, seed in enumerate(identities)}
    primary = np.full(len(model.ids), -1, dtype=np.int32)
    artists = {a: i for i, a in enumerate(sorted({identity.artists[0] for identity in identities.values()}))}
    for seed, identity in identities.items():
        primary[seed] = artists[identity.artists[0]]
    sample = np.asarray([positions[indices[row["recording_id"]]] for row in frozen["sample_manifest"]])
    validation_hash = manifest["query_artifact_sha256"]["validation"]
    validation_rows = queries(SUPPORT / "validation-queries.jsonl", validation_hash, model)
    validation = [(positions[seed], targets) for seed, targets in validation_rows if seed in positions]
    if not validation:
        raise ValueError("Frozen validation contains no V3 seeds")
    weights = bootstrap_weights(len(validation))
    cohorts = groups(catalog, supports)
    print("Checking legacy route parity across every V3 seed at K=5 and K=10", flush=True)
    raw = verify_legacy(artifact, release, catalog, indices)
    original, compact = legacy_ranks(raw[K], indices, identities)
    baseline = composition(compact, primary)
    _, compact_five = legacy_ranks(raw[5], indices, identities)
    for k, stats in ((5, composition(compact_five, primary, k=5)), (K, baseline)):
        for key, expected in (("cross_rate", "cross_artist_rate"), ("primary_diversity", "primary_artist_diversity"),
                              ("short", "short"), ("empty", "empty")):
            if stats[key] != frozen["serving_census"][str(k)]["served"][expected]:
                raise ValueError(f"Phase 1 census mismatch at K={k}: {key}")
    old_values, old_cross = query_values(compact, validation)
    original_values, original_cross = query_values(original, validation)

    policies = policy_grid()
    outputs = {(strategy, depth, name): Rankings(len(indices))
               for strategy in STRATEGIES for depth in DEPTHS for name in policies}
    max_ranks = {(strategy, depth): 0 for strategy in STRATEGIES for depth in DEPTHS}
    reference, lookup_times, profile_inputs = [], [], {}
    sample_rows = set(sample.tolist())
    floor_times = {strategy: [] for strategy in STRATEGIES}
    profile_policy = Policy(artist_cap=2, cap_accounting="all", min_score_ratio=.25)
    anchors = {}
    for row, (seed, identity) in enumerate(identities.items()):
        started = perf_counter_ns()
        global_pool, v3_pool = retrieve(model, seed, artifact.manifest["lambda"], member, max(DEPTHS))
        lookup_times.append(elapsed(started))
        if export_path:
            reference.append(v3_pool[:100])
        neighbors = artifact.arrays["neighbors"][seed]
        top = global_pool[:K]
        if ([r.index for r in top] != neighbors[neighbors >= 0].tolist()
                or [r.shared for r in top] != artifact.arrays["shared"][seed, :len(top)].tolist()
                or not np.allclose([r.score for r in top], artifact.arrays["scores"][seed, :len(top)],
                                   rtol=1e-12, atol=0)):
            raise ValueError(f"Offline score and rank parity failed for model row {seed}")
        best = top[0].score if top else 0.0
        if model.ids[seed].decode() in frozen["anchors"]:
            anchors[seed] = (v3_pool, best)
        for strategy, pool in zip(STRATEGIES, (global_pool, v3_pool)):
            prepared = prepare(seed, identity, pool, identities, model.counts)
            if row in sample_rows:
                profile_inputs.setdefault(strategy, []).append((prepared, best))
            started = perf_counter_ns()
            select_candidates(prepared, profile_policy, best, 100)
            floor_times[strategy].append(elapsed(started))
            for depth in DEPTHS:
                if pool:
                    max_ranks[strategy, depth] = max(max_ranks[strategy, depth],
                                                     pool[min(depth, len(pool)) - 1].original_rank)
            for name, policy in policies.items():
                for depth, result in select_prefixes(prepared, policy, best, DEPTHS).items():
                    outputs[strategy, depth, name].record(row, result)
        if (row + 1) % 500 == 0:
            print(f"Evaluated {row + 1}/{len(indices)} V3 seeds", flush=True)

    comparisons = {}
    shortlist = []
    for (strategy, depth, name), ranked in outputs.items():
        key = f"{strategy}/{depth}/{name}"
        stats = composition(ranked, primary)
        values, cross_precision = query_values(ranked, validation)
        scores = validation_report(values, old_values, weights, cross_precision)
        enough = int((ranked.pool_cross[sample] >= 5).sum())
        ten = int((ranked.pool_cross[sample] >= 10).sum())
        if name == "expanded":
            source = "catalog_constrained" if strategy == "v3_constrained" else strategy
            recorded = frozen["sampled_depths"][str(depth)][source]
            if (enough != recorded["seeds_with_at_least_5_cross"]
                    or ten != recorded["seeds_with_at_least_10_cross"]):
                raise ValueError(f"Phase 1 candidate supply mismatch: {key}")
        gate = gates(stats, baseline, scores, old_values[:, 0].mean(), enough, len(sample))
        comparisons[key] = dict(census=stats, validation=scores, gates=gate, sample_seeds_with_five_cross=enough,
                                sample_seeds_with_ten_cross=ten,
                                max_pool_original_rank=max_ranks[strategy, depth],
                                max_selected_original_rank=ranked.max_selected_original_rank,
                                attrition=dict(ranked.reasons))
        policy = policies[name]
        if policy.artist_cap and not policy.exclude_seed_artists and all(gate.values()):
            shortlist.append((depth, -scores["metrics"]["ndcg"], name, strategy, key))
    winner = min(shortlist)[-1] if shortlist else None
    winner_profile = profile_selection(winner, policies, profile_inputs) if winner else None
    detail_keys = {key for key in (winner, "v3_constrained/100/expanded", "v3_constrained/100/exclude",
                                  "v3_constrained/100/exclude_cap_all_2_ratio_0.5") if key}
    legacy_cohorts = cohort_report(compact, primary, cohorts, validation)
    detail = {}
    for key in sorted(detail_keys):
        strategy, depth, name = key.split("/")
        ranked = outputs[strategy, int(depth), name]
        detail[key] = cohort_report(ranked, primary, cohorts, validation)
    examples = anchor_examples(anchors, identities, policies, model, catalog, winner)
    export = export_reference(export_path, reference, identities, 100, release, model_hash) if export_path else None
    return dict(
        schema_version=1, phase_one_commit=PHASE_ONE_COMMIT, phase_one_baseline_sha256=sha256(BASELINE),
        code_sha256={name: sha256(Path(name)) for name in ("ml/artist_candidates.py", "ml/evaluate_artist_candidates.py")},
        catalog=release, model_manifest_sha256=model_hash, dataset_version=decision["dataset_version"],
        training_sha256=manifest["training_database_sha256"], validation_query_sha256=validation_hash,
        configuration=dict(depths=DEPTHS, policies={name: asdict(policy) for name, policy in policies.items()},
                           sample_seeds=len(sample), k=K, bootstrap_replicates=BOOTSTRAP_REPLICATES,
                           bootstrap_seed=BOOTSTRAP_SEED),
        parity=dict(endpoint_cases=2 * len(indices), training_rows=len(indices), k=(5, 10),
                    comparison="Real handler with pinned catalog snapshot; no HTTP or PostgreSQL"),
        validation=dict(all_scorable=len(validation_rows), queries=len(validation),
                        distinct_seeds=len({row for row, _ in validation}),
                        total_model_target_pairs=sum(len(t) for _, t in validation),
                        total_v3_target_pairs=sum(int(member[i]) for _, t in validation for i in t)),
        legacy=dict(census=baseline, cohorts=legacy_cohorts,
                    compact=validation_report(old_values, old_values, weights, old_cross),
                    original_rank=validation_report(original_values, old_values, weights, original_cross)),
        comparisons=comparisons, cohort_details=detail, balanced_winner=winner, examples=examples,
        timing=dict(offline_retrieval=latency(lookup_times),
                    selection_cap_all_2_floor_025_depth_100={s: latency(t) for s, t in floor_times.items()},
                    balanced_winner_selection=winner_profile,
                    peak_process_memory_bytes=peak_process_bytes()),
        environment=dict(os=platform.platform(), machine=platform.machine(), python=platform.python_version(),
                         numpy=np.__version__, scipy=scipy.__version__),
        experimental_export=export,
    )


def cohort_report(ranked, primary, cohorts, validation):
    output = {}
    for cohort, mask in cohorts.items():
        rows = [(row, targets) for row, targets in validation if mask[row]]
        values, _ = query_values(ranked, rows)
        output[cohort] = dict(census=composition(ranked, primary, mask),
                              validation_queries=len(rows),
                              validation_ndcg=float(values[:, 0].mean()) if rows else None)
    return output


def profile_selection(key, policies, inputs):
    strategy, depth, name = key.split("/")
    samples = []
    for prepared, best in inputs[strategy]:
        started = perf_counter_ns()
        select_candidates(prepared, policies[name], best, int(depth))
        samples.append(elapsed(started))
    return latency(samples)


def anchor_examples(anchors, identities, policies, model, catalog, winner):
    output = {}
    options = {"strict_reference": (100, "exclude_cap_all_2_ratio_0.5")}
    if winner:
        strategy, depth, name = winner.split("/")
        if strategy == "v3_constrained":
            options["balanced_winner"] = (int(depth), name)
    for seed, (pool, best) in anchors.items():
        prepared = prepare(seed, identities[seed], pool, identities, model.counts)
        examples = {}
        for tag, (depth, name) in options.items():
            result = select_candidates(prepared, policies[name], best, depth)
            examples[tag] = [dict(title=catalog[model.ids[r.edge.index].decode()]["title"],
                                  display_position=i, original_rank=r.edge.original_rank,
                                  score=r.edge.score, relation=r.relation)
                             for i, r in enumerate(result.rows, 1)]
        output[model.ids[seed].decode()] = examples
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--experimental-export", type=Path)
    args = parser.parse_args()
    if args.experimental_export and args.output.resolve() == args.experimental_export.resolve():
        parser.error("The report and export require different paths")
    for path in filter(None, (args.output, args.experimental_export)):
        if path.exists():
            parser.error(f"Output already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
    report = benchmark(args.experimental_export)
    encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded + "\n")


if __name__ == "__main__":
    main()
