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

## Important

Do not merge the draft PR or mark the Foolad series accepted solely because these smoke tests pass. Event identity, CODAL evidence links, PA/SC economics, residuals against the controlled reference, and the orchestrator's review gate still require validation.
