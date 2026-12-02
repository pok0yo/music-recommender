"""Load pinned offline candidate rows for explicitly opted-in experiments."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile, ZIP_STORED, ZipFile

import numpy as np

from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates

Ranking = Literal["most_similar", "balanced", "discover"]
EXPERIMENTS = ("balanced", "discover")
MAX_BYTES = 20_000_000
ARRAYS = {"seeds": "int32", "neighbors": "int32", "scores": "float64",
          "shared": "int32", "original_ranks": "int32"}


@dataclass(frozen=True)
class RankingExperiment:
    path: Path
    digest: str
    policy: Policy
    depth: int


def read_array(archive, name, dtype, shape):
    with archive.open(name + ".npy") as stream:
        version = np.lib.format.read_magic(stream)
        if version != (1, 0):
            raise ValueError("Unsupported candidate array format")
        actual_shape, fortran, actual_dtype = np.lib.format.read_array_header_1_0(stream)
        manifest = dtype is None
        if (fortran or actual_shape != shape or (manifest and (actual_dtype.kind != "U" or
                not 0 < actual_dtype.itemsize <= 4096)) or (not manifest and actual_dtype != np.dtype(dtype))):
            raise ValueError("Invalid candidate array shape or type")
        expected = actual_dtype.itemsize * int(np.prod(shape, dtype=np.int64))
        payload = stream.read(expected + 1)
        if len(payload) != expected:
            raise ValueError("Candidate array length differs")
        return np.frombuffer(payload, dtype=actual_dtype).reshape(shape)


def load_rows(config, artifact, release, verified_model_digest):
    n, depth = release["recording_count"], config.depth
    model_hash = release["model_manifest_sha256"]
    if (not 1 <= depth <= 500 or not 1 <= n <= MAX_BYTES // (20 * depth + 4)
            or verified_model_digest != model_hash or artifact.manifest["schema_version"] != 1):
        raise ValueError("Candidate release exceeds bounds or has a mismatched model")
    with config.path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or sha256(data).hexdigest() != config.digest:
        raise ValueError("Candidate file differs from pinned checksum or size budget")
    with ZipFile(BytesIO(data)) as archive:
        files = archive.infolist()
        expected = {name + ".npy" for name in (*ARRAYS, "manifest")}
        if (len(files) != len(expected) or {file.filename for file in files} != expected
                or any(file.compress_type != ZIP_STORED or file.flag_bits & 1 for file in files)
                or sum(file.file_size for file in files) > MAX_BYTES):
            raise ValueError("Unexpected candidate file inventory")
        manifest = json.loads(read_array(archive, "manifest", None, ()).item())
        if manifest != dict(schema=1, depth=depth, strategy="v3_constrained",
                            catalog_version=release["catalog_version"], model_sha256=model_hash,
                            index_basis="pinned serving artifact ids.npy") or type(manifest["schema"]) is not int:
            raise ValueError("Candidate release manifest differs")
        arrays = {key: read_array(archive, key, dtype, (n,) if key == "seeds" else (n, depth))
                  for key, dtype in ARRAYS.items()}
    return arrays


def validate_edges(arrays, artifact):
    seeds, neighbors, scores, shared, ranks = (arrays[key] for key in ARRAYS)
    support = artifact.arrays["support"]
    valid = neighbors >= 0
    if (np.any(seeds < 0) or np.any(seeds >= len(support)) or np.any(seeds[1:] <= seeds[:-1])
            or np.any(neighbors < -1) or np.any(neighbors >= len(support))
            or not np.isin(neighbors[valid], seeds).all()):
        raise ValueError("Invalid candidate catalog indices")
    if (np.any(valid[:, 1:] & ~valid[:, :-1]) or np.any(valid & (neighbors == seeds[:, None]))
            or np.any(ranks[valid] < 1) or np.any(ranks[valid] >= len(support))
            or np.any(valid[:, 1:] & (ranks[:, 1:] <= ranks[:, :-1]))
            or np.any(ranks[~valid]) or np.any(scores[~valid]) or np.any(shared[~valid])):
        raise ValueError("Invalid candidate rank, self-link or padding")
    seed_support = support[seeds][:, None]
    item_support = support[np.maximum(neighbors, 0)]
    if (np.any(seed_support < 5) or np.any(item_support[valid] < 5)
            or np.any(shared[valid] < 3) or np.any(valid & ((shared > seed_support) | (shared > item_support)))
            or not np.isfinite(scores).all() or np.any(scores[valid] <= 0) or np.any(scores[valid] > 1)):
        raise ValueError("Candidate support or score is outside the frozen bounds")
    shrinkage = artifact.manifest["lambda"]
    expected = shared / np.sqrt(seed_support.astype(float) * item_support) * shared / (shared + shrinkage + (shared == 0))
    if not np.allclose(scores[valid], expected[valid], rtol=1e-12, atol=0):
        raise ValueError("Candidate score differs from shared-listener evidence")
    for row in range(len(seeds)):
        ids, row_scores = neighbors[row, valid[row]], scores[row, valid[row]]
        if len(set(ids)) != len(ids) or not np.array_equal(np.lexsort((ids, -row_scores)), np.arange(len(ids))):
            raise ValueError("Candidate rows differ from the frozen score and MBID order")


def load_experiment(mode, config, artifact, release, catalog, verified_model_digest):
    """Prepare score-ordered rank and availability maps before accepting requests."""
    if mode not in EXPERIMENTS or (mode == "discover") != config.policy.exclude_seed_artists:
        raise ValueError("Candidate policy differs from the requested experiment")
    if mode == "balanced" and config.policy.artist_cap is None:
        raise ValueError("Balanced requires an approved artist cap")
    try:
        arrays = load_rows(config, artifact, release, verified_model_digest)
        validate_edges(arrays, artifact)
    except (BadZipFile, EOFError, TypeError, OverflowError) as error:
        raise ValueError("Unreadable offline candidate artifact") from error
    ids, support = artifact.arrays["ids"], artifact.arrays["support"]
    keys = {int(index): ids[index].decode() for index in arrays["seeds"]}
    tracks = catalog.get_many(list(keys.values()))
    if set(tracks) != set(keys.values()):
        raise ValueError("Candidate catalog rows differ from the verified release")
    identities = {i: Identity(tracks[key]["canonical_recording_id"], tuple(dict.fromkeys(
        credit["artist_id"] for credit in tracks[key]["artist_credits"]))) for i, key in keys.items()}
    projections = {}
    for row, (i, key) in enumerate(keys.items()):
        edges = tuple(Candidate(int(j), float(score), int(shared), int(rank))
                      for j, score, shared, rank in zip(arrays["neighbors"][row], arrays["scores"][row],
                                                       arrays["shared"][row], arrays["original_ranks"][row]) if j >= 0)
        pool = prepare(i, identities[i], edges, identities, support)
        strongest = float(artifact.arrays["scores"][i, 0])
        projections[key] = tuple(
            dict(recording_mbid=keys[item.edge.index], score=item.edge.score, original_rank=item.edge.original_rank,
                 shared_training_listeners=item.edge.shared, seed_training_listeners=int(support[i]),
                 candidate_training_listeners=int(support[item.edge.index]))
            for item in select_candidates(pool, config.policy, strongest, config.depth).rows)
    return projections
