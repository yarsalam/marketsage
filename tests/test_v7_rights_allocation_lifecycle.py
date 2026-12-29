from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionDimension, DecisionOutcome, DecisionRecord,
    EvidenceReference, InstrumentIdentity, SourceKind, SourceObservation,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate
from marketsage_adjustment_engine_v7.rights_allocation_review import ReviewedRightsAllocationLifecycle


def _case(payload_overrides=None):
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    observation = SourceObservation(
        "rights-codal", SourceKind.CODAL, instrument, None, "a" * 64,
        "codal://rights/allocation", "rights-allocation-1",
    )
    event = CorporateActionEvent(
        "rights-event", instrument, "RIGHTS_ISSUE", (observation.observation_id,), ()
    )
    fields = {
        "offered_rights_shares": "1000000",
        "subscribed_rights_shares": "850000",
        "allotted_shares": "830000",
        "unallocated_rights_shares": "170000",
        "registered_shares": "800000",
    }
    refs = {
        "offered_evidence_ids": ["e-offered"],
        "subscribed_evidence_ids": ["e-subscribed"],
        "allotted_evidence_ids": ["e-allotted"],
        "unallocated_evidence_ids": ["e-unallocated"],
        "registered_evidence_ids": ["e-registered"],
    }
    fields.update(refs)
    if payload_overrides:
        fields.update(payload_overrides)
    evidence_ids = tuple(ref for values in refs.values() for ref in values)
    evidence = [
        EvidenceReference(eid, SourceKind.CODAL, f"codal://{eid}", f"{i:064x}",
                          datetime(2026, 12, 1, tzinfo=timezone.utc))
        for i, eid in enumerate(evidence_ids, 1)
    ]
    decisions = [
        DecisionRecord(
            "allocation-review", event.event_id, DecisionDimension.RIGHTS_ALLOCATION_LIFECYCLE,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "each quantity verified",
            evidence_ids, fields,
        )
    ]
    return event, observation, decisions, evidence


def test_rights_allocation_gate_keeps_lifecycle_quantities_distinct():
    event, observation, decisions, evidence = _case()
    result = EvidenceGate().review_rights_allocation_lifecycle(
        event, observation, decisions, evidence
    )
    assert result.approved
    output = result.approved_output
    assert output.offered_rights_shares == Decimal("1000000")
    assert output.subscribed_rights_shares == Decimal("850000")
    assert output.allotted_shares == Decimal("830000")
    assert output.unallocated_rights_shares == Decimal("170000")
    assert output.registered_shares == Decimal("800000")
    assert result.factor is None


def test_rights_allocation_gate_does_not_infer_arithmetic_reconciliation():
    # These independently evidenced figures can differ; the gate must preserve
    # source values rather than inventing equality between lifecycle stages.
    event, observation, decisions, evidence = _case()
    result = EvidenceGate().review_rights_allocation_lifecycle(
        event, observation, decisions, evidence
    )
    assert result.approved
    assert result.approved_output.subscribed_rights_shares != result.approved_output.allotted_shares


def test_rights_allocation_gate_rejects_missing_stage_evidence():
    event, observation, decisions, evidence = _case({
        "registered_evidence_ids": [],
    })
    result = EvidenceGate().review_rights_allocation_lifecycle(
        event, observation, decisions, evidence
    )
    assert not result.approved
    assert "RIGHTS_ALLOCATION_EVIDENCE_REQUIRED:registered_shares" in result.reasons


def test_rights_allocation_gate_rejects_fractional_share_counts():
    event, observation, decisions, evidence = _case({
        "allotted_shares": "830000.5",
    })
    result = EvidenceGate().review_rights_allocation_lifecycle(
        event, observation, decisions, evidence
    )
    assert not result.approved
    assert "INVALID_OR_MISSING_RIGHTS_ALLOCATION_QUANTITY:allotted_shares" in result.reasons


def test_rights_allocation_gate_rejects_unresolved_stage_evidence():
    event, observation, decisions, evidence = _case({
        "subscribed_evidence_ids": ["not-in-evidence-registry"],
    })
    result = EvidenceGate().review_rights_allocation_lifecycle(
        event, observation, decisions, evidence
    )
    assert not result.approved
    assert "UNRESOLVED_RIGHTS_ALLOCATION_EVIDENCE:subscribed_rights_shares" in result.reasons


def test_rights_allocation_contract_rejects_negative_or_fractional_counts():
    common = dict(
        event_id="rights-event", instrument_hash="a" * 64, observation_id="rights-codal",
        decision_id="allocation-review", offered_rights_shares=Decimal("100"),
        subscribed_rights_shares=Decimal("80"), allotted_shares=Decimal("75"),
        unallocated_rights_shares=Decimal("20"), registered_shares=Decimal("70"),
        offered_evidence_ids=("e1",), subscribed_evidence_ids=("e2",),
        allotted_evidence_ids=("e3",), unallocated_evidence_ids=("e4",),
        registered_evidence_ids=("e5",), evidence_hashes=tuple(f"{i:064x}" for i in range(1, 6)),
    )
    for bad in (Decimal("-1"), Decimal("1.5")):
        try:
            ReviewedRightsAllocationLifecycle(**{**common, "allotted_shares": bad})
        except ValueError as exc:
            assert "allotted_shares" in str(exc)
        else:
            raise AssertionError("invalid share count was accepted")
