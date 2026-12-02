# Phase 2 artist-aware candidate selection

## Full benchmark recovered during Phase 3

The [full machine-readable report](../benchmarks/recommendation_phase2/results.json) supersedes the partial depth-100 report. The pinned rerun finished all 176 configurations and reproduced the independently checked depth-100 export byte for byte. It contains paired bootstrap intervals, cohort breakdowns, candidate attrition, deepest original ranks and resource measurements.

**Balanced winner is null.** All 80 capped Balanced candidates passed both discovery-gain gates, and none passed the 5% validation NDCG-loss gate. The highest validation NDCG for a Balanced candidate was .19113 for the exact V3 depth-100 primary-artist cap of three, compared with .25111 for compacted legacy. Its paired NDCG delta was -.05998 with a 95% interval from -.07113 to -.05021. Expanded retrieval alone improved NDCG by .01226 (95% interval .00945 to .01531), and remains the strongest simple relevance comparator for later experiments. Strict exclusion by itself lost .15364 NDCG (95% interval -.17652 to -.13413). Its 50%-of-best-score variant with a two-track all-credit cap rejected 141,780 seed-artist overlaps, 344,147 candidates below the floor, and 17,289 more at the cap. Exact V3 depth 100 reached original global rank 3,780 in the candidate pool.

The sweep uses 910 validation queries, 625 distinct seeds and 81,940 eligible target pairs, 16,956 of which are in V3. The candidate export is 10,972,562 bytes. Across 5,474 prepared V3 depth-100 calls, the all-credit cap-two selector with a .25 ratio floor measured p50 .0695 ms, p95 .1952 ms and max .7488 ms. The full offline sweep peaked at 592,535,552 process bytes. The test split was unused.

Phase 2 is an offline experiment on the checksummed V3 display catalog, frozen lambda-50 item-CF artifact, and cohort-v2 training index. It uses the frozen validation queries for policy comparison. The Stage 7 test split remains historical context. See the [Phase 1 audit](recommendation-audit.md) and [Phase 1 baseline](../benchmarks/recommendation_baseline/baseline.json).

## Candidate and policy contract

`ml/artist_candidates.py` calculates exact sparse co-listening overlap with the same five-listener item floor, three-listener edge floor and score formula as the existing model. It sorts descending by score and ascending by model recording MBID, then either takes the global prefix before joining V3 metadata or takes the prefix after restricting to V3. The original global rank remains attached in both cases.

The selector consumes a score-ordered prefix and rejects unsupported edges, missing display metadata, the seed and its canonical equivalents. Strict exclusion rejects any overlapping credited artist UUID, including featured artists, and rejects unknown credits. Caps can charge either the first credit or every credited artist. Canonical deduplication keeps the first viable row, so an earlier row rejected by a cap cannot block a later eligible alias. A ratio floor is relative to the strongest global model score across all strategies. Event histories and raw test queries stay in the offline environment.

The sweep compares depths 50, 100, 200 and 500 for both retrieval strategies. Policies include expanded retrieval alone, strict exclusion, caps of one through three under both accounting methods, exclusion plus those caps, and score floors of 25% and 50% for the two-track cap and the strict variants. The selector returns up to ten records in score order with their original scores and ranks. The display position is assigned independently. Attrition counts cover all scanned slots and charge each rejection to its first applicable rule. Candidate supply counts eligible cross-artist tracks across the whole policy-filtered prefix, including tracks beyond the ten display positions.

## Evaluation contract

- The two legacy comparators preserve API rank holes and compact to visible display order, respectively. All experimental lists use contiguous display positions for comparison with the compacted legacy baseline.
- NDCG uses binary targets and logarithmic discounts. Recall divides by the full frozen model-eligible target set per query. Precision divides by ten even when the selector abstains. Every reported paired interval is a percentile bootstrap of 1,000 listener-query resamples using seed 20261019. The intervals describe variation on the validation subset and are descriptive after the policy sweep.
- Cross-artist precision among returned cross-artist tracks divides observed cross-artist hits by known cross-artist recommendations across validation query slots. Cross-artist hits per requested slot divides the same hits by ten times the number of queries. Catalog reach is unique returned V3 recordings divided by 5,474. Validation target coverage is reported separately and does not change when a policy abstains.
- The 240 sampled seeds come from Phase 1, stratified by listener support, V3 primary-artist discography size, and credit count. Census results use all 5,474 seeds. Cohort comparisons use the full corresponding V3 groups and the frozen validation queries for those groups.
- Policy selection applies the published discovery, NDCG, candidate-supply and short-list gates. Among qualifying balanced configurations, the smallest depth wins, then the highest validation NDCG. The chosen configuration remains experimental pending a sealed or fresh holdout and endpoint validation.

## Validation comparison

The following comparisons use the same 910 frozen validation queries for V3 seeds. The diversity and short-list columns come from all 5,474 seeds. Legacy rankings have the same visible tracks in both orders.

| K=10 policy | Cross-artist share | Primary-artist diversity | Short lists | Validation NDCG | Recall | Precision |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Legacy, original ranks | 17.01% | 24.34% | 2,142 | .24661 | .05169 | .22813 |
| Legacy, compacted | 17.01% | 24.34% | 2,142 | .25111 | .05169 | .22813 |
| V3 depth 100, expanded only | 22.03% | 25.75% | 9 | .26336 | .05452 | .24473 |
| V3 depth 100, cap three primary credits | 69.97% | 56.58% | 16 | .19113 | .02995 | .15176 |
| V3 depth 100, cap three all credits | 72.22% | 56.49% | 17 | .19031 | .02965 | .15066 |
| V3 depth 100, strict exclusion | 100% | 51.23% | 15 | .09746 | .01162 | .09132 |
| V3 depth 100, strict exclusion, cap two all credits, 50% score floor | 100% | 77.48% | 4,409 | .07061 | .00869 | .06330 |

The two cross-artist relevance denominators produce different results. Legacy yielded 180 observed cross-artist hits across 2,093 returned cross-artist slots (8.60%) and 9,100 requested slots (1.98%). Expanded depth 100 yielded 244 hits across 2,816 returned cross-artist slots (8.66%) and 9,100 requested slots (2.68%). Strict exclusion at that depth yielded 831 hits across 9,100 returned cross-artist slots (9.13%). Its overall NDCG falls sharply because the frozen target set includes same-artist co-listens.

## Reproduce

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
.venv/Scripts/python.exe -m ml.evaluate_artist_candidates `
  --output artifacts/recommendation-phase2-replay.json `
  --experimental-export artifacts/recommendation-phase2-v3-depth100-replay.npz
```

Run from the repository root with the same local model, catalog, training database and validation-query files as Phase 1. The optional export and intermediate files belong under ignored `artifacts/`. Use new output paths. The committed report contains only metadata, aggregate measurements and a public track example.

## Candidate artifact lifecycle

The measured NPZ is a depth-100 reference for the exact V3-constrained path. It stores integer seed and neighbor keys into the pinned model ID array, float64 original scores, shared listener counts and original global ranks. Its manifest binds those keys to the model manifest and the V3 catalog version. It contains no listening histories. The aggregate report records its SHA-256 and size.

Regenerate the export whenever the V3 catalog version, model manifest or schema changes. A future loader should fail closed for experimental modes if these pins, the file checksum, shape, thresholds or ordering differ. Rollback would disable the opt-in modes and return to the still-pinned original ten-neighbor path, with cache and availability entries keyed to the catalog version and mode. Phase 2 uses no new loader or release setting. A loopback-capable HTTP and PostgreSQL environment is required to measure full endpoint latency before an activation proposal.

## Verification

| Check | Result |
| --- | --- |
| Fresh Phase 1 replay | Candidate-depth counts and census matched the published Phase 1 report. Skipped test queries in this run. |
| Legacy recommendation handler | Direct invocation with an offline V3 snapshot verified recording IDs, original ranks, omissions and status for 10,948 calls, covering every seed at K=5 and K=10. This bypasses HTTP, middleware and PostgreSQL. |
| Python model and experiment tests | 62 passed, including eight new tests for thresholds, canonical aliases, multi-artist overlap, cap accounting, ties, exhaustion, paired metrics and legacy rank holes. |
| Python backend tests | 37 passed outside the loopback-dependent TestClient group. A fresh full-suite attempt blocked in Windows loopback socket creation before the TestClient cases could proceed. |
| Frontend contract checks | TypeScript check and all three serverless Playwright contract assertions passed. Full browser and endpoint timing tests still require a loopback-capable environment. |
