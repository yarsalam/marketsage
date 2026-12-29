from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionDimension, DecisionOutcome, DecisionRecord,
    EvidenceReference, InstrumentIdentity, SourceKind, SourceObservation,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate


def _case(components):
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    observation = SourceObservation(
        "codal-capital-1", SourceKind.CODAL, instrument, None, "a" * 64,
        "codal://capital-increase/1", "letter-1",
    )
    event = CorporateActionEvent(
        "capital-event-1", instrument, "CAPITAL_INCREASE", (observation.observation_id,)
    )
    evidence = [
        EvidenceReference(f"e-{key}", SourceKind.CODAL, f"codal://{key}", digest,
                          datetime(2026, 12, 1, tzinfo=timezone.utc))
        for key, digest in (("class", "b" * 64), ("source", "c" * 64),
                            ("quality", "d" * 64), ("capital", "e" * 64),
                            ("component-a", "f" * 64), ("component-b", "1" * 64))
    ]
    decision_payload = {
        "currency": "IRR",
        "total_increase_amount": "300000000000",
        "components": components,
    }
    decisions = [
        DecisionRecord("d-class", event.event_id, DecisionDimension.EVENT_CLASSIFICATION,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "classification checked",
                       ("e-class",), {"event_type": "CAPITAL_INCREASE"}),
        DecisionRecord("d-source", event.event_id, DecisionDimension.SOURCE_LINK,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "source link checked",
                       ("e-source",), {"event_id": event.event_id, "observation_id": observation.observation_id}),
        DecisionRecord("d-quality", event.event_id, DecisionDimension.EVIDENCE_QUALITY,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "evidence checked",
                       ("e-quality",), {"quality_status": "ACCEPTED", "quarantined": False}),
        DecisionRecord("d-mechanics", event.event_id, DecisionDimension.CAPITAL_INCREASE_MECHANICS,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "capital composition reconciled",
                       ("e-capital", "e-component-a", "e-component-b"), decision_payload),
    ]
    return event, observation, decisions, evidence


def test_capital_increase_mechanics_gate_reviews_single_source():
    event, observation, decisions, evidence = _case([
        {"source": "RETAINED_EARNINGS", "amount": "300000000000",
         "evidence_ids": ["e-component-a"]},
    ])
    result = EvidenceGate().review_capital_increase_mechanics(event, observation, decisions, evidence)
    assert result.approved is True
    assert result.approved_output.mechanism == "RETAINED_EARNINGS"
    assert result.approved_output.total_increase_amount == Decimal("300000000000")
    assert result.approved_output.policy_version == "v7.3"


def test_capital_increase_mechanics_gate_reviews_mixed_sources():
    event, observation, decisions, evidence = _case([
        {"source": "CASH_CONTRIBUTION", "amount": "100000000000",
         "evidence_ids": ["e-component-a"]},
        {"source": "RETAINED_EARNINGS", "amount": "200000000000",
         "evidence_ids": ["e-component-b"]},
    ])
    result = EvidenceGate().review_capital_increase_mechanics(event, observation, decisions, evidence)
    assert result.approved is True
    assert result.approved_output.mechanism == "MIXED"
    assert len(result.approved_output.components) == 2


def test_capital_increase_mechanics_gate_rejects_non_reconciling_components():
    event, observation, decisions, evidence = _case([
        {"source": "RETAINED_EARNINGS", "amount": "299999999999",
         "evidence_ids": ["e-component-a"]},
    ])
    result = EvidenceGate().review_capital_increase_mechanics(event, observation, decisions, evidence)
    assert result.approved is False
    assert "CAPITAL_INCREASE_COMPONENTS_DO_NOT_RECONCILE_TO_TOTAL" in result.reasons


def test_capital_increase_mechanics_gate_rejects_component_without_its_own_evidence():
    event, observation, decisions, evidence = _case([
        {"source": "RETAINED_EARNINGS", "amount": "300000000000",
         "evidence_ids": []},
    ])
    result = EvidenceGate().review_capital_increase_mechanics(event, observation, decisions, evidence)
    assert result.approved is False
    assert "CAPITAL_INCREASE_COMPONENT_EVIDENCE_REQUIRED:0" in result.reasons


def test_capital_increase_mechanics_gate_rejects_wrong_event_type_and_source():
    event, observation, decisions, evidence = _case([
        {"source": "RETAINED_EARNINGS", "amount": "300000000000",
         "evidence_ids": ["e-component-a"]},
    ])
    event = CorporateActionEvent(event.event_id, event.instrument, "RIGHTS_ISSUE",
                                 event.source_observation_ids)
    result = EvidenceGate().review_capital_increase_mechanics(event, observation, decisions, evidence)
    assert result.approved is False
    assert "UNSUPPORTED_CAPITAL_INCREASE_MECHANICS_EVENT_TYPE" in result.reasons
