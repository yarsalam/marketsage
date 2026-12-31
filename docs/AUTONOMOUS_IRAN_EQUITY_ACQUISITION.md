# Autonomous Iranian equity acquisition and best-effort adjustment

## Purpose

Run TSETMC and CODAL acquisition independently for a symbol, preserve raw responses and hashes, calculate a provisional feed-based adjusted OHLCV series from whatever valid TSETMC data arrived, and emit a gap report. A failure or missing document at one provider must not stop the other provider or suppress calculations that are still possible.

The strict document-backed historical builder and its event assumptions are currently Foolad-specific. The generic multi-symbol runner can produce provisional feed-based outputs and per-symbol gap reports for the Pilot 60, but it does not make non-Foolad event ledgers or strict adjustment approvals available.

## Run locally

From the repository root:

```bash
python scripts/research/run_autonomous_iran_equity_adjustment.py \
  --output-root "$HOME/marketsage-data/iran-equity-autonomous"
```

Optional controls:

- `--codal-max-search-requests 500`: per-invocation CODAL search request budget. If CODAL returns HTTP 429 or the budget is reached, the collector preserves its checkpoint and the next invocation resumes the same CODAL run.
- `--codal-delay 1.5 --download-delay 1.5`: polite request pacing.
- `--skip-codal` / `--skip-tsetmc`: skip one provider for a controlled local test.
- `--symbol` and `--ins-code`: override the default instrument identity.

The output root contains timestamped run folders. The CODAL archive/checkpoint is kept in the stable codal_archive/ directory beneath the output root so repeated invocations resume rather than restart the search. Each TSETMC attempt is stored separately and never overwrites a previous capture.

## Multi-symbol Pilot 60 run

The same best-effort path can now be executed sequentially across the canonical research-only Pilot 60 selection. Generate `pilot_60_selection.json` with `build_pilot_60_orchestrator_config.py`, then run:

```bash
python scripts/research/run_autonomous_iran_equity_universe.py \\
  --selection-json /path/to/pilot_60_selection.json \\
  --output-root "$HOME/marketsage-data/iran-equity-autonomous" \\
  --codal-max-search-requests 5
```

The universe runner validates the canonical `PILOT_60_SELECTED_RESEARCH_ONLY` JSON and exactly 60 unique symbol/slug/insCode/ISIN identities, executes one symbol at a time, and preserves a separate report for every symbol. A failed provider process or malformed report for one symbol is recorded as a symbol-scoped failure and does not prevent the remaining symbols from running. CODAL uses a deliberately small per-symbol request budget; repeat the run to resume each symbol's stable CODAL checkpoint without discarding prior evidence. The universe summary includes the selection artifact SHA-256, per-symbol status, and counts of completed, gap-bearing, and failed runs.

This batch path produces provisional feed-based series and gap reports only. The strict document-backed builder remains Foolad-specific; other symbols stay explicitly provisional until their own event ledgers and reviewed CODAL packets are supplied.

## Run behavior

1. TSETMC acquisition: A0 and A1 chart histories, daily closing-price history, PA records, SC records, instrument identity and the last-trading-day endpoint are captured independently. Raw transport bytes, decoded payloads, normalized data, request metrics and SHA-256 hashes are retained by the existing downloader.
2. Best-effort adjustment starts as soon as the TSETMC attempt ends. It does not wait for CODAL documents: every available PA/SC factor is applied to A0 immediately, and A1 validation runs if A1 arrived.
3. CODAL acquisition then searches corporate-action categories for capital increases, shareholder meetings, material disclosures and dividend schedules. Main reports, attachment indexes and downloadable attachments are preserved with per-file hashes and a resumable manifest. A missing or rate-limited CODAL document therefore cannot block the already-generated price series.
4. Best-effort adjustment: when A0 exists, every valid PA factor is applied once to earlier OHLC rows. A same-date PA+SC event uses PA once for price; SC is kept as a separate share/volume dimension. An SC-only date uses old/new shares as a provisional price factor. Adjusted volume is put on the latest known share basis when an SC chain exists. No raw OHLC anomaly is silently repaired.
5. Validation: if A1 exists, A0/A1 date coverage and daily adjusted OHLC/volume are compared; mismatches are reported, not silently dropped.
6. Strict model attempt: the existing document-backed Foolad builder is attempted only when its reviewed event ledgers and all required TSETMC inputs exist. A strict-builder error becomes a reported gap; it does not erase the feed-based output.
7. Gap report: both autonomous_adjustment_report.json and .md list provider failures, missing datasets, unresolved PA/SC-to-CODAL document mapping, missing reviewed event ledgers, actual holder-level cashflow gaps and official-gazette coverage gaps.

## Important interpretation

- provisional_adjusted_ohlcv.csv is a feed-derived, best-effort all-action OHLCV series. It is not a legal event classification or production-approved adjustment.
- tsetmc_event_factor_ledger.csv marks every PA/SC event as unresolved until a CODAL document is linked and reviewed. Downloading a document is not the same as proving it explains a particular event.
- A0 can still be adjusted when A1 is unavailable; the report will explicitly say that independent A1 validation is missing.
- If SC is unavailable, raw volume is retained without claiming a latest-share-basis adjustment.
- A price-only/capital-only series and actual investor Total Return require event classification and source evidence. Actual Total Return additionally needs payment receipts/dates and holder-specific rights outcomes. A theoretical ex-date series must never be represented as actual investor return.
- CODAL and TSETMC are automatic sources in this pilot. A dedicated Official Gazette connector is not yet implemented; notices not available through CODAL/TSETMC are reported as a gap.
- Provider endpoints are public but undocumented/reverse-engineered in part. HTTP success and a valid response schema do not prove complete coverage, legal acceptance, or production eligibility.

## Acceptance checks

- The CODAL and TSETMC stages are invoked independently.
- A provider failure does not short-circuit the other provider.
- A0 plus any available PA/SC data produces a best-effort adjusted series.
- PA+SC overlap applies PA once to price; SC remains separate for volume.
- SC-only dates are clearly marked provisional.
- Missing A1, PA, SC, CODAL records, event mapping, actual cashflows and Gazette sources are explicit gaps.
- Raw files and manifests remain immutable across attempts.
- The run exits successfully after writing its report even when gaps remain; the report's result_status distinguishes COMPLETED from COMPLETED_WITH_GAPS.

The regression suite is tests/test_autonomous_iran_equity_adjustment.py, run by .github/workflows/autonomous-adjustment-regression.yml.
