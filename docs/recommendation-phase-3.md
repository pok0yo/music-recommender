# Phase 3 recommendation modes

Most Similar is the default. Balanced and Discover remain disabled for the real catalog because the full Phase 2 grid found no Balanced policy within the 5% NDCG loss budget and strict Discover has no independent holdout approval. The demo provides illustrative versions of both modes. The active deployment, catalog, model and approval configuration were preserved. See the [full Phase 2 evidence](../benchmarks/recommendation_phase2/results.json).

## API and rack behavior

| Request | Outcome |
| --- | --- |
| Omitted `ranking` or `ranking=most_similar` | Identical legacy seed lookup, list length, original model rank gaps, omission count, onward availability and response shape |
| `ranking=balanced` or `ranking=discover`, with no verified configured experiment | `409 ranking_unavailable`, with a switch to Most Similar in the rack |
| Unknown, blank or repeated ranking parameter | `422 invalid_input` |
| Explicit mode in an isolated application with a verified experiment | Mode-tagged response with contiguous display ranks, genuine short or empty lists, and availability counts from the same mode |

`ranking` is independent of the existing demo URL setting `mode=demo`. Browser switching retains the seed, cancels stale requests and saves ranking, seed, and search context in browser history. Refresh, shared links, Back/Forward and onward reseeding restore the selected ranking. Dismissals stay local to each ranking, with the existing Most Similar storage key retained. The rack suppresses legacy K=10 hints on browse cards in experimental rankings until it receives a mode-verified count. An onward-empty result remains listenable. The decoder rejects missing or mismatched mode tags, experimental rank gaps, canonical seed aliases, missing onward counts, and any Discover track sharing a seed artist credit.

## Candidate loading and approval

`create_app` can take a trusted, explicit experiment configuration for an isolated test harness. The shipped application supplies none. The loader verifies the intended model manifest and catalog version, the exact file checksum, the 20,000,000-byte file and uncompressed inventory bounds, array types and dimensions, index membership, padding, frozen support floors and score calculations, and ordering by global rank, score and MBID. Fixed NPY headers are read before allocation, and the ZIP member allowlist excludes pickle and listener-history fields. At startup it uses the existing pure selector to build K=10 projections once. The request handler reads the projection plus a batched verified catalog lookup. Original model scores and global ranks stay internal. No training SQLite, sparse scoring or metadata acquisition is on the request path.

Regenerate the export and its checksum on a catalog or model version change. Review the approved policy and independent evaluation together with those pins. A future rollback removes the experimental configuration and invalidates candidate and mode caches, leaving the legacy default usable.

For a future real-catalog Discover proposal, freeze a fresh or sealed holdout and the policy before reading results. Require no more than 5% relative compacted NDCG@10 loss against Most Similar on the same frozen eligible targets, at least five post-policy cross-artist candidates for 90% of the stratified seeds, and a short-list rate increase of at most five percentage points. Report query and target coverage and the coverage of the stricter candidate pool separately. For both experimental modes, require 20 MB or less for candidate bytes and a warm selector p95 of 2 ms or less. The full-endpoint p95 budget for future comparison is both a maximum +25 ms and +25% relative to matched Most Similar requests, with the same release, workload and environment. Hosted activation requires separate permission.

## Validation and measurements

The [direct-handler profile](../benchmarks/recommendation_phase3/profile.json) uses the verified V3 snapshot and original frozen model on Windows. It bypasses network, PostgreSQL, middleware and response serialization. The Discover configuration was loaded in isolation solely to exercise and profile the contract.

| Local operation | Samples | p50 ms | p95 ms | Max ms |
| --- | ---: | ---: | ---: | ---: |
| Legacy direct handler, K=5/10 | 10,948 | .1170 | .1730 | 1.1891 |
| Explicit Most Similar, K=5/10 | 10,948 | .0877 | .1492 | 3.1594 |
| Discover direct handler, K=10 | 5,474 | .0249 | .0350 | .1947 |
| Discover pure selector, prepared rows | 5,474 | .0161 | .0190 | .0559 |

Cold verified legacy artifact loading took 7,741 ms. The additional offline candidate validation and projection took 1,331 ms with the model and catalog already loaded. The isolated process peaked at 258,707,456 bytes. The 10,972,562-byte candidate export and local selector passed their respective budgets. These timings do not estimate full endpoint cost.

The V3 census matched prior legacy rank and omission behavior on all 5,474 seeds at K=5 and K=10. Every explicit Most Similar response also matched its default response. Every Discover returned rank and onward count matched its verified projection. Locally, 62 model tests, 40 backend tests, four serverless Playwright contract tests and TypeScript checking passed. Windows loopback returned EACCES and blocked the local HTTP, PostgreSQL, TestClient and browser integration paths. The two added browser journeys cover keyboard selection, narrow layout, state restoration, reseeding, stale requests and unavailable-mode recovery. A loopback-capable test environment and independent holdout remain required before activation.

The [Phase 4 implementation prompt](recommendation-phase-4-prompt.md) defines the next offline experiment.
