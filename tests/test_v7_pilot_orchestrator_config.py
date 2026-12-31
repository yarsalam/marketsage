from __future__ import annotations

import json

import pytest

from scripts.research.adjustment.acquisition.build_pilot_60_orchestrator_config import (
    ConfigBuildError, build_config,
)


def _selection():
    return {
        "status": "PILOT_60_SELECTED_RESEARCH_ONLY",
        "selected_symbols": [
            {
                "symbol": f"S{i:02d}", "slug": f"ins-{1000+i}",
                "ins_code": str(1000+i), "isin": f"IRO1TEST{i:04d}",
                "company_name": f"Company {i}",
            }
            for i in range(60)
        ],
    }


def test_builds_review_gated_multi_symbol_orchestrator_config(tmp_path):
    selection_path = tmp_path / "selection.json"
    selection_path.write_text(json.dumps(_selection()), encoding="utf-8")
    output = tmp_path / "config-output"
    repo_root = tmp_path / "repo"
    evidence_root = repo_root / "data" / "evidence"

    summary = build_config(selection_path, output, repo_root, evidence_root)
    config_path = output / "adjustment_orchestrator.pilot60.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    symbols = config["symbols_file"]
    assert summary["status"] == "CONFIG_READY_REVIEW_GATED"
    assert summary["selected_symbol_count"] == 60
    assert config["repo_root"] == str(repo_root)
    assert config["evidence_root"] == str(evidence_root)
    assert config["collectors"]["codal"]["argv"][1].endswith("acquire_pilot_codal_evidence.py")
    assert config["collectors"]["tsetmc"]["argv"][6] == "--out"
    assert config["reconcile"]["argv"][2] == "run"
    assert config["adjustment"]["argv"][2] == "publish"
    assert config["codal_document_processing"]["argv"][1].endswith("process_codal_collector_run.py")
    assert config["reviewed_codal_packet_to_v7"]["packet_path"] == (
        "{evidence_root}/{slug}/codal-review-packet-reviewed.json"
    )
    assert config["reviewed_codal_packet_to_v7"]["argv"][1].endswith(
        "build_v7_bundle_from_reviewed_codal_packet.py"
    )
    assert "{slug}/codal-review-packet-reviewed.json" in config["adjustment_input_files"]
    assert (output / "pilot_60_selection.json").is_file()
    assert symbols.endswith("pilot_60_symbols.csv")
    assert config["adjustment_input_files"] == [
        "{slug}/codal-review-packet-reviewed.json",
        "{slug}/v7-review-bundle.json",
        "{slug}/raw/{symbol}_raw.csv",
    ]
    from scripts.research.adjustment_orchestrator import read_config
    loaded = read_config(config_path)
    assert len(loaded["symbols"]) == 60
    assert summary["production_approved"] is False


def test_config_builder_rejects_duplicate_selected_identities(tmp_path):
    selection = _selection()
    selection["selected_symbols"][1]["ins_code"] = selection["selected_symbols"][0]["ins_code"]
    selection_path = tmp_path / "selection.json"
    selection_path.write_text(json.dumps(selection), encoding="utf-8")
    with pytest.raises(ConfigBuildError, match="duplicate ins_code"):
        build_config(selection_path, tmp_path / "out", tmp_path, tmp_path / "evidence")
