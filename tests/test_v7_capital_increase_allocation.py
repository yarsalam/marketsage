from datetime import datetime, timezone
from decimal import Decimal

from marketsage_adjustment_engine_v7.capital_increase_allocation_review import ReviewedCapitalIncreaseAllocation
from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionDimension, DecisionOutcome, DecisionRecord,
    EvidenceReference, InstrumentIdentity, SourceKind, SourceObservation,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate


def _case(payload=None):
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    observation = SourceObservation("codal-ci", SourceKind.CODAL, instrument, None,
                                    "a" * 64, "codal://ci", "ci-1")
    event = CorporateActionEvent("ci-event", instrument, "CAPITAL_INCREASE", ("codal-ci",))
    evidence = [
        EvidenceReference(eid, SourceKind.CODAL, f"codal://{eid}", digest,
                          datetime(2026, 12, 1, tzinfo=timezone.utc))
        for eid, digest in (("class", "b"*64), ("link", "c"*64), ("quality", "d"*64),
                            ("paid", "e"*64), ("free", "f"*64))
    ]
    allocation = payload or {
        "paid_shares": "200000", "free_shares": "100000", "total_new_shares": "300000",
        "subscription_price_irr": "1000", "entitlement_numerator": "3",
        "entitlement_denominator": "10", "paid_evidence_ids": ["paid"],
        "free_evidence_ids": ["free"],
    }
    decisions = [
        DecisionRecord("class-d", event.event_id, DecisionDimension.EVENT_CLASSIFICATION,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "classified", ("class",),
                       {"event_type": "CAPITAL_INCREASE"}),
        DecisionRecord("link-d", event.event_id, DecisionDimension.SOURCE_LINK,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "linked", ("link",),
                       {"event_id": event.event_id, "observation_id": observation.observation_id}),
        DecisionRecord("quality-d", event.event_id, DecisionDimension.EVIDENCE_QUALITY,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "quality", ("quality",),
                       {"quality_status": "ACCEPTED", "quarantined": False}),
        DecisionRecord("allocation-d", event.event_id, DecisionDimension.CAPITAL_INCREASE_ALLOCATION,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "allocation reviewed",
                       ("paid", "free"), allocation),
    ]
    return event, observation, decisions, evidence


def test_capital_increase_allocation_accepts_mixed_paid_and_free_shares_without_factor():
    event, observation, decisions, evidence = _case()
    result = EvidenceGate().review_capital_increase_allocation(event, observation, decisions, evidence)
    assert result.approved
    assert result.approved_output.paid_shares == Decimal("200000")
    assert result.approved_output.free_shares == Decimal("100000")
    assert result.factor is None


def test_capital_increase_allocation_rejects_non_reconciling_share_counts():
    payload = {"paid_shares": "200000", "free_shares": "100000", "total_new_shares": "350000",
               "subscription_price_irr": "1000", "entitlement_numerator": "3",
               "entitlement_denominator": "10", "paid_evidence_ids": ["paid"],
               "free_evidence_ids": ["free"]}
    event, observation, decisions, evidence = _case(payload)
    result = EvidenceGate().review_capital_increase_allocation(event, observation, decisions, evidence)
    assert not result.approved
    assert "PAID_FREE_SHARES_DO_NOT_RECONCILE_TO_TOTAL" in result.reasons


def test_capital_increase_allocation_rejects_paid_component_without_price():
    payload = {"paid_shares": "200000", "free_shares": "100000", "total_new_shares": "300000",
               "entitlement_numerator": "3", "entitlement_denominator": "10",
               "paid_evidence_ids": ["paid"], "free_evidence_ids": ["free"]}
    event, observation, decisions, evidence = _case(payload)
    result = EvidenceGate().review_capital_increase_allocation(event, observation, decisions, evidence)
    assert not result.approved
    assert "PAID_ALLOCATION_REQUIRES_POSITIVE_SUBSCRIPTION_PRICE" in result.reasons


def test_capital_increase_allocation_contract_rejects_free_only_with_subscription_price():
    try:
        ReviewedCapitalIncreaseAllocation(
            event_id="e", instrument_hash="a"*64, observation_id="o", decision_id="d",
            paid_shares=Decimal("0"), free_shares=Decimal("10"), total_new_shares=Decimal("10"),
            subscription_price_irr=Decimal("1000"), entitlement_numerator=Decimal("1"),
            entitlement_denominator=Decimal("5"), paid_evidence_ids=("p",), free_evidence_ids=("f",),
            evidence_ids=("p", "f"), evidence_hashes=("b"*64, "c"*64),
        )
    except ValueError as exc:
        assert "free-only allocation" in str(exc)
    else:
        raise AssertionError("free-only allocation accepted a subscription price")
