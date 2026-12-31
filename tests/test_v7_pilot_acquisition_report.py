from __future__ import annotations

import hashlib

import pytest

from scripts.research.adjustment.acquisition.build_pilot_60_acquisition_report import (
    ReportError, build_report,
)


SOURCES = ("A0", "A1", "DAILY", "PA", "SC", "IDENTITY", "INFO")


def _fixtures(tmp_path):
    symbols = [
        {
            "symbol": f"S{i:02d}", "slug": f"ins-{1000+i}",
            "ins_code": str(1000+i), "isin": f"IRO1TEST{i:04d}",
            "company_name": f"Company {i}", "cohort": "LIQUIDITY",
        }
        for i in range(60)
    ]
    selection = {
        "status": "PILOT_60_SELECTED_RESEARCH_ONLY",
        "as_of_date": "2026-12-27",
        "selected_symbols": symbols,
    }
    metrics = {
        item["symbol"]: {
            "symbol": item["symbol"], "slug": item["slug"],
            "source_coverage": "|".join(SOURCES) if i == 0 else "A0|IDENTITY|INFO",
        }
        for i, item in enumerate(symbols)
    }
    raw_sources = {}
    for source in SOURCES:
        path = tmp_path / f"{source.lower()}.response"
        path.write_text(f"{source} payload", encoding="utf-8")
        raw_sources[source] = {
            "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    capture = {
        "status": "CAPTURE_PARTIAL_USABLE_WITH_BLOCKERS",
        "completed": [symbols[0]["slug"]],
        "blocked": {item["slug"]: ["network unavailable"] for item in symbols[1:]},
        "raw_sources": {symbols[0]["slug"]: raw_sources},
    }
    codal_complete = [symbols[0]["symbol"]]
    codal_summary = {
        "status": "CODAL_ACQUISITION_INCOMPLETE",
        "complete_symbols": codal_complete,
        "incomplete_symbols": [x["symbol"] for x in symbols[1:]],
        "failures": [],
    }
    metadata_path = tmp_path / "metadata.json"
    metadata_path.write_text('{"TracingNo":"123","Title":"meeting"}', encoding="utf-8")
    letter = {
        "symbol": symbols[0]["symbol"], "letter_id": "1000:123",
        "tracing_no": "123", "title": "meeting",
        "metadata_path": str(metadata_path),
        "metadata_sha256": hashlib.sha256(metadata_path.read_bytes()).hexdigest(),
    }
    file_path = tmp_path / "report.pdf"
    file_path.write_bytes(b"%PDF-1.7 sample")
    codal_index = {
        "letters": [letter],
        "files": [{
            "symbol": symbols[0]["symbol"], "path": str(file_path),
            "sha256": hashlib.sha256(file_path.read_bytes()).hexdigest(),
            "status": "DOWNLOADED", "validation_status": "PDF_SIGNATURE_AND_EOF",
        }],
    }
    return selection, capture, metrics, codal_summary, codal_index


def test_report_preserves_all_60_symbols_and_reports_symbol_scoped_gaps(tmp_path):
    selection, capture, metrics, summary, index = _fixtures(tmp_path)
    report = build_report(selection, capture, metrics, summary, index, {})
    assert report["selected_symbol_count"] == 60
    assert report["ready_for_manual_reconciliation_count"] == 1
    assert report["symbols_with_acquisition_gaps_count"] == 59
    assert report["symbols"][0]["status"] == "READY_FOR_MANUAL_RECONCILIATION"
    assert report["symbols"][0]["codal_hash_verified_download_count"] == 1
    assert report["production_approved"] is False
    assert report["event_classification"] == "NOT_PERFORMED"


def test_report_rejects_non_60_or_non_research_selection(tmp_path):
    selection, capture, metrics, summary, index = _fixtures(tmp_path)
    selection["selected_symbols"].pop()
    with pytest.raises(ReportError, match="exactly 60"):
        build_report(selection, capture, metrics, summary, index, {})


def test_completed_codal_search_without_letters_is_still_a_review_gap(tmp_path):
    selection, capture, metrics, summary, index = _fixtures(tmp_path)
    index["letters"] = []
    index["files"] = []
    report = build_report(selection, capture, metrics, summary, index, {})
    first = report["symbols"][0]
    assert "NO_MATCHING_CODAL_LETTERS_FOUND_REVIEW_REQUIRED" in first["gaps"]
    assert first["status"] == "PARTIAL_EVIDENCE_WITH_GAPS"


def test_metrics_outside_selected_universe_are_rejected(tmp_path):
    selection, capture, metrics, summary, index = _fixtures(tmp_path)
    metrics["OUTSIDE"] = {"symbol": "OUTSIDE", "slug": "outside", "source_coverage": ""}
    with pytest.raises(ReportError, match="outside selection"):
        build_report(selection, capture, metrics, summary, index, {})
