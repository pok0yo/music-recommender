# Phase 5 release evidence

**Keep Most Similar as the serving default and retain exact uncapped V3 depth 100 as the strongest simple offline comparator.** The independently sealed final holdout is unavailable. Validation supports further evaluation of expansion, and its discovery gains fall below the Balanced gates.

The [dated protocol](../benchmarks/recommendation_phase5/protocol.json) binds the Phase 4 input manifest, catalog, model, training index, candidate export, seed sample, evaluation code and bootstrap. All deterministic fields in the 176 Phase 2 and 56 Phase 4 configurations reproduced on fresh runs. We excluded resource timings and the optional regenerated Phase 2 export from that equality comparison. The experiment used no Stage 7 test queries.

| Policy | NDCG@10 | Recall@10 | Precision@10 | Hit rate | MRR | Cross-artist share | Short / zero |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Legacy Most Similar | .25111 | .05169 | .22813 | .57473 | .38979 | 17.01% | 2,142 / 17 |
| Exact uncapped expansion | .26336 | .05452 | .24473 | .59560 | .39354 | 22.03% | 9 / 0 |
| Primary cap three | .19113 | .02995 | .15176 | .56154 | .38853 | 69.97% | 16 / 0 |
| Strict exclusion | .09746 | .01162 | .09132 | .36264 | .18860 | 100% | 15 / 2 |
| Depth-100 uncapped MMR .95 | .26300 | .05429 | .24385 | .59560 | .39409 | 22.18% | 9 / 0 |
| Depth-100 artist overlap MMR .65 | .26193 | .05365 | .24297 | .60989 | .39733 | 25.15% | 9 / 0 |
| Depth-40 artist overlap MMR .45 | .23441 | .04556 | .21516 | .60769 | .39941 | 35.02% | 9 / 0 |

Expansion's paired NDCG gain over legacy was .01226 with a 95% bootstrap interval of [.00945, .01531]. Its hit rate gained .02088 [.01209, .02967]. The paired intervals are descriptive validation evidence. Each listener contributed at most one query per split, and we resampled listener queries using the fixed Phase 4 seed and replicate count.

The validation pipeline constructed 11,082 queries. Of those, 3,195 were unscorable on the full model and another 6,977 had seeds outside V3, leaving 910 queries on 625 distinct V3 seeds. A further 503 listeners never entered the constructed query count because they lacked a seed in the anchor period. The 910 queries have 81,940 eligible targets, 16,956 of which are in V3 (20.69%). Across policies, Recall divides by fixed full-model eligible targets and Precision uses ten requested slots even for short or empty lists. NDCG and MRR use compact display ranks, and Hit Rate measures whether at least one target appeared.

The [machine-readable evidence](../benchmarks/recommendation_phase5/results.json) reports paired deltas for all five metrics versus both primary controls, and census and relevance breakdowns by support, V3 artist discography size and single versus multiple credited artists. Low support has only six validation queries. The Phase 4 .45 artist-overlap comparison showed losses for large discographies and multi-credit seeds when increasing cross-artist share. Novelty is slot-weighted `-log2(train item support / 16,726)`. Expansion scored 7.418 bits versus 7.453 for legacy, so its additional cross-artist slots do not establish greater train-popularity novelty.

Same-artist overlap checks all known credits, and unknown relationships count in the returned-slot denominator and are tallied separately. Primary and all-credit diversity sum distinct credits within each list and divide by known primary slots or known credit occurrences, respectively. Expansion reached 25.75% primary and 32.19% all-credit diversity, versus 24.34% and 30.69% for legacy. Artist and catalog coverage use the pinned V3 universes. Cross-artist precision uses returned known-cross slots. Cross-artist target yield uses all 9,100 requested validation slots. Expansion scored 244/2,816 (8.66%) and 244/9,100 (2.68%), respectively.

| Decision gate | Validation evidence |
| --- | --- |
| Balanced discovery | Expansion missed +10 pp cross-artist and +5 pp primary diversity. Cap three met both and missed relevance. |
| Balanced relevance, supply and short lists | Expansion passed all three. The highest-cross MMR within the relevance budget missed cross-artist gain, and the .45 depth-40 MMR missed relevance, supply and expansion dominance. |
| Discover | Strict exclusion returned only verified cross-artist tracks and met supply and short-list thresholds. Its validation relevance fell below the preregistered 5% loss limit. |
| Independent holdout | Blocked. No independent steward seal with untouched queries was available. |
| Matched PostgreSQL endpoint latency | Open. The pinned read-only fixture run did not finish. |
| Serving approval | Blocked. Most Similar remains active. |

The optional holdout reader checks a separately supplied seal digest, exact protocol and input digests, a fixed UTC window after the historical test and training periods, declared cohort and steward attestation, unique listener query keys, canonical alias and within-query deduplication, V3 seed eligibility and full-model target eligibility. The holdout input is private JSONL with one `listener_key` and an `events` array of `at` and `recording_id` per line. Supply `--holdout`, `--seal`, and `--seal-sha256` together. The steward must substantiate cohort membership, completeness, custody and untouched outcomes independently. File and date checks alone do not establish independence.

## Reproduction and rollback

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
.venv/Scripts/python.exe -m ml.evaluate_artist_candidates --output artifacts/phase5-artist-replay.json
.venv/Scripts/python.exe -m ml.evaluate_mmr --output artifacts/phase5-mmr-replay.json
.venv/Scripts/python.exe -m ml.evaluate_release --output artifacts/phase5-evaluation.json
.venv/Scripts/python.exe -m backend.profile_release_evidence matched --output artifacts/phase5-pg-profile
```

Use fresh paths and the pinned local artifacts. The matched command requires the existing local project PostgreSQL server. It creates and removes a randomly named temporary database built from the checksummed V3 rows, uses the restricted loopback reader for API requests, and binds the test server to an ephemeral loopback port. The uncapped projection exists only in that isolated test process. Both policies use K=10, the same seed order and 20 warmup plus 240 measured requests per policy. Credentials, listener histories, per-query values and expanded arrays stay outside the commit.

The offline evaluation passed 10,948 explicit/default Most Similar parity cases. All 68 local model tests and 50 backend tests passed, including UUID alias, uniqueness, denominator, repeated mode and invalid mode checks. No deployment or artifact mutation was needed. A later opt-in rollback would remove the experimental projection and retain the pinned Most Similar path.

## Performance evidence

| Verified snapshot HTTP | Warm n | p50 ms | p95 ms | Max ms | Cold model load ms | Peak process bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Most Similar | 240 | 4.726 | 5.845 | 70.907 | 5,769 | 224,796,672 |
| Exact expansion | 240 | 3.735 | 4.917 | 6.337 | 6,090 | 260,403,200 |

The loopback [diagnostic profile](../benchmarks/recommendation_phase5/profile.json) used the verified in-memory V3 release. Expansion preparation took another 2,618 ms after cold model load. First requests were 88.84 ms and 82.92 ms, respectively. The 10,972,562-byte export and .071 ms prepared selector p95 passed their offline budgets, and the full offline evaluation peaked at 636,067,840 process bytes. The diagnostic HTTP values exclude PostgreSQL.

The existing local database connection initially timed out or lacked the matching release. The isolated PostgreSQL fixture attempt was stopped by automatic approval review after an incidental connection to a Visual Studio telemetry endpoint with an unknown payload. No completed matched PostgreSQL figures were available. Rerun the matched fixture with network egress restricted to loopback in a compatible environment to evaluate both the +25 ms and +25% p95 thresholds.

[Copy-ready Phase 6 prompt](recommendation-phase-6-prompt.md)
