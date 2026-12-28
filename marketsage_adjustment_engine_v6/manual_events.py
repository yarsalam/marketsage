from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .canonical import canonical_json, sha256_value
from .decisions import DecisionChainError, GENESIS

ALLOWED_EVENT_TYPES = {
    "CASH_DIVIDEND",
    "CAPITAL_INCREASE",
    "RIGHTS_ACTION",
    "STOCK_SPLIT",
    "REVERSE_SPLIT",
    "MERGER",
    "SYMBOL_CHANGE",
    "SPIN_OFF_OR_DISTRIBUTION",
    "DELISTING_OR_CANCELLATION",
    "OTHER",
    "UNKNOWN",
}
ALLOWED_CALENDARS = {"GREGORIAN", "JALALI", "EXCHANGE_DEFINED", "UNKNOWN"}


def _record_hash(record: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in record.items() if key != "record_hash"}
    return sha256_value(payload)


def read_manual_event_chain(path: Path) -> list[dict[str, Any]]:
    path = Path(path)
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
                raise DecisionChainError(f"Invalid manual-event JSON at line {line_number}") from exc
            if not isinstance(record, dict):
                raise DecisionChainError(f"Manual event at line {line_number} is not an object")
            if record.get("previous_hash") != previous:
                raise DecisionChainError(f"Broken manual-event previous_hash at line {line_number}")
            expected = _record_hash(record)
            if record.get("record_hash") != expected:
                raise DecisionChainError(f"Invalid manual-event record_hash at line {line_number}")
            previous = expected
            records.append(record)
    return records


def append_manual_event(
    path: Path,
    *,
    symbol: str,
    ins_code: str,
    event_type: str,
    actor: str,
    rationale: str,
    evidence_refs: list[str],
    dates: list[Mapping[str, Any]],
    facts: Mapping[str, Any],
) -> dict[str, Any]:
    symbol = str(symbol).strip()
    ins_code = str(ins_code).strip()
    event_type = str(event_type).strip().upper()
    actor = str(actor).strip()
    rationale = str(rationale).strip()
    evidence_refs = [str(item).strip() for item in evidence_refs if str(item).strip()]
    if not all([symbol, ins_code, actor, rationale]):
        raise ValueError("symbol, ins_code, actor and rationale are required")
    if event_type not in ALLOWED_EVENT_TYPES:
        raise ValueError(f"Unsupported event_type: {event_type}")
    if not evidence_refs:
        raise ValueError("Manual event registration requires at least one evidence_ref")
    if not isinstance(dates, list) or not dates:
        raise ValueError("dates must be a non-empty array of typed date objects")
    if not isinstance(facts, Mapping):
        raise ValueError("facts must be a JSON object")

    normalized_dates: list[dict[str, Any]] = []
    for index, item in enumerate(dates):
        if not isinstance(item, Mapping):
            raise ValueError(f"dates[{index}] must be an object")
        date_type = str(item.get("date_type", "")).strip().upper()
        calendar = str(item.get("calendar", "")).strip().upper()
        date_value = str(item.get("date_value", "")).strip()
        if not date_type or not date_value:
            raise ValueError(f"dates[{index}] requires date_type and date_value")
        if calendar not in ALLOWED_CALENDARS:
            raise ValueError(f"dates[{index}].calendar must be one of {sorted(ALLOWED_CALENDARS)}")
        normalized_dates.append({
            "date_type": date_type,
            "calendar": calendar,
            "date_value": date_value,
            "evidence_ref": str(item.get("evidence_ref", "")).strip() or None,
            "notes": str(item.get("notes", "")).strip() or None,
        })

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_handle = None
    try:
        try:
            import fcntl  # type: ignore
            lock_handle = path.open("a+", encoding="utf-8")
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            records = read_manual_event_chain(path)
            previous = records[-1]["record_hash"] if records else GENESIS
            record: dict[str, Any] = {
                "schema_version": "1.0",
                "manual_event_id": str(uuid.uuid4()),
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "symbol": symbol,
                "ins_code": ins_code,
                "event_type_claimed": event_type,
                "actor": actor,
                "rationale": rationale,
                "evidence_refs": evidence_refs,
                "dates": normalized_dates,
                "facts": dict(facts),
                "previous_hash": previous,
            }
            record["record_hash"] = _record_hash(record)
            lock_handle.seek(0, os.SEEK_END)
            lock_handle.write(canonical_json(record) + "\n")
            lock_handle.flush()
            os.fsync(lock_handle.fileno())
            return record
        except ImportError:
            records = read_manual_event_chain(path)
            previous = records[-1]["record_hash"] if records else GENESIS
            record = {
                "schema_version": "1.0",
                "manual_event_id": str(uuid.uuid4()),
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "symbol": symbol,
                "ins_code": ins_code,
                "event_type_claimed": event_type,
                "actor": actor,
                "rationale": rationale,
                "evidence_refs": evidence_refs,
                "dates": normalized_dates,
                "facts": dict(facts),
                "previous_hash": previous,
            }
            record["record_hash"] = _record_hash(record)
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
