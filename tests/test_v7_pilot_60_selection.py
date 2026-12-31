from __future__ import annotations

import csv

import pytest

from scripts.research.adjustment.acquisition.select_pilot_60 import (
    SelectionError, load_snapshot, select_pilot,
)

FIELDS = [
    "as_of_date", "symbol", "slug", "ins_code", "isin", "company_name", "sector_code",
    "avg_daily_turnover_20d", "market_cap", "trading_days_20d",
    "positive_volume_days_20d", "corporate_action_count", "corporate_action_types",
    "data_gap_days", "unresolved_event_count", "source_coverage", "last_trade_date",
    "instrument_status",
]


def _row(i: int, **overrides):
    row = {
        "as_of_date": "2026-12-27", "symbol": f"S{i}", "slug": f"ins-{i}",
        "ins_code": str(100000 + i), "isin": f"IRO1TEST{i:05d}",
        "company_name": f"Company {i}", "sector_code": f"{i:04d}",
        "avg_daily_turnover_20d": str(1000 + i), "market_cap": str(100000 + i),
        "trading_days_20d": "20", "positive_volume_days_20d": "18",
        "corporate_action_count": str(i % 7), "corporate_action_types": "PA|SC" if i % 7 else "",
        "data_gap_days": str(i % 5), "unresolved_event_count": str(i % 3),
        "source_coverage": "A0|A1|DAILY|PA|SC|TSETMC_CODAL_MIRROR",
        "last_trade_date": "2026-12-27", "instrument_status": "A",
    }
    row.update({k: str(v) for k, v in overrides.items()})
    return row


def _write(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def test_selects_exact_20_20_10_10_with_exclusive_cohorts(tmp_path):
    path = tmp_path / "snapshot.csv"
    _write(path, [_row(i) for i in range(1, 101)])
    rows, as_of, digest = load_snapshot(path, "2026-12-27")
    result = select_pilot(rows, as_of, digest)
    assert result["selected_count"] == 60
    assert result["cohort_counts"] == {
        "CORPORATE_ACTION_COMPLEXITY": 10,
        "DATA_QUALITY_CHALLENGE": 10,
        "LIQUIDITY": 20,
        "SECTOR_DIVERSITY": 20,
    }
    codes = [item["ins_code"] for item in result["selected_symbols"]]
    assert len(codes) == len(set(codes)) == 60
    assert result["status"] == "PILOT_60_SELECTED_RESEARCH_ONLY"


def test_missing_required_metric_fails_closed(tmp_path):
    path = tmp_path / "bad.csv"
    fields = [f for f in FIELDS if f != "market_cap"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerow({k: v for k, v in _row(1).items() if k in fields})
    with pytest.raises(SelectionError, match="missing required columns"):
        load_snapshot(path, "2026-12-27")


def test_mixed_snapshot_dates_fail_closed(tmp_path):
    path = tmp_path / "mixed.csv"
    _write(path, [_row(1), _row(2, as_of_date="2026-12-26", last_trade_date="2026-12-26")])
    with pytest.raises(SelectionError, match="mixed as_of_date"):
        load_snapshot(path, "2026-12-27")


def test_insufficient_distinct_sector_candidates_fail_closed(tmp_path):
    path = tmp_path / "sectors.csv"
    rows = [_row(i, sector_code="SAME") for i in range(1, 80)]
    _write(path, rows)
    snapshot, as_of, digest = load_snapshot(path, "2026-12-27")
    with pytest.raises(SelectionError, match="SECTOR_DIVERSITY"):
        select_pilot(snapshot, as_of, digest)


def test_wrong_expected_snapshot_date_fails_closed(tmp_path):
    path = tmp_path / "stale.csv"
    _write(path, [_row(1)])
    with pytest.raises(SelectionError, match="does not match required"):
        load_snapshot(path, "2026-12-28")


def test_invalid_active_status_fails_closed(tmp_path):
    path = tmp_path / "inactive.csv"
    _write(path, [_row(1, instrument_status="I")])
    with pytest.raises(SelectionError, match="not active"):
        load_snapshot(path, "2026-12-27")


def test_complexity_cohort_requires_actual_corporate_actions(tmp_path):
    path = tmp_path / "no-actions.csv"
    rows = [_row(i, corporate_action_count=0, corporate_action_types="") for i in range(1, 101)]
    _write(path, rows)
    snapshot, as_of, digest = load_snapshot(path, "2026-12-27")
    with pytest.raises(SelectionError, match="CORPORATE_ACTION_COMPLEXITY"):
        select_pilot(snapshot, as_of, digest)


def test_missing_optional_metrics_are_retained_for_data_quality_cohort(tmp_path):
    path = tmp_path / "partial.csv"
    rows = [_row(i) for i in range(1, 101)]
    rows[-1].update({
        "avg_daily_turnover_20d": "",
        "market_cap": "",
        "corporate_action_count": "",
        "data_gap_days": "",
        "unresolved_event_count": "",
        "corporate_action_types": "PA",
        "source_coverage": "A0|DAILY",
    })
    _write(path, rows)
    snapshot, as_of, digest = load_snapshot(path, "2026-12-27")
    result = select_pilot(snapshot, as_of, digest)
    assert result["selected_count"] == 60
    challenge = [x for x in result["selected_symbols"] if x["cohort"] == "DATA_QUALITY_CHALLENGE"]
    assert any(x["ins_code"] == rows[-1]["ins_code"] for x in challenge)


def test_duplicate_symbol_names_fail_closed(tmp_path):
    path = tmp_path / "duplicate-symbol.csv"
    _write(path, [_row(1), _row(2, symbol="S1")])
    with pytest.raises(SelectionError, match="duplicate symbol"):
        load_snapshot(path, "2026-12-27")


def test_mixed_snapshot_error_precedes_row_date_validation(tmp_path):
    path = tmp_path / "mixed-invalid-row.csv"
    _write(path, [
        _row(1),
        _row(2, as_of_date="2026-12-26", last_trade_date="2026-12-27"),
    ])
    with pytest.raises(SelectionError, match="mixed as_of_date"):
        load_snapshot(path, "2026-12-27")
