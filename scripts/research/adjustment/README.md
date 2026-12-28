# MarketSage research scripts

Canonical locations for reusable research tooling:

- `acquisition/`: source-data acquisition and refresh.
- `ledger/`: corporate-action ledger maintenance and consolidation.
- `audit/`: historical/offline audits.
- `tests/`: parser and research-tool tests.
- `engine/`: engine entrypoints and legacy aliases.
- `symbols/`: central symlink index for older symbol-specific scripts; originals remain beside evidence until path dependencies are refactored.
- `../ranking/`: ranking release gates (separate from adjustment).

The current generic adjustment prototype at `scripts/research/build_adjusted_series.py` is exposed as `engine/build_adjusted_series_legacy.py`; do not run it over accepted symbol outputs.

New, not-yet-classified evidence belongs in `data/market-research/iran-equities/adjustment-evidence/` `_shared/incoming/`; do not mix it directly into accepted `raw/` or `derived/` data.
