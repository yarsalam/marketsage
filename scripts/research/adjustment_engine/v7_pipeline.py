#!/usr/bin/env python3
"""Run the V7 evidence gate and approved-factor adapter on an explicitly reviewed bundle.

Bundle schema is intentionally explicit: instrument, evidence, observations, events,
and decisions. This command never manufactures decisions from Event Ledger rows or
TSETMC PA/SC values. A human-reviewed bundle is required for every symbol.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent, DecisionRecord, EventDateKind, EvidenceReference,
    InstrumentIdentity, SourceKind, SourceObservation, TypedEventDate,
)
from marketsage_adjustment_engine_v7.engine_adapter import adapt_approved_factors
from marketsage_adjustment_engine_v7.event_taxonomy import (
    ProcessingPath, resolve_event_type,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate
from marketsage_adjustment_engine_v7.total_return import build_total_return_series


class PipelineInputError(ValueError):
    pass


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineInputError(f"Cannot read JSON input {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise PipelineInputError(f"Expected a JSON object: {path}")
    return value


def build_bundle(path: Path, expected_symbol: str, expected_ins_code: str):
    bundle = load_json(path)
    if bundle.get("schema_version") != 1:
        raise PipelineInputError("Unsupported V7 review bundle schema_version")
    raw_identity = bundle.get("instrument")
    if not isinstance(raw_identity, dict):
        raise PipelineInputError("Bundle requires instrument object")
    if raw_identity.get("symbol") != expected_symbol or str(raw_identity.get("ins_code")) != str(expected_ins_code):
        raise PipelineInputError("Bundle instrument does not match orchestrator symbol/ins_code")
    instrument = InstrumentIdentity(
        symbol=raw_identity["symbol"], ins_code=str(raw_identity["ins_code"]),
        exchange=raw_identity.get("exchange", "TSE"),
        currency=raw_identity.get("currency", "IRR"),
    )
    evidence = tuple(EvidenceReference(
        evidence_id=x["evidence_id"], source_kind=SourceKind(x["source_kind"]),
        locator=x["locator"], sha256=x["sha256"],
        retrieved_at=datetime.fromisoformat(x["retrieved_at"].replace("Z", "+00:00")),
        publisher=x.get("publisher", ""),
    ) for x in bundle.get("evidence", []))
    observations = tuple(SourceObservation(
        observation_id=x["observation_id"], source_kind=SourceKind(x["source_kind"]),
        instrument=instrument,
        provider_date=date.fromisoformat(x["provider_date"]) if x.get("provider_date") else None,
        payload_sha256=x["payload_sha256"], source_locator=x["source_locator"],
        native_key=x.get("native_key", ""), native_id_usable=x.get("native_id_usable", True),
    ) for x in bundle.get("observations", []))
    events = tuple(CorporateActionEvent(
        event_id=x["event_id"], instrument=instrument, event_type=x["event_type"],
        source_observation_ids=tuple(x["source_observation_ids"]),
        typed_dates=tuple(TypedEventDate(
            value=date.fromisoformat(d["value"]), kind=EventDateKind(d["kind"]),
            evidence_ids=tuple(d["evidence_ids"]), notes=d.get("notes", ""),
        ) for d in x.get("typed_dates", [])),
    ) for x in bundle.get("events", []))
    decisions = tuple(DecisionRecord(
        decision_id=x["decision_id"], subject_id=x["subject_id"],
        dimension=x["dimension"], outcome=x["outcome"], actor=x["actor"],
        rationale=x["rationale"], evidence_ids=tuple(x.get("evidence_ids", [])),
        payload=x.get("payload", {}), supersedes=tuple(x.get("supersedes", [])),
    ) for x in bundle.get("decisions", []))
    if not evidence or not observations or not events or not decisions:
        raise PipelineInputError("Bundle must contain non-empty evidence, observations, events and decisions")
    if len({x.evidence_id for x in evidence}) != len(evidence):
        raise PipelineInputError("Duplicate evidence_id in bundle")
    if len({x.observation_id for x in observations}) != len(observations):
        raise PipelineInputError("Duplicate observation_id in bundle")
    if len({x.event_id for x in events}) != len(events):
        raise PipelineInputError("Duplicate event_id in bundle")
    return bundle, instrument, evidence, observations, events, decisions


def raw_rows(path: Path) -> list[dict]:
    required = {"date", "open", "high", "low", "close", "final_price", "volume"}
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(set(reader.fieldnames or [])):
            raise PipelineInputError(f"Raw CSV missing columns: {sorted(required - set(reader.fieldnames or []))}")
        for n, row in enumerate(reader, 2):
            rows.append({
                "date": row["date"],
                "raw_open": row["open"], "raw_high": row["high"],
                "raw_low": row["low"], "raw_close": row["close"],
                "raw_last": row["final_price"], "raw_volume": row["volume"],
                "raw_prev_price": row.get("prev_price", ""),
                "raw_value": row.get("value", ""), "raw_trades": row.get("trades", ""),
            })
    if not rows:
        raise PipelineInputError("Raw OHLCV CSV is empty")
    return rows


def json_default(value):
    if isinstance(value, (Decimal, date, datetime)):
        return str(value) if isinstance(value, Decimal) else value.isoformat()
    raise TypeError(type(value).__name__)


def run(args) -> int:
    bundle_path, raw_path, out = Path(args.bundle), Path(args.raw_csv), Path(args.output_dir)
    if not bundle_path.is_file() or not raw_path.is_file():
        raise PipelineInputError(f"Required input missing: bundle={bundle_path.is_file()}, raw_csv={raw_path.is_file()}")
    bundle, instrument, evidence, observations, events, decisions = build_bundle(
        bundle_path, args.symbol, args.ins_code
    )
    by_id = {x.observation_id: x for x in observations}
    gate = EvidenceGate()
    price_results, volume_results, cashflow_results, mechanics_results, capital_allocations, rights_results, allocation_results, trading_results, gate_audit = [], [], [], [], [], [], [], [], []
    unresolved_events = []
    result_targets = (price_results, volume_results, cashflow_results, mechanics_results,
                      capital_allocations, rights_results, allocation_results, trading_results)
    for event in events:
        checkpoints = tuple(len(items) for items in result_targets)
        try:
            linked = [by_id[x] for x in event.source_observation_ids if x in by_id]
            if len(linked) != len(event.source_observation_ids):
                raise PipelineInputError(f"Event {event.event_id} references unknown observation")

            try:
                event_policy = resolve_event_type(event.event_type)
            except ValueError as exc:
                linked_kinds = ",".join(sorted({item.source_kind.value for item in linked}))
                raise PipelineInputError(
                    f"Corporate action taxonomy blocked event={event.event_id} "
                    f"type={event.event_type}: {exc}; linked source kinds: {linked_kinds or 'none'}"
                ) from exc

            if event_policy.processing_path is ProcessingPath.CASHFLOW_GATE:
                matches = [o for o in linked if o.source_kind in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}]
                if not matches:
                    raise PipelineInputError(
                        f"Cash dividend {event.event_id} requires exactly one CODAL/ISSUER_NOTICE observation"
                    )
                if len(matches) > 1:
                    raise PipelineInputError(
                        f"Cash dividend {event.event_id} has multiple CODAL/ISSUER_NOTICE observations"
                    )
                result = gate.approve_cashflow(event, matches[0], decisions, evidence)
                gate_audit.append({
                    "event_id": event.event_id, "observation_id": matches[0].observation_id,
                    "dimension": result.dimension.value, "approved": result.approved,
                    "reasons": list(result.reasons), "decision_id": result.decision_id,
                })
                if not result.approved:
                    raise PipelineInputError(
                        f"V7 cashflow gate rejected event={event.event_id}: {','.join(result.reasons)}"
                    )
                cashflow_results.append(result)
                continue

            if event_policy.processing_path is ProcessingPath.EVIDENCE_REVIEW_GATE:
                review_sources = [
                    item for item in linked
                    if item.source_kind in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}
                ]
                if not review_sources:
                    raise PipelineInputError(
                        f"Rights event {event.event_id} requires exactly one "
                        "CODAL/ISSUER_NOTICE review observation"
                    )
                if len(review_sources) > 1:
                    raise PipelineInputError(
                        f"Rights event {event.event_id} has multiple CODAL/ISSUER_NOTICE review observations"
                    )
                rights_result = gate.review_rights_subscription_mechanics(
                    event, review_sources[0], decisions, evidence
                )
                gate_audit.append({
                    "event_id": event.event_id,
                    "observation_id": review_sources[0].observation_id,
                    "dimension": rights_result.dimension.value,
                    "approved": rights_result.approved,
                    "reasons": list(rights_result.reasons),
                    "decision_id": rights_result.decision_id,
                })
                if not rights_result.approved:
                    raise PipelineInputError(
                        f"V7 rights/subscription evidence gate rejected event={event.event_id}: "
                        f"{','.join(rights_result.reasons)}"
                    )
                rights_results.append(rights_result)

                allocation_result = gate.review_rights_allocation_lifecycle(
                    event, review_sources[0], decisions, evidence
                )
                gate_audit.append({
                    "event_id": event.event_id,
                    "observation_id": review_sources[0].observation_id,
                    "dimension": allocation_result.dimension.value,
                    "approved": allocation_result.approved,
                    "reasons": list(allocation_result.reasons),
                    "decision_id": allocation_result.decision_id,
                })
                if not allocation_result.approved:
                    raise PipelineInputError(
                        f"V7 rights allocation lifecycle gate rejected event={event.event_id}: "
                        f"{','.join(allocation_result.reasons)}"
                    )
                allocation_results.append(allocation_result)

                trading_result = gate.review_rights_trading_mechanics(
                    event, review_sources[0], decisions, evidence
                )
                gate_audit.append({
                    "event_id": event.event_id,
                    "observation_id": review_sources[0].observation_id,
                    "dimension": trading_result.dimension.value,
                    "approved": trading_result.approved,
                    "reasons": list(trading_result.reasons),
                    "decision_id": trading_result.decision_id,
                })
                if not trading_result.approved:
                    raise PipelineInputError(
                        f"V7 rights trading gate rejected event={event.event_id}: "
                        f"{','.join(trading_result.reasons)}"
                    )
                trading_results.append(trading_result)
                continue

            if event_policy.processing_path is not ProcessingPath.PA_SC_FACTOR_GATE:
                raise PipelineInputError(
                    f"Unsupported corporate action event={event.event_id} "
                    f"type={event.event_type}: evidence-only taxonomy path"
                )

            # Capital increases require a separately reviewed, evidence-backed
            # funding composition before any linked PA/SC factor can be accepted.
            if event.event_type == "CAPITAL_INCREASE":
                mechanics_sources = [
                    item for item in linked
                    if item.source_kind in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}
                ]
                if not mechanics_sources:
                    raise PipelineInputError(
                        f"Capital increase {event.event_id} requires exactly one "
                        "CODAL/ISSUER_NOTICE mechanics observation"
                    )
                if len(mechanics_sources) > 1:
                    raise PipelineInputError(
                        f"Capital increase {event.event_id} has multiple CODAL/ISSUER_NOTICE mechanics observations"
                    )
                mechanics_result = gate.review_capital_increase_mechanics(
                    event, mechanics_sources[0], decisions, evidence
                )
                gate_audit.append({
                    "event_id": event.event_id,
                    "observation_id": mechanics_sources[0].observation_id,
                    "dimension": mechanics_result.dimension.value,
                    "approved": mechanics_result.approved,
                    "reasons": list(mechanics_result.reasons),
                    "decision_id": mechanics_result.decision_id,
                })
                if not mechanics_result.approved:
                    raise PipelineInputError(
                        f"V7 capital-increase mechanics gate rejected event={event.event_id}: "
                        f"{','.join(mechanics_result.reasons)}"
                    )
                mechanics_results.append(mechanics_result)

                allocation_result = gate.review_capital_increase_allocation(
                    event, mechanics_sources[0], decisions, evidence
                )
                gate_audit.append({
                    "event_id": event.event_id,
                    "observation_id": mechanics_sources[0].observation_id,
                    "dimension": allocation_result.dimension.value,
                    "approved": allocation_result.approved,
                    "reasons": list(allocation_result.reasons),
                    "decision_id": allocation_result.decision_id,
                })
                if not allocation_result.approved:
                    raise PipelineInputError(
                        f"V7 capital-increase allocation gate rejected event={event.event_id}: "
                        f"{','.join(allocation_result.reasons)}"
                    )
                capital_allocations.append(allocation_result)

            handled_by_tsetmc_factor = False
            for kind, method, target in (
                (SourceKind.PA, gate.approve_price_factor, price_results),
                (SourceKind.SC, gate.approve_volume_factor, volume_results),
            ):
                matches = [o for o in linked if o.source_kind is kind]
                if len(matches) > 1:
                    raise PipelineInputError(f"Event {event.event_id} has multiple {kind.value} observations; resolve explicitly")
                if not matches:
                    continue
                handled_by_tsetmc_factor = True
                result = method(event, matches[0], decisions, evidence)
                gate_audit.append({
                    "event_id": event.event_id, "observation_id": matches[0].observation_id,
                    "dimension": result.dimension.value, "approved": result.approved,
                    "reasons": list(result.reasons), "decision_id": result.decision_id,
                })
                if not result.approved:
                    raise PipelineInputError(
                        f"V7 gate rejected event={event.event_id} source={kind.value}: {','.join(result.reasons)}"
                    )
                target.append(result)
            if not handled_by_tsetmc_factor:
                linked_kinds = ",".join(sorted({item.source_kind.value for item in linked}))
                raise PipelineInputError(
                    f"Unsupported or unresolved corporate action event={event.event_id} "
                    f"type={event.event_type}: no linked PA/SC factor observation "
                    f"(linked source kinds: {linked_kinds or 'none'}); refusing partial adjustment"
                )
        except PipelineInputError as exc:
            message = str(exc)
            recoverable_gap = (
                "requires exactly one CODAL/ISSUER_NOTICE observation" in message
                or "requires exactly one CODAL/ISSUER_NOTICE review observation" in message
                or "requires exactly one CODAL/ISSUER_NOTICE mechanics observation" in message
                or "no linked PA/SC factor observation" in message
            )
            if not recoverable_gap:
                raise
            for items, checkpoint in zip(result_targets, checkpoints):
                del items[checkpoint:]
            unresolved_events.append({
                "event_id": event.event_id,
                "event_type": event.event_type,
                "status": "UNRESOLVED_MISSING_INPUTS",
                "reason": str(exc),
                "source_observation_ids": list(event.source_observation_ids),
            })
    if not price_results and not volume_results and not cashflow_results:
        reasons = "; ".join(item["reason"] for item in unresolved_events)
        raise PipelineInputError(
            "No approved price, volume or cashflow evidence; no adjusted series emitted"
            + (f". Unresolved events: {reasons}" if reasons else "")
        )
    adapted = adapt_approved_factors(
        raw_rows(raw_path), instrument, price_results, volume_results
    )
    out.mkdir(parents=True, exist_ok=True)
    series_path = out / "adjusted-series.csv"
    fields = list(adapted.rows[0].keys())
    with series_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in adapted.rows:
            writer.writerow({k: str(v) if isinstance(v, Decimal) else v for k, v in row.items()})
    factors_path = out / "approved-factors.json"
    factors_path.write_text(json.dumps([
        {
            "event_id": x.event_id, "decision_id": x.decision_id,
            "observation_id": x.observation_id, "effective_date": x.effective_date.isoformat(),
            "factor": str(x.factor), "factor_kind": x.factor_kind,
            "instrument_hash": x.instrument_hash, "evidence_ids": list(x.evidence_ids),
            "evidence_hashes": list(x.evidence_hashes), "policy_version": x.policy_version,
        } for x in adapted.applied_factors
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    mechanics_path = out / "reviewed-capital-increase-mechanics.json"
    mechanics_path.write_text(json.dumps([
        {
            "event_id": item.approved_output.event_id,
            "instrument_hash": item.approved_output.instrument_hash,
            "observation_id": item.approved_output.observation_id,
            "decision_id": item.approved_output.decision_id,
            "currency": item.approved_output.currency,
            "total_increase_amount": str(item.approved_output.total_increase_amount),
            "mechanism": item.approved_output.mechanism,
            "components": [
                {"source": source.value, "amount": str(amount), "evidence_ids": list(refs)}
                for source, amount, refs in item.approved_output.components
            ],
            "evidence_ids": list(item.approved_output.evidence_ids),
            "evidence_hashes": list(item.approved_output.evidence_hashes),
            "policy_version": item.approved_output.policy_version,
        } for item in mechanics_results
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    capital_allocation_path = out / "reviewed-capital-increase-allocation.json"
    capital_allocation_path.write_text(json.dumps([
        {
            "event_id": item.approved_output.event_id,
            "instrument_hash": item.approved_output.instrument_hash,
            "observation_id": item.approved_output.observation_id,
            "decision_id": item.approved_output.decision_id,
            "paid_shares": str(item.approved_output.paid_shares),
            "free_shares": str(item.approved_output.free_shares),
            "total_new_shares": str(item.approved_output.total_new_shares),
            "subscription_price_irr": str(item.approved_output.subscription_price_irr) if item.approved_output.subscription_price_irr is not None else None,
            "entitlement_numerator": str(item.approved_output.entitlement_numerator),
            "entitlement_denominator": str(item.approved_output.entitlement_denominator),
            "allocation_classification": ("MIXED" if item.approved_output.paid_shares > 0 and item.approved_output.free_shares > 0 else "PAID" if item.approved_output.paid_shares > 0 else "FREE"),
            "paid_evidence_ids": list(item.approved_output.paid_evidence_ids),
            "free_evidence_ids": list(item.approved_output.free_evidence_ids),
            "evidence_ids": list(item.approved_output.evidence_ids),
            "evidence_hashes": list(item.approved_output.evidence_hashes),
            "policy_version": item.approved_output.policy_version,
            "factor_approved": False,
        } for item in capital_allocations
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    rights_path = out / "reviewed-rights-subscription-mechanics.json"
    rights_path.write_text(json.dumps([
        {
            "event_id": item.approved_output.event_id,
            "instrument_hash": item.approved_output.instrument_hash,
            "observation_id": item.approved_output.observation_id,
            "decision_id": item.approved_output.decision_id,
            "offered_rights_shares": str(item.approved_output.offered_rights_shares),
            "entitlement_numerator": str(item.approved_output.entitlement_numerator),
            "entitlement_denominator": str(item.approved_output.entitlement_denominator),
            "subscription_price_irr": str(item.approved_output.subscription_price_irr),
            "nominal_value_irr": str(item.approved_output.nominal_value_irr),
            "rights_start_date": item.approved_output.rights_start_date.isoformat(),
            "rights_end_date": item.approved_output.rights_end_date.isoformat(),
            "subscription_deadline": item.approved_output.subscription_deadline.isoformat(),
            "registration_date": item.approved_output.registration_date.isoformat()
                if item.approved_output.registration_date else None,
            "evidence_ids": list(item.approved_output.evidence_ids),
            "evidence_hashes": list(item.approved_output.evidence_hashes),
            "policy_version": item.approved_output.policy_version,
            "factor_approved": False,
        } for item in rights_results
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    allocation_path = out / "reviewed-rights-allocation-lifecycle.json"
    allocation_path.write_text(json.dumps([
        {
            "event_id": item.approved_output.event_id,
            "instrument_hash": item.approved_output.instrument_hash,
            "observation_id": item.approved_output.observation_id,
            "decision_id": item.approved_output.decision_id,
            "offered_rights_shares": str(item.approved_output.offered_rights_shares),
            "subscribed_rights_shares": str(item.approved_output.subscribed_rights_shares),
            "allotted_shares": str(item.approved_output.allotted_shares),
            "unallocated_rights_shares": str(item.approved_output.unallocated_rights_shares),
            "registered_shares": str(item.approved_output.registered_shares),
            "offered_evidence_ids": list(item.approved_output.offered_evidence_ids),
            "subscribed_evidence_ids": list(item.approved_output.subscribed_evidence_ids),
            "allotted_evidence_ids": list(item.approved_output.allotted_evidence_ids),
            "unallocated_evidence_ids": list(item.approved_output.unallocated_evidence_ids),
            "registered_evidence_ids": list(item.approved_output.registered_evidence_ids),
            "registration_date": item.approved_output.registration_date.isoformat()
                if item.approved_output.registration_date else None,
            "evidence_hashes": list(item.approved_output.evidence_hashes),
            "policy_version": item.approved_output.policy_version,
            "factor_approved": False,
        } for item in allocation_results
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


    trading_path = out / "reviewed-rights-trading-mechanics.json"
    trading_path.write_text(json.dumps([
        {
            "event_id": item.approved_output.event_id,
            "instrument_hash": item.approved_output.instrument_hash,
            "observation_id": item.approved_output.observation_id,
            "decision_id": item.approved_output.decision_id,
            "rights_instrument_symbol": item.approved_output.rights_instrument_symbol,
            "rights_instrument_ins_code": item.approved_output.rights_instrument_ins_code,
            "trading_start_date": item.approved_output.trading_start_date.isoformat(),
            "trading_end_date": item.approved_output.trading_end_date.isoformat(),
            "evidence_ids": list(item.approved_output.evidence_ids),
            "evidence_hashes": list(item.approved_output.evidence_hashes),
            "policy_version": item.approved_output.policy_version,
            "factor_approved": False,
        } for item in trading_results
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cashflows_path = out / "approved-cashflows.json"
    cashflows_path.write_text(json.dumps([
        {
            "event_id": x.approved_output.event_id,
            "decision_id": x.approved_output.decision_id,
            "observation_id": x.approved_output.observation_id,
            "amount_per_share": str(x.approved_output.amount_per_share),
            "amount_unit": x.approved_output.amount_unit,
            "amount_basis": x.approved_output.amount_basis,
            "currency": x.approved_output.currency,
            "direction": x.approved_output.direction,
            "entitlement_date": x.approved_output.entitlement_date.isoformat(),
            "payment_date": x.approved_output.payment_date.isoformat(),
            "instrument_hash": x.approved_output.instrument_hash,
            "evidence_ids": list(x.approved_output.evidence_ids),
            "evidence_hashes": list(x.approved_output.evidence_hashes),
            "policy_version": x.approved_output.policy_version,
        } for x in cashflow_results
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    total_return_path = None
    total_return_audit_path = None
    if cashflow_results:
        total_return = build_total_return_series(adapted, cashflow_results)
        total_return_path = out / "total-return.csv"
        with total_return_path.open("w", encoding="utf-8", newline="") as stream:
            fields = list(total_return.rows[0].keys())
            writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            for row in total_return.rows:
                writer.writerow({key: str(value) if isinstance(value, Decimal) else value
                                 for key, value in row.items()})
        total_return_audit_path = out / "total-return-audit.json"
        total_return_audit_path.write_text(
            json.dumps({
                "policy_version": total_return.policy_version,
                "instrument_hash": total_return.instrument_hash,
                "currency": total_return.currency,
                "cashflows": list(total_return.cashflow_audit),
                "reinvestment_policy": "ENTITLEMENT_DATE_CLOSE",
                "cash_dividend_price_factors_applied": False,
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    unresolved_path = out / "unresolved-events.json"
    unresolved_path.write_text(
        json.dumps(unresolved_events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest = {
        "schema_version": 1, "status": "RESEARCH_OUTPUT_NOT_PRODUCTION_APPROVED",
        "series_completeness": "PARTIAL" if unresolved_events else "COMPLETE_WITHIN_BUNDLE_SCOPE",
        "unresolved_event_count": len(unresolved_events),
        "unresolved_events_sha256": digest(unresolved_path),        "symbol": args.symbol, "ins_code": args.ins_code,
        "instrument_hash": adapted.instrument_hash, "policy_version": adapted.policy_version,
        "bundle_sha256": digest(bundle_path), "raw_csv_sha256": digest(raw_path),
        "adjusted_series_sha256": digest(series_path), "approved_factors_sha256": digest(factors_path),
        "approved_cashflows_sha256": digest(cashflows_path),
        "reviewed_capital_increase_mechanics_sha256": digest(mechanics_path),
        "reviewed_capital_increase_mechanics": len(mechanics_results),
        "reviewed_capital_increase_allocation_sha256": digest(capital_allocation_path),
        "reviewed_capital_increase_allocations": len(capital_allocations),
        "reviewed_rights_subscription_mechanics_sha256": digest(rights_path),
        "reviewed_rights_subscription_mechanics": len(rights_results),
        "reviewed_rights_allocation_lifecycle_sha256": digest(allocation_path),
        "reviewed_rights_allocation_lifecycle": len(allocation_results),
        "reviewed_rights_trading_mechanics_sha256": digest(trading_path),
        "reviewed_rights_trading_mechanics": len(trading_results),
        "raw_rows": len(raw_rows(raw_path)), "output_rows": len(adapted.rows),
        "approved_price_factors": len(price_results), "approved_volume_factors": len(volume_results),
        "approved_cashflows": len(cashflow_results),
        "total_return_status": "COMPUTED_RESEARCH_ONLY" if total_return_path else "NOT_COMPUTED_NO_VERIFIED_CASHFLOW_SERIES",
        "total_return_computed": total_return_path is not None,
        "total_return_sha256": digest(total_return_path) if total_return_path else None,
        "total_return_audit_sha256": digest(total_return_audit_path) if total_return_audit_path else None,
        "total_return_policy_version": "V7.2_EX_DATE_CLOSE_REINVESTMENT" if total_return_path else None,
        "gate_audit": gate_audit, "production_approved": False,
        "accepted_series_promoted": False,
    }
    (out / "pipeline_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def publish(args) -> int:
    source, target = Path(args.input_dir), Path(args.output_dir)
    manifest_path = source / "pipeline_manifest.json"
    manifest = load_json(manifest_path)
    if manifest.get("status") != "RESEARCH_OUTPUT_NOT_PRODUCTION_APPROVED" or manifest.get("production_approved") is not False:
        raise PipelineInputError("Input is not a valid research-only V7 output")
    if manifest.get("series_completeness") == "PARTIAL" or manifest.get("unresolved_event_count", 0):
        raise PipelineInputError("Partial V7 series cannot be published; resolve unresolved events first")
    required_artifacts = [
        ("adjusted-series.csv", "adjusted_series_sha256"),
        ("approved-factors.json", "approved_factors_sha256"),
        ("approved-cashflows.json", "approved_cashflows_sha256"),
        ("reviewed-capital-increase-mechanics.json", "reviewed_capital_increase_mechanics_sha256"),
        ("reviewed-capital-increase-allocation.json", "reviewed_capital_increase_allocation_sha256"),
        ("reviewed-rights-subscription-mechanics.json", "reviewed_rights_subscription_mechanics_sha256"),
        ("reviewed-rights-allocation-lifecycle.json", "reviewed_rights_allocation_lifecycle_sha256"),
        ("reviewed-rights-trading-mechanics.json", "reviewed_rights_trading_mechanics_sha256"),
        ("unresolved-events.json", "unresolved_events_sha256"),
    ]
    if manifest.get("total_return_computed") is True:
        required_artifacts.extend([
            ("total-return.csv", "total_return_sha256"),
            ("total-return-audit.json", "total_return_audit_sha256"),
        ])
    for filename, key in required_artifacts:
        path = source / filename
        if not path.is_file() or digest(path) != manifest.get(key):
            raise PipelineInputError(f"Published artifact missing or hash mismatch: {filename}")
    target.mkdir(parents=True, exist_ok=True)
    filenames = ["adjusted-series.csv", "approved-factors.json", "approved-cashflows.json",
                 "reviewed-capital-increase-mechanics.json", "reviewed-capital-increase-allocation.json", "reviewed-rights-subscription-mechanics.json",
                 "reviewed-rights-allocation-lifecycle.json", "reviewed-rights-trading-mechanics.json", "unresolved-events.json", "pipeline_manifest.json"]
    if manifest.get("total_return_computed") is True:
        filenames.extend(["total-return.csv", "total-return-audit.json"])
    for filename in filenames:
        shutil.copy2(source / filename, target / filename)
    print(json.dumps({"status": "PUBLISHED_RESEARCH_ARTIFACTS_ONLY", "output_dir": str(target)}, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run_parser = sub.add_parser("run")
    for name in ("bundle", "raw-csv", "output-dir", "symbol", "ins-code"):
        run_parser.add_argument("--" + name, required=True)
    publish_parser = sub.add_parser("publish")
    publish_parser.add_argument("--input-dir", required=True)
    publish_parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    try:
        return run(args) if args.action == "run" else publish(args)
    except (PipelineInputError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"V7_PIPELINE_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
