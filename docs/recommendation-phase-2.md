# Phase 2 artist-aware candidate selection

Implemented offline retrieval and deterministic artist-aware selection for the pinned V3 catalog. The available evidence covers the legacy census and six exact V3-constrained policies at depth 100. The Windows workspace disconnected before the full sweep report could be recovered. No experimental mode has been qualified for activation.

## Implementation

`ml/artist_candidates.py` reconstructs exact sparse item-CF scores with lambda 50, at least five training listeners per item and at least three shared listeners per edge. Ties follow ascending model MBID. It can take a global prefix before joining V3 metadata or constrain retrieval to V3 first. Each edge retains its original global rank and score.

The pure selector drops unsupported edges, missing display metadata, the seed and canonical equivalents. Strict exclusion rejects overlapping artist UUIDs across all credits, including features, and rejects unknown credits. Caps can count the primary credit or all credits. The first viable candidate wins a canonical tie. Ratio floors compare each score with the strongest global eligible edge. The selector preserves score order and returns at most ten display rows. Attrition counts cover the whole scanned prefix and use the first reason that applies. Cross-artist supply counts tracks that survive policy rules throughout the prefix, including those beyond the ten display positions.

`ml/evaluate_artist_candidates.py` compares both retrieval strategies at depths 50, 100, 200 and 500. Its 176 configurations cover expansion, exclusion, caps of one through three, their combinations, and 25% and 50% score floors at selected settings. It uses the frozen validation queries, computes paired listener-query bootstrap intervals, and leaves the test queries sealed for this phase. The production API, UI, deployment and release pins remain as before.

## Verified subset

The [machine-readable report](../benchmarks/recommendation_phase2/results.json) contains the independently replayed depth-100 subset. The diversity and completeness columns cover all 5,474 V3 seeds. Validation uses 910 frozen queries on V3 seeds.

| K=10 policy | Cross-artist share | Primary-artist diversity | Short lists | Validation NDCG | Recall | Precision |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Legacy, original ranks | 17.01% | 24.34% | 2,142 | .24661 | .05169 | .22813 |
| Legacy, compacted | 17.01% | 24.34% | 2,142 | .25111 | .05169 | .22813 |
| V3 depth 100, expanded only | 22.03% | 25.75% | 9 | .26336 | .05452 | .24473 |
| V3 depth 100, cap three primary credits | 69.97% | 56.58% | 16 | .19113 | .02995 | .15176 |
| V3 depth 100, cap three all credits | 72.22% | 56.49% | 17 | .19031 | .02965 | .15066 |
| V3 depth 100, cap two all credits, 25% score floor | 74.05% | 67.93% | 2,352 | .16688 | .02508 | .12769 |
| V3 depth 100, strict exclusion | 100% | 51.23% | 15 | .09746 | .01162 | .09132 |
| V3 depth 100, strict exclusion, cap two all credits, 50% score floor | 100% | 77.48% | 4,409 | .07061 | .00869 | .06330 |

Expanded retrieval is the simplest promising baseline for further testing. It improves compacted validation NDCG by 4.88% and cuts short lists by 2,133, while its cross-artist and diversity gains fall short of the Balanced gates. Both three-track caps clear the discovery gates, but they lose about 24% NDCG and exceed the 5% loss budget. Expanded retrieval, both three-track caps, and strict exclusion supply at least five eligible cross-artist candidates for 239/240 stratified seeds. The 25% capped floor reduces supply to 173/240. The 50% strict floor with the all-credit cap reduces it to 88/240 and produces 3,072 empty lists. The full-grid winner remains unverified.

All paired point estimates use the original frozen model-eligible target set. Recall divides by that set and Precision uses the requested ten slots. NDCG uses original rank holes for the original-order legacy comparator and compacted display positions for the other rows. Cross-artist precision uses cross-artist slots only. For legacy, 180 cross-artist hits across 2,093 such slots yield 8.60% and the same hits across 9,100 requested slots yield 1.98%. Expansion yields 244 hits across 2,816 cross-artist slots (8.66%) and 9,100 requested slots (2.68%). Strict exclusion yields 831 cross-artist hits in 9,100 slots (9.13%) while overall validation NDCG falls. These are later co-listens. The V3 catalog reach of legacy and expansion is 5,403/5,474 and 5,414/5,474, respectively. The aggregate report distinguishes reach from the cross-artist precision denominators.

## Export, verification and recovery

The experimental V3-constrained depth-100 export measured **10,972,562 bytes**, below the 20 MB budget. The independent readback verified the model and catalog binding, dimensions, numeric types, membership, support floors, self-exclusion, padding, and original global rank ordering. The export uses integer keys into the exact pinned model ID array and stores original float64 scores and ranks. It belongs in ignored `artifacts/` along with the input data. Regenerate on catalog, model or schema changes. A future experimental loader should verify those pins and the file SHA-256 before use. Rollback is disabling experimental modes and serving the existing pinned legacy path.

A fresh Phase 1 replay matched census and candidate-depth counts without reading Stage 7 test queries. The real recommendation handler matched recording IDs, ranks, omission counts and status for every V3 seed at K=5 and K=10 (10,948 direct calls against the offline catalog snapshot). Frozen scoring reproduced every V3 seed's stored top ten during the first sweep. That sweep reached report serialization and failed on a NumPy boolean. The serialization fix passed the regression tests, and the workspace disconnected on the rerun after progress passed 5,000 seeds. The earlier depth-100 export supplied the independently verified aggregate subset.

- **62 model tests passed**, including eight new benchmark and selection tests.
- **37 backend tests passed**. Windows loopback setup blocked nine TestClient cases. Direct handler parity bypasses HTTP and PostgreSQL.
- **Three frontend contract tests and TypeScript checking passed**. Browser journeys and full endpoint latency require compatible HTTP and database access.

The full results, paired intervals, eligible-target counts, complete attrition and cohort breakdowns, maximum original ranks, selector timing and peak process memory remain pending. Recover the final output from the original workspace if available, using its hashes to verify the inputs. Otherwise rerun from the repository root with the local Phase 1 pinned inputs and fresh paths. The benchmark was run on Windows AMD64 with Python 3.12.14 and one OpenBLAS thread.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
.venv/Scripts/python.exe -m ml.evaluate_artist_candidates --output artifacts/recommendation-phase2-replay.json --experimental-export artifacts/recommendation-phase2-v3-depth100-replay.npz
```

See the [copy-ready Phase 3 prompt](recommendation-phase-3-prompt.md) for the remaining evidence gate and the implementation sequence.
