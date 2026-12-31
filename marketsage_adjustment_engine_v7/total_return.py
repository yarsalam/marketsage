"""Total Return calculation from non-dividend adjusted prices and approved cash dividends.

Policy V7.2: cash dividends are reinvested at the entitlement (ex-date) close.
Cash dividend amounts are normalized by later approved non-dividend price factors
so they share the same per-share basis as the adjusted price series.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from .contracts import ApprovedCashflow, DecisionDimension
from .engine_adapter import AdaptedSeries
from .gate import GateResult


class TotalReturnError(ValueError):
    """Total Return inputs are incomplete, inconsistent or double-counted."""


POLICY_VERSION = "V7.2_EX_DATE_CLOSE_REINVESTMENT"


@dataclass(frozen=True, slots=True)
class TotalReturnResult:
    rows: tuple[dict[str, Any], ...]
    cashflows: tuple[ApprovedCashflow, ...]
    cashflow_audit: tuple[dict[str, Any], ...]
    instrument_hash: str
    currency: str
    policy_version: str = POLICY_VERSION


def build_total_return_series(
    adapted: AdaptedSeries,
    cashflow_gate_results: Iterable[GateResult],
) -> TotalReturnResult:
    """Build a reinvested total-return index from approved per-share cash dividends.

    The input adjusted series must exclude cash-dividend price factors. The gate
    enforces that rule; this function independently rejects overlapping event IDs.
    """
    if not isinstance(adapted, AdaptedSeries):
        raise TotalReturnError("adapted must be an AdaptedSeries")
    if not adapted.rows:
        raise TotalReturnError("adjusted price series is empty")

    cashflows = []
    seen_events = set()
    price_factor_events = {
        item.event_id for item in adapted.applied_factors if item.factor_kind == "PRICE"
    }
    for result in cashflow_gate_results:
        if not isinstance(result, GateResult):
            raise TotalReturnError("only EvidenceGate GateResult values are accepted")
        if result.approved is not True or result.reasons:
            raise TotalReturnError("unapproved cashflow cannot enter Total Return")
        if result.dimension is not DecisionDimension.CASHFLOW:
            raise TotalReturnError("gate result is not a CASHFLOW decision")
        flow = result.approved_output
        if not isinstance(flow, ApprovedCashflow):
            raise TotalReturnError("cashflow gate result has no typed ApprovedCashflow")
        if result.subject_id != flow.event_id or result.decision_id != flow.decision_id:
            raise TotalReturnError("cashflow gate result identity mismatch")
        if result.factor != flow.amount_per_share:
            raise TotalReturnError("cashflow gate result amount mismatch")
        if flow.instrument_hash != adapted.instrument_hash:
            raise TotalReturnError("cashflow instrument identity mismatch")
        if flow.currency != adapted.currency:
            raise TotalReturnError("cashflow currency differs from adjusted price series")
        if flow.amount_unit != "IRR_PER_SHARE" or flow.amount_basis != "GROSS":
            raise TotalReturnError("cashflow amount unit or gross/net basis is unsupported")
        if flow.direction != "TO_INVESTOR" or flow.flow_type != "CASH_DIVIDEND":
            raise TotalReturnError("unsupported cashflow direction or type")
        if flow.event_id in seen_events:
            raise TotalReturnError(f"duplicate cashflow event: {flow.event_id}")
        if flow.event_id in price_factor_events:
            raise TotalReturnError(
                f"cash dividend is already represented by a price factor: {flow.event_id}"
            )
        seen_events.add(flow.event_id)
        cashflows.append(flow)
    if not cashflows:
        raise TotalReturnError("no approved cash dividends supplied")

    normalized_rows = []
    seen_dates = set()
    for index, row in enumerate(adapted.rows):
        try:
            row_date = date.fromisoformat(str(row["date"]))
            close = Decimal(str(row["adjusted_close"]))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise TotalReturnError(f"invalid adjusted close row #{index}") from None
        if not close.is_finite() or close <= 0:
            raise TotalReturnError(f"non-positive or non-finite adjusted close on {row_date}")
        if row_date in seen_dates:
            raise TotalReturnError(f"duplicate adjusted price date: {row_date.isoformat()}")
        seen_dates.add(row_date)
        normalized_rows.append((row_date, close))
    if normalized_rows != sorted(normalized_rows, key=lambda x: x[0]):
        raise TotalReturnError("adjusted price rows must be in ascending date order")

    first_date, last_date = normalized_rows[0][0], normalized_rows[-1][0]
    price_dates = {item[0] for item in normalized_rows}
    cash_by_date: dict[date, Decimal] = {}
    events_by_date: dict[date, list[str]] = {}
    audit = []
    for flow in sorted(cashflows, key=lambda x: (x.entitlement_date, x.event_id)):
        if flow.entitlement_date <= first_date or flow.entitlement_date > last_date:
            raise TotalReturnError(
                f"cashflow entitlement date outside calculable range: {flow.event_id}"
            )
        if flow.entitlement_date not in price_dates:
            raise TotalReturnError(
                f"cashflow entitlement date has no exact trading row: {flow.event_id}"
            )
        normalization = Decimal("1")
        for factor in adapted.applied_factors:
            if factor.factor_kind == "PRICE" and factor.effective_date > flow.entitlement_date:
                normalization *= factor.factor
        normalized_amount = flow.amount_per_share * normalization
        cash_by_date[flow.entitlement_date] = (
            cash_by_date.get(flow.entitlement_date, Decimal("0")) + normalized_amount
        )
        events_by_date.setdefault(flow.entitlement_date, []).append(flow.event_id)
        audit.append({
            "event_id": flow.event_id,
            "decision_id": flow.decision_id,
            "observation_id": flow.observation_id,
            "entitlement_date": flow.entitlement_date.isoformat(),
            "payment_date": flow.payment_date.isoformat(),
            "amount_per_share_original": str(flow.amount_per_share),
            "price_factor_normalization": str(normalization),
            "amount_per_share_normalized": str(normalized_amount),
            "currency": flow.currency,
            "evidence_ids": list(flow.evidence_ids),
            "evidence_hashes": list(flow.evidence_hashes),
        })

    output = []
    previous_close = None
    index_value = Decimal("100")
    for row_date, close in normalized_rows:
        cash = cash_by_date.get(row_date, Decimal("0"))
        if previous_close is None:
            daily_return = Decimal("0")
        else:
            daily_return = (close + cash) / previous_close - Decimal("1")
            index_value *= Decimal("1") + daily_return
        output.append({
            "date": row_date.isoformat(),
            "adjusted_close": close,
            "cash_dividend_per_share_reinvested": cash,
            "cashflow_event_ids": "|".join(sorted(events_by_date.get(row_date, []))),
            "tr_daily_return": daily_return,
            "total_return_index": index_value,
            "tr_cumulative": index_value / Decimal("100") - Decimal("1"),
            "reinvestment_policy": "ENTITLEMENT_DATE_CLOSE",
        })
        previous_close = close

    return TotalReturnResult(
        rows=tuple(output),
        cashflows=tuple(sorted(cashflows, key=lambda x: (x.entitlement_date, x.event_id))),
        cashflow_audit=tuple(audit),
        instrument_hash=adapted.instrument_hash,
        currency=adapted.currency,
    )
