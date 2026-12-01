"""Offline artist-diversity audit of the pinned serving artifact and training index."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import platform
import random
from statistics import mean
import subprocess
import sys
from time import perf_counter_ns

import numpy as np
import scipy

from backend.catalog import Catalog, content_hash
from ml.audit_support import sha256
from ml.evaluate import metrics as frozen_metrics, queries
from ml.inspect_spark import peak_process_bytes
from ml.recommend import top_k
from ml.run_stage7 import DECISION, SUPPORT, verified_model
from ml.serving_artifact import Artifact

CATALOG = Path("data/processed/catalog-gap-repair-v3")
ARTIFACT = Path("artifacts/stage-7-cf-v1")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_catalog(directory, release_pin):
    release_path = directory / "release.json"
    if sha256(release_path) != release_pin["catalog/release.json"]["sha256"]:
        raise ValueError("Catalog release differs from deploy/release.json")
    release = read_json(release_path)
    rows = read_json(directory / "recordings.json")
    if (len(rows) != release["recording_count"] or content_hash(rows) != release["content_sha256"]
            or release["model_manifest_sha256"] != release_pin["model/manifest.json"]["sha256"]):
        raise ValueError("Catalog contents or model binding differ from the pinned release")
    catalog = {row["recording_id"]: Catalog.track(row) for row in rows}
    if len(catalog) != len(rows):
        raise ValueError("Duplicate recording ID in release")
    return release, catalog


def credits(track):
    return tuple(dict.fromkeys(c["artist_id"] for c in track["artist_credits"]))


def relation(seed_credits, candidate):
    candidate_credits = credits(candidate) if candidate else ()
    if not seed_credits or not candidate_credits:
        return "unknown"
    return "same" if set(seed_credits).intersection(candidate_credits) else "cross"


def summarize_lists(lists, catalog, requested):
    """Pool counts over all seed lists, with unknown artist identity explicit."""
    counts = Counter()
    unique_tracks, unique_artists = set(), set()
    list_lengths = []
    for seed, ids in lists:
        seed_credits = credits(catalog[seed])
        list_lengths.append(len(ids))
        primary = {credits(catalog[i])[0] for i in ids if i in catalog and credits(catalog[i])}
        counts["within_list_unique_primary_sum"] += len(primary)
        counts["duplicate_recording_slots"] += len(ids) - len(set(ids))
        counts["seed_slots"] += ids.count(seed)
        counts["duplicate_canonical_slots"] += sum(i in catalog for i in ids) - len({
            catalog[i]["canonical_recording_id"] for i in ids if i in catalog})
        per_seed = Counter(relation(seed_credits, catalog.get(i)) for i in ids)
        counts.update(per_seed)
        counts["majority_same_artist_lists"] += 2 * per_seed["same"] > len(ids)
        counts["all_same_artist_lists"] += bool(ids) and per_seed["same"] == len(ids)
        unique_tracks.update(ids)
        unique_artists.update(primary)
    total = sum(list_lengths)
    known = counts["same"] + counts["cross"]
    return dict(
        seeds=len(list_lengths), slots=total, same=counts["same"], cross=counts["cross"],
        unknown=counts["unknown"], same_artist_rate=counts["same"] / total if total else None,
        cross_artist_rate=counts["cross"] / total if total else None,
        same_artist_rate_known=counts["same"] / known if known else None,
        cross_artist_rate_known=counts["cross"] / known if known else None,
        primary_artist_diversity=(counts["within_list_unique_primary_sum"] / known if known else None),
        empty=sum(n == 0 for n in list_lengths),
        short=sum(n < requested for n in list_lengths),
        majority_same_artist_lists=counts["majority_same_artist_lists"],
        all_same_artist_lists=counts["all_same_artist_lists"],
        duplicate_recording_slots=counts["duplicate_recording_slots"],
        duplicate_canonical_slots=counts["duplicate_canonical_slots"], seed_slots=counts["seed_slots"],
        unique_recordings=len(unique_tracks), unique_primary_artists=len(unique_artists),
        serving_catalog_coverage=len(unique_tracks.intersection(catalog)) / len(catalog),
    )


def band(value, small, medium):
    return "low" if value <= small else "medium" if value <= medium else "high"


def select_seeds(catalog, supports, sample_size, random_seed, anchors):
    """Round-robin deterministic strata, keeping purpose-selected anchors separate."""
    artist_sizes = Counter(credits(track)[0] for track in catalog.values())
    strata = defaultdict(list)
    for recording in sorted(catalog):
        track = catalog[recording]
        key = (band(supports[recording], 19, 99), band(artist_sizes[credits(track)[0]], 5, 30),
               "multi" if len(credits(track)) > 1 else "single")
        strata[key].append(recording)
    rng = random.Random(random_seed)
    for key in sorted(strata):
        rng.shuffle(strata[key])
    selected = []
    while len(selected) < min(sample_size, len(catalog)):
        for key in sorted(strata):
            if strata[key] and len(selected) < sample_size:
                selected.append((strata[key].pop(), key))
    return [dict(recording_id=i, support_band=key[0], discography_band=key[1], credits_band=key[2],
                 training_listeners=supports[i], primary_artist_serving_tracks=artist_sizes[credits(catalog[i])[0]])
            for i, key in selected], sorted(set(anchors))


def diagnostic(model, seed, shrinkage, depths, serving_mask):
    """Recreate the train-only scoring formula; preserve thresholds and tie rule."""
    shared = (model.matrix[[seed]] @ model.transpose).tocsr()
    counts, candidates = shared.data, shared.indices
    eligible = (candidates != seed) & (counts >= 3)
    counts, candidates = counts[eligible], candidates[eligible]
    cosine = counts / np.sqrt(float(model.counts[seed]) * model.counts[candidates])
    scores = cosine * counts / (counts + shrinkage)
    known = serving_mask[candidates]
    global_order = top_k(candidates, scores, max(depths))
    serving_positions = np.flatnonzero(known)
    serving_order = serving_positions[top_k(candidates[known], scores[known], max(depths))]
    unshrunk_order = top_k(candidates, cosine, 10)
    return candidates, counts, scores, global_order, serving_order, unshrunk_order


def latency(samples):
    return dict(n=len(samples), median_ms=float(np.median(samples)),
                p95_ms=float(np.percentile(samples, 95)), max_ms=max(samples))


def elapsed(start):
    return (perf_counter_ns() - start) / 1_000_000


def serving_relevance(artifact, model, catalog_indices, decision, counts):
    """Frozen test queries with serving-catalog seeds; original rank holes score zero."""
    rows = queries(SUPPORT / "test-queries.jsonl",
                   decision["frozen_manifest"]["query_artifact_sha256"]["test"], model)
    depths = [k for k in counts if k <= artifact.manifest["k"]]
    results = {}
    for k in depths:
        model, api, compact, reachable, seeds = [], [], [], [], set()
        for seed, targets in rows:
            if not catalog_indices[seed]:
                continue
            seeds.add(seed)
            ranked = [int(i) for i in artifact.arrays["neighbors"][seed, :k] if i >= 0]
            visible = [i if catalog_indices[i] else -1 for i in ranked]
            model.append(relevance_at(ranked, targets, k))
            api.append(relevance_at(visible, targets, k))
            compact.append(relevance_at([i for i in visible if i >= 0], targets, k))
            reachable.append(sum(catalog_indices[i] for i in targets) / len(targets))
            if k == 10 and not np.allclose(model[-1], frozen_metrics(ranked, targets), rtol=1e-12, atol=0):
                raise ValueError("Benchmark relevance differs from original Stage 7 formula")
        if model:
            names = ("ndcg", "recall", "precision")
            results[str(k)] = dict(
                queries=len(model), distinct_seeds=len(seeds), all_scorable_queries=len(rows),
                model=dict(zip(names, np.mean(model, axis=0).tolist())),
                api_original_ranks=dict(zip(names, np.mean(api, axis=0).tolist())),
                api_compacted=dict(zip(names, np.mean(compact, axis=0).tolist())),
                mean_per_query_target_fraction_in_serving_catalog=mean(reachable),
            )
    return results


def relevance_at(ranked, relevant, k):
    hits = np.array([item in relevant for item in ranked])
    discount = 1 / np.log2(np.arange(2, k + 2))
    count = int(hits.sum())
    return (float(np.dot(hits, discount[:len(hits)]) / discount[:min(k, len(relevant))].sum()),
            count / len(relevant), count / k)


class FrozenIndex:
    """Index adapter for the existing frozen-query reader."""

    def __init__(self, artifact):
        self.arrays = artifact.arrays

    def index(self, recording):
        ids = self.arrays["ids"]
        value = recording.encode()
        position = int(np.searchsorted(ids, value))
        return position if position < len(ids) and ids[position] == value else None


def percentiles(values):
    if not len(values):
        return None
    return dict(zip(("min", "median", "p95", "max"), np.percentile(values, [0, 50, 95, 100]).tolist()))


def summarize_depth(rows, catalog, depth):
    result = {}
    for name, order_key in (
        ("global_first", "global_order"),
        ("catalog_constrained", "serving_order"),
    ):
        lists, cross_counts, ratios, ranks = [], [], [], []
        for row in rows:
            order = row[order_key][:depth]
            ids = [row["ids"][p] for p in order]
            lists.append((row["seed"], ids))
            cross = [p for p in order if row["relations"][p] == "cross"]
            cross_counts.append(len(cross))
            if cross:
                ratios.append(row["scores"][cross[0]] / row["scores"][row["global_order"][0]])
                ranks.append(next(rank for rank, p in enumerate(order, 1) if p == cross[0]))
        result[name] = dict(
            composition=summarize_lists(lists, catalog, depth),
            cross_candidates=percentiles(cross_counts),
            seeds_with_at_least_5_cross=sum(n >= 5 for n in cross_counts),
            seeds_with_at_least_10_cross=sum(n >= 10 for n in cross_counts),
            best_cross_score_over_global_top_score=percentiles(ratios),
            best_cross_rank=percentiles(ranks),
        )
    return result


def benchmark(args):
    started = perf_counter_ns()
    print("Verifying frozen serving inputs", file=sys.stderr, flush=True)
    release_pin = read_json(Path("deploy/release.json"))["files"]
    model_hash = release_pin["model/manifest.json"]["sha256"]
    artifact = Artifact(args.artifact, model_hash)
    load_ms = elapsed(started)
    release, catalog = load_catalog(args.catalog, release_pin)
    index = FrozenIndex(artifact)
    arrays = artifact.arrays
    indices = {i: index.index(i) for i in catalog}
    if (any(i is None for i in indices.values()) or any(not credits(t) for t in catalog.values())):
        raise ValueError("Expected supported catalog tracks with verified artist credits")
    supports = {i: int(arrays["support"][p]) for i, p in indices.items()}
    mask = np.zeros(len(arrays["ids"]), dtype=bool)
    mask[list(indices.values())] = True
    anchors = [i for i, track in catalog.items() if track["title"].casefold() == "pink + white"
               and any(c["name"].casefold() == "frank ocean" for c in track["artist_credits"])]
    manifest, anchors = select_seeds(catalog, supports, args.sample_size, args.random_seed, anchors)
    model_lookup, snapshot_lookup, rankings, displayable = [], [], {}, {}
    for seed in sorted(catalog):
        started = perf_counter_ns()
        ids = [row["recording_mbid"] for row in artifact.recommend(seed)["items"]]
        model_lookup.append(elapsed(started))
        started = perf_counter_ns()
        displayable[seed] = {i for i in ids if i in catalog}
        snapshot_lookup.append(elapsed(started))
        rankings[seed] = ids
    baseline = {}
    for k in args.counts:
        if k > artifact.manifest["k"]:
            baseline[str(k)] = dict(unavailable="Artifact and API only support up to 10.")
            continue
        raw = [(seed, ids[:k]) for seed, ids in rankings.items()]
        api = [(seed, [i for i in ids if i in displayable[seed]]) for seed, ids in raw]
        baseline[str(k)] = dict(model=summarize_lists(raw, catalog, k),
                                served=summarize_lists(api, catalog, k))
    started = perf_counter_ns()
    print("Reconstructing the sparse model from the frozen training index", file=sys.stderr, flush=True)
    model, decision = verified_model()
    reconstruction_ms = elapsed(started)
    if not np.array_equal(model.ids, arrays["ids"]) or not np.array_equal(model.counts, arrays["support"]):
        raise ValueError("Training index and serving artifact differ")
    dataset = read_json(SUPPORT / "training-index.json")
    if dataset["database_sha256"] != decision["frozen_manifest"]["training_database_sha256"]:
        raise ValueError("Training statistics receipt differs from verified SQLite input")
    stats = dataset["statistics"]
    cells = stats["listeners"] * stats["recordings"]
    diagnostics, times = {}, []
    depths = sorted(set(args.depths) | {10})
    print("Measuring deeper candidate rankings and checking top-ten parity", file=sys.stderr, flush=True)
    for seed in dict.fromkeys([row["recording_id"] for row in manifest] + anchors):
        started = perf_counter_ns()
        candidates, counts, scores, global_order, serving_order, unshrunk = diagnostic(
            model, indices[seed], artifact.manifest["lambda"], depths, mask)
        times.append(elapsed(started))
        seed_index = indices[seed]
        top = global_order[:10]
        stored = arrays["neighbors"][seed_index]
        if (not np.array_equal(candidates[top], stored[stored >= 0])
                or not np.array_equal(counts[top], arrays["shared"][seed_index, :len(top)])
                or not np.allclose(scores[top], arrays["scores"][seed_index, :len(top)], rtol=1e-12, atol=0)):
            raise ValueError(f"Offline ranking does not reproduce artifact for {seed}")
        seed_credits = credits(catalog[seed])
        eligible = Counter(relation(seed_credits, catalog[arrays["ids"][i].decode()])
                           for i in candidates[mask[candidates]])
        eligible["unknown"] = len(candidates) - sum(eligible.values())
        positions = np.unique(np.concatenate((global_order, serving_order, unshrunk)))
        ids = [arrays["ids"][i].decode() for i in candidates[positions]]
        diagnostics[seed] = dict(
            seed=seed, ids=ids, scores=scores[positions], counts=counts[positions],
            candidates=candidates[positions], global_order=np.searchsorted(positions, global_order),
            serving_order=np.searchsorted(positions, serving_order),
            unshrunk=np.searchsorted(positions, unshrunk), eligible=eligible,
            relations=[relation(seed_credits, catalog.get(i)) for i in ids])
    sample = [diagnostics[row["recording_id"]] for row in manifest]
    primary = Counter(credits(track)[0] for track in catalog.values())
    artist_support = Counter()
    for recording, track in catalog.items():
        artist_support[credits(track)[0]] += supports[recording]
    cohorts = {}
    for field in ("support_band", "discography_band", "credits_band"):
        cohorts[field] = {group: summarize_lists(
            [(row["recording_id"], [i for i in rankings[row["recording_id"]] if i in catalog])
             for row in manifest if row[field] == group], catalog, 10)
            for group in sorted({row[field] for row in manifest})}
    examples = {}
    highest = sorted(sample, key=lambda row: (-sum(row["relations"][p] == "same" for p in row["global_order"][:10]),
                                               row["seed"]))
    sample_examples = [row["seed"] for row in highest[:3]]
    if highest:
        sample_examples.append(highest[-1]["seed"])
    for seed in dict.fromkeys(anchors + sample_examples):
        row = diagnostics[seed]
        order = row["global_order"]
        examples[seed] = dict(
            title=catalog[seed]["title"], artists=[c["name"] for c in catalog[seed]["artist_credits"]],
            global_top_10=[example_candidate(row, p, catalog, rank) for rank, p in enumerate(order[:10], 1)],
            first_cross_artist_at_depth=[
                example_candidate(row, p, catalog, rank)
                for rank, p in enumerate(order, 1) if row["relations"][p] == "cross"
            ][:5],
            first_catalog_constrained_cross_artist=[
                example_candidate(row, p, catalog, rank)
                for rank, p in enumerate(row["serving_order"], 1) if row["relations"][p] == "cross"
            ][:5],
        )
    co_listening = {}
    for group in ("same", "cross", "unknown"):
        edges = [(int(row["counts"][p]), float(row["scores"][p]),
                  int(arrays["support"][row["candidates"][p]]))
                 for row in sample for p in row["global_order"][:10] if row["relations"][p] == group]
        co_listening[group] = dict(
            top_10_edges=len(edges), shared_listeners=percentiles([v[0] for v in edges]),
            model_score=percentiles([v[1] for v in edges]),
            candidate_support=percentiles([v[2] for v in edges]),
            eligible_edges=sum(row["eligible"][group] for row in sample),
        )
    density = int(model.matrix.nnz) / (model.matrix.shape[0] * model.matrix.shape[1])
    if not args.skip_holdout:
        print("Measuring the frozen held-out co-listening proxy", file=sys.stderr, flush=True)
    relevance = None if args.skip_holdout else serving_relevance(artifact, model, mask, decision, args.counts)
    return dict(
        schema_version=1,
        configuration=dict(sample_size=args.sample_size, random_seed=args.random_seed, k=args.counts,
                           depths=args.depths, artifact=str(args.artifact), catalog=str(args.catalog),
                           held_out_evaluation=not args.skip_holdout),
        source_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        benchmark_source_sha256=sha256(Path(__file__)),
        artifact=dict(manifest_sha256=model_hash, **artifact.manifest), catalog=release,
        dataset=dict(
            version=decision["dataset_version"], training_index_sha256=dataset["database_sha256"],
            test_queries_sha256=decision["frozen_manifest"]["query_artifact_sha256"]["test"],
            **stats, training_binary_density=stats["binary_pairs"] / cells,
            eligible_binary_pairs=int(model.matrix.nnz), eligible_binary_density=density,
            serving_recordings=len(catalog), serving_eligible_fraction=len(catalog)/len(model.ids),
            serving_primary_artists=len(primary),
            serving_credit_artists=len({a for track in catalog.values() for a in credits(track)}),
            serving_distinct_canonical_recordings=len({t["canonical_recording_id"] for t in catalog.values()}),
            serving_missing_credit_tracks=sum(not credits(t) for t in catalog.values()),
            serving_multi_credit_tracks=sum(len(credits(t)) > 1 for t in catalog.values()),
            serving_tracks_per_primary_artist=percentiles(list(primary.values())),
            serving_support_by_primary_artist=percentiles(list(artist_support.values())),
            training_support=percentiles(arrays["support"]), serving_support=percentiles(list(supports.values())),
        ),
        environment=dict(os=platform.platform(), machine=platform.machine(), python=platform.python_version(),
                         numpy=np.__version__, scipy=scipy.__version__),
        timing=dict(cold_artifact_load_and_validation_ms=load_ms, model_reconstruction_ms=reconstruction_ms,
                    artifact_lookup=latency(model_lookup), snapshot_filter_only=latency(snapshot_lookup),
                    diagnostic_retrieval=latency(times), peak_process_memory_bytes=peak_process_bytes()),
        serving_census=baseline, sample_manifest=manifest, anchors=anchors, examples=examples,
        sample_cohorts=cohorts, sampled_co_listening=co_listening,
        sampled_depths={str(d): summarize_depth(sample, catalog, d) for d in depths},
        sampled_unshrunk_top_10=summarize_lists(
            [(row["seed"], [row["ids"][p] for p in row["unshrunk"]]) for row in sample], catalog, 10),
        relevance=relevance,
    )


def example_candidate(row, position, catalog, rank):
    recording = row["ids"][position]
    track = catalog.get(recording)
    return dict(rank=rank, recording_id=recording, title=track["title"] if track else None,
                artists=[c["name"] for c in track["artist_credits"]] if track else [],
                relation=row["relations"][position], score=float(row["scores"][position]),
                shared_training_listeners=int(row["counts"][position]))


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--artifact", type=Path, default=ARTIFACT)
    parser.add_argument("--sample-size", type=int, default=240)
    parser.add_argument("--random-seed", type=int, default=20261201)
    parser.add_argument("--counts", type=int, nargs="+", default=[5, 10, 20])
    parser.add_argument("--depths", type=int, nargs="+", default=[50, 100, 200, 500])
    parser.add_argument("--skip-holdout", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not 1 <= args.sample_size <= 500 or any(not 1 <= n <= 500 for n in args.counts + args.depths):
        parser.error("Sample size, counts and depths must be within 1–500.")
    args.counts, args.depths = sorted(set(args.counts)), sorted(set(args.depths))
    return args


def main():
    args = options()
    if args.output.exists():
        raise SystemExit("Output already exists. Choose a fresh path.")
    try:
        report = benchmark(args)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Benchmark failed: {error}") from None


if __name__ == "__main__":
    main()
