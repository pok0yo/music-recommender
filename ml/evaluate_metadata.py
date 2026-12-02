"""Offline metadata feasibility on the frozen exact V3 candidate pool."""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from time import perf_counter_ns
import unicodedata
from urllib.parse import urlsplit
from uuid import UUID

import numpy as np
from scipy.stats import rankdata

from backend.ranking import RankingExperiment, load_rows, validate_edges
from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates
from ml.audit_support import sha256
from ml.benchmark_recommendations import ARTIFACT, CATALOG, FrozenIndex, elapsed, latency, load_catalog, read_json
from ml.evaluate import queries
from ml.evaluate_artist_candidates import bootstrap_weights, gates, groups, legacy_ranks
from ml.evaluate_mmr import Experiment, PROTOCOL as MMR_PROTOCOL, verify_explicit_legacy
from ml.evaluate_release import BASELINE, DEFAULT_EXPORT, NAMES, additional_scores, census, paired
from ml.inspect_spark import peak_process_bytes
from ml.recommend import K
from ml.run_stage7 import SUPPORT
from ml.serving_artifact import Artifact

PROTOCOL = Path("benchmarks/recommendation_phase6/protocol.json")
PHASE5 = Path("benchmarks/recommendation_phase5/results.json")


@dataclass(frozen=True)
class Features:
    artists: tuple
    title: frozenset


def features(track):
    artists = tuple(dict.fromkeys(str(UUID(credit["artist_id"])) for credit in track["artist_credits"]))
    normalized = unicodedata.normalize("NFKC", track["title"]).casefold()
    return Features(artists, frozenset(re.findall(r"[^\W_]+", normalized)))


def affinity(seed, candidate):
    artist = title = None
    if seed.artists and candidate.artists:
        left, right = set(seed.artists), set(candidate.artists)
        artist = ((seed.artists[0] == candidate.artists[0]) + len(left & right) / len(left | right)) / 2
    if seed.title and candidate.title:
        title = 2 * len(seed.title & candidate.title) / (len(seed.title) + len(candidate.title))
    available = [x for x in (artist, title) if x is not None]
    return artist, title, sum(available)/len(available) if available else None


def fuse(pool, soft, weight):
    if len(pool) != len(soft) or not 0 <= weight <= 1:
        raise ValueError("Invalid fusion inputs")
    if not weight or all(x is None for x in soft):
        return pool[:K]
    original = np.asarray([row.edge.score for row in pool])
    model_rank = (rankdata(original) - .5) / len(pool)
    known = np.asarray([x is not None for x in soft])
    calibrated = model_rank.copy()
    calibrated[known] = (rankdata([x for x in soft if x is not None]) - .5) / int(known.sum())
    order = np.lexsort(([row.edge.index for row in pool], -original, -(model_rank + weight*(calibrated-model_rank))))
    return tuple(pool[i] for i in order[:K])


def audit(raw, derived):
    for row in raw:
        url = urlsplit(row["source_url"])
        if (url.scheme != "https" or url.netloc != "musicbrainz.org" or not url.path.startswith("/ws/2/recording")
                or not re.fullmatch(r"[a-f0-9]{64}", row["source_sha256"])):
            raise ValueError("Catalog provenance receipt differs")
        UUID(row["recording_id"])
        UUID(row["canonical_recording_id"])
    return dict(rows=len(raw), official_source_receipts=len(raw),
                canonical_ids=len({row["canonical_recording_id"] for row in raw}),
                model_to_canonical_aliases=sum(row["recording_id"]!=row["canonical_recording_id"] for row in raw),
                known_artist=sum(bool(f.artists) for f in derived.values()),
                multiple_credits=sum(len(f.artists)>1 for f in derived.values()),
                known_title_tokens=sum(bool(f.title) for f in derived.values()),
                verified_release_relationships=sum(bool(row.get("releases")) for row in raw),
                disambiguation_present=sum(bool(row.get("disambiguation")) for row in raw))


def pinned_inputs(protocol):
    for path, digest in protocol["pins"].items():
        if sha256(Path(path)) != digest:
            raise ValueError(f"Inherited pin differs: {path}")
    if sha256(SUPPORT/"training.sqlite") != protocol["training_database_sha256"]:
        raise ValueError("Frozen training digest differs")
    pins=read_json(Path("deploy/release.json"))["files"]
    digest=protocol["stage7_model_manifest_sha256"]
    release,catalog=load_catalog(CATALOG,pins)
    if release["content_sha256"]!=protocol["catalog_content_sha256"] or pins["model/manifest.json"]["sha256"]!=digest:
        raise ValueError("Frozen catalog or model differs")
    artifact=Artifact(ARTIFACT,digest)
    config=RankingExperiment(DEFAULT_EXPORT,protocol["candidate_export_sha256"],Policy(),100)
    arrays=load_rows(config,artifact,release,digest)
    validate_edges(arrays,artifact)
    model=FrozenIndex(artifact)
    rows=queries(SUPPORT/"validation-queries.jsonl",protocol["validation_query_sha256"],model)
    return artifact,model,release,dict(sorted(catalog.items())),arrays,rows


def evaluate():
    protocol = read_json(PROTOCOL)
    for name, projection in protocol["pins"].items():
        if sha256(Path(name)) != projection:
            raise ValueError(f"Phase 6 pin mismatch: {name}")
    phase5=read_json(PHASE5)
    if phase5["phase4_qualification"]:
        raise ValueError("Phase 4 decision differs")
    artifact,model,release,catalog,arrays,query_rows=pinned_inputs(read_json(MMR_PROTOCOL))
    indices={key:model.index(key) for key in catalog}
    seeds=list(indices.values())
    positions={i:p for p,i in enumerate(seeds)}
    if not np.array_equal(arrays["seeds"],seeds):
        raise ValueError("Frozen pool order differs")
    raw=read_json(CATALOG/"recordings.json")
    metadata={i:features(catalog[key]) for key,i in indices.items()}
    source=audit(raw,metadata)
    identities={i:Identity(str(UUID(catalog[key]["canonical_recording_id"])),metadata[i].artists) for key,i in indices.items()}
    rows=[(positions[i],targets) for i,targets in query_rows if i in positions]
    expected=phase5["evidence"]["validation"]
    if (len(rows),sum(len(t) for _,t in rows))!=(expected["scorable"],expected["full_target_pairs"]):
        raise ValueError("Frozen targets differ")
    previous=verify_explicit_legacy(artifact,release,catalog,indices)
    _,legacy=legacy_ranks(previous[K],indices,identities)
    plans={f"{name}/{w:g}":(name,w) for name,weights in protocol["grid"].items() for w in weights}
    results={key:Experiment(len(seeds)) for key in ("expanded","strict_exclusion",*plans)}
    support=artifact.arrays["support"]
    observations=Counter()
    fallbacks=0
    for pos,i in enumerate(seeds):
        candidates=tuple(Candidate(int(j),float(s),int(c),int(r)) for j,s,c,r in zip(
            arrays["neighbors"][pos],arrays["scores"][pos],arrays["shared"][pos],arrays["original_ranks"][pos]) if j>=0)
        prepared=prepare(i,identities[i],candidates,identities,support)
        strongest=float(artifact.arrays["scores"][i,0])
        clean=select_candidates(prepared,Policy(),strongest,100,limit=100)
        pool=clean.rows
        results["expanded"].record(pos,pool[:K],clean.pool_cross,0)
        strict=select_candidates(prepared,Policy(exclude_seed_artists=True),strongest,100)
        results["strict_exclusion"].record(pos,strict.rows,strict.pool_cross,0)
        values={name:[] for name in protocol["grid"]}
        for row in pool:
            for name,value in zip(values,(*affinity(metadata[i],metadata[row.edge.index]),int(support[row.edge.index]))):
                values[name].append(value)
                observations[name+"_known"]+=value is not None
                observations[name+"_positive"]+=value is not None and value>0
        observations["candidate_pairs"]+=len(pool)
        for key,(name,w) in plans.items():
            started=perf_counter_ns()
            order=fuse(pool,values[name],w)
            results[key].record(pos,order,clean.pool_cross,elapsed(started))
            if fuse(pool,[None]*len(pool),w)!=pool[:K]:
                raise ValueError("Missing-feature fallback changed the frozen prefix")
            fallbacks+=1
    rankings={"legacy":legacy}|{key:x.ranks for key,x in results.items()}
    base=read_json(BASELINE)
    sample=[positions[indices[row["recording_id"]]] for row in base["sample_manifest"]]
    masks={"all":np.ones(len(seeds),dtype=bool)}|groups(catalog,{k:int(support[i]) for k,i in indices.items()})
    scored={k:additional_scores(v,rows) for k,v in rankings.items()}
    references={k:scored[k][0] for k in ("legacy","expanded")}
    weights=bootstrap_weights(len(rows))
    report={}
    for key,ranking in rankings.items():
        values,cross=scored[key]
        cohorts={}
        for label,mask in masks.items():
            chosen=[j for j,(seed,_) in enumerate(rows) if mask[seed]]
            cohorts[label]=dict(queries=len(chosen),metrics=dict(zip(NAMES,values[chosen].mean(axis=0).tolist())) if chosen else None,
                census=census(ranking,seeds,identities,support,base["dataset"]["listeners"],mask))
        report[key]=dict(census=cohorts["all"]["census"],cohorts=cohorts,
            validation=dict(metrics=dict(zip(NAMES,values.mean(axis=0).tolist())),cross_relevance=cross,
                            paired=paired(values,references,weights)))
        if key in expected["policies"] and report[key]["validation"]["metrics"]!=expected["policies"][key]["validation"]["metrics"]:
            raise ValueError("Phase 5 comparator differs")
        if key in plans:
            r=report[key]
            hits=int((ranking.pool_cross[sample]>=5).sum())
            r["sample_with_five_cross"]=hits
            r["selector_ms"]=latency(results[key].times)
            r["display_positions"]=results[key].diagnostics()
            r["gates"]=gates(r["census"],report["legacy"]["census"],r["validation"],references["legacy"][:,0].mean(),hits,len(sample))
            ref=report["expanded"]
            gains=[r["validation"]["metrics"]["ndcg"]-ref["validation"]["metrics"]["ndcg"],
                   *(r["census"][k]-ref["census"][k] for k in ("cross_rate","primary_diversity"))]
            r["gates"].update(meaningful_vs_expansion=min(gains)>=0 and
                (gains[0]>=.001 or max(gains[1:])>=.01) and r["census"]["short"]<=ref["census"]["short"],
                fallback=True,resources=r["selector_ms"]["p95_ms"]<=2 and DEFAULT_EXPORT.stat().st_size<=20_000_000)
    return dict(protocol_sha256=sha256(PROTOCOL),code_sha256=sha256(Path(__file__)),release=release,source=source,
                feature_coverage=dict(observations),queries=len(rows),legacy_parity_cases=2*len(seeds),fallback_checks=fallbacks,
                phase4_mmr_descriptive={k:expected["policies"][k]["validation"]["metrics"] for k in expected["policies"] if "/" in k},
                phase4_qualification=[],holdout="unavailable",qualified=[k for k in plans if all(report[k]["gates"].values())],
                policies=report,candidate_bytes=DEFAULT_EXPORT.stat().st_size,peak_process_bytes=peak_process_bytes())


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh output")
    def offline(event, _args):
        if event.startswith(("socket.", "subprocess.")) or event in {"os.system", "os.startfile"}:
            raise RuntimeError("Phase 6 evaluator only reads local artifacts")

    sys.addaudithook(offline)
    result=json.dumps(evaluate(),allow_nan=False,separators=(",",":"))
    with args.output.open("x",encoding="utf8",newline="\n") as out:
        out.write(result+"\n")
