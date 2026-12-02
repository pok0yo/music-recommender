# Phase 6 metadata feasibility

**Implementation and catalog audit verified. Hybrid comparison pending.** Automatic approval review stopped both local benchmark attempts after an incidental connection to a Visual Studio telemetry endpoint with an unknown payload. The second attempt used only frozen files and blocked Python socket and subprocess operations. No complete benchmark output was available, so the Phase 6 relevance, discovery, fallback census, parity census and resource gates remain unverified. Most Similar remains the serving default. Exact uncapped V3 depth 100 remains the strongest measured simple offline comparator from Phase 5.

The [frozen protocol](../benchmarks/recommendation_phase6/protocol.json) binds the exact V3 recording rows and the Phase 4/5 manifests. The V3 pool, Stage 7 model, training database and validation-query digests are reverified at runtime. The experiment uses the same 910 validation queries and full-model eligible targets in compact K=10 order. No final holdout, new training or live serving was used.

## Field audit

| V3 field | Treatment |
| --- | --- |
| Model and canonical recording MBIDs | Verify UUIDs and preserve the catalog's canonical mapping. Use the existing Phase 2 selector for seed exclusion and canonical deduplication. |
| Ordered artist credits | Use distinct artist MBIDs. First verified credit is the primary feature. All additional credits are included without inferring which represent a featured performance from display text. |
| Recording title | Use label-free normalized lexical overlap. Title similarity never establishes identity. |
| Recording-to-release links | No verified relationship field in the pinned V3 projection. Omitted from scoring. No release IDs were inferred from titles or disambiguation. |
| Credit text, join phrases, disambiguation, external links | Excluded as scoring features. |
| Tags, genres, artwork, audio and supplementary derived fields | Excluded. |

The checksummed V3 projection has 5,474 unique canonical recordings and 59 model-MBID-to-canonical aliases. All 5,474 rows have artist UUIDs and source receipts, 724 have multiple distinct credits, and 5,470 have at least one normalized title token. The four token-empty titles trigger title fallback. No row supplies a verified release relationship. Disambiguation is present in 805 rows and never enters scoring. See [aggregate audit and dependency digests](../benchmarks/recommendation_phase6/audit.json).

MusicBrainz classifies its core database under CC0 and lists artist, release and recording tables in the core archive. The schema and credit documentation identify recording artist credits and their structured positions. V3's existing catalog preparation and repair paths verify recording identity and metadata against checksummed MusicBrainz source receipts. Phase 6 rechecks the frozen catalog content, the receipt domain and digest format. It does not reacquire upstream rows or revalidate the offline receipt payloads individually. [MusicBrainz data license](https://musicbrainz.org/doc/About/Data_License) · [Official dump inventory](https://musicbrainz.org/doc/MusicBrainz_Database/Download) · [MusicBrainz schema](https://musicbrainz.org/doc/MusicBrainz_Database/Schema) · [Artist credits](https://musicbrainz.org/doc/Artist_Credits)

## Scoring

Artist affinity averages first-credit UUID equality and Jaccard overlap over distinct artist credits. Title affinity uses Dice similarity on sets of NFKC casefolded Unicode alphanumeric tokens. The combined metadata score averages available components. Artist-only, title-only, and train-popularity controls isolate the available signals. Each variant uses within-pool midrank percentiles and weights .10, .25 and 1.00. Weight one is the metadata-only or popularity-only baseline, with original score and MBID as deterministic tie-breakers. This calibration aligns relative within-seed ranks. It does not estimate relevance probabilities.

Missing soft values keep the candidate's calibrated collaborative score. Entirely missing metadata returns the exact collaborative prefix even at weight one. Strict exclusion is a separate full-credit UUID policy that does not consume soft scores. The original candidate object retains the collaborative score, shared-listener evidence and global rank.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
.venv/Scripts/python.exe -m ml.evaluate_metadata --output artifacts/recommendation-phase6-replay.json
```

Run in a clean offline environment with network egress disabled at the host or executor level. A completed run writes Phase 5 denominators and per-cohort metrics, paired bootstrap results, and aggregate original-rank and score diagnostics by display slot. Input histories, per-listener rows and candidate and feature arrays stay local.

The local suites passed 70 model and 50 backend tests. Focused metadata tests passed after the guarded loader change, including alias exclusion, repeated credits, strict featured-credit overlap, missing titles and exact fallback. A final independent holdout and matched HTTP/PostgreSQL evidence remain necessary for a serving proposal. See the [copy-ready next prompt](recommendation-next-prompt.md).
