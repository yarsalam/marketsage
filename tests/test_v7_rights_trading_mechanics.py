from __future__ import annotations

from datetime import date, datetime, timezone

from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionDimension, DecisionOutcome, DecisionRecord,
    EventDateKind, EvidenceReference, InstrumentIdentity, SourceKind,
    SourceObservation, TypedEventDate,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate


def _case(start=date(2026, 12, 1), end=date(2026, 12, 15)):
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    observation = SourceObservation(
        "rights-codal", SourceKind.CODAL, instrument, None, "a" * 64,
        "codal://rights/trading", "rights-trading-1",
    )
    event = CorporateActionEvent(
        "rights-event", instrument, "RIGHTS_ISSUE", (observation.observation_id,),
        (
            TypedEventDate(start, EventDateKind.RIGHTS_TRADING_START_DATE, ("e-start",)),
            TypedEventDate(end, EventDateKind.RIGHTS_TRADING_END_DATE, ("e-end",)),
        ),
    )
    ids = ("e-class", "e-source", "e-quality", "e-trading", "e-start", "e-end")
    evidence = tuple(
        EvidenceReference(eid, SourceKind.CODAL, f"codal://{eid}", f"{i:064x}",
                          datetime(2026, 12, 1, tzinfo=timezone.utc))
        for i, eid in enumerate(ids, 1)
    )
    decisions = (
        DecisionRecord("d-class", event.event_id, DecisionDimension.EVENT_CLASSIFICATION,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "classified", ("e-class",),
            {"event_type": "RIGHTS_ISSUE"}),
        DecisionRecord("d-source", event.event_id, DecisionDimension.SOURCE_LINK,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "linked", ("e-source",),
            {"event_id": event.event_id, "observation_id": observation.observation_id}),
        DecisionRecord("d-quality", event.event_id, DecisionDimension.EVIDENCE_QUALITY,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "accepted", ("e-quality",),
            {"quality_status": "ACCEPTED", "quarantined": False}),
        DecisionRecord("d-trading", event.event_id, DecisionDimension.RIGHTS_TRADING_MECHANICS,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "rights instrument verified",
            ("e-trading", "e-start", "e-end"),
            {"rights_instrument_symbol": "فولادح", "rights_instrument_ins_code": "46348559193224091"}),
    )
    return event, observation, decisions, evidence


def test_rights_trading_gate_reviews_separate_instrument_without_factor():
    event, observation, decisions, evidence = _case()
    result = EvidenceGate().review_rights_trading_mechanics(event, observation, decisions, evidence)
    assert result.approved
    assert result.approved_output.rights_instrument_symbol == "فولادح"
    assert result.approved_output.trading_start_date == date(2026, 12, 1)
    assert result.factor is None


def test_rights_trading_gate_rejects_missing_typed_date():
    event, observation, decisions, evidence = _case()
    event = CorporateActionEvent(event.event_id, event.instrument, event.event_type,
                                 event.source_observation_ids, event.typed_dates[:1])
    result = EvidenceGate().review_rights_trading_mechanics(event, observation, decisions, evidence)
    assert not result.approved
    assert "REQUIRES_EXACTLY_ONE_TYPED_DATE:RIGHTS_TRADING_END_DATE" in result.reasons


def test_rights_trading_gate_rejects_reversed_window():
    event, observation, decisions, evidence = _case(date(2026, 12, 20), date(2026, 12, 15))
    result = EvidenceGate().review_rights_trading_mechanics(event, observation, decisions, evidence)
    assert not result.approved
    assert "INVALID_RIGHTS_TRADING_DATE_ORDER" in result.reasons


def test_rights_trading_gate_rejects_missing_rights_instrument_code():
    event, observation, decisions, evidence = _case()
    invalid = list(decisions)
    last = invalid[-1]
    invalid[-1] = DecisionRecord(last.decision_id, last.subject_id, last.dimension, last.outcome,
        last.actor, last.rationale, last.evidence_ids,
        {"rights_instrument_symbol": "فولادح"})
    result = EvidenceGate().review_rights_trading_mechanics(event, observation, invalid, evidence)
    assert not result.approved
    assert "MISSING_RIGHTS_INSTRUMENT_INS_CODE" in result.reasons
