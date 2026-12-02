"""Profile two Phase 5 policies via isolated loopback HTTP and read-only PostgreSQL."""
import argparse
from contextlib import asynccontextmanager
import ipaddress
import json
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread
from time import perf_counter_ns, sleep
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg import sql
from psycopg.types.json import Jsonb
import uvicorn

from backend.catalog import Catalog, search_text
from backend.main import create_app
from backend.ranking import RankingExperiment, load_rows, validate_edges
from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates
from ml.audit_support import sha256
from ml.benchmark_recommendations import ARTIFACT, CATALOG, credits, elapsed, latency, load_catalog, read_json
from ml.evaluate_release import BASELINE, DEFAULT_EXPORT, PROTOCOL
from ml.evaluate_mmr import PROTOCOL as MMR_PROTOCOL
from ml.inspect_spark import peak_process_bytes
from ml.serving_artifact import Artifact


def projection(path, artifact, release, catalog, digest, expected):
    arrays=load_rows(RankingExperiment(path,expected,Policy(),100),artifact,release,digest)
    validate_edges(arrays,artifact)
    ids,support=artifact.arrays["ids"],artifact.arrays["support"]
    labels={int(i):ids[i].decode() for i in arrays["seeds"]}
    identities={i:Identity(catalog[key]["canonical_recording_id"],credits(catalog[key])) for i,key in labels.items()}
    result,times={},[]
    for row,(i,key) in enumerate(labels.items()):
        edges=tuple(Candidate(int(j),float(s),int(c),int(r)) for j,s,c,r in zip(
            arrays["neighbors"][row],arrays["scores"][row],arrays["shared"][row],arrays["original_ranks"][row]) if j>=0)
        prepared=prepare(i,identities[i],edges,identities,support)
        tick=perf_counter_ns()
        selection=select_candidates(prepared,Policy(),float(artifact.arrays["scores"][i,0]),100)
        times.append(elapsed(tick))
        result[key]=tuple(dict(recording_mbid=labels[x.edge.index],shared_training_listeners=x.edge.shared,
            seed_training_listeners=int(support[i]),candidate_training_listeners=int(support[x.edge.index]))
            for x in selection.rows)
    return result,latency(times)


class OfflineCatalog:
    def __init__(self, rows, release):
        self.rows,self.release,self.listening_links=rows,release,{}

    def check(self, full=False):
        # load_catalog has already verified this immutable offline copy.
        pass

    def get(self, recording):
        return self.rows.get(recording)

    def get_many(self, recordings):
        return {key:self.rows[key] for key in recordings if key in self.rows}


def local_dsn(role, database=None):
    dsn=read_json(Path("artifacts/local-postgres/connections.json"))[role]
    params=conninfo_to_dict(dsn)
    if (not ipaddress.ip_address(params["host"]).is_loopback or params.get("hostaddr")
            or params.get("user")!=("music_reader" if role=="reader" else "music_admin")
            or params.get("port")!="55432"):
        raise ValueError("Profile requires the project loopback cluster")
    return make_conninfo(dsn,dbname=database) if database else dsn


def matched(directory):
    """Create and remove a dedicated fixture database on the project's local cluster."""
    pins=read_json(Path("deploy/release.json"))["files"]
    release,_=load_catalog(CATALOG,pins)
    raw=read_json(CATALOG/"recordings.json")
    database="music_phase5_"+uuid4().hex
    with psycopg.connect(local_dsn("admin","postgres"),autocommit=True,connect_timeout=3) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            with psycopg.connect(local_dsn("admin",database),connect_timeout=3) as fixture:
                fixture.execute(Path("backend/schema.sql").read_text())
                version=release["catalog_version"]
                fixture.execute("INSERT INTO music_catalog.releases VALUES (%s,%s,%s,%s)",
                    (version,release["model_manifest_sha256"],release["content_sha256"],release["recording_count"]))
                with fixture.cursor() as cursor:
                    cursor.executemany("INSERT INTO music_catalog.recordings VALUES (%s,%s,%s,%s,%s)",
                        ((version,row["recording_id"],Jsonb(row),search_text(row),False) for row in raw))
            for policy in ("legacy","expanded"):
                subprocess.run([sys.executable,"-m","backend.profile_release_evidence",policy,
                    "--database",database,"--output",str(directory/(policy+".json"))],check=True)
        finally:
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))


def profile(policy, snapshot=False, database=None):
    protocol=read_json(PROTOCOL)
    mmr=read_json(MMR_PROTOCOL)
    if sha256(MMR_PROTOCOL)!=protocol["phase4_protocol_sha256"] or any(
        sha256(Path(path))!=digest for path,digest in mmr["pins"].items()
    ):
        raise ValueError("Profile inputs differ from the frozen release")
    pins=read_json(Path("deploy/release.json"))["files"]
    digest=pins["model/manifest.json"]["sha256"]
    release,metadata=load_catalog(CATALOG,pins)
    if snapshot:
        catalog=OfflineCatalog(metadata,release)
    else:
        catalog=Catalog(local_dsn("reader",database),release)
    catalog.check(full=True)
    tick=perf_counter_ns()
    artifact=Artifact(ARTIFACT,digest)
    cold_model=elapsed(tick)
    rows,selector,cold_candidate=None,None,None
    if policy=="expanded":
        tick=perf_counter_ns()
        rows,selector=projection(DEFAULT_EXPORT,artifact,release,metadata,digest,mmr["candidate_export_sha256"])
        cold_candidate=elapsed(tick)
    app=create_app(catalog,artifact,release,rate_limit=1000)
    if rows is not None:
        original=app.router.lifespan_context

        @asynccontextmanager
        async def isolated(app):
            async with original(app):
                # Local test transport for uncapped expansion, not a Balanced approval.
                app.state.experimental_rankings["balanced"]=rows
                yield

        app.router.lifespan_context=isolated
    config=protocol["resources"]
    seeds=[row["recording_id"] for row in read_json(BASELINE)["sample_manifest"]][:config["http_recorded_per_policy"]]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        server=uvicorn.Server(uvicorn.Config(app,log_level="critical",access_log=False,proxy_headers=False))
        worker=Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                if not worker.is_alive():
                    raise RuntimeError("Loopback HTTP server did not start")
                sleep(.05)
            if not server.started:
                raise RuntimeError("Loopback HTTP readiness timed out")
            with httpx.Client(base_url=f"http://127.0.0.1:{listener.getsockname()[1]}",trust_env=False,timeout=10) as client:
                params={"limit":config["http_limit"],"ranking":"balanced" if rows is not None else "most_similar"}
                controls=[]
                for i,seed in enumerate(seeds[:config["http_warmup_per_policy"]]+seeds):
                    tick=perf_counter_ns()
                    response=client.get("/v1/recommendations/"+seed,params=params)
                    duration=elapsed(tick)
                    response.raise_for_status()
                    data=response.json()
                    if data["seed"]["recording_id"]!=seed or data.get("ranking")!=("balanced" if rows is not None else None):
                        raise ValueError("Transport returned a different policy or seed")
                    if rows is not None and [x["recording_id"] for x in data["results"]]!=[x["recording_mbid"] for x in rows[seed]]:
                        raise ValueError("HTTP expansion differs from the offline projection")
                    if i==0:
                        cold_request=duration
                    if i>=config["http_warmup_per_policy"]:
                        controls.append(duration)
        finally:
            server.should_exit=True
            worker.join(15)
    return dict(policy=policy,storage="verified_snapshot" if snapshot else "postgresql",
        protocol_sha256=sha256(PROTOCOL),catalog=release,cold_model_load_ms=cold_model,
        cold_candidate_preparation_ms=cold_candidate,first_http_ms=cold_request,candidate_bytes=DEFAULT_EXPORT.stat().st_size if rows else 0,
        prepared_selector_ms=selector,warm_http_ms=latency(controls),peak_process_bytes=peak_process_bytes())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy",choices=("legacy","expanded","matched"))
    parser.add_argument("--snapshot",action="store_true",help="Diagnostic HTTP run without PostgreSQL")
    parser.add_argument("--database",help=argparse.SUPPRESS)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh output path")
    try:
        if args.policy=="matched":
            args.output.mkdir()
            matched(args.output)
            return
        if args.database and not args.database.startswith("music_phase5_"):
            raise ValueError("Only temporary Phase 5 database overrides are permitted")
        result=profile(args.policy,args.snapshot,args.database)
    except (ValueError,OSError,httpx.HTTPError,RuntimeError,psycopg.Error,subprocess.CalledProcessError) as error:
        parser.exit(1,f"Local HTTP profile blocked ({type(error).__name__})\n")
    with args.output.open("x",encoding="utf-8") as stream:
        json.dump(result,stream,indent=2,allow_nan=False)
        stream.write("\n")


if __name__=="__main__":
    main()
