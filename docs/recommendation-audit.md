# Recommendation engine audit

Phase 1 examines checkout `1bf547bc641b97537708d84a34b4a4a225dbf581` on `codex/catalog-expansion-v2` and the deployment-pinned V3 catalog and Stage 7 artifact. The recorded public release source is `a85cde945f7091355dae1cd5fe97053c2f49fb92`. The audited recommendation route, artifact, ranker, catalog reader and request hook match the deployed source. See the [release record](catalog-v3-activation.md) and [benchmark](../benchmarks/recommendation_baseline/README.md).

## Architecture and request trace

| Layer | Code and behavior |
| --- | --- |
| Seed selection | `app/page.tsx` mounts the Next.js App Router's client-side music rack in real mode by default. `components/music-rack-study.tsx` calls `useDiscovery` when the user confirms a starter, search result, or prior recommendation. A URL seed can be restored directly. |
| Request and contract | `lib/use-discovery.ts` validates the recording UUID, cancels superseded requests and calls `lib/api.ts` `recommend`. The browser requests FastAPI directly at `GET /v1/recommendations/{recording_id}`. The client checks the seed and response shape with `lib/contracts.ts`. Demo mode uses fixtures and was excluded from the benchmark. |
| Metadata and seed resolution | `backend/main.py` `ensure_ready` checks release bindings. `backend/catalog.py` `Catalog` reads a version-scoped PostgreSQL schema from `backend/schema.sql`. The route resolves the seed by exact recording UUID and returns 404 outside the serving catalog. Search uses normalized title and all credited artist names; this is catalog search, separate from recommendation ranking. |
| Serving inference | `ml/serving_artifact.py` `Artifact` validates the pinned manifest and checksummed arrays, uses binary search over sorted recording MBIDs and emits up to ten stored neighbors with evidence. The request contains no live similarity computation. |
| Top-K and display gate | `backend/main.py` `recommend` validates limit 1–10, slices the stored ranking first, then calls `Catalog.get_many` for display metadata. It omits unknown catalog IDs, preserves their original rank positions and reports the omission count. There is no backfill, artist filter or fallback. `with_availability` separately counts displayable neighbors for the seed and each returned track. |
| Rendering | `useDiscovery` stores and renders API results in response order. The main rack hides tracks the listener explicitly dismissed on that device via `lib/use-feedback.ts` and disables onward discovery for a zero-availability track. Feedback does not retrain the model or alter the API response. |
| Release infrastructure | Vercel builds the Next.js/React/TypeScript frontend. Render runs Python/FastAPI using `render.yaml` and `backend/production.py`. `backend/release_files.py` verifies private Supabase Storage release files against `deploy/release.json`. Supabase PostgreSQL stores versioned catalog/credits and optional listening links; SQLite/Parquet are offline workflow inputs. `.github/workflows` contains Python model and backend tests and sharded Playwright CI. |

### Offline data and model

- `ml/acquire_events.py` reads selected columns from a pinned ListenBrainz source into a deterministic 30% listener hash cohort. `ml/prepare_events.py` and `ml/audit_events.py` normalize and deduplicate listens, apply two verified recording redirects, and split by listen timestamp. See [Stage 6](stage-6-data-audit.md) and its [frozen protocol](stage-6-protocol-v2.json).
- `ml/audit_support.py` reduces the train window to a read-only SQLite index of binary listener–recording pairs at replay time, plus per-track support and listener activity. Each track needs at least five listeners and each returned edge needs at least three distinct shared listeners. `ml/recommend.py` `from_training_database` constructs an int32 CSR item-by-listener matrix. Cosine normalization divides the overlap by the geometric mean of the two item supports. For overlap c and item supports nᵢ and nⱼ, the final score is `c / sqrt(nᵢ × nⱼ) × c / (c + 50)`. Lambda 50 won the frozen validation comparison against 0 and 10. Ties favor the ascending recording MBID.
- The model uses only binary listening data, so repeat plays by one listener do not add weight to that listener's pair. Highly active listeners can still vote across many pairs. Similarity uses neither artist, album, title, acoustic features nor event sequence. There is no learned embedding, nearest-neighbor index, matrix-factorization objective or artist popularity term. `ItemCF.rank_block` uses sparse multiplication and an exact partial top-K sort. Serving lookup is logarithmic in model catalog size plus a bounded ten-item row read.
- `ml/run_stage7.py` and `ml/evaluate.py` use chronological validation/test queries, comparing against distinct-training-listener popularity. Training spans February 1 through July 31, 2026, UTC. The export contains recording IDs, listener support, top-ten neighbor indices, scores and pair overlap counts. `backend/prepare_catalog.py`, `backend/expand_catalog.py` and `backend/repair_catalog.py` create MusicBrainz display releases independently of model training. Ordered artist credits carry stable artist UUIDs. The first is used for the primary-artist diversity metric.

## Training and catalog characteristics

| Measure | Observation |
| --- | ---: |
| Training listeners | 16,726 |
| Clean training events | 59,207,212 |
| Distinct training recording IDs | 3,550,552 |
| Binary listener–recording pairs | 15,380,182 |
| All-recording matrix sparsity | 99.9741% |
| Model-eligible recordings and pairs | 565,147 and 10,847,115 |
| Eligible matrix sparsity | 99.8852% |
| Train support median / p95 / max over all recordings | 1 / 14 / 1,911 |
| Eligible support median / p95 / max | 9 / 60 / 1,911 |
| V3 support median / p95 / max | 75.5 / 599.05 / 1,911 |
| Serving catalog / model-eligible universe | 5,474 / 565,147 (0.969%) |
| V3 primary artists / all credited artists | 701 / 1,091 |
| V3 tracks with more than one credited artist | 724 |
| V3 duplicate model IDs / duplicate canonical IDs / missing artist credits | 0 / 0 / 0 |
| V3 tracks per primary artist median / p95 / max | 2 / 38 / 88 |
| V3 summed per-track support per primary artist median / p95 / max | 327 / 6,286 / 22,376 |

Artist support sums distinct listeners per track and can count a listener for several tracks by one artist. The training SQLite index carries recording IDs and listeners only. The verified V3 metadata covers an artist- and graph-targeted subset of the model. Full-training artist counts, missing/ambiguous artist IDs, version-level recording duplicates, unique artist listener counts and full-catalog within-artist edge share cannot be verified from these inputs. Source event artist fields exist but are submitted metadata, and the benchmark uses the verified credits. No consistent genre labels are available for the sample. The most active 1% of training listeners account for 31.59% of events. That imbalance can affect binary co-listening through breadth of activity. The source population and relatively high-support serving subset limit generalization.

## Serving baseline

| Surface | K | Returned slots | Same artist | Cross artist | Unknown | Primary artist diversity | Empty / short lists |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stored model | 5 | 27,364 | 76.80% | 10.85% | 12.35% | 32.01% | 0 / 2 |
| API-visible | 5 | 23,984 | 87.63% | 12.37% | 0% | 32.01% | 95 / 1,528 |
| Stored model | 10 | 54,719 | 70.86% | 14.53% | 14.61% | 24.34% | 0 / 3 |
| API-visible | 10 | 46,723 | 82.99% | 17.01% | 0% | 24.34% | 17 / 2,142 |

The full serving census uses the pinned V3 catalog as a metadata snapshot. Every visible result is classified by the intersection of the seed and candidate's credited MusicBrainz artist IDs. The stored model rates are lower bounds, with unverified credits shown separately. Artist diversity uses known slots in both views. K=20 exceeds the artifact and endpoint contract. The census found no repeated recording IDs, repeated verified canonical IDs or seed IDs in returned lists. The K=10 results reached 5,403 distinct V3 recordings, or 98.70% of the catalog.

The concentration arises before the API. Even if all 7,996 omitted K=10 model results were cross-artist tracks, verified same-artist recordings would still account for 70.86% of model output. The metadata gate removes potential discoveries and shortens lists. Its precise directional effect on the same-artist fraction cannot be identified without the omitted recordings' artist credits. The client neither scores nor filters for artist, and device-local dismissals occur after the already concentrated API response.

Of all V3 seeds, 3,864 (70.59%) have a strict verified same-artist majority in the stored top ten. After the display gate, 4,428 (80.89%) have a same-artist majority among visible results, including 3,591 whose nonempty visible list is entirely same-artist.

### Pink + White

`Pink + White` resolves to one V3 recording with Frank Ocean's credit. Its ten stored tracks, in order, are **Nights, Ivy, Self Control, White Ferrari, Nikes, Lost, Thinkin Bout You, Solo, Skyline To,** and **Seigfried**. All ten have verified metadata and Frank Ocean as the artist. Nights has 308 shared training listeners and score 0.48946. Seigfried has 163 and score 0.34143. The first verified cross-artist edge is **See You Again** by Tyler, The Creator and Kali Uchis at rank 15, with 265 shared listeners and score 0.32380. It falls just below rank ten's score and is already displayable in V3. EARFQUAKE, Alright and luther follow at ranks 17, 21 and 22. These examples come from the frozen model, and the scores are model predictions.

## Candidate depth and root cause

The diagnostic replays the exact frozen scores, item and overlap thresholds, and tie-breaks for 240 stratified seeds plus the separate Pink + White anchor. For all 241 seeds, recaptured top-ten ordering, scores and evidence counts match the artifact. The depth experiment changes only how many ranked candidates are observed and whether the candidate universe is restricted to verified V3 metadata before slicing.

| Depth | Global-first seeds with ≥5 / ≥10 verified cross-artist candidates | V3-constrained seeds with ≥5 / ≥10 | Median cross-artist candidates, global / V3 | Global slots without V3 metadata |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 53 / 4 | 89 / 24 | 0 / 1 | 510 |
| 50 | 177 / 156 | 220 / 210 | 16 / 36.5 | 4,254 |
| 100 | 221 / 207 | 239 / 239 | 37 / 82.5 | 9,929 |
| 200 | 238 / 231 | 239 / 239 | 82 / 177 | 22,195 |
| 500 | 239 / 238 | 239 / 239 | 190.5 / 459.5 | 61,148 |

Across those 240 seeds there are 430,878 V3 cross-artist and 6,859 V3 same-artist candidate edges meeting the overlap threshold, counted per seed and direction. Another 4,255,320 eligible edges lack verified V3 credits. Of the 1,885 sampled top-ten slots with verified metadata, 1,396 (74.06%) are same-artist. The median score is 0.1822 on same-artist slots and 0.1403 on cross-artist slots. Median raw overlap is 27 and 31 listeners, respectively. Cross-artist neighbors also have higher median item support (149 versus 67). The normalized and shrunk score can favor a concentrated overlap with a smaller pool. The aggregates show differences in ranking and support across those groups. They do not isolate the effect of any one factor.

Artist discography size in V3 is strongly associated with concentration. In 80 equally sampled seeds per size band, API-visible same-artist share is 30.0% at 1–5 primary-artist tracks, 86.7% at 6–30 tracks, and 95.0% at 31+. The three listener support bands range from 71.2% to 76.4%. The zero-shrinkage diagnostic still places 1,288 verified same-artist slots in 2,395 model results, versus 1,396 with lambda 50. The unshrunk ranking has more unknown slots (789 versus 510), so the difference cannot establish the full-catalog effect of shrinkage or any gain in relevance.

**High confidence in the direct cause.** The model scores many cross-artist candidates, and same-artist edges rank highest disproportionately. The fixed top-ten model export and the API's slice-before-metadata rule leave many supported cross-artist alternatives outside the returned results. The score is content-blind and contains no explicit artist term. The cohort, support normalization and artist-targeted metadata coverage shape the result. Album listening and source-population behavior are plausible contributors, but the binary ranker has no album or sequence input and this audit establishes no causal album effect. Verified metadata and seed IDs agree with release evidence and there are no observed duplicate canonical IDs or seed leaks. The audit cannot rule out equivalent releases under different MBIDs, identity errors outside V3, or the effect of prolific listeners without further data and ablations.

## Held-out behavioral relevance

| Ranking | K | Listener queries | NDCG | Recall | Precision |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stored model, V3 seeds | 5 | 912 | .28898 | .03666 | .27522 |
| API-visible, original ranks | 5 | 912 | .25998 | .03286 | .24627 |
| Stored model, V3 seeds | 10 | 912 | .26879 | .06010 | .24715 |
| API-visible, original ranks | 10 | 912 | .23707 | .05206 | .21502 |
| API-visible, compacted order | 10 | 912 | .24121 | .05206 | .21502 |
| Historical stored model, all scorable seeds | 10 | 7,848 | .21835 | .06089 | .19526 |

Each new row uses the same 912 frozen test queries for 613 seeds supported by V3. Targets remain the original in-model-catalog targets and the mean per-query fraction reachable in V3 is 24.80%. Fixed target denominators expose metadata losses and make the paired model/API comparison meaningful. The historical Stage 7 row uses a broader population. Temporal co-listening supports an offline proxy for relevance. The baseline does not measure preference, acoustics or the relevance of a Phase 2 policy. Full credit coverage is needed to label all cross-artist targets, and fresh judgments or online evidence would be needed to validate discovery usefulness. See [definitions](../benchmarks/recommendation_baseline/README.md) and [Stage 7 evaluation](stage-7-evaluation.md).

## Latency and resource cost

| Operation | N | Median ms | P95 ms | Max ms |
| --- | ---: | ---: | ---: | ---: |
| Warm artifact lookup | 5,474 | .0323 | .0493 | 3.7156 |
| Snapshot metadata membership filter | 5,474 | .0049 | .0090 | .3103 |
| Offline sparse scoring and diagnostics | 241 | 12.4592 | 55.5285 | 112.9754 |
| Historical warm public HTTPS requests | 41 | 541.9 | 817.8 | 1,183.2 |

This Windows 11 AMD64 run used Python 3.12.14, NumPy 2.5.4 and SciPy 1.18.1. The single cold artifact load including validation took 9.85 seconds. Verifying and constructing the sparse model from the local training index took 98.78 seconds. Peak process memory was 494,796,800 bytes. Local lookup timings exclude HTTP, PostgreSQL and provider startup. The V3 release record supplies the historical HTTPS measurements. Actual backend database round-trip and end-to-end latency for an expanded design need a new paired measurement before release.

## Phase 2 decision

- **Artist-aware filtering is feasible with expanded retrieval.** Filtering the stored ten would leave many holes. Start with exact V3-constrained depth 100 as a reference and compare 50, 100, 200 and 500 against global-first. Depth 100 reaches ten known cross-artist candidates for 239/240 seeds in the exact V3 path, versus 207/240 global-first. Availability says nothing about the count that survives a relevance floor, canonical deduplication or artist caps.
- **Predicted relevance will move for some seeds.** Among seeds with an identified cross-artist candidate at V3 depth 100, the median best cross-artist score divided by the best global score is 0.551. Some strong model edges are left out today, as the Frank Ocean example shows. Measure the price of exclusions on paired validation queries and permit short or empty lists. The baseline supports neither retraining nor replacement as a prerequisite.
- **Keep online computation bounded.** As a raw-array estimate, depth 100 for 5,474 V3 seeds adds about 8.76 MB to store indices, float64 scores and overlap counts at 16 bytes per slot, before row IDs and provenance. Depth 100 over all 565,147 model seeds would require about 904 MB solely for those fields. A separately versioned V3-constrained export trades catalog portability for a smaller output and avoids serving the training matrix. Re-export on catalog version changes, and measure disk, cold startup and memory in the actual deployment envelope.
- **Reranking is technically feasible offline.** Train-only sparse overlap gives a candidate-to-candidate similarity for an MMR experiment. Current top-ten row arrays do not supply complete pairwise scores, so online MMR would need precomputed results or a measured, bounded redundancy representation. Run this in Phase 4 only if simpler controls leave measurable room for improvement.

The [implementation roadmap](recommendation-roadmap.md) records dependencies and gates. The [Phase 2 prompt](recommendation-phase-2-prompt.md) specifies the offline experiment, constraints and promotion criteria.

## Verification and completion

| Check | Result |
| --- | --- |
| `.venv/Scripts/python.exe -m ml.benchmark_recommendations --output benchmarks/recommendation_baseline/baseline.json` | Completed using the pinned V3 release and frozen training/query files. All 241 diagnostic reconstructions match the artifact top ten. The baseline includes the full census, K=5/10/20 contract check, four depth comparisons and held-out query metrics. |
| Replay to `artifacts/recommendation-baseline-replay.json` | Every non-timing field matched the published baseline, including the exact seed manifest and held-out metrics. |
| `.venv/Scripts/python.exe -m unittest discover -s ml/tests` | 54 passed, including six new benchmark tests. The first run hit a pre-existing SQLite URI issue with the sandbox's default temporary path containing a hash. Setting TEMP and TMP to the checkout's ignored `artifacts/test-tmp` resolved it without editing the original tests or code. |
| `.venv/Scripts/python.exe -m unittest discover -s backend/tests -v` | Full run blocked in Python's Windows loopback socket setup for FastAPI TestClient. Of 46 backend tests, all 37 that avoid the TestClient harness passed. Direct invocation of the production recommendation endpoint with the real model and offline V3 catalog also verified ranks and omission counts in 208 K=5/10 cases. The direct probe omits middleware and PostgreSQL networking. |
| `npm run typecheck` | Passed. |
| `npm run test -- discovery.spec.ts availability.spec.ts startup-recovery.spec.ts approved-starters.spec.ts` | Full run blocked on the Next.js server probe. A local Node HTTP test bound to loopback and received EACCES connecting back. All three existing serverless assertions in these files passed with a temporary Playwright config. The browser journeys and server-dependent assertions need a loopback-capable environment. |

Source changes are limited to the benchmark, tests and Phase 1 documents/evidence. Production ranking, application contracts, shared data, release pins and deployment were left in place.
