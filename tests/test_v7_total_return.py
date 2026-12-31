from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from marketsage_adjustment_engine_v7.contracts import InstrumentIdentity
from marketsage_adjustment_engine_v7.engine_adapter import (
    AdaptedSeries, AppliedFactor, adapt_approved_factors,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate, GateResult
from marketsage_adjustment_engine_v7.contracts import (
    ApprovedCashflow, DecisionDimension, DecisionOutcome, EvidenceReference,
    SourceKind, SourceObservation, CorporateActionEvent, TypedEventDate, EventDateKind,
    DecisionRecord,
)
from marketsage_adjustment_engine_v7.total_return import (
    TotalReturnError, build_total_return_series,
)
def _approved_flow():
    instrument = InstrumentIdentity("فولاد", "46348559193224090", currency="IRR")
    observation = SourceObservation(
        "CODAL-OBS-1", SourceKind.CODAL, instrument, date(2026, 3, 10),
        "a" * 64, "codal://letter/1003037", "1003037",
    )
    event = CorporateActionEvent(
        "EV-DIV-1", instrument, "CASH_DIVIDEND", (observation.observation_id,),
        (
            TypedEventDate(date(2026, 3, 10), EventDateKind.EX_DATE, ("ev-ex",)),
            TypedEventDate(date(2026, 4, 10), EventDateKind.PAYMENT_DATE, ("ev-pay",)),
        ),
    )
    evidence = tuple(
        EvidenceReference(
            evidence_id, SourceKind.CODAL, f"codal://{evidence_id}",
            (str(index + 1) * 64)[:64], datetime(2026, 3, 1, tzinfo=timezone.utc), "CODAL",
        )
        for index, evidence_id in enumerate(("ev-class", "ev-source", "ev-quality", "ev-ex", "ev-pay"))
    )
    records = (
        DecisionRecord("D-CLASS", event.event_id, DecisionDimension.EVENT_CLASSIFICATION,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "classification",
                       ("ev-class",), {"event_type": "CASH_DIVIDEND"}),
        DecisionRecord("D-SOURCE", event.event_id, DecisionDimension.SOURCE_LINK,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "source",
                       ("ev-source",), {"event_id": event.event_id, "observation_id": observation.observation_id}),
        DecisionRecord("D-QUALITY", event.event_id, DecisionDimension.EVIDENCE_QUALITY,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "quality",
                       ("ev-quality",), {"quality_status": "ACCEPTED", "quarantined": False}),
        DecisionRecord("D-CASHFLOW", event.event_id, DecisionDimension.CASHFLOW,
                       DecisionOutcome.MANUALLY_VERIFIED, "reviewer", "cash dividend",
                       ("ev-class", "ev-source", "ev-quality", "ev-ex", "ev-pay"), {
                           "flow_type": "CASH_DIVIDEND", "amount_per_share": "10",
                           "amount_unit": "IRR_PER_SHARE", "amount_basis": "GROSS",
                           "currency": "IRR", "direction": "TO_INVESTOR",
                           "entitlement_date": "2026-03-10", "payment_date": "2026-04-10",
                       }),
    )
    result = EvidenceGate().approve_cashflow(event, observation, records, evidence)
    assert result.approved
    return result


def _adapted():
    instrument = InstrumentIdentity("فولاد", "46348559193224090", currency="IRR")
    raw = [
        {"date": "2026-03-09", "raw_open": "100", "raw_high": "101", "raw_low": "99",
         "raw_close": "100", "raw_last": "100", "raw_volume": "10"},
        {"date": "2026-03-10", "raw_open": "95", "raw_high": "96", "raw_low": "94",
         "raw_close": "95", "raw_last": "95", "raw_volume": "11"},
        {"date": "2026-03-11", "raw_open": "96", "raw_high": "97", "raw_low": "95",
         "raw_close": "96", "raw_last": "96", "raw_volume": "12"},
    ]
    return adapt_approved_factors(raw, instrument)


def test_total_return_reinvests_cash_dividend_on_entitlement_date_close():
    result = build_total_return_series(_adapted(), [_approved_flow()])
    assert len(result.rows) == 3
    assert result.rows[0]["total_return_index"] == 100
    assert result.rows[1]["cash_dividend_per_share_reinvested"] == 10
    assert result.rows[1]["tr_daily_return"] == Decimal("0.05")
    assert result.rows[1]["total_return_index"] == Decimal("105.00")
    assert result.rows[2]["total_return_index"] > result.rows[1]["total_return_index"]
    assert result.rows[1]["reinvestment_policy"] == "ENTITLEMENT_DATE_CLOSE"


def test_total_return_rejects_cash_dividend_already_applied_as_price_factor():
    adapted = _adapted()
    duplicate = AppliedFactor(
        event_id="EV-DIV-1", decision_id="D-PRICE", observation_id="PA-OBS",
        effective_date=date(2026, 3, 10), factor=Decimal("0.9"),
        factor_kind="PRICE", instrument_hash=adapted.instrument_hash,
        evidence_ids=("e1",), evidence_hashes=("a" * 64,), policy_version="v7.1",
    )
    contaminated = AdaptedSeries(
        rows=adapted.rows, applied_factors=(duplicate,),
        instrument_hash=adapted.instrument_hash, policy_version="v7.1",
        currency=adapted.currency,
    )
    with pytest.raises(TotalReturnError, match="already represented by a price factor"):
        build_total_return_series(contaminated, [_approved_flow()])


def test_total_return_requires_exact_entitlement_trading_date():
    flow = _approved_flow()
    output = flow.approved_output
    from dataclasses import replace
    changed = replace(output, entitlement_date=date(2026, 3, 12))
    result = GateResult(
        approved=True, subject_id=flow.subject_id, dimension=DecisionDimension.CASHFLOW,
        reasons=(), factor=flow.factor, decision_id=flow.decision_id,
        approved_output=changed,
    )
    with pytest.raises(TotalReturnError, match="outside calculable range"):
        build_total_return_series(_adapted(), [result])


def test_total_return_rejects_currency_mismatch():
    flow = _approved_flow()
    from dataclasses import replace
    changed = replace(flow.approved_output, currency="USD")
    result = GateResult(
        approved=True, subject_id=flow.subject_id, dimension=DecisionDimension.CASHFLOW,
        reasons=(), factor=flow.factor, decision_id=flow.decision_id,
        approved_output=changed,
    )
    with pytest.raises(TotalReturnError, match="currency differs"):
        build_total_return_series(_adapted(), [result])


def test_total_return_requires_approved_cashflows():
    with pytest.raises(TotalReturnError, match="no approved cash dividends"):
        build_total_return_series(_adapted(), [])



def test_cash_dividend_is_normalized_by_later_non_dividend_price_factors():
    base = _adapted()
    factor = AppliedFactor(
        event_id="EV-CAP-1", decision_id="D-CAP", observation_id="PA-CAP",
        effective_date=date(2026, 3, 11), factor=Decimal("0.5"),
        factor_kind="PRICE", instrument_hash=base.instrument_hash,
        evidence_ids=("cap-evidence",), evidence_hashes=("c" * 64,), policy_version="v7.1",
    )
    normalized = AdaptedSeries(
        rows=(
            {**base.rows[0], "adjusted_close": Decimal("50")},
            {**base.rows[1], "adjusted_close": Decimal("47.5")},
            {**base.rows[2], "adjusted_close": Decimal("48")},
        ),
        applied_factors=(factor,), instrument_hash=base.instrument_hash,
        policy_version="v7.1", currency=base.currency,
    )
    result = build_total_return_series(normalized, [_approved_flow()])
    assert result.rows[1]["cash_dividend_per_share_reinvested"] == Decimal("5.0")
    assert result.rows[1]["tr_daily_return"] == Decimal("0.05")
