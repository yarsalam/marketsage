from __future__ import annotations

import csv
import json
from types import SimpleNamespace

import pytest

from scripts.research.adjustment_engine.v7_pipeline import PipelineInputError, publish, run


def bundle_data():
    return {
        "schema_version": 1,
        "instrument": {"symbol": "فولاد", "ins_code": "46348559193224090"},
        "evidence": [
            {"evidence_id": "e1", "source_kind": "CODAL", "locator": "codal://decision",
             "sha256": "a" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
            {"evidence_id": "edate", "source_kind": "CODAL", "locator": "codal://date",
             "sha256": "b" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        ],
        "observations": [
            {"observation_id": "pa1", "source_kind": "PA", "provider_date": "2024-01-02",
             "payload_sha256": "c" * 64, "source_locator": "tsetmc://pa1"}
        ],
        "events": [{
            "event_id": "evt1", "event_type": "CASH_DIVIDEND",
            "source_observation_ids": ["pa1"],
            "typed_dates": [{"value": "2024-01-03", "kind": "FIRST_AFFECTED_SESSION",
                             "evidence_ids": ["edate"]}],
        }],
        "decisions": [
            {"decision_id": "d-class", "subject_id": "evt1", "dimension": "EVENT_CLASSIFICATION",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1"], "payload": {"event_type": "CASH_DIVIDEND"}},
            {"decision_id": "d-link", "subject_id": "evt1", "dimension": "SOURCE_LINK",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1"], "payload": {"event_id": "evt1", "observation_id": "pa1"}},
            {"decision_id": "d-date", "subject_id": "evt1", "dimension": "LEGAL_DATE_MAPPING",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1", "edate"],
             "payload": {"date_kind": "FIRST_AFFECTED_SESSION", "effective_date": "2024-01-03"}},
            {"decision_id": "d-quality", "subject_id": "evt1", "dimension": "EVIDENCE_QUALITY",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1"], "payload": {"quality_status": "ACCEPTED", "quarantined": False}},
            {"decision_id": "d-factor", "subject_id": "evt1", "dimension": "PRICE_FACTOR",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1"], "payload": {"factor": "0.5"}},
        ],
    }


def create_inputs(tmp_path):
    bundle = tmp_path / "bundle.json"
    bundle.write_text(json.dumps(bundle_data(), ensure_ascii=False), encoding="utf-8")
    raw = tmp_path / "raw.csv"
    raw.write_text(
        "date,open,high,low,close,final_price,volume,value,trades\n"
        "2024-01-02,100,110,90,105,104,10,1000,1\n"
        "2024-01-03,80,88,72,84,83,20,2000,2\n",
        encoding="utf-8",
    )
    return bundle, raw


def test_v7_gate_adapter_and_research_publish(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    workspace = tmp_path / "workspace"
    assert run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(workspace),
                                symbol="فولاد", ins_code="46348559193224090")) == 0
    manifest = json.loads((workspace / "pipeline_manifest.json").read_text(encoding="utf-8"))
    assert manifest["approved_price_factors"] == 1
    assert manifest["production_approved"] is False
    with (workspace / "adjusted-series.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["adjusted_close"] == "52.5"
    assert float(rows[1]["adjusted_close"]) == 84.0
    target = tmp_path / "published"
    assert publish(SimpleNamespace(input_dir=str(workspace), output_dir=str(target))) == 0
    assert (target / "approved-factors.json").is_file()


def test_v7_pipeline_rejects_cross_instrument_bundle(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["instrument"]["ins_code"] = "wrong"
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PipelineInputError, match="does not match"):
        run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(tmp_path / "out"),
                            symbol="فولاد", ins_code="46348559193224090"))


def test_publish_rejects_mutated_artifact(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    workspace = tmp_path / "workspace"
    run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(workspace),
                        symbol="فولاد", ins_code="46348559193224090"))
    with (workspace / "adjusted-series.csv").open("a", encoding="utf-8") as stream:
        stream.write("tampered\\n")
    with pytest.raises(PipelineInputError, match="hash mismatch"):
        publish(SimpleNamespace(input_dir=str(workspace), output_dir=str(tmp_path / "published")))


def test_committed_foolad_review_bundle_loads_and_fails_closed_pending_human_review():
    from pathlib import Path
    from scripts.research.adjustment_engine.v7_pipeline import build_bundle
    from marketsage_adjustment_engine_v7.gate import EvidenceGate

    bundle_path = (
        Path(__file__).resolve().parents[1]
        / "data/market-research/iran-equities/adjustment-evidence/foolad/v7-review-bundle.json"
    )
    bundle, instrument, evidence, observations, events, decisions = build_bundle(
        bundle_path, "فولاد", "46348559193224090"
    )
    assert bundle["status"] == "REVIEW_PACKAGE_READY_APPROVAL_PENDING"
    assert instrument.identity_hash
    assert len(evidence) >= 5
    assert len(observations) == 1
    assert len(events) == 1
    assert all(item.outcome.value == "INSUFFICIENT_EVIDENCE" for item in decisions)

    result = EvidenceGate().approve_volume_factor(
        events[0], observations[0], decisions, evidence
    )
    assert result.approved is False
    assert result.approved_output is None
    assert any(reason.startswith("NOT_MANUALLY_VERIFIED:") for reason in result.reasons)
