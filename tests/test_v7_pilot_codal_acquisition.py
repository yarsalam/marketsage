from __future__ import annotations

import json

import pytest

from scripts.research.adjustment.acquisition.acquire_pilot_codal_evidence import (
    PilotCodalError,
    inspect_progress,
    load_selection,
    write_symbols_csv,
)


def _selection():
    return {
        "status": "PILOT_60_SELECTED_RESEARCH_ONLY",
        "selected_symbols": [
            {
                "symbol": f"S{i:02d}", "company_name": f"Company {i}",
                "ins_code": str(100000 + i), "isin": f"IRO1TEST{i:04d}",
                "slug": f"ins-{100000 + i}",
            }
            for i in range(60)
        ],
    }


def test_load_selection_requires_exactly_60_unique_verified_identities(tmp_path):
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(_selection()), encoding="utf-8")
    rows = load_selection(path)
    assert len(rows) == 60

    invalid = _selection()
    invalid["selected_symbols"][1]["ins_code"] = invalid["selected_symbols"][0]["ins_code"]
    path.write_text(json.dumps(invalid), encoding="utf-8")
    with pytest.raises(PilotCodalError, match="duplicate"):
        load_selection(path)


def test_load_selection_rejects_non_research_selection(tmp_path):
    path = tmp_path / "selection.json"
    payload = _selection()
    payload["status"] = "PRODUCTION_APPROVED"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PilotCodalError, match="research-only"):
        load_selection(path)


def test_symbols_csv_preserves_company_identity_fields(tmp_path):
    path = tmp_path / "selected.csv"
    write_symbols_csv(_selection()["selected_symbols"], path)
    text = path.read_text(encoding="utf-8-sig")
    assert "symbol,company_name,ins_code" in text
    assert "S00,Company 0,100000" in text


def test_progress_is_complete_only_when_all_query_categories_are_complete(tmp_path):
    symbols = _selection()["selected_symbols"]
    root = tmp_path / "codal"
    run_id = "pilot-20261229"
    first = symbols[0]
    from scripts.research.adjustment.acquisition.download_codal_corporate_actions import safe_component, QUERY_PLAN
    run_dir = root / safe_component(first["symbol"]) / "runs" / safe_component(run_id)
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({
        "status": "COMPLETED",
        "query_progress": {item["id"]: {"completed": True} for item in QUERY_PLAN},
    }), encoding="utf-8")
    state = inspect_progress(symbols, root, run_id)
    assert state["complete_count"] == 1
    assert state["incomplete_count"] == 59
    assert state["status"] == "CODAL_ACQUISITION_INCOMPLETE"


def test_progress_surfaces_rate_limit_as_blocker(tmp_path):
    symbols = _selection()["selected_symbols"]
    root = tmp_path / "codal"
    run_id = "pilot-20261229"
    from scripts.research.adjustment.acquisition.download_codal_corporate_actions import safe_component
    run_dir = root / safe_component(symbols[0]["symbol"]) / "runs" / safe_component(run_id)
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({
        "status": "PAUSED_RATE_LIMIT", "stopped_reason": "HTTP 429",
        "query_progress": {},
    }), encoding="utf-8")
    state = inspect_progress(symbols, root, run_id)
    assert state["status"] == "CODAL_ACQUISITION_BLOCKED"
    assert state["failed_count"] == 1
