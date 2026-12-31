"""Fail-closed bridge from V7 EvidenceGate results to adjustment-series rows.

Only GateResult values carrying a typed Approved*Factor can cross this boundary.
Raw/unapproved decisions are deliberately not accepted by this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Mapping, Any

from .contracts import ApprovedPriceFactor, ApprovedVolumeFactor, InstrumentIdentity
from .gate import GateResult


class ApprovedFactorAdapterError(ValueError):
    """An approved-factor bundle cannot be safely applied to a raw series."""


@dataclass(frozen=True, slots=True)
class AppliedFactor:
    event_id: str
    decision_id: str
    observation_id: str
    effective_date: date
    factor: Decimal
    factor_kind: str
    instrument_hash: str
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    policy_version: str


@dataclass(frozen=True, slots=True)
class AdaptedSeries:
    rows: tuple[dict[str, Any], ...]
    applied_factors: tuple[AppliedFactor, ...]
    instrument_hash: str
    policy_version: str
    currency: str = "IRR"


def _factor_from_gate(result: GateResult, expected_type):
    if not isinstance(result, GateResult):
        raise ApprovedFactorAdapterError("Only EvidenceGate GateResult values are accepted")
    if result.approved is not True or result.reasons:
        raise ApprovedFactorAdapterError("Unapproved or reason-bearing gate result cannot enter the engine")
    factor = result.approved_output
    if not isinstance(factor, expected_type):
        raise ApprovedFactorAdapterError("Gate result has the wrong approved factor type")
    if result.subject_id != factor.event_id or result.decision_id != factor.decision_id:
        raise ApprovedFactorAdapterError("Gate result and approved factor identity mismatch")
    if result.factor != factor.factor:
        raise ApprovedFactorAdapterError("Gate result and approved factor value mismatch")
    return factor


def adapt_approved_factors(
    raw_rows: Iterable[Mapping[str, Any]],
    instrument: InstrumentIdentity,
    price_gate_results: Iterable[GateResult] = (),
    volume_gate_results: Iterable[GateResult] = (),
) -> AdaptedSeries:
    """Apply V7-approved factors to raw OHLCV rows, strictly before effective_date.

    Input rows must use raw_open/raw_high/raw_low/raw_close/raw_last/raw_volume.
    The adapter never reads TSETMC PA/SC observations or V6 decision payloads.
    """
    if not isinstance(instrument, InstrumentIdentity):
        raise ApprovedFactorAdapterError("instrument must be a V7 InstrumentIdentity")
    instrument_hash = instrument.identity_hash
    prices = tuple(_factor_from_gate(item, ApprovedPriceFactor) for item in price_gate_results)
    volumes = tuple(_factor_from_gate(item, ApprovedVolumeFactor) for item in volume_gate_results)
    factors = []
    seen_events = set()
    for kind, group in (("PRICE", prices), ("VOLUME", volumes)):
        for factor in group:
            key = (kind, factor.event_id)
            if key in seen_events:
                raise ApprovedFactorAdapterError(f"duplicate {kind} factor for event {factor.event_id}")
            seen_events.add(key)
            if factor.instrument_hash != instrument_hash:
                raise ApprovedFactorAdapterError("approved factor instrument identity mismatch")
            if not factor.evidence_ids or not factor.evidence_hashes:
                raise ApprovedFactorAdapterError("approved factor lacks evidence provenance")
            factors.append(AppliedFactor(
                event_id=factor.event_id,
                decision_id=factor.decision_id,
                observation_id=factor.observation_id,
                effective_date=factor.effective_date,
                factor=factor.factor,
                factor_kind=kind,
                instrument_hash=factor.instrument_hash,
                evidence_ids=tuple(factor.evidence_ids),
                evidence_hashes=tuple(factor.evidence_hashes),
                policy_version=factor.policy_version,
            ))

    source = list(raw_rows)
    if not source:
        raise ApprovedFactorAdapterError("raw series is empty")
    required = ("date", "raw_open", "raw_high", "raw_low", "raw_close", "raw_last", "raw_volume")
    normalized = []
    seen_dates = set()
    for index, row in enumerate(source):
        if not isinstance(row, Mapping):
            raise ApprovedFactorAdapterError(f"raw row {index} is not a mapping")
        if any(key.startswith("adjusted_") or key.endswith("_factor_cumulative") for key in row):
            raise ApprovedFactorAdapterError("input appears already adjusted; refusing double application")
        missing = [key for key in required if key not in row]
        if missing:
            raise ApprovedFactorAdapterError(f"raw row {index} missing fields: {missing}")
        raw_date = row["date"]
        try:
            row_date = (raw_date.date() if isinstance(raw_date, datetime) else raw_date) if isinstance(raw_date, date) else date.fromisoformat(str(raw_date))
        except (TypeError, ValueError):
            raise ApprovedFactorAdapterError(f"raw row {index} has invalid ISO date") from None
        if row_date in seen_dates:
            raise ApprovedFactorAdapterError(f"duplicate raw date: {row_date.isoformat()}")
        seen_dates.add(row_date)
        values = {}
        for field in required[1:]:
            try:
                value = Decimal(str(row[field]))
            except Exception:
                raise ApprovedFactorAdapterError(f"raw row {index} has invalid {field}") from None
            if not value.is_finite() or (field != "raw_volume" and value <= 0) or (field == "raw_volume" and value < 0):
                raise ApprovedFactorAdapterError(f"raw row {index} has out-of-range {field}")
            values[field] = value
        normalized.append((row_date, dict(row), values))

    # Sweep backwards through trading dates. A factor is active only on rows
    # strictly before its effective date; this preserves the boundary convention
    # while reducing work from O(rows * factors) to O(rows + factors).
    ordered_factors = sorted(
        factors,
        key=lambda item: (item.effective_date, item.factor_kind, item.event_id, item.decision_id),
        reverse=True,
    )
    ordered_rows = sorted(normalized, key=lambda item: item[0], reverse=True)
    output_desc = []
    price_factor = Decimal("1")
    volume_factor = Decimal("1")
    factor_index = 0
    while factor_index < len(ordered_factors) and ordered_factors[factor_index].effective_date > ordered_rows[0][0]:
        factor = ordered_factors[factor_index]
        if factor.factor_kind == "PRICE":
            price_factor *= factor.factor
        else:
            volume_factor *= factor.factor
        factor_index += 1
    for row_date, original, values in ordered_rows:
        while factor_index < len(ordered_factors) and ordered_factors[factor_index].effective_date > row_date:
            factor = ordered_factors[factor_index]
            if factor.factor_kind == "PRICE":
                price_factor *= factor.factor
            else:
                volume_factor *= factor.factor
            factor_index += 1
        adjusted = dict(original)
        adjusted.update({
            "price_adjustment_factor_cumulative": price_factor,
            "share_normalization_factor_cumulative": volume_factor,
            "adjusted_open": values["raw_open"] * price_factor,
            "adjusted_high": values["raw_high"] * price_factor,
            "adjusted_low": values["raw_low"] * price_factor,
            "adjusted_close": values["raw_close"] * price_factor,
            "adjusted_last": values["raw_last"] * price_factor,
            "share_normalized_volume": values["raw_volume"] * volume_factor,
            "adjustment_policy": "V7_GATE_APPROVED_ONLY",
        })
        adjusted["date"] = row_date.isoformat()
        output_desc.append(adjusted)
    output = list(reversed(output_desc))

    versions = {item.policy_version for item in factors}
    if len(versions) > 1:
        raise ApprovedFactorAdapterError("mixed V7 policy versions in one adjustment batch")
    policy_version = next(iter(versions), "NO_APPROVED_FACTORS")
    return AdaptedSeries(tuple(output), tuple(factors), instrument_hash, policy_version,
                         instrument.currency)
