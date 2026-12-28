# Foolad local smoke test

This is a research-only network smoke. Run it from a networked developer machine; GitHub-hosted runners in this project could not resolve the TSETMC/CODAL hosts.

## 1. Checkout the test branch

```bash
cd "$HOME/projects/marketsage"
git fetch origin
git switch --track origin/research/foolad-adjustment-e2e
```

If the local branch already exists, use `git switch research/foolad-adjustment-e2e` instead.

## 2. Run the adjustment regression suite

```bash
python3 -m pytest -q \
  marketsage_adjustment_engine_v4/tests \
  tests/test_foolad_v4_committed_replay.py \
  scripts/research/adjustment/acquisition/test_tsetmc_historical_downloader.py \
  scripts/research/adjustment/acquisition/test_download_codal_v2_0_5.py \
  scripts/research/adjustment/acquisition/test_codal_downloader_v2_0_5_manifest_path_hotfix.py \
  tests/test_adjustment_orchestrator.py \
  tests/test_pa_sc_validation.py \
  tests/test_v6_core.py \
  tests/test_v6_cli.py \
  tests/test_v7_contracts.py \
  tests/test_v7_adapter.py \
  tests/test_v7_adapter_gate.py
```

## 3. Download live TSETMC data and replay V4

```bash
python3 scripts/research/adjustment/audit/run_foolad_live_replay.py \
  --keep-output "$HOME/tmp/marketsage-foolad-live-$(date -u +%Y%m%dT%H%M%SZ)"
```

The script:
- probes TSETMC endpoints, then downloads A0/A1, daily, PA, SC and identity for the exact primary InsCode;
- checks A0/A1 date-set consistency and the downloaded identity against `46348559193224090`;
- feeds the downloader's headered A0 CSV and the downloaded JSON feeds into V4;
- prints acquisition counts, V4 row counts, date coverage, blockers and warnings.

By default, downloaded files and V4 outputs are placed in a temporary directory and removed on exit. With `--keep-output`, the complete workspace is copied to the specified new destination before the temporary directory is removed. The destination must not exist; choose a fresh timestamped path. It does not overwrite the repository's evidence, ledger or derived outputs.

A V4 status of `BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES` means the engine emitted a review candidate but identified source/reconciliation blockers. It is not a successful acceptance. Even `RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED` is research-only.

## 4. Run a bounded CODAL acquisition

```bash
CODAL_OUT="$HOME/tmp/marketsage-codal-foolad"
mkdir -p "$HOME/tmp"

python3 scripts/research/adjustment/acquisition/download_codal_corporate_actions.py \
  --symbols "فولاد" \
  --scope corporate-actions \
  --output-root "$CODAL_OUT" \
  --run-id "local-$(date -u +%Y%m%dT%H%M%SZ)" \
  --max-search-requests 5 \
  --download-limit 1 \
  --timeout 25 \
  --delay 1 \
  --download-delay 1
```

This is deliberately limited to five search requests and one report download. The downloaded disclosures are raw evidence only; they do not automatically change or approve the event ledger.

## 5. Resume directly with the capital-increase disclosures

If the previous CODAL run paused at the global request budget while processing category 6, reuse its exact output root and run ID. The following locates the latest matching local run directory, derives its run ID, resumes the same immutable checkpoint, searches category 7 only, and downloads up to five letters discovered by that category. It does not re-download category-6-only letters.

```bash
cd "$HOME/projects/marketsage"

CODAL_OUT="$(find "$HOME/tmp" -maxdepth 1 -type d -name 'marketsage-codal-foolad-local-*' -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -n1 | cut -d' ' -f2-)"
if [ -z "$CODAL_OUT" ]; then
  echo "ERROR: previous CODAL output directory not found; do not start a new run blindly."
  exit 1
fi

RUN_ID="${CODAL_OUT##*/marketsage-codal-foolad-}"
echo "Resuming CODAL output: $CODAL_OUT"
echo "Run ID: $RUN_ID"

python3 scripts/research/adjustment/acquisition/download_codal_corporate_actions.py \
  --symbols "فولاد" \
  --scope corporate-actions \
  --query-ids category-7-capital-increase \
  --output-root "$CODAL_OUT" \
  --run-id "$RUN_ID" \
  --max-search-requests 5 \
  --download-limit 5 \
  --timeout 25 \
  --delay 1 \
  --download-delay 1
```

The focused query option was added after the first sample revealed that the original global request budget could be consumed by 135 pages of category-6 meeting results before category 7 was reached. The checkpoint remains resumable; query pages and raw responses are retained. The explicit query filter also limits downloads to letters whose recorded query hits include category 7. The default behavior is unchanged when `--query-ids` is omitted.

After the command completes, archive the same output directory before sharing it. Preserve the prior archive and do not overwrite either archive.

## Important

Do not merge the draft PR or mark the Foolad series accepted solely because these smoke tests pass. Event identity, CODAL evidence links, PA/SC economics, residuals against the controlled reference, and the orchestrator's review gate still require validation.


## 6. Build the complete TSETMC↔CODAL event evidence matrix

After a live CODAL acquisition has been resumed to completion and its curated reconciliation records have been reviewed, build a dated coverage matrix from the immutable TSETMC PA/SC feeds and Event Ledger:

```bash
cd "$HOME/projects/marketsage"
MATRIX_OUT="$HOME/tmp/foolad-event-matrix-$(date -u +%Y%m%dT%H%M%SZ)"
python3 scripts/research/adjustment/audit/build_foolad_event_evidence_matrix.py \
  --output-dir "$MATRIX_OUT"
```

The default run reads the repository's retained PA/SC snapshots, Event Ledger and explicit structured CODAL reconciliation JSON files. It writes:
- `foolad_event_evidence_matrix.csv`: one row per unique TSETMC event date, with PA/SC observations, exact-date Event Ledger join, explicit CODAL link status, source hashes and review gate.
- `summary.json`: source counts, PA/SC overlap dates, unmatched dates, CODAL link coverage and fail-closed safety flags.

The matrix groups multiple TSETMC feed observations on the same date; it does not equate 35 feed observations with 35 distinct economic events. It only recognizes a CODAL↔TSETMC link when a curated structured reconciliation JSON explicitly names the market date. Date proximity, matching dates or factor arithmetic alone never create a CODAL link. Existing output directories are never overwritten.

For an acquisition archive whose CODAL records have not yet been curated, the matrix deliberately reports those event dates as having no explicit structured CODAL link. Review and add a source-hashed reconciliation record before treating a link as supported.

The script is a coverage and review tool, not a new adjustment engine. It does not modify the Event Ledger, accept PA factors, infer the funding source of SC events, compute total return, promote a series or enable production.


## 7. Replay a retained live capture offline (no new network request)

If the live capture has already been downloaded and retained, rerun V4 against those exact immutable source bytes without contacting TSETMC again:

```bash
cd "$HOME/projects/marketsage"
REPLAY_OUT="$HOME/tmp/foolad-v4-replay-$(date -u +%Y%m%dT%H%M%SZ)"
python3 scripts/research/adjustment/audit/replay_foolad_capture.py \
  --input "$HOME/tmp/marketsage-foolad-live-14051007T094825Z.tar.gz" \
  --output-dir "$REPLAY_OUT"
```

Replace the input path only if the retained archive has a different exact name. The tool accepts either the retained directory or the `.tar.gz` created by `run_foolad_live_replay.py --keep-output`. It validates the acquisition manifest, A0/A1 date-set check, required source files and instrument identity, then runs the V4 engine into a new output directory. It does not modify the source archive or Event Ledger. The replay summary records source hashes, output row counts, blockers and warnings. It fails closed on incomplete acquisition or unsafe archive members, and refuses to overwrite an existing output directory.

This offline replay is a reproducibility check against the retained capture. A fresh live download remains a separate networked-machine operation; the GitHub-hosted CI workflow is not used as a live TSETMC/CODAL downloader.
