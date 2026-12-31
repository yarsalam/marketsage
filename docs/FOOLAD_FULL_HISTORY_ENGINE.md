# Foolad full-history adjustment engine

The reproducible builder is `scripts/research/build_foolad_final_adjustment.py` (engine v3).

## Three independent series

1. **Adjusted Close / OHLC:** `adjusted_ohlcv_full_history.csv` applies all price-adjust events to OHLC once, with raw OHLCV preserved.
2. **Adjusted Volume:** in the same file, raw volume is converted to the latest known share-count basis using ShareChange ratios only. It remains separate from price factors.
3. **Total Return:** `theoretical_total_return_portfolio_v2.csv` is a self-financing ex-date portfolio model. It reinvests cash DPS at the first effective chart-session close, keeps reserved DPS as a restricted asset, uses the restricted asset to exercise paid rights, sells unfunded rights at theoretical intrinsic value, reinvests those proceeds, and applies free-share increases. `theoretical_total_return_event_audit.csv` records every state transition and arithmetic check.

Two additional DPS-only files remain available as sensitivities:
- `total_return_index_declared_dps_sensitivity.csv`
- `total_return_index_cash_dps_sensitivity.csv`

The model inputs include the 30-event theoretical TR ledger and the 12-event rights valuation ledger. FY1392 remains 660 = 313 cash + 347 reserved; FY1393 remains 450 = 50 cash + 400 reserved.

## Event policy and controls

- 23 PA observations and 12 SC observations reconcile to 30 unique event dates.
- For same-date PA+SC events, PA is applied exactly once to price. SC is used separately for share-basis volume normalization; PA and SC are never multiplied together for price.
- SC-only capital events use the supplied funding classification and old/new share ratio for historical price basis.
- Events affect chart rows strictly before their effective `dEven`; no synthetic trading rows are created.
- All 18 DPS values are checked against the exact PA reference-price difference.
- The 2021 capital event retains its 83.553738B retained-earnings + 0.446262B reserves split. The 2026 435B increase is classified as reserves in the current supplied-input model.
- The 285 raw OHLC quality flags are preserved. No raw price is silently repaired.
- The 1,000 IRR subscription price is an explicit theoretical assumption. Rights are valued at intrinsic value in the theoretical TR scenario, not at an actual realized market sale price.

## Reproduce

The committed CI snapshot currently covers **2007-03-11 through 2026-11-11 (4,266 sessions)**. The builder accepts explicit matched A0/A1 snapshots, including the separately archived 4,271-session snapshot through 2026-11-18; do not combine rows from different snapshots.

```bash
python scripts/research/build_foolad_final_adjustment.py \
  --symbol-dir data/market-research/iran-equities/adjustment-evidence/foolad \
  --output-dir /tmp/foolad-full-history \
  --raw-a0 data/market-research/iran-equities/adjustment-evidence/_shared/official_chart_validation/foolad_official_chart_raw.decoded.csv \
  --adjusted-a1 data/market-research/iran-equities/adjustment-evidence/_shared/official_chart_validation/foolad_official_chart_adjusted.decoded.csv \
  --price-adjust data/market-research/iran-equities/adjustment-evidence/foolad/raw/tsetmc/foolad_price_adjust_raw.json \
  --share-change data/market-research/iran-equities/adjustment-evidence/foolad/raw/tsetmc/foolad_share_change_raw.json \
  --event-ledger data/market-research/iran-equities/adjustment-evidence/foolad/event-ledger.csv \
  --tr-event-ledger data/market-research/iran-equities/adjustment-evidence/foolad/theoretical_total_return_event_ledger.csv \
  --rights-valuation-ledger data/market-research/iran-equities/adjustment-evidence/foolad/rights_theoretical_valuation_ledger.csv
```

The `Foolad full-history adjustment engine` workflow executes this replay on the exact commit and uploads the complete output directory as a workflow artifact.

## Research and release boundary

The computational engine is complete for the supplied event and rights assumptions. It is not a signed-source acceptance or production release.

- The theoretical Total Return is **not actual investor realized return**: actual dividend payment dates, holder-specific record-date entitlements, rights exercise/sale choices, realized sale proceeds and bank receipts are not represented.
- The 1,000 IRR subscription price and intrinsic-value rights sale are model assumptions.
- Adjusted Volume is a derived share-basis series; A1 validates raw volume, not adjusted volume.
- The 15.8B initial share anchor is carried back to 2007-03-11.
- A1 residuals and all raw OHLC exceptions remain visible; no factors are fit to A1.

CODAL source retrieval, original-file SHA-256 archival, and final acceptance remain a separate evidence workstream and do not prevent this engine from producing its research outputs.

## Actual investor Total Return engine (ready for verified documents)

A separate generic calculator is implemented at `marketsage_adjustment_engine_v7/actual_total_return.py`, with CLI `scripts/research/build_actual_total_return.py`. It is not Foolad-specific and can be reused for the 60-symbol universe.

Input template:
`data/market-research/iran-equities/adjustment-evidence/foolad/actual_total_return_cashflows_template.csv`

Each row is a portfolio-ledger movement with:
- `date`, `sequence`, `event_id`, `event_type`
- `cash_delta_irr`, `shares_delta`
- `receivable_delta_irr`, `rights_asset_delta_irr`
- `external_flow_irr` (positive = investor capital contribution; negative = withdrawal)
- `flow_timing` (`start` or `end`)
- `source_ref`, `source_sha256`, `verification_status`

Event mapping:
- Dividend record/entitlement: positive `receivable_delta_irr`.
- Actual dividend payment: negative receivable and positive cash on the actual payment date.
- Dividend reinvestment: negative cash and positive shares.
- Rights entitlement: positive rights asset using the verified market value or documented valuation.
- Rights sale: negative rights asset and positive cash at the realized sale price/date.
- Rights exercise: negative rights asset, subscription cash payment, positive `external_flow_irr`, and shares credited on the actual registration date.
- Free shares: positive `shares_delta`.

The calculator maps non-trading cashflow dates to the first chart session on/after the event date, applies deterministic same-day `sequence`, maintains cash/receivable/rights balances, and computes a time-weighted return index. It fails closed unless every event is marked VERIFIED/ACCEPTED and has a source reference plus a valid 64-character SHA-256.

Example after the actual cashflow ledger is populated from source documents:

```bash
python scripts/research/build_actual_total_return.py \
  --prices /path/to/adjusted_ohlcv_full_history.csv \
  --cashflows /path/to/actual_total_return_cashflows.csv \
  --output-dir /path/to/actual-total-return
```

This means the computational engine is ready for actual investor cashflows; it does not claim that the current proposed payment schedules are bank receipts or that actual holder-level outcomes have already been loaded.

