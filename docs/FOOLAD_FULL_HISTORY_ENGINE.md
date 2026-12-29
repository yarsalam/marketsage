# Foolad full-history adjustment engine

This repository now contains the reproducible full-history builder at
`scripts/research/build_foolad_final_adjustment.py`.

## Independent output series

The builder emits separate files for:

1. `adjusted_ohlcv_full_history.csv` — all-action adjusted OHLC and share-normalized volume, with raw OHLCV preserved.
2. `price_only_adjusted_close.csv` — capital-action-only adjusted close, excluding cash-dividend reinvestment.
3. `total_return_index_declared_dps_sensitivity.csv` — theoretical ex-date reinvestment using gross declared DPS.
4. `total_return_index_cash_dps_sensitivity.csv` — theoretical ex-date reinvestment using cash DPS after the 347 IRR FY1392 and 400 IRR FY1393 reserved allocations.

It also emits the event-factor ledger, 18-row dividend reconciliation, 12-row capital/rights ledger, A1 daily and period validation, 285 raw-OHLC exception register, manifest, and audit report.

## Event policy

- 23 PA observations and 12 SC observations reconcile to 30 unique event dates.
- For same-date PA+SC events, PA is applied exactly once to price. SC is used separately for share-basis volume normalization; PA and SC are never multiplied together for price.
- SC-only capital events use the supplied funding classification and old/new share ratio for the historical price basis. This assumption remains explicit in the factor ledger.
- Events affect chart rows strictly before their effective `dEven`; no synthetic trading rows are created.
- Raw A0 values and their 285 OHLC quality flags are preserved. No raw price is silently repaired.
- All 18 DPS values are checked against the exact PA reference-price difference. FY1392 (660 = 313 cash + 347 reserved) and FY1393 (450 = 50 cash + 400 reserved) remain separately represented.
- The 2021 capital event retains its 83.553738B retained-earnings + 0.446262B reserves breakdown. The 2026 435B increase is classified as reserves in the current supplied-input model.

## Reproduce

The source data is already in the repository. Example:

```bash
python scripts/research/build_foolad_final_adjustment.py \
  --symbol-dir data/market-research/iran-equities/adjustment-evidence/foolad \
  --output-dir /tmp/foolad-full-history \
  --raw-a0 data/market-research/iran-equities/adjustment-evidence/_shared/official_chart_validation/foolad_official_chart_raw.decoded.csv \
  --adjusted-a1 data/market-research/iran-equities/adjustment-evidence/_shared/official_chart_validation/foolad_official_chart_adjusted.decoded.csv \
  --price-adjust data/market-research/iran-equities/adjustment-evidence/foolad/raw/tsetmc/foolad_price_adjust_raw.json \
  --share-change data/market-research/iran-equities/adjustment-evidence/foolad/raw/tsetmc/foolad_share_change_raw.json \
  --event-ledger data/market-research/iran-equities/adjustment-evidence/foolad/event-ledger.csv
```

The `Foolad full-history adjustment engine` workflow performs this replay on the exact commit and stores the complete output directory as a workflow artifact.

## Research and release boundary

This is a complete, deterministic research build for the supplied snapshot and supplied event assumptions. It is not a signed-source acceptance or production release.

- Total Return outputs are theoretical ex-date sensitivities, not actual investor realized returns. Actual payment dates, holder-specific rights exercise/sale, and realized rights proceeds are not represented.
- The 1,000 IRR subscription price remains a model assumption.
- Volume normalization is a derived share-basis series; A1 validates raw volume, not adjusted volume.
- The 15.8B initial share anchor is carried back to 2007-03-11.
- A1 price residuals and all raw OHLC exceptions remain visible; no factors are fit to A1.

CODAL source retrieval, original-file SHA-256 archival, and final acceptance remain a separate evidence workstream and do not prevent this engine from producing its research outputs.
