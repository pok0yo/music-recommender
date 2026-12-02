# Recommendation release evidence follow-up

Most Similar stays active. Exact uncapped V3 depth 100 remains the sole candidate for further independent evaluation. This decision freezes the Phase 5 legacy and expansion controls, compact K=10 ranks, full-model eligible targets, cohort denominators and paired bootstrap before any new outcomes. The [Phase 5 protocol](../benchmarks/recommendation_phase5/protocol.json) and [Phase 6 protocol](../benchmarks/recommendation_phase6/protocol.json) govern the follow-up. The Phase 4 MMR qualification list remains empty.

## Checks and open gates

| Evidence | Status |
| --- | --- |
| Frozen inputs | Local SHA-256 values matched the pinned V3 recording rows, Stage 7 manifest, cohort-v2 training SQLite, validation queries, depth-100 export and Phase 5/6 protocols. |
| Legacy and expansion | Phase 5 reproduced 10,948 legacy parity cases. Its 910 validation queries gave .25111 vs .26336 NDCG@10 and 17.01% vs 22.03% cross-artist share. The paired NDCG gain was .01226 with a 95% interval of [.00945, .01531]. |
| Balanced discovery | Expansion missed the +10 pp cross-artist and +5 pp primary diversity gates. Phase 5 measured gains of +5.02 and +1.41 pp. |
| Balanced relevance, supply and short lists | Expansion passed on Phase 5 validation. NDCG rose, 239/240 sampled seeds had at least five cross-artist candidates, and short lists fell from 2,142 to 9. |
| Phase 6 hybrid | Pending. No clean egress-blocked executor was verified. The current Windows executor denied WSL access and Docker daemon access. Earlier telemetry-related stops still apply. No new hybrid relevance, discovery, fallback, resource or parity counts were measured. |
| Independent holdout | Pending. The workspace supplied neither a steward-sealed final dataset nor a separately supplied seal digest. Confirm authorized handling, independent custody, complete extraction and temporal isolation before reading outcome rows. |
| Offline resource budgets | Phase 5 measured 10,972,562 candidate bytes and .071 ms prepared selector p95. Both passed their respective 20 MB and 2 ms budgets. |
| Matched HTTP/PostgreSQL | Pending. No isolated PostgreSQL profile was completed. Phase 5 snapshot HTTP reported 5.845 ms legacy and 4.917 ms expansion p95. Both matched endpoint gates, +25 ms and +25% p95, remain open. |
| Recording-to-release signals | Pending verified, pinned recording–track–release links and independent provenance review. Phase 6 V3 audited coverage was zero. |

## Resume in a clean executor

Place the pinned inputs in a local checkout with host-level outbound network access blocked. For profiling, keep HTTP and the disposable PostgreSQL cluster on loopback and use the expected restricted reader and fixture administrator. Retain the worker stdout and aggregate output. Verify the temporary database, process and socket are removed before publishing cleanup evidence. Enter the holdout only after its steward attestation and independently supplied seal have been verified.

```text
python -m ml.evaluate_metadata --output artifacts/recommendation-phase6-replay.json
python -m backend.profile_release_evidence matched --output artifacts/recommendation-phase5-matched-clean
python -m ml.verify_release_followup --replay artifacts/recommendation-phase6-replay.json --matched artifacts/recommendation-phase5-matched-clean
```

The verifier accepts either output independently. It checks frozen aggregate control parity, the complete hybrid grid and stated gates, and the matched PostgreSQL summaries against the Phase 5 budgets. Host isolation, fixture cleanup, run provenance and holdout independence require separate evidence. Preserve private inputs and per-query evidence locally and publish only checked aggregates.

[Copy-ready next prompt](recommendation-release-next-prompt.md)
