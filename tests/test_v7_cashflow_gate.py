from __future__ import annotations

from datetime import date, datetime, timezone

from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionDimension, DecisionOutcome, DecisionRecord,
    EventDateKind, EvidenceReference, InstrumentIdentity, SourceKind,
    SourceObservation, TypedEventDate, ApprovedCashflow,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate


def _case(*, source_kind=SourceKind.CODAL, payment_date=True, amount="1250",
          entitlement="2026-03-10", include_date_evidence=True):
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    observation = SourceObservation(
        "CODAL-OBS-1", source_kind, instrument, date(2026, 3, 10),
        "a" * 64, "codal://letter/1003037", "1003037",
    )
    typed_dates = [
        TypedEventDate(date(2026, 3, 10), EventDateKind.EX_DATE, ("ev-ex",)),
    ]
    if payment_date:
        typed_dates.append(
            TypedEventDate(date(2026, 4, 10), EventDateKind.PAYMENT_DATE, ("ev-pay",))
        )
    event = CorporateActionEvent(
        "EV-DIV-1", instrument, "CASH_DIVIDEND",
        (observation.observation_id,), tuple(typed_dates),
    )
    evidence = tuple(
        EvidenceReference(
            evidence_id, SourceKind.CODAL, f"codal://{evidence_id}",
            (str(index + 1) * 64)[:64],
            datetime(2026, 3, 1, tzinfo=timezone.utc), "CODAL",
        )
        for index, evidence_id in enumerate(("ev-class", "ev-source", "ev-quality", "ev-ex", "ev-pay"))
    )
    flow_evidence = ["ev-class", "ev-source", "ev-quality"]
    if include_date_evidence:
        flow_evidence += ["ev-ex", "ev-pay"]
    records = (
        DecisionRecord(
            "D-CLASS", event.event_id, DecisionDimension.EVENT_CLASSIFICATION,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "Classified as cash dividend.",
            ("ev-class",), {"event_type": "CASH_DIVIDEND"},
        ),
        DecisionRecord(
            "D-SOURCE", event.event_id, DecisionDimension.SOURCE_LINK,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "CODAL source linked.",
            ("ev-source",), {"event_id": event.event_id, "observation_id": observation.observation_id},
        ),
        DecisionRecord(
            "D-QUALITY", event.event_id, DecisionDimension.EVIDENCE_QUALITY,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "Evidence reviewed.",
            ("ev-quality",), {"quality_status": "ACCEPTED", "quarantined": False},
        ),
        DecisionRecord(
            "D-CASHFLOW", event.event_id, DecisionDimension.CASHFLOW,
            DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "Dividend amount and dates verified.",
            tuple(flow_evidence), {
                "flow_type": "CASH_DIVIDEND",
                "amount_per_share": amount,
                "amount_unit": "IRR_PER_SHARE",
                "amount_basis": "GROSS",
                "currency": "IRR",
                "direction": "TO_INVESTOR",
                "entitlement_date": entitlement,
                "payment_date": "2026-04-10",
            },
        ),
    )
    return event, observation, records, evidence


def test_gate_approves_typed_cash_dividend_with_two_distinct_dates():
    event, observation, records, evidence = _case()
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved is True
    assert result.reasons == ()
    assert isinstance(result.approved_output, ApprovedCashflow)
    assert result.approved_output.amount_per_share == 1250
    assert result.approved_output.entitlement_date == date(2026, 3, 10)
    assert result.approved_output.payment_date == date(2026, 4, 10)
    assert result.approved_output.policy_version == "v7.2"


def test_gate_rejects_cashflow_without_exact_payment_date():
    event, observation, records, evidence = _case(payment_date=False)
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved is False
    assert "REQUIRES_EXACTLY_ONE_PAYMENT_DATE" in result.reasons


def test_gate_rejects_non_codal_or_non_issuer_source():
    event, observation, records, evidence = _case(source_kind=SourceKind.PA)
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved is False
    assert "WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE" in result.reasons


def test_gate_rejects_entitlement_date_mismatch():
    event, observation, records, evidence = _case(entitlement="2026-03-11")
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved is False
    assert "CASHFLOW_ENTITLEMENT_DATE_MISMATCH" in result.reasons


def test_gate_rejects_cashflow_decision_missing_typed_date_evidence():
    event, observation, records, evidence = _case(include_date_evidence=False)
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved is False
    assert "CASHFLOW_DECISION_MISSING_DATE_EVIDENCE" in result.reasons


def test_gate_rejects_zero_or_negative_dividend_amount():
    event, observation, records, evidence = _case(amount="0")
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved is False
    assert "INVALID_OR_MISSING_CASH_DIVIDEND_AMOUNT" in result.reasons


def test_approved_cashflow_contract_rejects_payment_before_entitlement():
    import pytest
    with pytest.raises(ValueError, match="cannot precede"):
        ApprovedCashflow(
            event_id="EV", amount_per_share=100, amount_unit="IRR_PER_SHARE",
            amount_basis="GROSS", currency="IRR",
            direction="TO_INVESTOR", entitlement_date=date(2026, 4, 10),
            payment_date=date(2026, 4, 9), decision_id="D",
            instrument_hash="a" * 64, observation_id="OBS",
            evidence_ids=("E",), evidence_hashes=("b" * 64,),
        )



def test_gate_rejects_unspecified_or_non_rial_per_share_units():
    event, observation, records, evidence = _case()
    changed = list(records)
    cashflow = changed[-1]
    from dataclasses import replace
    changed[-1] = replace(cashflow, payload={
        **dict(cashflow.payload), "amount_unit": "TOMAN_PER_SHARE",
    })
    result = EvidenceGate().approve_cashflow(event, observation, changed, evidence)
    assert result.approved is False
    assert "UNSUPPORTED_CASHFLOW_AMOUNT_UNIT" in result.reasons
