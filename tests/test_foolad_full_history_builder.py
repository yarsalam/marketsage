"""End-to-end regression for the immutable Foolad full-history research builder."""
from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "data/market-research/iran-equities/adjustment-evidence"
SYMBOL_DIR = EVIDENCE / "foolad"
CHART = EVIDENCE / "_shared/official_chart_validation"
RAW_A0 = CHART / "foolad_official_chart_raw.decoded.csv"
A1 = CHART / "foolad_official_chart_adjusted.decoded.csv"
PA = SYMBOL_DIR / "raw/tsetmc/foolad_price_adjust_raw.json"
SC = SYMBOL_DIR / "raw/tsetmc/foolad_share_change_raw.json"
LEDGER = SYMBOL_DIR / "event-ledger.csv"
BUILDER = ROOT / "scripts/research/build_foolad_final_adjustment.py"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_foolad_full_history_engine_replays_all_three_independent_series(tmp_path):
    inputs = (RAW_A0, A1, PA, SC, LEDGER)
    before = {str(path): sha256(path) for path in inputs}
    output = tmp_path / "foolad-full-history"
    command = [
        sys.executable, str(BUILDER),
        "--symbol-dir", str(SYMBOL_DIR),
        "--output-dir", str(output),
        "--raw-a0", str(RAW_A0),
        "--adjusted-a1", str(A1),
        "--price-adjust", str(PA),
        "--share-change", str(SC),
        "--event-ledger", str(LEDGER),
    ]
    completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["symbol"] == "فولاد"
    assert manifest["insCode"] == "46348559193224090"
    assert manifest["snapshot"] == {
        "first_date": "2007-03-11",
        "last_date": "2026-11-18",
        "a0_rows": 4271,
        "a1_rows": 4271,
        "common_rows": 4271,
    }
    assert manifest["corporate_actions"]["ledger_events"] == 30
    assert manifest["corporate_actions"]["price_adjust_records"] == 23
    assert manifest["corporate_actions"]["share_change_records"] == 12
    assert manifest["corporate_actions"]["dividend_events_with_dps"] == 18
    assert manifest["corporate_actions"]["capital_increase_events"] == 12
    assert manifest["validation"]["all_dps_reconcile_exactly_to_tsetmc_price_difference"] is True
    assert manifest["validation"]["raw_volume_exact_match_count_vs_a1"] == 4271
    assert manifest["validation"]["raw_ohlc_quality_exception_rows"] == 285
    assert manifest["release_status"] == "PROVISIONAL_NOT_ACCEPTED_FOR_SCORING"

    adjusted = read_csv(output / "adjusted_ohlcv_full_history.csv")
    price_only = read_csv(output / "price_only_adjusted_close.csv")
    tr_gross = read_csv(output / "total_return_index_declared_dps_sensitivity.csv")
    tr_cash = read_csv(output / "total_return_index_cash_dps_sensitivity.csv")
    factors = read_csv(output / "corporate_action_factor_ledger.csv")
    dividends = read_csv(output / "dividend_reconciliation_ledger.csv")
    capital = read_csv(output / "capital_rights_entitlement_ledger.csv")
    quality = read_csv(output / "raw_ohlc_quality_exceptions.csv")

    assert all(len(rows) == 4271 for rows in (adjusted, price_only, tr_gross, tr_cash))
    assert len(factors) == 30
    assert len(dividends) == 18
    assert len(capital) == 12
    assert len(quality) == 285
    assert tr_gross[0]["gross_declared_dps_index_base_100"] == "100"
    assert tr_cash[0]["cash_only_dps_index_base_100"] == "100"

    # Same-date PA+SC: PA is applied once to price; SC remains an independent
    # share/volume factor. Multiplying the two price factors is prohibited.
    overlaps = [row for row in factors if row["price_adjust_and_share_change_same_date"] == "true"]
    assert len(overlaps) == 5
    for row in overlaps:
        assert row["price_factor_used_once"] == row["price_adjust_factor"]
        assert row["do_not_multiply_pa_and_sc_for_price"] == "true"
        assert row["volume_share_multiplier"] != ""

    # Preserve the two mixed rights issues and the two dividend-reserve links.
    by_event = {row["event_id"]: row for row in capital}
    assert by_event["EV-FOOLAD-2011-02"]["paid_increase_billion"] == "7.9"
    assert by_event["EV-FOOLAD-2013-07-C"]["paid_increase_billion"] == "4.2"
    assert by_event["EV-FOOLAD-2014-08"]["paid_increase_billion"] == "12.5"
    assert by_event["EV-FOOLAD-2015-10"]["paid_increase_billion"] == "20"
    assert by_event["EV-FOOLAD-2014-08"]["linked_reserved_dps_irr"] == 347
    assert by_event["EV-FOOLAD-2015-10"]["linked_reserved_dps_irr"] == 400
    assert "83.553738B retained earnings + 0.446262B reserves" in by_event["EV-FOOLAD-2021-05"]["source_evidence"]
    assert by_event["EV-FOOLAD-2026-03"]["source_evidence"] == "RESERVES"

    # The source snapshots remain byte-for-byte unchanged.
    assert before == {str(path): sha256(path) for path in inputs}
