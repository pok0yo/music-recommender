"""Offline release evidence, with an optional steward-sealed final split."""
import argparse
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256 as hash_bytes
import json
from pathlib import Path
from time import perf_counter_ns
from uuid import UUID

import numpy as np

from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates
from ml.audit_support import sha256
from ml.benchmark_recommendations import elapsed, latency, read_json
from ml.evaluate_artist_candidates import Rankings, bootstrap_weights, gates, groups, legacy_ranks, query_values
from ml.evaluate_mmr import PROTOCOL as MMR_PROTOCOL, Experiment, expansion_gate, load_inputs, verify_explicit_legacy
from ml.inspect_spark import peak_process_bytes
from ml.mmr import artist_neighbors, pair_redundancy, rerank
from ml.recommend import K

PROTOCOL = Path("benchmarks/recommendation_phase5/protocol.json")
BASELINE = Path("benchmarks/recommendation_baseline/baseline.json")
PHASE2 = Path("benchmarks/recommendation_phase2/results.json")
PHASE4 = Path("benchmarks/recommendation_phase4/results.json")
DEFAULT_EXPORT = Path("artifacts/recommendation-phase2-phase3-depth100.npz")
NAMES = ("ndcg", "recall", "precision", "hit_rate", "mrr")
CONTROLS = {"expanded": Policy(), "cap_primary_3": Policy(artist_cap=3),
            "strict_exclusion": Policy(exclude_seed_artists=True)}


def additional_scores(ranks, rows):
    core, credit = query_values(ranks, rows)
    first = [next((i + 1 for i, item in enumerate(ranks.indices[row]) if int(item) in targets), 0)
             for row, targets in rows]
    return np.column_stack((core, np.array(first) > 0, [1 / rank if rank else 0 for rank in first])), credit


def time_utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("Expected UTC holdout timestamps")
    return parsed


def holdout_rows(path, seal, protocol, protocol_sha, model, positions, aliases):
    config = protocol["holdout"]
    start, end = time_utc(config["start_utc"]), time_utc(config["end_utc_exclusive"])
    if (seal.get("protocol_sha256") != protocol_sha or seal.get("input_sha256") != sha256(path)
            or not isinstance(seal.get("steward_attestation"), str) or not seal["steward_attestation"].strip()
            or seal.get("cohort") != "cohort-v2" or seal.get("untouched") is not True
            or (seal.get("start_utc"), seal.get("end_utc_exclusive")) != (config["start_utc"], config["end_utc_exclusive"])
            or start < time_utc("2026-09-26T00:00:00Z") or end <= start):
        raise ValueError("Holdout commitment, cohort, date window or attestation differs")
    seen, counts, scored = set(), Counter(), []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            listener = row["listener_key"]
            if not isinstance(listener, str) or not listener or listener in seen:
                raise ValueError("Holdout needs exactly one row per listener")
            seen.add(listener)
            counts["total"] += 1
            events = []
            for item in row["events"]:
                when, recording = time_utc(item["at"]), str(UUID(item["recording_id"]))
                if not start <= when < end:
                    raise ValueError("Holdout contains events outside its frozen window")
                events.append((when, aliases.get(recording, recording)))
            if not events:
                counts["no_events"] += 1
                continue
            when, seed = min(events)
            index = model.index(seed)
            if index not in positions:
                counts["seed_outside_v3"] += 1
                continue
            targets = {model.index(rec) for at, rec in events if rec != seed and when < at < when + timedelta(days=7)}
            targets.discard(None)
            if not targets:
                counts["no_eligible_targets"] += 1
                continue
            scored.append((positions[index], targets))
    if len(scored) < config["min_scorable_v3_queries"] or len({i for i, _ in scored}) < config["min_distinct_v3_seeds"]:
        raise ValueError("Holdout falls below frozen scorable-query or seed minima")
    return scored, dict(counts)


def census(ranks, seeds, identities, support, listeners, keep):
    length, pickup, same, cross, unknown, primary_n, primary_d, all_n, all_d = [], [], 0, 0, 0, 0, 0, 0, 0
    reached, artists = set(), set()
    for row in np.flatnonzero(keep):
        items = [int(i) for i in ranks.indices[row] if i >= 0]
        length.append(len(items))
        reached.update(items)
        pickup.extend(support[items].tolist())
        seed = set(identities[seeds[row]].artists)
        primary, all_credits = [], []
        for item in items:
            credits = identities[item].artists
            if not seed or not credits:
                unknown += 1
            elif seed.intersection(credits):
                same += 1
            else:
                cross += 1
            if credits:
                primary.append(credits[0])
                all_credits.extend(credits)
        artists.update(all_credits)
        primary_n += len(set(primary))
        primary_d += len(primary)
        all_n += len(set(all_credits))
        all_d += len(all_credits)
    slots = sum(length)
    universe = {artist for item in identities.values() for artist in item.artists}
    return dict(seeds=len(length), slots=slots, same=same, cross=cross, unknown=unknown,
                same_rate=same/slots if slots else None, cross_rate=cross/slots if slots else None,
                primary_diversity=primary_n/primary_d if primary_d else None,
                all_credit_diversity=all_n/all_d if all_d else None, known_primary_slots=primary_d,
                known_credit_occurrences=all_d, short=sum(n<K for n in length), zero=length.count(0),
                catalog_coverage=len(reached)/len(identities), artist_coverage=len(artists)/len(universe),
                mean_training_support=float(np.mean(pickup)) if pickup else None,
                mean_train_novelty_bits=float(np.mean(-np.log2(np.asarray(pickup)/listeners))) if pickup else None)


def paired(values, references, weights):
    result = {}
    for key, ref in references.items():
        delta = values-ref
        low, high = np.percentile(weights @ delta, [2.5, 97.5], axis=0)
        result[key] = {n: dict(delta=float(delta[:, i].mean()), low=float(low[i]), high=float(high[i]))
                       for i, n in enumerate(NAMES)}
    return result


def evaluate(args):
    start = perf_counter_ns()
    protocol = read_json(PROTOCOL)
    protocol_sha = sha256(PROTOCOL)
    pins = {**protocol["code_pins"], str(MMR_PROTOCOL):protocol["phase4_protocol_sha256"],
            str(PHASE4):protocol["phase4_results_sha256"], str(PHASE2):protocol["phase2_results_sha256"]}
    if any(sha256(Path(path)) != digest for path,digest in pins.items()):
        raise ValueError("Frozen Phase 5 input differs")
    mmr = read_json(MMR_PROTOCOL)
    published = read_json(PHASE4)
    if published["qualified"]:
        raise ValueError("The frozen protocol assumes no qualified MMR candidate")
    artifact, model, release, catalog, arrays, all_validation = load_inputs(mmr, args.candidates)
    cold_ms = elapsed(start)
    indices = {key:model.index(key) for key in catalog}
    seeds = list(indices.values())
    positions = {i:r for r,i in enumerate(seeds)}
    if not np.array_equal(arrays["seeds"], seeds):
        raise ValueError("Candidate export rows differ from pinned V3 order")
    from ml.benchmark_recommendations import credits
    identities = {i:Identity(catalog[key]["canonical_recording_id"],credits(catalog[key])) for key,i in indices.items()}
    cohorts = {"all":np.ones(len(seeds),dtype=bool)} | groups(catalog,{k:int(model.counts[i]) for k,i in indices.items()})
    baseline = read_json(BASELINE)
    if hash_bytes(json.dumps(baseline["sample_manifest"],sort_keys=True,separators=(",",":")).encode()).hexdigest()!=mmr["sample_manifest_sha256"]:
        raise ValueError("Sample manifest differs")
    sample = [positions[indices[x["recording_id"]]] for x in baseline["sample_manifest"]]
    validation = [(positions[i], targets) for i,targets in all_validation if i in positions]
    if (len(validation),len({i for i,_ in validation}),sum(len(t) for _,t in validation),
            sum(i in positions for _,t in validation for i in t)) != (910,625,81940,16956):
        raise ValueError("Frozen validation denominator differs")
    raw = verify_explicit_legacy(artifact,release,catalog,indices)
    _, legacy = legacy_ranks(raw[K],indices,identities)
    descriptions = {f"{d}/{name}/{w:g}":(d,name,w) for d,name,w in protocol["descriptive_mmr"]}
    experiments = {key:Experiment(len(seeds)) for key in (*CONTROLS,*descriptions)}
    for row,i in enumerate(seeds):
        edges=tuple(Candidate(int(j),float(s),int(c),int(r)) for j,s,c,r in zip(
            arrays["neighbors"][row],arrays["scores"][row],arrays["shared"][row],arrays["original_ranks"][row]) if j>=0)
        prepared=prepare(i,identities[i],edges,identities,model.counts)
        strongest=float(artifact.arrays["scores"][i,0])
        graph=pair_redundancy(model.matrix,model.counts,[edge.index for edge in edges],mmr["min_pair_overlap"])
        for key,policy in CONTROLS.items():
            tick=perf_counter_ns()
            selection=select_candidates(prepared,policy,strongest,100)
            experiments[key].record(row,selection.rows,selection.pool_cross,elapsed(tick))
        for key,(depth,name,weight) in descriptions.items():
            selection=select_candidates(prepared,Policy(),strongest,depth,limit=depth)
            pool=selection.rows
            positions_in_graph={e.index:p for p,e in enumerate(edges)}
            mask=[positions_in_graph[x.edge.index] for x in pool]
            redundancy=graph[mask][:,mask]
            artist=artist_neighbors(pool) if name=="artist_overlap_penalty" else None
            tick=perf_counter_ns()
            selected=rerank(pool,redundancy,weight,artist_edges=artist,artist_floor=mmr["artist_overlap_floor"])
            experiments[key].record(row,selected,selection.pool_cross,elapsed(tick))
    rankings={"legacy":legacy}|{key:x.ranks for key,x in experiments.items()}
    heldout=None
    if args.holdout:
        if sha256(args.seal) != args.seal_sha256:
            raise ValueError("Seal differs from externally supplied digest")
        canonical={}
        for key in sorted(indices):
            canonical.setdefault(catalog[key]["canonical_recording_id"],key)
        aliases={key:canonical[catalog[key]["canonical_recording_id"]] for key in indices}|canonical
        heldout=holdout_rows(args.holdout,read_json(args.seal),protocol,protocol_sha,model,positions,aliases)
    reports={}
    audit = read_json(Path("docs/evidence/stage-6-support-audit-v2.json"))["holdouts"]["validation"]
    stages={"validation":(validation,dict(total=audit["constructed_queries"],scorable_full_model=len(all_validation),
        full_model_unscorable=audit["constructed_queries"]-len(all_validation),
        seed_outside_v3=len(all_validation)-len(validation),
        listeners_without_seed=audit["listeners_without_seed_in_first_21_days"]))}
    if heldout:
        stages["holdout"]=heldout
    for split,(rows,exclusions) in stages.items():
        table={}
        weights=bootstrap_weights(len(rows))
        scores={key:additional_scores(r,rows) for key,r in rankings.items()}
        refs={key:scores[key][0] for key in ("legacy","expanded")}
        for key,r in rankings.items():
            values,credit=scores[key]
            subsets={}
            for label,mask in cohorts.items():
                selected=[n for n,(i,_) in enumerate(rows) if mask[i]]
                subsets[label]=dict(queries=len(selected),metrics=dict(zip(NAMES,values[selected].mean(axis=0).tolist())) if selected else None,
                    census=census(r,seeds,identities,model.counts,baseline["dataset"]["listeners"],mask))
            table[key]=dict(census=subsets["all"]["census"],
                validation=dict(metrics=dict(zip(NAMES,values.mean(axis=0).tolist())),cross_relevance=credit,paired=paired(values,refs,weights)),
                cohorts=subsets)
            if split=="validation":
                old=published["experiments" if key in descriptions else "controls"][key]["validation"]["metrics"]
                if any(not np.isclose(table[key]["validation"]["metrics"][m],old[m],rtol=1e-12,atol=1e-13) for m in NAMES[:3]):
                    raise ValueError(f"Phase 4 reference mismatch for {key}")
            if key!="legacy":
                hits=int((r.pool_cross[sample]>=5).sum())
                table[key]["sample_with_five_cross"]=hits
                table[key]["balanced_gates"]=gates(table[key]["census"],table["legacy"]["census"],table[key]["validation"],
                    refs["legacy"][:,0].mean(),hits,len(sample))
                if key in descriptions:
                    table[key]["balanced_gates"]["dominates_expansion"]=expansion_gate(table[key],table["expanded"])
                if key=="strict_exclusion":
                    g=table[key]["balanced_gates"]
                    table[key]["discover_gates"]={**{x:g[x] for x in ("validation_ndcg","sample_cross_supply","short_lists")},
                        "verified_nonoverlap":table[key]["census"]["cross_rate"]==1}
        reports[split]=dict(scorable=len(rows),distinct_seeds=len({i for i,_ in rows}),
            full_target_pairs=sum(len(t) for _,t in rows),v3_target_pairs=sum(i in positions for _,t in rows for i in t),
            query_counts=exclusions,policies=table)
    return dict(protocol_sha256=protocol_sha,code_sha256=sha256(Path(__file__)),legacy_parity_cases=2*len(seeds),
        phase4_qualification=published["qualified"],holdout_status="steward_supplied_checks_passed" if heldout else "unavailable",
        evidence=reports,offline=dict(input_load_and_validation_ms=cold_ms,peak_process_bytes=peak_process_bytes(),
        candidate_bytes=args.candidates.stat().st_size,selectors={key:latency(x.times) for key,x in experiments.items()}),
        positions={key:x.diagnostics() for key,x in experiments.items()})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates",type=Path,default=DEFAULT_EXPORT)
    parser.add_argument("--holdout",type=Path)
    parser.add_argument("--seal",type=Path)
    parser.add_argument("--seal-sha256",help="Independently provided SHA-256 for the steward seal")
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    if not (bool(args.holdout)==bool(args.seal)==bool(args.seal_sha256)) or args.output.exists():
        parser.error("Use a fresh output and supply both holdout and independent seal, or neither")
    result=json.dumps(evaluate(args),allow_nan=False,separators=(",",":"))
    with args.output.open("x",encoding="utf-8",newline="\n") as out:
        out.write(result+"\n")


if __name__=="__main__":
    main()
