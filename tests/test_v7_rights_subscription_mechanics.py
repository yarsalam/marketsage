from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionDimension, DecisionOutcome, DecisionRecord,
    EvidenceReference, EventDateKind, InstrumentIdentity, SourceKind, SourceObservation, TypedEventDate,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate
from marketsage_adjustment_engine_v7.rights_subscription_review import ReviewedRightsSubscriptionMechanics


def _rights_case(deadline=date(2026, 12, 20)):
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    observation = SourceObservation("rights-codal", SourceKind.CODAL, instrument, None,
        "a" * 64, "codal://rights/1", "rights-1")
    date_specs = [
        (EventDateKind.RIGHTS_START_DATE, date(2026, 12, 1), "e-start"),
        (EventDateKind.RIGHTS_END_DATE, date(2026, 12, 15), "e-end"),
        (EventDateKind.SUBSCRIPTION_DEADLINE, deadline, "e-deadline"),
    ]
    event = CorporateActionEvent("rights-event", instrument, "RIGHTS_ISSUE",
        (observation.observation_id,),
        tuple(TypedEventDate(value, kind, (evidence_id,)) for kind, value, evidence_id in date_specs))
    evidence = [EvidenceReference(eid, SourceKind.CODAL, f"codal://{eid}", digest,
        datetime(2026, 12, 1, tzinfo=timezone.utc))
        for eid, digest in zip(("e-class", "e-source", "e-quality", "e-terms", "e-start", "e-end", "e-deadline"),
                               ("b"*64, "c"*64, "d"*64, "e"*64, "f"*64, "1"*64, "2"*64))]
    payload = {"offered_rights_shares":"1000000", "entitlement_numerator":"1",
        "entitlement_denominator":"5", "subscription_price_irr":"1000",
        "nominal_value_irr":"1000"}
    decisions = [
        DecisionRecord("dr-class", event.event_id, DecisionDimension.EVENT_CLASSIFICATION,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "classified", ("e-class",),
            {"event_type":"RIGHTS_ISSUE"}),
        DecisionRecord("dr-source", event.event_id, DecisionDimension.SOURCE_LINK,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "linked", ("e-source",),
            {"event_id":event.event_id, "observation_id":observation.observation_id}),
        DecisionRecord("dr-quality", event.event_id, DecisionDimension.EVIDENCE_QUALITY,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "quality", ("e-quality",),
            {"quality_status":"ACCEPTED", "quarantined":False}),
        DecisionRecord("dr-rights", event.event_id, DecisionDimension.RIGHTS_SUBSCRIPTION_MECHANICS,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "terms checked",
            ("e-terms","e-start","e-end","e-deadline"), payload),
    ]
    return event, observation, decisions, evidence


def test_rights_subscription_gate_reviews_terms_without_approving_factor():
    event, observation, decisions, evidence = _rights_case()
    result = EvidenceGate().review_rights_subscription_mechanics(event, observation, decisions, evidence)
    assert result.approved
    assert result.approved_output.offered_rights_shares == Decimal("1000000")
    assert result.approved_output.entitlement_numerator / result.approved_output.entitlement_denominator == Decimal("0.2")
    assert result.approved_output.subscription_deadline == date(2026, 12, 20)
    assert result.factor is None


def test_rights_subscription_gate_rejects_missing_typed_dates():
    event, observation, decisions, evidence = _rights_case()
    event = CorporateActionEvent(event.event_id, event.instrument, event.event_type,
                                 event.source_observation_ids, ())
    result = EvidenceGate().review_rights_subscription_mechanics(event, observation, decisions, evidence)
    assert not result.approved
    assert "REQUIRES_RIGHTS_START_END_AND_SUBSCRIPTION_DEADLINE" in result.reasons


def test_rights_subscription_gate_rejects_invalid_date_order():
    event, observation, decisions, evidence = _rights_case(date(2026, 12, 10))
    result = EvidenceGate().review_rights_subscription_mechanics(event, observation, decisions, evidence)
    assert not result.approved
    assert "INVALID_RIGHTS_SUBSCRIPTION_DATE_ORDER" in result.reasons


def test_rights_subscription_gate_rejects_wrong_event_type():
    event, observation, decisions, evidence = _rights_case()
    event = CorporateActionEvent(event.event_id, event.instrument, "CAPITAL_INCREASE",
                                 event.source_observation_ids, event.typed_dates)
    result = EvidenceGate().review_rights_subscription_mechanics(event, observation, decisions, evidence)
    assert not result.approved
    assert "UNSUPPORTED_RIGHTS_SUBSCRIPTION_EVENT_TYPE" in result.reasons



def _reviewed_contract(**overrides):
    values = {
        "event_id": "rights-event",
        "instrument_hash": "a" * 64,
        "observation_id": "rights-codal",
        "decision_id": "dr-rights",
        "offered_rights_shares": Decimal("1000000"),
        "entitlement_numerator": Decimal("1"),
        "entitlement_denominator": Decimal("5"),
        "subscription_price_irr": Decimal("1000"),
        "nominal_value_irr": Decimal("1000"),
        "rights_start_date": date(2026, 12, 1),
        "rights_end_date": date(2026, 12, 15),
        "subscription_deadline": date(2026, 12, 20),
        "registration_date": date(2027, 1, 5),
        "evidence_ids": ("e-terms", "e-dates"),
        "evidence_hashes": ("b" * 64, "c" * 64),
    }
    values.update(overrides)
    return ReviewedRightsSubscriptionMechanics(**values)


def test_rights_review_contract_rejects_non_decimal_numeric_values():
    try:
        _reviewed_contract(offered_rights_shares=1000000)
    except ValueError as exc:
        assert "offered_rights_shares" in str(exc)
    else:
        raise AssertionError("non-Decimal numeric value was accepted")


def test_rights_review_contract_rejects_registration_before_deadline():
    try:
        _reviewed_contract(registration_date=date(2026, 12, 19))
    except ValueError as exc:
        assert "registration_date cannot precede" in str(exc)
    else:
        raise AssertionError("registration before deadline was accepted")


def test_rights_review_contract_rejects_datetime_for_date_field():
    try:
        _reviewed_contract(rights_start_date=datetime(2026, 12, 1, tzinfo=timezone.utc))
    except ValueError as exc:
        assert "rights_start_date must be a date" in str(exc)
    else:
        raise AssertionError("datetime was accepted as a legal date")


def test_rights_review_contract_rejects_duplicate_evidence_ids():
    try:
        _reviewed_contract(evidence_ids=("e-terms", "e-terms"))
    except ValueError as exc:
        assert "evidence IDs must be unique" in str(exc)
    else:
        raise AssertionError("duplicate evidence IDs were accepted")


def test_rights_review_contract_rejects_malformed_instrument_hash():
    try:
        _reviewed_contract(instrument_hash="not-a-hash")
    except ValueError as exc:
        assert "instrument_hash" in str(exc)
    else:
        raise AssertionError("malformed instrument hash was accepted")
