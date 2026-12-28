# Foolad adjustment engine — end-to-end audit

Audit date: 2026-12-28  
Audited base: `95277d8466a881705928824d7cf724c130ce2551`  
Working branch: `research/foolad-adjustment-e2e`  
Scope: research-only; no production approval or automatic publication.

## Executive finding

The repository has working acquisition components, several adjustment/review implementations, an evidence ledger, and historical adjusted outputs. It does **not** yet demonstrate one configured, tested end-to-end pipeline that acquires fresh TSETMC/CODAL data, reconciles the evidence, calculates an accepted adjusted OHLCV series, and validates that output against a controlled reference.

The current Foolad orchestrator configuration intentionally leaves both `reconcile.argv` and `adjustment.argv` empty. When source changes require recalculation, the orchestrator correctly stops with `BLOCKED_RECONCILIATION_NOT_CONFIGURED`; it does not silently reuse a stale output. This fail-closed behavior must be retained until a tested reconciler and engine command are connected.

## Verified repository facts

### Acquisition

`scripts/research/adjustment/acquisition/marketsage_tsetmc_historical_downloader.py` is an acquisition-only downloader. Its declared outputs include TSETMC A0/A1 chart histories, daily closing-price JSON, PA and SC feeds, instrument identity and last-possible-trading-day data. It preserves raw transport bodies and decoded payloads with metadata/hashes. Its own module documentation explicitly says it does not calculate factors, merge PA/SC events, build a legal event ledger, or approve data.

The CODAL collector is `scripts/research/adjustment/acquisition/download_codal_corporate_actions.py`. The orchestrator invokes it independently from the TSETMC downloader and fingerprints the resulting snapshots. A bounded live smoke from the GitHub-hosted runner could not resolve the TSETMC or CODAL hostnames (`Temporary failure in name resolution`); this establishes a runner egress/DNS limitation, not that the public services are down. The local smoke script `scripts/research/adjustment/audit/run_foolad_live_replay.py` is provided for execution from a networked developer machine.

### Orchestration

`scripts/research/adjustment_orchestrator.py` provides run locking, immutable source fingerprints, semantic daily-record comparison, identity fingerprinting, review-approval checks, recalculation planning, and versioned run manifests. It runs CODAL and TSETMC acquisition stages, but the committed Foolad config currently has empty reconciliation and adjustment commands. A changed input therefore blocks before calculation.

The existing orchestrator tests are run by the current CI analysis job and passed on the audited base commit.

### Adjustment implementations

- `marketsage_adjustment_engine_v4` is the strongest tracked OHLCV research candidate found in this audit. It takes explicit A0, daily JSON, PA JSON, SC JSON and ledger inputs; writes into a new output directory; preserves input hashes; audits A0/JSON discrepancies and non-trading observations; and refuses to overwrite an existing output.
- V4 now accepts both the legacy headerless/semicolon A0 format and the headered newline CSV emitted by the TSETMC downloader. A regression test covers the downloader's exact header contract; before this fix, the downloader output could not be passed directly to V4.
- V4 treats a unique positive TSETMC PA ratio as a **research-only** price factor. A date match to a ledger row is diagnostic, not proof that the PA observation and issuer event are the same economic event. Its output status is `RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED`.
- V4 treats SC as a volume-basis input only and explicitly does not infer paid/free/mixed capital classification from share-count changes. This is safer than silently treating every SC-only event as a free capital increase, but it does not itself solve the event-economics problem.
- `marketsage_adjustment_engine_v5` validates explicitly linked PA/SC cases and reconstructs selected theoretical ex-right prices; it is a validator, not a series calculator.
- V6 is a candidate scanner/review-decision workflow. V7 is a fail-closed evidence/decision gate. V7 documentation explicitly says it is not an adjusted OHLCV, normalized-volume, or total-return engine.
- The older V2 implementation is not selected as canonical; it has weaker source/reconciliation controls than V4.

### Existing Foolad evidence and outputs

The tracked evidence contains the exact primary InsCode `46348559193224090`, raw daily/PA/SC snapshots, an event ledger, official-chart captures, TSE Client comparison files, and historical derived output.

The tracked historical derived manifest identifies engine version `1.0`, 4,269 daily rows, 23 PA records, 30 forward events and 7 SC-only events. It does not identify the currently audited V4 implementation and must not be presented as a fresh V4 replay.

The current acceptance JSON is provisional and retains a high-severity CODAL funding-source blocker and a total-return blocker. It also contains historical verification summaries that need reconciliation against the later acceptance-review artifacts before any release claim. A `READY` ledger status or a good provider-comparison metric is not, by itself, legal/economic verification.

### CI coverage and baseline status

On the audited base commit, GitHub Actions run `52261458349` showed:
- analysis job: passed, including orchestrator tests;
- admin workspace: passed;
- CI automation helper tests: passed;
- user frontend: failed TypeScript build because `AuthContextType` has no `refreshSession` property used by `src/app/auth/login/page.tsx`;
- user backend: build passed, but Jest failed to compile `markets.service.spec.ts` because the test calls four methods not implemented on `MarketsService`;
- the overall CI run failed.

The current main CI workflow did not run the V4, V5, V6 and V7 adjustment test suites. This branch adds a dedicated regression workflow. On commit `d1b1224`, 116 tests passed, including six focused tests for the TSETMC identity endpoint's `insCode=0` sentinel behavior, the committed-data Foolad V4 replay, the headered A0 CSV parser test, the TSETMC bounded-probe regression, and both CODAL v2.0.5 regression suites; the adjustment/acquisition package compile step also passed. On 2026-12-28, the developer machine completed a corrected live TSETMC replay after the identity validator was changed to accept the endpoint's `insCode=0` sentinel only when both ticker and issuer match the verified Foolad identity; conflicting non-zero codes remain rejected. The run reached all seven TSETMC endpoints and downloaded A0/A1 (4,296 rows each, 2007-03-11 through 2026-12-27), daily (4,709 rows), PA (23), SC (12), and identity metadata. V4 emitted 4,296 adjusted OHLCV rows, 35 event-decision rows, matched all 23 PA rows and 12 SC rows, and reported zero blockers and zero quarantined event groups. Its status remained `RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED`. Quality warnings were `A0_DATES_RECOVERED_WITHOUT_JSON_DAILY_ROW` (one date), `INVALID_JSON_OPEN_REPLACED_BY_A0_CANONICAL_VALUE` (one open), and `JSON_AND_A0_FIELD_MISMATCHES_RECORDED_A0_REMAINS_CANONICAL` (one open-field mismatch); A0 remained canonical. The run reported manifest SHA-256 `da895583b5261a13ccc6db1f57b2454f743b25f93e8e3bc4ee12046f921a0bf8`, but the smoke script writes its capture and output under a temporary directory and removes them on exit, so the manifest and row-level artifacts are not retained for independent inspection. The replay used the existing event ledger unchanged and inferred no CODAL legal classification. Live TSETMC and CODAL acquisition from GitHub-hosted runners remains blocked by DNS resolution failure.

## Local-only evidence boundary

The previous local Git status showed untracked evidence and output directories, including `foolad/engine-v2` through `engine-v6`, local run artifacts, raw A0/A1 files and event-ledger consolidation review outputs. These paths are not present in the audited GitHub tree at this commit. This GitHub-side audit cannot inspect or execute those local-only files. They must not be overwritten or treated as reviewed until their exact contents are made available in a controlled way.

## Required work before asking for a local pull/test

1. Keep all tracked adjustment, TSETMC acquisition and CODAL acquisition unit/regression suites in CI so failures are visible on the working branch.
2. Run the V4 pipeline against a frozen, hash-identified Foolad fixture from the committed evidence; compare output row counts, date coverage, raw OHLCV, factor boundaries, PA/SC decisions, quarantine counts and output hashes.
3. Reconcile V4's exact-date ledger diagnostic with the canonical event ledger and explicit event/source links. Do not equate date overlap with event identity.
4. Connect the orchestrator to a tested reconciliation command and a versioned adjustment command only after their input/output contracts are explicit. Keep the current fail-closed block until then.
5. Add regression cases for the Foolad 2026 dividend, the SC-only capital events, duplicate/reciprocal PA rows, missing or revised source rows, identity mismatch, non-trading/stale observations, and immutable-output behavior.
6. Validate the candidate series against the same frozen reference definition, field, anchor, date set, units and rounding policy. Explain residuals; do not rely on a single median-error statistic.
7. The draft PR is `#89` against the canonical research branch; it is not merged. After the latest CODAL regression run passes, provide the owner with a precise pull and local live-network smoke-test procedure. The live smoke must be run on a networked developer machine because the GitHub-hosted runner cannot resolve the external source hosts.

## Release boundary

This work remains research-only. Do not enable a scheduler, auto-approve ledger events, publish adjusted data as accepted, activate investment outputs, or claim total-return validity as part of this audit.


## CODAL document-processing gap and next implementation boundary

The current CODAL collector v2.0.5 classifies raw payloads by signatures (PDF, JPEG, PNG, GIF, TIFF, ZIP and OLE) rather than trusting URL extensions or HTTP content-type. It preserves downloaded bytes and hashes, and discovers explicit attachment links from HTML/inline JavaScript. This is acquisition and byte-level validation only.

It does not yet determine whether a PDF page has a usable text layer, OCR scanned PDFs/images, extract tables into provenance-bearing records, recursively inventory ZIP/OLE contents, or produce normalized evidence claims. A PDF that consists only of page images is currently still just a valid PDF container from the collector's perspective. The design boundary and proposed staged implementation are documented in `docs/research/CODAL_DOCUMENT_INGESTION_DESIGN.md`.

Regression coverage now includes deliberately mismatched MIME/signature cases and a scanned-PDF marker case. These tests validate byte identification only; they do not claim OCR support or OCR accuracy.

## Live replay artifact retention

The Foolad live replay script now accepts optional `--keep-output PATH`. When supplied, it copies the complete temporary workspace (raw TSETMC capture, acquisition manifest, staged symbol inputs and V4 outputs) to the requested path and includes `retained_artifacts_path` in the printed summary. The destination must not already exist and must not be inside the temporary workspace. Default behavior remains ephemeral. Unit tests cover complete copying, no-overwrite behavior and rejection of nested destinations.


## Retained live replay artifact inspection — 2026-12-28 (supersedes prior ephemeral run)

A second local live replay was run after adding `--keep-output`. The complete archive was received and inspected, including raw TSETMC payloads, acquisition manifest, staged Event Ledger, V4 outputs and quality report.

### Acquisition and cross-source checks

- A0: 4,296 rows, 2007-03-11 through 2026-12-27.
- A1: 4,296 rows, same date set as A0.
- TSETMC daily JSON: 4,711 rows, comprising 4,296 positive-volume dates and 415 zero-volume observations retained separately.
- PA: 23 rows; SC: 12 rows; identity payload: 22 rows.
- Every one of the 4,296 A0 trading dates has a JSON daily row. All six compared fields (open, high, low, close, last and volume) match exactly; no invalid JSON opens or positive-volume JSON dates missing from A0 were found.
- No zero-volume JSON date conflicts with an A0 trading date.
- V4 quality report: zero blockers, zero warnings, zero quarantined event groups, zero invalid ledger dates, and zero invalid ledger rows.
- Identity was validated using the TSETMC sentinel `insCode=0` only with matching ticker `فولاد` and issuer `فولاد مباركه اصفهان`; ISIN `IRO1FOLD0009` and instrumentID `IRO1FOLD0001` were retained.

### Event and factor diagnostics

- V4 emitted 35 source event decisions: 23 price-adjust records and 12 share-change records, on 30 distinct calendar dates. Five dates contain both a PA and an SC record.
- All 23 PA dates have an exact-date Event Ledger overlap. The reconciliation output explicitly labels these as `SAME_DATE_RECORDS_PRESENT_NOT_PROOF_OF_SAME_EVENT`; date equality does not prove that the TSETMC dEven is the AGM, entitlement, ex-date, approval or legal registration date.
- All 12 SC records were applied to historical volume basis only. No paid/free/mixed capital classification was inferred. Their event classification remains unverified by the V4 source comparison.
- Price factors were applied to dates strictly before each source dEven; share factors were applied to volume only. The cumulative products in this run are approximately 0.02484440447 for price and 122.46835443 for historical volume normalization. These are candidate transformation factors, not evidence that every underlying event has been legally classified.
- `total_return.csv` contains blank index values with `NOT_COMPUTED_NO_VERIFIED_INVESTOR_CASHFLOW_SERIES`. Total return is not calculated or validated.
- `expected_through` remains null. The run therefore has no explicit expected-latest-date target, even though its observed A0/A1 coverage ends on 2026-12-27.

### CODAL evidence boundary

The retained archive contains TSETMC raw payloads and the staged Event Ledger, but no original CODAL letters or attachments. Some ledger notes cite CODAL notices, including historical capital/dividend evidence, but those underlying documents were not part of this archive and were not independently inspected in this replay review. OCR/document ingestion and legal/economic classification remain separate pending work.

### Disposition

This run is materially cleaner than the prior ephemeral replay: the earlier three data-quality warnings are absent, all 4,296 daily trading rows reconcile exactly between A0 and JSON, and the complete artifact set is retained for audit. It still remains `RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED`. No event is newly accepted, no Event Ledger row is promoted, no production or scheduler approval is granted, and PR #89 remains unmerged.


## First retained live CODAL sample — 2026-12-28

A bounded local CODAL acquisition archive was received and inspected. The run is intentionally incomplete: it reached the global five-search-request budget while processing only the first query-plan item, `category-6-meetings` (pages 1–5 of 135 reported results; 100 unique letters discovered). It downloaded one letter, tracing number `1003037`; a second record (`1051356`) has metadata only. The run status is `PAUSED_REQUEST_BUDGET`, not acquisition completion. Categories 7, 2 and the dividend queries have not yet been searched in this invocation.

### Letter 1003037 — capital increase decision

The CODAL record identifies Foolad / فولاد مبارکه اصفهان and is titled `تصمیمات مجمع عمومی فوق العاده دوره ۱۲ ماهه منتهی به ۱۴۰۱/۱۲/۲۹`. Its publication and extraordinary-meeting date are both 1401/12/24 (2023-03-15). The machine-readable `Decision.html` says the displayed information matches the signed information; the derived two-page report PDF also has a native selectable text layer.

The capital-increase table in the HTML records:
- Previously registered capital: 530,000,000 million IRR, represented by 530,000,000,000 shares at 1,000 IRR nominal value.
- Approved increase: 270,000,000 million IRR, exactly 51% as stated by CODAL.
- Entire funding source: retained earnings (سود انباشته), 270,000,000 million IRR.
- Cash/receivables, reserves, revaluation surplus, share premium and cash contribution with pre-emptive-right waiver: zero.
- The resolution is marked قطعی. The text says the increase was to be registered with the Companies Registration Authority by the time of the FY 1401 ordinary AGM; this is a stated timetable, not proof of the actual legal registration date.

### Cross-check against the retained TSETMC replay

The same retained TSETMC archive contains one SC observation at dEven 2023-03-19 (Jalali 1401/12/28): old shares 530,000,000,000 and new shares 800,000,000,000. The increase is exactly 270,000,000,000 shares; the implied ratio is 800/530 = 1.5094339623, or 50.9434%, which rounds to the CODAL-stated 51%. The existing Event Ledger has `EV-FOOLAD-2023-03` on that exact TSETMC date as a capital-increase row. This is strong independent numerical and event-kind corroboration for linking CODAL letter 1003037 to the 2023-03-19 SC observation; the four-day gap between the meeting date and TSETMC dEven is retained rather than collapsed.

This cross-check does **not** establish the legal registration date, prove that all relevant eligibility/entitlement conditions are known, or independently justify changing the Event Ledger review status. The V4 replay still applies SC factors to volume basis only and does not infer paid/free/mixed treatment from the share ratio. The category-7 acquisition subsequently located registration notice 1004878. Its CODAL Decision.html states that registration occurred on 1401/12/25 (2023-03-16), and the attached Isfahan Companies Registration certificate visually corroborates the registered capital and share count. Keep the candidate link in research review pending explicit event-link review; do not collapse the meeting date, legal registration date and TSETMC dEven.

### Media and extraction findings

- `Decision.html`: valid HTML; the capital-increase table is structured in the source markup and contains the values above.
- Derived `seo-codal-report.pdf`: two pages; native text extraction succeeded. Its raw HTTP response had 5,778 bytes of ASP.NET server-error content after the PDF EOF marker. The collector retained the full raw response and a separately hashed derived PDF ending at the PDF EOF; do not discard or overwrite the raw response.
- Attachment `صورتجلسه مجمع عمومی فوق العاده-14011224.pdf`: two-page PDF, valid signature/EOF, but `pdftotext` returned no usable text. It is an image-only/scanned document and requires OCR. No OCR transcription or OCR confidence is claimed from this inspection.
- The attachment-index HTML confirms the attachment title and added date 1401/12/24 10:40.

Relevant source hashes from the acquisition manifest:
- Raw report response: `2736c7b3e9c635a8bc171959a6fac246552d412f44628979c50e8ac18aa2c2b3`.
- Derived report PDF: `b97e3821fa007da9589a7ce1915fde8e62d7a9017e4efeff35933efcb7bf021c`.
- Scanned meeting-minutes attachment: `343341a1a3ad9ad3633b383f3cadc13cfda018ec1087a4aa5a0fdec07fa74c13`.

### Disposition

This is the first CODAL document in the retained live workflow that independently corroborates a Foolad SC capital event's type, funding source, amount and rounded ratio. It materially improves the evidence for the 2023-03-19 share-count change, but does not close legal-registration verification or the OCR pipeline gap. No Event Ledger row is promoted, no production approval is granted, and PR #89 remains unmerged.


## Focused CODAL category resume support — 2026-12-28

The first live CODAL sample showed that the global five-request budget was consumed by category 6 (meetings), while category 7 (capital increases) had not yet been queried. To avoid repeatedly paging through the large meeting category, the collector now supports an optional `--query-ids` subset for the existing corporate-action query plan.

- `--query-ids category-7-capital-increase` searches only category 7 while reusing the same run checkpoint and immutable API-page cache.
- When this option is explicit, the download pass filters discovered letters by their recorded `_marketSage.query_hits`; old category-6-only letters are not selected again.
- Omitting `--query-ids` preserves the previous default query order and download behavior. `--scope all` cannot be combined with a query subset.
- Six regression tests cover focused selection, deterministic ordering/deduplication, unknown IDs, incompatible scope, query-hit filtering and unchanged default behavior.

A focused local resume procedure was added to `FOOLAD_LOCAL_SMOKE.md`. GitHub Actions run `52289130378` for head `85ed98be0453f47038530393f5022217f179d2a6` completed successfully: the full adjustment/evidence regression step and compile step both passed. The workflow summary does not expose a test count in the available run metadata, so no count is asserted here. The feature does not alter Event Ledger data or any event acceptance state.


### CODAL resume limit correction

Code review found that verified cached downloads were consuming the per-run download limit on resume. The limit now counts only letters that produce at least one new download attempt, so cached records cannot starve later category-7 discoveries. Two additional regression tests cover this behavior. GitHub Actions run `52289313919` for code-bearing commit `27c73ae2a9cad7a98d950a660f51dda78d685ea3` completed successfully; both the regression suite and compile step passed. A later documentation-only head is pending its own workflow run.


## CODAL category-7 completion and legal registration evidence — 2026-12-28

A second local CODAL archive was received after resuming the same checkpoint with the focused query `category-7-capital-increase`. The archive manifest reports:

- Status: `COMPLETED`.
- Focused query: category 7 only.
- Search requests in this invocation: 4 (within the configured maximum of 5).
- Category-7 result count: 62; pages 1–4 were all completed, with the last page containing 2 records.
- 162 unique letters are present in the combined checkpoint (100 category-6 records and 62 category-7 records).
- Five letters had new download attempts in this invocation; the manifest's `letters_with_new_download_attempts_this_invocation` is 5.
- The previous category-6 query remains incomplete at page 5 of 135; that does not prevent category 7 itself from being complete.

### Letter 1004878 — registration notice

The newly acquired CODAL record is for فولاد / شرکت فولاد مبارکه اصفهان:

- Tracing number: `1004878`.
- Title: `آگهی ثبت افزایش سرمایه`.
- CODAL publish/send date: 1401/12/25 10:08:15.
- The machine-readable `Decision.html` states that, under the extraordinary general meeting resolution dated 1401/12/24 and permit `DPM-IOP-01A-228` dated 1401/12/10, the company's capital increased from 530,000,000 million IRR to 800,000,000 million IRR.
- The same HTML explicitly states that the increase was registered with the Companies Registration Authority on 1401/12/25.
- The recorded increase is 270,000,000 million IRR from retained earnings.
- The attached one-page PDF is a scanned Isfahan Companies Registration certificate. Visual inspection (not automated OCR) shows registration number 7841, the company identity, the 530,000 billion IRR → 800,000 billion IRR capital change, and 800,000,000,000 ordinary registered shares of 1,000 IRR nominal value. The scan is image-only: `pdftotext` returns no usable text. No OCR transcript or confidence score is claimed.

The registered share-count movement is therefore 530,000,000,000 → 800,000,000,000, an increase of 270,000,000,000 shares. This exactly matches the SC share counts already present in the retained TSETMC replay. The implied new/old ratio is 800/530 = 1.5094339623, corresponding to +50.9434%, which rounds to the CODAL-stated 51%.

### Keep the three dates distinct

| Milestone | Jalali date | Gregorian date | Evidence meaning |
|---|---:|---:|---|
| Extraordinary general meeting | 1401/12/24 | 2023-03-15 | Resolution date in CODAL |
| Legal registration | 1401/12/25 | 2023-03-16 | Explicit date in CODAL Decision.html; supported by attached registration certificate |
| TSETMC SC dEven | 1401/12/28 | 2023-03-19 | TSETMC share-change effective observation |

The registration date is now supported by a specific CODAL registration notice; the earlier statement that legal registration was unverified is superseded. The TSETMC dEven remains three calendar days after the legal registration date and four calendar days after the meeting date. These dates must remain separate fields. Their proximity and exact share-count agreement support linking the CODAL notice to the TSETMC SC observation, but the event-link decision should remain explicit and reviewable rather than being inferred solely from date proximity.

### Integrity and media validation

For tracing number 1004878:

- Attachment: `آگهی_ثبت_افزایش_سرمایه_اسفند_1401.pdf`, 213,990 bytes, one page, PDF signature and EOF valid; SHA-256 `d994abb7b6c8f90f3e374c59d2027bc2b0fb13eb1c54ec9a0606af5abb9bd7e6`.
- `Decision.html`: SHA-256 `a916ff05e41d77b1bec771abb5644be325a04d78b455afe92b1fef527311babb`.
- Raw report response: SHA-256 `db1f79c1f7c0ae2582102da6714b529ed94b2728d262ebcab07c7a1fb4be254a`. It contains a PDF candidate followed by 5,779 bytes of server-error content; the collector preserved the raw response.
- Derived report PDF: SHA-256 `b7793f492a765ca6ce2432d6f458517862406d864e382e9d5c5fdd965214ea66`. The report PDF is not the registration certificate; the separate attachment above is the relevant scanned registry document.

The HTML and attachment are preserved separately. The raw report response must not be discarded or replaced by its derived PDF.

### Disposition and remaining gates

This materially closes the narrow legal-registration-date evidence gap for the 2023-03 capital increase. It does not implement OCR, automatically approve the Event Ledger link, or validate the economics of all other SC events. No Event Ledger row is promoted, no production approval or scheduler activation is granted, and PR #89 remains draft and unmerged. Next work is to record this source-backed three-date reconciliation in a reviewable evidence structure, implement page-level PDF text-layer detection/OCR with provenance, and continue the independent PA/SC event-economics review.

## Structured CODAL reconciliation regression — 2026-12-28

The CODAL↔TSETMC evidence record is stored at `data/market-research/iran-equities/adjustment-evidence/foolad/codal/FOOLAD-CODAL-SC-2023-03.json`. Its source index and per-symbol README preserve the distinction between public repository metadata and owner-retained source bytes.

A dedicated test module, `tests/test_foolad_codal_event_reconciliation.py`, verifies exact share-count/delta reconciliation, distinct meeting/legal-registration/provider dates, SHA-256 metadata shape and fail-closed review state. Its first CI run exposed a test-only floating-point exact-equality assertion (1.5094339622641508 versus the result of the same integer division). The assertion was corrected to use `math.isclose` with a 1e-12 relative tolerance; the underlying share counts and ratio were unchanged.

Dedicated Adjustment Regression run `52294323119` on commit `ccfa763b239cdf38b4ed35913d990edcc845387c` completed successfully: **136 tests passed**, and adjustment-package compile step succeeded. This validates the evidence contract and regression suite, not OCR, Event Ledger promotion, factor acceptance or production approval.
