from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .canonical import canonical_json, sha256_value

GENESIS = "0" * 64
ALLOWED_TYPES = {
    "EVENT_CLASSIFICATION",
    "SOURCE_LINK",
    "LEGAL_DATE_MAPPING",
    "PRICE_FACTOR",
    "VOLUME_FACTOR",
    "CASHFLOW",
    "EVIDENCE_QUALITY",
}
ALLOWED_OUTCOMES = {
    "MANUALLY_VERIFIED",
    "REJECTED",
    "CONFLICT",
    "INSUFFICIENT_EVIDENCE",
    "QUARANTINED",
}


class DecisionChainError(ValueError):
    pass


def _hash_record(record: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in record.items() if key != "record_hash"}
    return sha256_value(payload)


def read_decision_chain(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    previous = GENESIS
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DecisionChainError(f"Invalid JSON at line {line_number}") from exc
            if not isinstance(record, dict):
                raise DecisionChainError(f"Decision at line {line_number} is not an object")
            if record.get("previous_hash") != previous:
                raise DecisionChainError(f"Broken previous_hash at line {line_number}")
            expected = _hash_record(record)
            if record.get("record_hash") != expected:
                raise DecisionChainError(f"Invalid record_hash at line {line_number}")
            previous = expected
            records.append(record)
    return records


def append_decision(
    path: Path,
    *,
    subject_key: str,
    decision_type: str,
    outcome: str,
    actor: str,
    rationale: str,
    evidence_refs: list[str],
    payload: Mapping[str, Any] | None = None,
    resolves_decision_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Append one human decision to a hash-chained JSONL audit log.

    Single-writer semantics are enforced using an OS file lock where available.
    The log is append-only; corrections must be new records, never edits.
    """
    subject_key = str(subject_key).strip()
    actor = str(actor).strip()
    rationale = str(rationale).strip()
    evidence_refs = [str(item).strip() for item in evidence_refs if str(item).strip()]
    decision_type = str(decision_type).strip().upper()
    outcome = str(outcome).strip().upper()
    if not subject_key or not actor or not rationale:
        raise ValueError("subject_key, actor and rationale are required")
    if decision_type not in ALLOWED_TYPES:
        raise ValueError(f"Unsupported decision_type: {decision_type}")
    if outcome not in ALLOWED_OUTCOMES:
        raise ValueError(f"Unsupported outcome: {outcome}")
    if outcome == "MANUALLY_VERIFIED" and not evidence_refs:
        raise ValueError("MANUALLY_VERIFIED requires at least one evidence_ref")
    if payload is not None and not isinstance(payload, Mapping):
        raise ValueError("payload must be a JSON object")

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    resolves_decision_ids = [str(item).strip() for item in (resolves_decision_ids or []) if str(item).strip()]
    # Linux is the target environment; fallback still validates the chain.
    lock_handle = None
    try:
        try:
            import fcntl  # type: ignore
            lock_handle = path.open("a+", encoding="utf-8")
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            records = read_decision_chain(path)
            known = {row["decision_id"]: row for row in records}
            for decision_id in resolves_decision_ids:
                if (
                    decision_id not in known
                    or known[decision_id].get("subject_key") != subject_key
                    or known[decision_id].get("decision_type") != decision_type
                ):
                    raise ValueError(f"Cannot resolve unknown or different-subject/type decision: {decision_id}")
            previous = records[-1]["record_hash"] if records else GENESIS
            record: dict[str, Any] = {
                "schema_version": "1.0",
                "decision_id": str(uuid.uuid4()),
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "subject_key": subject_key,
                "decision_type": decision_type,
                "outcome": outcome,
                "actor": actor,
                "rationale": rationale,
                "evidence_refs": evidence_refs,
                "payload": dict(payload or {}),
                "resolves_decision_ids": resolves_decision_ids,
                "previous_hash": previous,
            }
            record["record_hash"] = _hash_record(record)
            lock_handle.seek(0, os.SEEK_END)
            lock_handle.write(canonical_json(record) + "\n")
            lock_handle.flush()
            os.fsync(lock_handle.fileno())
            return record
        except ImportError:
            records = read_decision_chain(path)
            known = {row["decision_id"]: row for row in records}
            for decision_id in resolves_decision_ids:
                if (
                    decision_id not in known
                    or known[decision_id].get("subject_key") != subject_key
                    or known[decision_id].get("decision_type") != decision_type
                ):
                    raise ValueError(f"Cannot resolve unknown or different-subject/type decision: {decision_id}")
            previous = records[-1]["record_hash"] if records else GENESIS
            record = {
                "schema_version": "1.0",
                "decision_id": str(uuid.uuid4()),
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "subject_key": subject_key,
                "decision_type": decision_type,
                "outcome": outcome,
                "actor": actor,
                "rationale": rationale,
                "evidence_refs": evidence_refs,
                "payload": dict(payload or {}),
                "resolves_decision_ids": resolves_decision_ids,
                "previous_hash": previous,
            }
            record["record_hash"] = _hash_record(record)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(canonical_json(record) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            return record
    finally:
        if lock_handle is not None:
            try:
                import fcntl  # type: ignore
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            finally:
                lock_handle.close()


def resolve_subject_status(
    subject_key: str,
    decisions: list[dict[str, Any]],
    decision_type: str | None = None,
) -> tuple[str, list[str]]:
    relevant = [row for row in decisions if row.get("subject_key") == subject_key]
    if decision_type is not None:
        relevant = [row for row in relevant if row.get("decision_type") == decision_type]
    if not relevant:
        return "REVIEW_REQUIRED", []
    superseded = {
        decision_id
        for row in relevant
        for decision_id in row.get("resolves_decision_ids", [])
    }
    active_approvals = [
        row for row in relevant
        if row.get("outcome") == "MANUALLY_VERIFIED" and row.get("decision_id") not in superseded
    ]
    approval_payloads = {canonical_json(row.get("payload", {})) for row in active_approvals}
    if len(approval_payloads) > 1:
        return "CONFLICT", [row["decision_id"] for row in active_approvals]
    latest = relevant[-1]
    outcome = latest["outcome"]
    mapping = {
        "MANUALLY_VERIFIED": "MANUALLY_VERIFIED",
        "REJECTED": "REJECTED",
        "CONFLICT": "CONFLICT",
        "INSUFFICIENT_EVIDENCE": "INSUFFICIENT_EVIDENCE",
        "QUARANTINED": "QUARANTINED",
    }
    return mapping[outcome], [latest["decision_id"]]
