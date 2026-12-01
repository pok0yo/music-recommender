# Phase 4 offline MMR experiment

**Retain exact uncapped V3 expansion as the strongest simple offline comparator.** None of the 48 nontrivial variants passed all gates or dominated expansion. Experimental modes remain disabled for serving.

The [frozen protocol](../benchmarks/recommendation_phase4/protocol.json) pins the V3 catalog, Stage 7 artifact, cohort-v2 training database, validation queries, stratified seed manifest and candidate export. The same 910 validation queries on 625 V3 seeds use 81,940 fixed full-model eligible targets, including 16,956 V3 targets. The sample-supply gate uses the original 240 stratified seeds. Every comparison scores compact display position at K=10. Recall uses all held-out targets for that query. Precision uses ten requested slots. Cross-artist relevance has separate denominators for returned known cross-artist slots and requested slots. Artist credit equality uses stable IDs.

## Method

MMR chooses the first track by seed relevance. For each subsequent slot it maximizes `weight × normalized seed relevance − (1 − weight) × maximum redundancy to any selected track`. The original seed score is divided by the strongest score in that fixed pool for the objective. The original score and global rank are retained for diagnostics. Exact ties use ascending model MBID.

Redundancy is binary train-listener cosine, with shared listeners divided by the geometric mean of the two tracks' train listener counts. It lies in [0, 1]. Pairs below three shared listeners and absent edges contribute zero observed redundancy. They can still be related. The diagonal is removed. One sparse graph is formed over at most 100 local candidate rows and sliced for alternate pools. Greedy updates keep one vector of maximum observed redundancy per candidate.

The grid crosses depths 40 and 100 with seven relevance weights and four separate ablations. The uncapped pool uses verified V3 metadata and canonical deduplication. Other ablations independently apply a primary-artist cap of three, strict full-credit seed-artist exclusion, or a .35 redundancy floor for intersecting artist credits. The cap and exclusion use the original relevance order to define a fixed pool before reranking. Strict exclusion rejects unknown overlap and never pads. Objective weight one must reproduce the exact candidate prefix in every pool.

All experiment intervals are paired percentile bootstrap intervals over listener queries, using 1,000 resamples and seed 20261019. The validation grid and intervals are descriptive after searching the grid. A sealed or fresh holdout would be needed for a release proposal. Paired results in the aggregate report use all four controls independently.

## Results

The four control results reproduce Phase 2 exactly. Across the full 5,474-seed V3 census, all 43,792 weight-one checks reproduced the fixed candidate prefix.

| K=10 policy | NDCG | Recall | Precision | Cross-artist share | Primary diversity | Short lists |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Legacy Most Similar | .25111 | .05169 | .22813 | 17.01% | 24.34% | 2,142 |
| Uncapped expansion, depth 100 | .26336 | .05452 | .24473 | 22.03% | 25.75% | 9 |
| Primary-artist cap three, depth 100 | .19113 | .02995 | .15176 | 69.97% | 56.58% | 16 |
| Strict exclusion, depth 100 | .09746 | .01162 | .09132 | 100.00% | 51.23% | 15 |
| Uncapped MMR, depth 100, .95 | .262995 | .05429 | .24385 | 22.19% | 26.25% | 9 |
| Artist-overlap MMR, depth 100, .65 | .26193 | .05365 | .24297 | 25.15% | 31.34% | 9 |
| Artist-overlap MMR, depth 40, .45 | .23441 | .04556 | .21516 | 35.02% | 42.43% | 9 |

Depth 100 with uncapped weight .95 came closest to expansion on relevance. Its paired NDCG difference was -.00037, with a 95% interval of [-.00113, +.00037]. The small apparent tradeoff does not establish a relevance loss, and the measured discovery gains fell short. Among variants within the 5% NDCG loss budget, the largest cross-artist share was 25.15%, +8.14 points over legacy, below the +10-point gate. The strongest NDCG among variants meeting both discovery-gain thresholds was depth 40 with the .45 artist penalty. It lost 6.65% NDCG versus legacy and served at least five cross-artist candidates for 209/240 sampled seeds, below the required 216. Its paired NDCG difference from expansion was -.02895 with a 95% interval of [-.03541, -.02304].

| Gate | Passing variants out of 48 |
| --- | ---: |
| Cross-artist share gain of at least +10 points | 32 |
| Primary diversity gain of at least +5 points | 36 |
| At most 5% relative validation NDCG loss versus legacy | 16 |
| At least five cross-artist candidates for 90% of sampled seeds | 24 |
| Short-list rate increase of at most 5 points | 48 |
| Dominance over uncapped expansion | 0 |
| Prepared-selector p95 and candidate size | 48 each |

For uncapped depth 100, 5,450 distinct recordings appear in eligible pools (99.56% V3 coverage) with deepest original global rank 3,780. The .80 uncapped reranker put a track of original global rank 1,011 in display position ten in its deepest case. The median original global rank at that display position was 11. The depth-100 .45 artist-overlap variant found more cross-artist held-out hits than expansion (315 versus 244) but had lower precision among its larger number of returned cross-artist validation slots (6.90% versus 8.66%). The same hits represented 3.46% versus 2.68% of requested validation slots.

Cohort differences matter. At depth 100, the .45 artist penalty raised cross-artist share from 5.31% to 21.41% for seeds whose primary artist had 31+ V3 tracks, while validation NDCG fell from .20389 to .19033. Multi-credit seeds saw cross-artist share rise from 26.58% to 42.72% and NDCG fall from .20574 to .18901. The 5–19 listener-support cohort had six validation queries, so its point estimates are descriptive. Full support, discography and credit cohorts are in the aggregate report.

## Performance and remaining evidence

The export measured 10,972,562 bytes. On Windows 11 AMD64, Python 3.12.14 with NumPy 2.5.4 and SciPy 1.18.1 using one OpenBLAS thread, the prepared depth-100 uncapped .95 selector measured p50 .0682 ms, p95 .0812 ms and max .6962 ms. The largest observed prepared-selector p95 was .0947 ms against a 2 ms budget. Sparse pair preparation across 5,474 seeds measured p50 1.497 ms, p95 3.526 ms and max 22.925 ms. That is separate offline work. The largest sparse graph had 9,900 directed edges. The experiment peaked at 588,537,856 process bytes, including training data reconstruction and aggregate statistics.

The real handler reproduced old ranks, omissions and response fields for default and explicit Most Similar across all 10,948 K=5/10 calls on the verified V3 snapshot. Locally, 66 model tests and 40 of 50 backend tests passed. Windows loopback restrictions prevented the remaining local TestClient cases. The offline experiment never changed the active serving model, catalog, API or deployment settings.

Any future release decision needs a sealed or fresh holdout with the candidate policy fixed before evaluation. Use identical eligible targets, compacted order, paired queries and cohort reporting. A matching HTTP/PostgreSQL environment must independently verify request and cold artifact-load latency, resource use and rollback against the Phase 3 budget. Prepared selector timings do not measure endpoint latency.

## Reproduction

Run from the repository root with the same pinned Phase 1–3 inputs and depth-100 export. Use a new output path. The candidate arrays, training database, per-query outputs and listening histories stay local.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
.venv/Scripts/python.exe -m ml.evaluate_mmr --candidates artifacts/recommendation-phase2-phase3-depth100.npz --output artifacts/recommendation-phase4-replay.json
```

The [aggregate results](../benchmarks/recommendation_phase4/results.json) include input hashes, depth-specific pool coverage and attrition, per-position global-rank and original-score summaries, cohort metrics and a public recording example.
