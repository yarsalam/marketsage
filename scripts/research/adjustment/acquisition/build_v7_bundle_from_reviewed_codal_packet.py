#!/usr/bin/env python3
"""Build a V7 review bundle only from an explicitly completed human CODAL packet.

Machine-extracted claims are intentionally ignored. The reviewer must provide
typed event dates, linked TSETMC observations, provenance metadata, and explicit
V7 DecisionRecord payloads. This adapter does not approve any factor.
"""
from __future__ import annotations

import argparse
import json
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from marketsage_adjustment_engine_v7.contracts import (
    DecisionDimension, DecisionOutcome, EventDateKind, SourceKind,
)
from marketsage_adjustment_engine_v7.event_taxonomy import resolve_event_type

PACKET_SCHEMA = "marketsage.v7.codal-evidence-review-packet-with-claims.v1"
OUTPUT_SCHEMA_VERSION = 1


class ReviewedPacketError(ValueError):
    """Raised when a human review packet cannot safely become a V7 input bundle."""


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReviewedPacketError(f"{label} must be a non-empty string")
    return value.strip()


def _aware_datetime(value: Any, label: str) -> str:
    raw = _text(value, label)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ReviewedPacketError(f"{label} must be ISO-8601 datetime") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ReviewedPacketError(f"{label} must include a timezone offset")
    return parsed.isoformat()


def _sha(value: Any, label: str) -> str:
    raw = _text(value, label).lower()
    if len(raw) != 64 or any(c not in "0123456789abcdef" for c in raw):
        raise ReviewedPacketError(f"{label} must be a SHA-256 digest")
    return raw


def _validate_decisions(decisions: Any, evidence_ids: set[str], reviewer: str, event_id: str) -> list[dict]:
    if not isinstance(decisions, list) or not decisions:
        raise ReviewedPacketError("review_submission.v7_decisions must be a non-empty list")
    result = []
    seen = set()
    for index, row in enumerate(decisions, 1):
        if not isinstance(row, dict):
            raise ReviewedPacketError(f"V7 decision {index} must be an object")
        decision_id = _text(row.get("decision_id"), f"decision {index}.decision_id")
        if decision_id in seen:
            raise ReviewedPacketError(f"duplicate decision_id: {decision_id}")
        seen.add(decision_id)
        subject_id = _text(row.get("subject_id"), f"decision {index}.subject_id")
        dimension = _text(row.get("dimension"), f"decision {index}.dimension")
        outcome = _text(row.get("outcome"), f"decision {index}.outcome")
        try:
            DecisionDimension(dimension)
            DecisionOutcome(outcome)
        except ValueError as exc:
            raise ReviewedPacketError(f"decision {decision_id} has unsupported dimension/outcome: {exc}") from None
        actor = _text(row.get("actor"), f"decision {index}.actor")
        rationale = _text(row.get("rationale"), f"decision {index}.rationale")
        refs = row.get("evidence_ids")
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) for ref in refs) or len(refs) != len(set(refs)):
            raise ReviewedPacketError(f"decision {decision_id} requires unique evidence_ids")
        unknown = sorted(set(refs) - evidence_ids)
        if unknown:
            raise ReviewedPacketError(f"decision {decision_id} references unknown evidence IDs: {unknown}")
        payload = row.get("payload", {})
        supersedes = row.get("supersedes", [])
        if not isinstance(payload, dict) or not isinstance(supersedes, list):
            raise ReviewedPacketError(f"decision {decision_id} payload/supersedes has invalid type")
        result.append({
            "decision_id": decision_id,
            "subject_id": subject_id,
            "dimension": dimension,
            "outcome": outcome,
            "actor": actor,
            "rationale": rationale,
            "evidence_ids": refs,
            "payload": payload,
            "supersedes": supersedes,
        })
    # The adapter never upgrades outcomes. Every MANUALLY_VERIFIED record must
    # explicitly be authored by the named reviewer, not by the extractor.
    for row in result:
        if row["outcome"] == DecisionOutcome.MANUALLY_VERIFIED.value and row["actor"] != reviewer:
            raise ReviewedPacketError("MANUALLY_VERIFIED decision actor must match the named reviewer")
    return result


def build_v7_bundle_from_review_packet(
    packet: dict[str, Any], expected_symbol: str, expected_ins_code: str
) -> dict[str, Any]:
    if not isinstance(packet, dict) or packet.get("schema") != PACKET_SCHEMA:
        raise ReviewedPacketError("unsupported CODAL review packet schema")
    if packet.get("v7_bundle_compatible") is not False or packet.get("adjustment_factor_approved") is not False:
        raise ReviewedPacketError("input packet must remain review-only and deny factor approval")
    packets = packet.get("review_packets")
    if not isinstance(packets, list) or len(packets) != 1:
        raise ReviewedPacketError("exactly one review packet is required per V7 bundle")
    item = packets[0]
    if not isinstance(item, dict):
        raise ReviewedPacketError("review packet entry must be an object")
    if item.get("review_state") != "MANUALLY_REVIEWED":
        raise ReviewedPacketError("review_state must be MANUALLY_REVIEWED")
    submission = item.get("review_submission")
    if not isinstance(submission, dict):
        raise ReviewedPacketError("review_submission is required")

    reviewer = _text(submission.get("reviewer"), "reviewer")
    reviewed_at = _aware_datetime(submission.get("reviewed_at"), "reviewed_at")
    reviewed_at_dt = datetime.fromisoformat(reviewed_at)
    if submission.get("content_authenticity") is not True:
        raise ReviewedPacketError("content_authenticity must be explicitly true after human review")
    retrieved_at = _aware_datetime(submission.get("retrieved_at"), "retrieved_at")
    if datetime.fromisoformat(retrieved_at) > reviewed_at_dt:
        raise ReviewedPacketError("retrieved_at cannot be later than reviewed_at")
    publisher = _text(submission.get("publisher"), "publisher")

    raw_instrument = submission.get("instrument")
    if not isinstance(raw_instrument, dict):
        raise ReviewedPacketError("instrument review is required")
    symbol = _text(raw_instrument.get("symbol"), "instrument.symbol")
    ins_code = _text(str(raw_instrument.get("ins_code", "")), "instrument.ins_code")
    if symbol != expected_symbol or ins_code != str(expected_ins_code):
        raise ReviewedPacketError("reviewed instrument does not match expected symbol/ins_code")
    identity_evidence = raw_instrument.get("identity_match_evidence_ids")
    if not isinstance(identity_evidence, list) or not identity_evidence:
        raise ReviewedPacketError("instrument identity requires evidence IDs")

    observation = submission.get("observation")
    event = submission.get("event")
    source_link = submission.get("source_link")
    quality = submission.get("evidence_quality")
    if not all(isinstance(x, dict) for x in (observation, event, source_link, quality)):
        raise ReviewedPacketError("observation, event, source_link and evidence_quality reviews are required")
    observation_id = _text(observation.get("observation_id"), "observation.observation_id")
    provider_date = observation.get("provider_date")
    if not isinstance(provider_date, str) or not provider_date:
        raise ReviewedPacketError("observation.provider_date must be an ISO date")
    from datetime import date
    try:
        date.fromisoformat(provider_date)
    except ValueError:
        raise ReviewedPacketError("observation.provider_date must be an ISO date") from None
    native_key = observation.get("native_key") or ""

    event_id = _text(event.get("event_id"), "event.event_id")
    event_type = _text(event.get("event_type"), "event.event_type").upper()
    try:
        resolve_event_type(event_type)
    except ValueError as exc:
        raise ReviewedPacketError(f"event type is blocked by V7 taxonomy: {exc}") from None
    classification_refs = event.get("event_classification_evidence_ids")
    if not isinstance(classification_refs, list) or not classification_refs:
        raise ReviewedPacketError("event classification requires explicit evidence IDs")

    linked_ids = source_link.get("linked_observation_ids")
    if not isinstance(linked_ids, list) or observation_id not in linked_ids or len(linked_ids) != len(set(linked_ids)):
        raise ReviewedPacketError("source_link IDs must exactly match included V7 observations and include the CODAL observation once")
    if quality.get("status") != "ACCEPTED" or quality.get("quarantined") is not False:
        raise ReviewedPacketError("evidence quality must be explicitly ACCEPTED and not quarantined")
    quality_refs = quality.get("evidence_ids")
    if not isinstance(quality_refs, list) or not quality_refs:
        raise ReviewedPacketError("evidence quality decision requires evidence IDs")

    candidate_digest = _sha(item.get("sha256"), "review packet sha256")
    evidence_id = _text(item.get("evidence_id"), "review packet evidence_id")
    locator = _text(item.get("source_locator"), "review packet source_locator")
    evidence = [{
        "evidence_id": evidence_id,
        "source_kind": SourceKind.CODAL.value,
        "locator": locator,
        "sha256": candidate_digest,
        "retrieved_at": retrieved_at,
        "publisher": publisher,
    }]
    observations = [{
        "observation_id": observation_id,
        "source_kind": SourceKind.CODAL.value,
        "provider_date": provider_date,
        "payload_sha256": candidate_digest,
        "source_locator": locator,
        "native_key": native_key,
        "native_id_usable": True,
    }]

    extra_observations = submission.get("v7_linked_observations", [])
    if not isinstance(extra_observations, list):
        raise ReviewedPacketError("v7_linked_observations must be a list")
    for row in extra_observations:
        if not isinstance(row, dict):
            raise ReviewedPacketError("linked observation must be an object")
        kind = _text(row.get("source_kind"), "linked observation source_kind")
        linked_provider_date = row.get("provider_date")
        if not isinstance(linked_provider_date, str) or not linked_provider_date:
            raise ReviewedPacketError("linked observation.provider_date must be an ISO date")
        try:
            date.fromisoformat(linked_provider_date)
        except ValueError:
            raise ReviewedPacketError("linked observation.provider_date must be an ISO date") from None
        native_id_usable = row.get("native_id_usable")
        if not isinstance(native_id_usable, bool):
            raise ReviewedPacketError("linked observation.native_id_usable must be boolean")
        try:
            SourceKind(kind)
        except ValueError:
            raise ReviewedPacketError(f"unsupported linked observation source_kind: {kind}") from None
        if kind == SourceKind.CODAL.value:
            raise ReviewedPacketError("additional CODAL observations require separate review packets")
        ref = row.get("evidence_reference")
        if not isinstance(ref, dict):
            raise ReviewedPacketError("linked observation requires evidence_reference")
        ref_kind = _text(ref.get("source_kind"), "evidence_reference.source_kind")
        if ref_kind != kind:
            raise ReviewedPacketError("observation and evidence_reference source_kind mismatch")
        evidence.append({
            "evidence_id": _text(ref.get("evidence_id"), "evidence_reference.evidence_id"),
            "source_kind": ref_kind,
            "locator": _text(ref.get("locator"), "evidence_reference.locator"),
            "sha256": _sha(ref.get("sha256"), "evidence_reference.sha256"),
            "retrieved_at": _aware_datetime(ref.get("retrieved_at"), "evidence_reference.retrieved_at"),
            "publisher": str(ref.get("publisher") or ""),
        })
        observations.append({
            "observation_id": _text(row.get("observation_id"), "linked observation.observation_id"),
            "source_kind": kind,
            "provider_date": row.get("provider_date"),
            "payload_sha256": _sha(row.get("payload_sha256"), "linked observation.payload_sha256"),
            "source_locator": _text(row.get("source_locator"), "linked observation.source_locator"),
            "native_key": str(row.get("native_key") or ""),
            "native_id_usable": native_id_usable,
        })

    evidence_ids = {row["evidence_id"] for row in evidence}
    if len(evidence_ids) != len(evidence):
        raise ReviewedPacketError("duplicate evidence_id in reviewed packet")
    observation_ids = {row["observation_id"] for row in observations}
    if len(observation_ids) != len(observations):
        raise ReviewedPacketError("duplicate observation_id in reviewed packet")
    if set(linked_ids) != observation_ids:
        raise ReviewedPacketError("source_link IDs must exactly match included V7 observations")
    required_refs = set(identity_evidence) | set(classification_refs) | set(quality_refs)
    if not required_refs.issubset(evidence_ids):
        raise ReviewedPacketError(f"review dimensions reference unknown evidence IDs: {sorted(required_refs - evidence_ids)}")

    typed_dates = event.get("typed_dates")
    if not isinstance(typed_dates, list):
        raise ReviewedPacketError("event.typed_dates must be a list")
    normalized_dates = []
    for index, row in enumerate(typed_dates, 1):
        if not isinstance(row, dict):
            raise ReviewedPacketError(f"typed date {index} must be an object")
        value = _text(row.get("value"), f"typed date {index}.value")
        try:
            date.fromisoformat(value)
            kind = EventDateKind(_text(row.get("kind"), f"typed date {index}.kind"))
        except ValueError as exc:
            raise ReviewedPacketError(f"typed date {index} is invalid: {exc}") from None
        refs = row.get("evidence_ids")
        if not isinstance(refs, list) or not refs or not set(refs).issubset(evidence_ids):
            raise ReviewedPacketError(f"typed date {index} requires known evidence IDs")
        normalized_dates.append({"value": value, "kind": kind.value, "evidence_ids": refs, "notes": str(row.get("notes") or "")})

    if observation_id not in linked_ids:
        raise ReviewedPacketError("CODAL observation is not linked to the event")
    decisions = _validate_decisions(submission.get("v7_decisions"), evidence_ids, reviewer, event_id)
    for dimension, refs in (
        ("EVENT_CLASSIFICATION", classification_refs),
        ("SOURCE_LINK", source_link.get("evidence_ids")),
        ("EVIDENCE_QUALITY", quality_refs),
    ):
        if not isinstance(refs, list) or not refs or not set(refs).issubset(evidence_ids):
            raise ReviewedPacketError(f"{dimension} review requires known evidence IDs")
        if not any(row["dimension"] == dimension and row["outcome"] == "MANUALLY_VERIFIED" for row in decisions):
            raise ReviewedPacketError(f"missing explicit MANUALLY_VERIFIED {dimension} decision")

    if not any(row["dimension"] == "EVENT_CLASSIFICATION" and row["payload"].get("event_type") == event_type for row in decisions):
        raise ReviewedPacketError("EVENT_CLASSIFICATION decision payload must match reviewed event_type")
    source_link_decisions = [row for row in decisions if row["dimension"] == "SOURCE_LINK"]
    if not source_link_decisions:
        raise ReviewedPacketError("explicit SOURCE_LINK decision is required")
    if not any(
        row["subject_id"] == event_id
        and row["payload"].get("event_id") == event_id
        and row["payload"].get("observation_id") in linked_ids
        for row in source_link_decisions
    ):
        raise ReviewedPacketError("SOURCE_LINK decision must bind this event to an included observation")
    if not any(row["dimension"] == "EVIDENCE_QUALITY" for row in decisions):
        raise ReviewedPacketError("explicit EVIDENCE_QUALITY decision is required")

    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "instrument": {
            "symbol": symbol,
            "ins_code": ins_code,
            "exchange": "TSE",
            "currency": "IRR",
        },
        "evidence": evidence,
        "observations": observations,
        "events": [{
            "event_id": event_id,
            "event_type": event_type,
            "source_observation_ids": linked_ids,
            "typed_dates": normalized_dates,
        }],
        "decisions": decisions,
        "provenance": {
            "source_review_packet_sha256": packet.get("source_review_packet_sha256"),
            "candidate_id": item.get("candidate_id"),
            "document_sha256": candidate_digest,
            "reviewer": reviewer,
            "reviewed_at": reviewed_at,
            "machine_extracted_claims_used": False,
            "legal_event_classification_inferred": False,
            "adjustment_factor_approved": False,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-packet", type=Path, required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--ins-code", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-packet-sha256", default=None)
    args = parser.parse_args()
    packet_bytes = args.review_packet.read_bytes()
    packet_sha256 = hashlib.sha256(packet_bytes).hexdigest()
    if args.expected_packet_sha256 and packet_sha256 != args.expected_packet_sha256:
        raise ReviewedPacketError("review packet file SHA-256 does not match expected fingerprint")
    packet = json.loads(packet_bytes.decode("utf-8"))
    result = build_v7_bundle_from_review_packet(packet, args.symbol, args.ins_code)
    result["provenance"]["review_packet_file_sha256"] = packet_sha256
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "schema_version": result["schema_version"],
        "symbol": result["instrument"]["symbol"],
        "event_count": len(result["events"]),
        "evidence_count": len(result["evidence"]),
        "decision_count": len(result["decisions"]),
        "machine_extracted_claims_used": False,
        "adjustment_factor_approved": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
