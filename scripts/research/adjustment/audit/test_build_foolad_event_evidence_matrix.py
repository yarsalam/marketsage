from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("build_foolad_event_evidence_matrix.py")
SPEC = importlib.util.spec_from_file_location("foolad_event_matrix", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_build_matrix_groups_pa_sc_and_joins_ledger_by_exact_date(tmp_path: Path) -> None:
    pa = write_json(tmp_path / "pa.json", {
        "priceAdjust": [
            {"dEven": 20230319, "pClosing": 2549, "pClosingNotAdjusted": 2604},
            {"dEven": 20230320, "pClosing": 900, "pClosingNotAdjusted": 1000},
        ]
    })
    sc = write_json(tmp_path / "sc.json", {
        "instrumentShareChange": [
            {"dEven": 20230319, "numberOfShareOld": 530000000000,
             "numberOfShareNew": 800000000000},
        ]
    })
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "event_id,event_date_gregorian,event_type,status\n"
        "EV-1,2023-03-19,capital_increase,READY\n"
        "EV-2,2023-03-20,dividend,READY\n",
        encoding="utf-8",
    )
    codal = write_json(tmp_path / "codal.json", {
        "record_id": "CODAL-1",
        "linked_market_event": {
            "event_ledger_id": "EV-1",
            "d_even_gregorian": "2023-03-19",
        },
        "reconciliation": {
            "candidate_link_status": "STRONG_CORROBORATION_REQUIRES_EXPLICIT_REVIEW",
            "reviewer_decision": "PENDING",
        },
    })

    matrix, summary = MODULE.build_matrix(
        price_adjust_path=pa,
        share_change_path=sc,
        ledger_path=ledger,
        codal_paths=[codal],
    )

    assert len(matrix) == 2
    first = matrix[0]
    assert first["event_date_gregorian"] == "2023-03-19"
    assert first["event_ledger_id"] == "EV-1"
    assert first["price_adjust_present"] is True
    assert first["share_change_present"] is True
    assert first["shares_delta"] == 270000000000
    assert first["codal_record_id"] == "CODAL-1"
    assert first["review_required"] is True
    assert summary["counts"]["dual_pa_sc_dates"] == 1
    assert summary["counts"]["explicit_codal_links"] == 1
    assert summary["safety"]["event_ledger_modified"] is False
    assert summary["safety"]["production_approved"] is False


def test_date_overlap_without_curated_codal_record_is_not_a_codal_link(tmp_path: Path) -> None:
    pa = write_json(tmp_path / "pa.json", {
        "priceAdjust": [{"dEven": 20230319, "pClosing": 90, "pClosingNotAdjusted": 100}]
    })
    sc = write_json(tmp_path / "sc.json", {"instrumentShareChange": []})
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "event_id,event_date_gregorian,event_type,status\nEV-1,2023-03-19,dividend,READY\n",
        encoding="utf-8",
    )

    matrix, summary = MODULE.build_matrix(
        price_adjust_path=pa,
        share_change_path=sc,
        ledger_path=ledger,
        codal_paths=[],
    )

    assert matrix[0]["codal_link_status"] == "NO_EXPLICIT_STRUCTURED_CODAL_LINK"
    assert matrix[0]["review_required"] is True
    assert summary["counts"]["events_without_explicit_codal_link"] == 1


def test_duplicate_ledger_dates_fail_closed(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "event_id,event_date_gregorian,event_type,status\n"
        "EV-1,2023-03-19,capital_increase,READY\n"
        "EV-2,2023-03-19,dividend,READY\n",
        encoding="utf-8",
    )
    try:
        MODULE.load_ledger(ledger)
    except ValueError as exc:
        assert "duplicate Event Ledger date" in str(exc)
    else:
        raise AssertionError("duplicate Event Ledger dates must fail closed")


def test_write_outputs_refuses_overwrite(tmp_path: Path) -> None:
    output = tmp_path / "out"
    MODULE.write_outputs(
        [{"event_date_gregorian": "2023-03-19", "event_ledger_id": "EV-1"}],
        {"counts": {"unique_tsetmc_event_dates": 1}},
        output,
    )
    with (output / "foolad_event_evidence_matrix.csv").open(
        "r", encoding="utf-8-sig", newline=""
    ) as stream:
        assert list(csv.DictReader(stream))[0]["event_ledger_id"] == "EV-1"

    try:
        MODULE.write_outputs([], {}, output)
    except FileExistsError:
        pass
    else:
        raise AssertionError("existing evidence output must not be overwritten")
