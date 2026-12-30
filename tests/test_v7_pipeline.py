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
            {"evidence_id": "emechanics", "source_kind": "CODAL", "locator": "codal://capital-mechanics",
             "sha256": "d" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
            {"evidence_id": "ecomponent", "source_kind": "CODAL", "locator": "codal://retained-earnings",
             "sha256": "e" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
            {"evidence_id": "e-paid-shares", "source_kind": "CODAL", "locator": "codal://paid-shares",
             "sha256": "1" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
            {"evidence_id": "e-free-shares", "source_kind": "CODAL", "locator": "codal://free-shares",
             "sha256": "2" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        ],
        "observations": [
            {"observation_id": "pa1", "source_kind": "PA", "provider_date": "2024-01-02",
             "payload_sha256": "c" * 64, "source_locator": "tsetmc://pa1"},
            {"observation_id": "codal1", "source_kind": "CODAL", "provider_date": "2024-01-01",
             "payload_sha256": "f" * 64, "source_locator": "codal://capital-increase/evt1"}
        ],
        "events": [{
            "event_id": "evt1", "event_type": "CAPITAL_INCREASE",
            "source_observation_ids": ["pa1", "codal1"],
            "typed_dates": [{"value": "2024-01-03", "kind": "FIRST_AFFECTED_SESSION",
                             "evidence_ids": ["edate"]}],
        }],
        "decisions": [
            {"decision_id": "d-class", "subject_id": "evt1", "dimension": "EVENT_CLASSIFICATION",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1"], "payload": {"event_type": "CAPITAL_INCREASE"}},
            {"decision_id": "d-link", "subject_id": "evt1", "dimension": "SOURCE_LINK",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e1"], "payload": {"event_id": "evt1", "observation_ids": ["pa1", "codal1"]}},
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
            {"decision_id": "d-mechanics", "subject_id": "evt1",
             "dimension": "CAPITAL_INCREASE_MECHANICS", "outcome": "MANUALLY_VERIFIED",
             "actor": "reviewer", "rationale": "funding composition reconciled",
             "evidence_ids": ["emechanics", "ecomponent"],
             "payload": {"currency": "IRR", "total_increase_amount": "300000000000",
                         "components": [{"source": "RETAINED_EARNINGS",
                                         "amount": "300000000000",
                                         "evidence_ids": ["ecomponent"]}]}},
            {"decision_id": "d-allocation", "subject_id": "evt1",
             "dimension": "CAPITAL_INCREASE_ALLOCATION", "outcome": "MANUALLY_VERIFIED",
             "actor": "reviewer", "rationale": "paid and free share allocation reviewed",
             "evidence_ids": ["e-paid-shares", "e-free-shares"],
             "payload": {"paid_shares": "200000", "free_shares": "100000",
                         "total_new_shares": "300000", "subscription_price_irr": "1000",
                         "entitlement_numerator": "3", "entitlement_denominator": "10",
                         "paid_evidence_ids": ["e-paid-shares"],
                         "free_evidence_ids": ["e-free-shares"]}},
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
    assert manifest["approved_cashflows"] == 0
    assert manifest["reviewed_capital_increase_mechanics"] == 1
    assert manifest["reviewed_capital_increase_allocations"] == 1
    capital_allocation = json.loads((workspace / "reviewed-capital-increase-allocation.json").read_text(encoding="utf-8"))
    assert capital_allocation[0]["allocation_classification"] == "MIXED"
    assert capital_allocation[0]["paid_shares"] == "200000"
    assert capital_allocation[0]["free_shares"] == "100000"
    assert capital_allocation[0]["factor_approved"] is False
    mechanics = json.loads((workspace / "reviewed-capital-increase-mechanics.json").read_text(encoding="utf-8"))
    assert mechanics[0]["mechanism"] == "RETAINED_EARNINGS"
    assert manifest["total_return_computed"] is False
    assert manifest["total_return_status"] == "NOT_COMPUTED_NO_VERIFIED_CASHFLOW_SERIES"
    assert (workspace / "total-return.csv").exists() is False
    assert manifest["production_approved"] is False
    with (workspace / "adjusted-series.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["adjusted_close"] == "52.5"
    assert float(rows[1]["adjusted_close"]) == 84.0
    target = tmp_path / "published"
    assert publish(SimpleNamespace(input_dir=str(workspace), output_dir=str(target))) == 0
    assert (target / "approved-factors.json").is_file()


def test_v7_pipeline_blocks_codal_only_unsupported_event_instead_of_silently_skipping(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["observations"].append({
        "observation_id": "codal-rights-1", "source_kind": "CODAL",
        "provider_date": "2024-01-04", "payload_sha256": "d" * 64,
        "source_locator": "codal://rights-issue/1",
    })
    data["events"].append({
        "event_id": "evt-rights-1", "event_type": "RIGHTS_ISSUE",
        "source_observation_ids": ["codal-rights-1"],
        "typed_dates": [],
    })
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(PipelineInputError, match="V7 rights/subscription evidence gate rejected event=evt-rights-1"):
        run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(tmp_path / "out"),
                            symbol="فولاد", ins_code="46348559193224090"))


def test_v7_pipeline_blocks_known_unsupported_event_even_with_pa_sc_observation(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["events"][0]["event_type"] = "RIGHTS_ISSUE"
    data["decisions"][0]["payload"]["event_type"] = "RIGHTS_ISSUE"
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(PipelineInputError, match="V7 rights/subscription evidence gate rejected event=evt1: MISSING_DECISION:RIGHTS_SUBSCRIPTION_MECHANICS"):
        run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(tmp_path / "out"),
                            symbol="فولاد", ins_code="46348559193224090"))


def test_v7_pipeline_blocks_unknown_event_type_even_with_pa_observation(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["events"][0]["event_type"] = "UNRECOGNIZED_ACTION"
    data["decisions"][0]["payload"]["event_type"] = "UNRECOGNIZED_ACTION"
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(PipelineInputError, match="UNKNOWN_CORPORATE_ACTION_TYPE"):
        run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(tmp_path / "out"),
                            symbol="فولاد", ins_code="46348559193224090"))


def test_event_taxonomy_exposes_factor_and_evidence_review_paths():
    from marketsage_adjustment_engine_v7.event_taxonomy import (
        CorporateActionType, ProcessingPath, event_type_catalog, resolve_event_type,
    )

    assert resolve_event_type("CASH_DIVIDEND").processing_path is ProcessingPath.CASHFLOW_GATE
    assert resolve_event_type("capital_increase").processing_path is ProcessingPath.PA_SC_FACTOR_GATE
    rights = next(item for item in event_type_catalog()
                  if item["event_type"] == CorporateActionType.RIGHTS_ISSUE.value)
    assert rights["processing_path"] == ProcessingPath.EVIDENCE_REVIEW_GATE.value
    assert resolve_event_type("RIGHTS_ISSUE").processing_path is ProcessingPath.EVIDENCE_REVIEW_GATE
    assert resolve_event_type("RIGHTS_SUBSCRIPTION").processing_path is ProcessingPath.EVIDENCE_REVIEW_GATE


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
        stream.write("tampered\n")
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


def cash_dividend_bundle_data():
    evidence = [
        {"evidence_id": key, "source_kind": "CODAL", "locator": f"codal://{key}",
         "sha256": digest, "retrieved_at": "2026-01-01T00:00:00+00:00"}
        for key, digest in (
            ("e-class", "a" * 64), ("e-source", "b" * 64),
            ("e-quality", "c" * 64), ("e-ex", "d" * 64), ("e-pay", "e" * 64),
        )
    ]
    return {
        "schema_version": 1,
        "instrument": {"symbol": "فولاد", "ins_code": "46348559193224090"},
        "evidence": evidence,
        "observations": [{
            "observation_id": "codal-div-1", "source_kind": "CODAL",
            "provider_date": "2026-03-10", "payload_sha256": "f" * 64,
            "source_locator": "codal://letter/1003037", "native_key": "1003037",
        }],
        "events": [{
            "event_id": "evt-div-1", "event_type": "CASH_DIVIDEND",
            "source_observation_ids": ["codal-div-1"],
            "typed_dates": [
                {"value": "2024-01-03", "kind": "EX_DATE", "evidence_ids": ["e-ex"]},
                {"value": "2024-02-01", "kind": "PAYMENT_DATE", "evidence_ids": ["e-pay"]},
            ],
        }],
        "decisions": [
            {"decision_id": "d-class", "subject_id": "evt-div-1", "dimension": "EVENT_CLASSIFICATION",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "reviewed",
             "evidence_ids": ["e-class"], "payload": {"event_type": "CASH_DIVIDEND"}},
            {"decision_id": "d-source", "subject_id": "evt-div-1", "dimension": "SOURCE_LINK",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "linked",
             "evidence_ids": ["e-source"], "payload": {"event_id": "evt-div-1", "observation_id": "codal-div-1"}},
            {"decision_id": "d-quality", "subject_id": "evt-div-1", "dimension": "EVIDENCE_QUALITY",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "accepted",
             "evidence_ids": ["e-quality"], "payload": {"quality_status": "ACCEPTED", "quarantined": False}},
            {"decision_id": "d-cashflow", "subject_id": "evt-div-1", "dimension": "CASHFLOW",
             "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "amount and dates verified",
             "evidence_ids": ["e-class", "e-source", "e-quality", "e-ex", "e-pay"],
             "payload": {"flow_type": "CASH_DIVIDEND", "amount_per_share": "10",
                         "amount_unit": "IRR_PER_SHARE", "amount_basis": "GROSS",
                         "currency": "IRR", "direction": "TO_INVESTOR",
                         "entitlement_date": "2024-01-03", "payment_date": "2024-02-01"}},
        ],
    }


def test_v7_pipeline_publishes_total_return_only_from_approved_cashflows(tmp_path):
    bundle = tmp_path / "cashflow-bundle.json"
    bundle.write_text(json.dumps(cash_dividend_bundle_data(), ensure_ascii=False), encoding="utf-8")
    raw = tmp_path / "cashflow-raw.csv"
    raw.write_text(
        "date,open,high,low,close,final_price,volume,value,trades\n"
        "2024-01-02,100,101,99,100,100,10,1000,1\n"
        "2024-01-03,95,96,94,95,95,11,1100,1\n"
        "2024-01-04,96,97,95,96,96,12,1200,1\n",
        encoding="utf-8",
    )
    workspace = tmp_path / "cashflow-workspace"
    assert run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(workspace),
                                symbol="فولاد", ins_code="46348559193224090")) == 0
    manifest = json.loads((workspace / "pipeline_manifest.json").read_text(encoding="utf-8"))
    assert manifest["approved_cashflows"] == 1
    assert manifest["approved_price_factors"] == 0
    assert manifest["total_return_computed"] is True
    assert manifest["total_return_status"] == "COMPUTED_RESEARCH_ONLY"
    with (workspace / "total-return.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["total_return_index"] == "100"
    assert rows[1]["cash_dividend_per_share_reinvested"] == "10"
    assert float(rows[1]["total_return_index"]) == 105.0

    target = tmp_path / "cashflow-published"
    assert publish(SimpleNamespace(input_dir=str(workspace), output_dir=str(target))) == 0
    assert (target / "total-return.csv").is_file()
    assert (target / "approved-cashflows.json").is_file()


def test_v7_pipeline_blocks_capital_increase_without_mechanics_review(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["decisions"] = [
        item for item in data["decisions"]
        if item["dimension"] != "CAPITAL_INCREASE_MECHANICS"
    ]
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(
        PipelineInputError,
        match="V7 capital-increase mechanics gate rejected event=evt1: MISSING_DECISION:CAPITAL_INCREASE_MECHANICS",
    ):
        run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw),
                            output_dir=str(tmp_path / "blocked"),
                            symbol="فولاد", ins_code="46348559193224090"))


def test_v7_pipeline_reviews_and_publishes_rights_mechanics_as_evidence_only(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["evidence"].extend([
        {"evidence_id": "r-class", "source_kind": "CODAL", "locator": "codal://rights/class",
         "sha256": "1" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-source", "source_kind": "CODAL", "locator": "codal://rights/source",
         "sha256": "2" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-quality", "source_kind": "CODAL", "locator": "codal://rights/quality",
         "sha256": "3" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-terms", "source_kind": "CODAL", "locator": "codal://rights/terms",
         "sha256": "4" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-start", "source_kind": "CODAL", "locator": "codal://rights/start",
         "sha256": "5" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-end", "source_kind": "CODAL", "locator": "codal://rights/end",
         "sha256": "6" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-deadline", "source_kind": "CODAL", "locator": "codal://rights/deadline",
         "sha256": "7" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-offered", "source_kind": "CODAL", "locator": "codal://rights/offered",
         "sha256": "9" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-subscribed", "source_kind": "CODAL", "locator": "codal://rights/subscribed",
         "sha256": "a" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-allotted", "source_kind": "CODAL", "locator": "codal://rights/allotted",
         "sha256": "b" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-unallocated", "source_kind": "CODAL", "locator": "codal://rights/unallocated",
         "sha256": "c" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-registered", "source_kind": "CODAL", "locator": "codal://rights/registered",
         "sha256": "d" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
    ])
    data["evidence"].extend([
        {"evidence_id": "r-trading-start", "source_kind": "CODAL", "locator": "codal://rights/trading-start",
         "sha256": "e" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-trading-end", "source_kind": "CODAL", "locator": "codal://rights/trading-end",
         "sha256": "f" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
        {"evidence_id": "r-trading", "source_kind": "CODAL", "locator": "codal://rights/trading",
         "sha256": "0" * 64, "retrieved_at": "2026-01-01T00:00:00+00:00"},
    ])
    data["observations"].append({
        "observation_id": "rights-codal", "source_kind": "CODAL",
        "provider_date": "2024-01-04", "payload_sha256": "8" * 64,
        "source_locator": "codal://rights/evt-rights",
    })
    data["events"].append({
        "event_id": "evt-rights", "event_type": "RIGHTS_ISSUE",
        "source_observation_ids": ["rights-codal"],
        "typed_dates": [
            {"value": "2024-02-01", "kind": "RIGHTS_START_DATE", "evidence_ids": ["r-start"]},
            {"value": "2024-02-10", "kind": "RIGHTS_END_DATE", "evidence_ids": ["r-end"]},
            {"value": "2024-02-20", "kind": "SUBSCRIPTION_DEADLINE", "evidence_ids": ["r-deadline"]},
            {"value": "2024-02-05", "kind": "RIGHTS_TRADING_START_DATE", "evidence_ids": ["r-trading-start"]},
            {"value": "2024-02-18", "kind": "RIGHTS_TRADING_END_DATE", "evidence_ids": ["r-trading-end"]},
        ],
    })
    data["decisions"].extend([
        {"decision_id": "r-d-class", "subject_id": "evt-rights", "dimension": "EVENT_CLASSIFICATION",
         "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "classified",
         "evidence_ids": ["r-class"], "payload": {"event_type": "RIGHTS_ISSUE"}},
        {"decision_id": "r-d-source", "subject_id": "evt-rights", "dimension": "SOURCE_LINK",
         "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "linked",
         "evidence_ids": ["r-source"], "payload": {"event_id": "evt-rights", "observation_id": "rights-codal"}},
        {"decision_id": "r-d-quality", "subject_id": "evt-rights", "dimension": "EVIDENCE_QUALITY",
         "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "accepted",
         "evidence_ids": ["r-quality"], "payload": {"quality_status": "ACCEPTED", "quarantined": False}},
        {"decision_id": "r-d-terms", "subject_id": "evt-rights", "dimension": "RIGHTS_SUBSCRIPTION_MECHANICS",
         "outcome": "MANUALLY_VERIFIED", "actor": "reviewer", "rationale": "terms reviewed",
         "evidence_ids": ["r-terms", "r-start", "r-end", "r-deadline"],
         "payload": {"offered_rights_shares": "1000000", "entitlement_numerator": "1",
                     "entitlement_denominator": "5", "subscription_price_irr": "1000",
                     "nominal_value_irr": "1000"}},
        {"decision_id": "r-d-allocation", "subject_id": "evt-rights",
         "dimension": "RIGHTS_ALLOCATION_LIFECYCLE", "outcome": "MANUALLY_VERIFIED",
         "actor": "reviewer", "rationale": "allocation stages independently evidenced",
         "evidence_ids": ["r-offered", "r-subscribed", "r-allotted", "r-unallocated", "r-registered"],
         "payload": {
             "offered_rights_shares": "1000000", "offered_evidence_ids": ["r-offered"],
             "subscribed_rights_shares": "850000", "subscribed_evidence_ids": ["r-subscribed"],
             "allotted_shares": "820000", "allotted_evidence_ids": ["r-allotted"],
             "unallocated_rights_shares": "180000", "unallocated_evidence_ids": ["r-unallocated"],
             "registered_shares": "800000", "registered_evidence_ids": ["r-registered"],
         }},
        {"decision_id": "r-d-trading", "subject_id": "evt-rights",
         "dimension": "RIGHTS_TRADING_MECHANICS", "outcome": "MANUALLY_VERIFIED",
         "actor": "reviewer", "rationale": "rights instrument and trading window verified",
         "evidence_ids": ["r-trading", "r-trading-start", "r-trading-end"],
         "payload": {"rights_instrument_symbol": "فولادح", "rights_instrument_ins_code": "46348559193224091"}},
    ])
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    workspace = tmp_path / "rights-workspace"
    assert run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(workspace),
                                symbol="فولاد", ins_code="46348559193224090")) == 0
    manifest = json.loads((workspace / "pipeline_manifest.json").read_text(encoding="utf-8"))
    assert manifest["reviewed_rights_subscription_mechanics"] == 1
    rights = json.loads((workspace / "reviewed-rights-subscription-mechanics.json").read_text(encoding="utf-8"))
    assert rights[0]["offered_rights_shares"] == "1000000"
    assert rights[0]["factor_approved"] is False
    lifecycle_path = workspace / "reviewed-rights-allocation-lifecycle.json"
    lifecycle = json.loads(lifecycle_path.read_text(encoding="utf-8"))
    assert manifest["reviewed_rights_allocation_lifecycle"] == 1
    assert lifecycle[0]["offered_rights_shares"] == "1000000"
    assert lifecycle[0]["subscribed_rights_shares"] == "850000"
    assert lifecycle[0]["allotted_shares"] == "820000"
    assert lifecycle[0]["unallocated_rights_shares"] == "180000"
    assert lifecycle[0]["registered_shares"] == "800000"
    assert lifecycle[0]["factor_approved"] is False
    trading = json.loads((workspace / "reviewed-rights-trading-mechanics.json").read_text(encoding="utf-8"))
    assert manifest["reviewed_rights_trading_mechanics"] == 1
    assert trading[0]["rights_instrument_symbol"] == "فولادح"
    assert trading[0]["trading_start_date"] == "2024-02-05"
    assert trading[0]["factor_approved"] is False
    target = tmp_path / "rights-published"
    assert publish(SimpleNamespace(input_dir=str(workspace), output_dir=str(target))) == 0
    assert (target / "reviewed-rights-subscription-mechanics.json").is_file()
    assert (target / "reviewed-rights-allocation-lifecycle.json").is_file()
    assert (target / "reviewed-rights-trading-mechanics.json").is_file()

    blocked_data = json.loads(bundle.read_text(encoding="utf-8"))
    blocked_data["decisions"] = [
        item for item in blocked_data["decisions"]
        if item["dimension"] != "RIGHTS_ALLOCATION_LIFECYCLE"
    ]
    blocked_bundle = tmp_path / "rights-without-allocation-review.json"
    blocked_bundle.write_text(json.dumps(blocked_data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(
        PipelineInputError,
        match="V7 rights allocation lifecycle gate rejected event=evt-rights: MISSING_DECISION:RIGHTS_ALLOCATION_LIFECYCLE",
    ):
        run(SimpleNamespace(bundle=str(blocked_bundle), raw_csv=str(raw),
                            output_dir=str(tmp_path / "rights-blocked"),
                            symbol="فولاد", ins_code="46348559193224090"))

    blocked_trading_data = json.loads(bundle.read_text(encoding="utf-8"))
    blocked_trading_data["decisions"] = [
        item for item in blocked_trading_data["decisions"]
        if item["dimension"] != "RIGHTS_TRADING_MECHANICS"
    ]
    blocked_trading_bundle = tmp_path / "rights-without-trading-review.json"
    blocked_trading_bundle.write_text(json.dumps(blocked_trading_data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(
        PipelineInputError,
        match="V7 rights trading gate rejected event=evt-rights: MISSING_DECISION:RIGHTS_TRADING_MECHANICS",
    ):
        run(SimpleNamespace(bundle=str(blocked_trading_bundle), raw_csv=str(raw),
                            output_dir=str(tmp_path / "rights-trading-blocked"),
                            symbol="فولاد", ins_code="46348559193224090"))

def test_v7_pipeline_blocks_capital_increase_without_paid_free_allocation_review(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["decisions"] = [
        item for item in data["decisions"]
        if item["dimension"] != "CAPITAL_INCREASE_ALLOCATION"
    ]
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(
        PipelineInputError,
        match="V7 capital-increase allocation gate rejected event=evt1: MISSING_DECISION:CAPITAL_INCREASE_ALLOCATION",
    ):
        run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw),
                            output_dir=str(tmp_path / "blocked-allocation"),
                            symbol="فولاد", ins_code="46348559193224090"))

def test_v7_pipeline_isolates_unresolved_event_and_refuses_partial_publish(tmp_path):
    bundle, raw = create_inputs(tmp_path)
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["observations"].append({
        "observation_id": "codal-rights-gap", "source_kind": "CODAL",
        "provider_date": "2024-01-04", "payload_sha256": "9" * 64,
        "source_locator": "codal://rights/gap",
    })
    data["events"].append({
        "event_id": "evt-rights-gap", "event_type": "RIGHTS_ISSUE",
        "source_observation_ids": ["codal-rights-gap"], "typed_dates": [],
    })
    bundle.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    workspace = tmp_path / "partial-workspace"

    assert run(SimpleNamespace(bundle=str(bundle), raw_csv=str(raw), output_dir=str(workspace),
                               symbol="فولاد", ins_code="46348559193224090")) == 0
    manifest = json.loads((workspace / "pipeline_manifest.json").read_text(encoding="utf-8"))
    unresolved = json.loads((workspace / "unresolved-events.json").read_text(encoding="utf-8"))

    assert manifest["series_completeness"] == "PARTIAL"
    assert manifest["unresolved_event_count"] == 1
    assert manifest["approved_price_factors"] == 1
    assert unresolved[0]["event_id"] == "evt-rights-gap"
    assert unresolved[0]["status"] == "UNRESOLVED_MISSING_INPUTS"
    assert (workspace / "adjusted-series.csv").is_file()

    with pytest.raises(PipelineInputError, match="Partial V7 series cannot be published"):
        publish(SimpleNamespace(input_dir=str(workspace), output_dir=str(tmp_path / "partial-published")))

