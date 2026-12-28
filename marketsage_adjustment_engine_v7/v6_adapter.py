"""Strict, fail-closed V6 decision-chain adapter for V7."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
import re

from marketsage_adjustment_engine_v6.decisions import (
    DecisionChainError,
    read_decision_chain,
)

from .contracts import DecisionDimension, DecisionOutcome, DecisionRecord


class V6AdapterError(ValueError):
    """V6 decision chain cannot be safely imported into V7."""


@dataclass(frozen=True)
class V6DecisionProvenance:
    decision_id: str
    schema_version: str
    created_at_utc: str
    previous_hash: str
    record_hash: str
    source_path: str
    chain_index: int


@dataclass(frozen=True)
class V6AdapterResult:
    records: tuple[DecisionRecord, ...]
    provenance: tuple[V6DecisionProvenance, ...]
    chain_head_hash: str
    source_path: str

    @property
    def record_count(self) -> int:
        return len(self.records)


_HEX64 = re.compile(r"^[0-9a-f]{64}$")

_REQUIRED_FIELDS = {
    "schema_version", "decision_id", "created_at_utc",
    "subject_key", "decision_type", "outcome", "actor",
    "rationale", "evidence_refs", "payload",
    "resolves_decision_ids", "previous_hash", "record_hash",
}


def _require_string(record: Mapping[str, Any], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise V6AdapterError(f"{key} must be a non-empty string")
    return value


def _require_string_list(
    record: Mapping[str, Any], key: str
) -> tuple[str, ...]:
    value = record.get(key)
    if not isinstance(value, list):
        raise V6AdapterError(f"{key} must be a list")

    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise V6AdapterError(f"{key} contains an invalid string")

    if len(value) != len(set(value)):
        raise V6AdapterError(f"{key} contains duplicate values")

    return tuple(value)


def _validate_record(record: Mapping[str, Any], index: int) -> None:
    missing = _REQUIRED_FIELDS - set(record)
    if missing:
        raise V6AdapterError(
            f"Record #{index} missing fields: {sorted(missing)}"
        )

    if record["schema_version"] != "1.0":
        raise V6AdapterError(
            f"Unsupported schema_version at record #{index}"
        )

    for key in (
        "decision_id", "subject_key", "decision_type",
        "outcome", "actor", "rationale",
    ):
        _require_string(record, key)

    timestamp = _require_string(record, "created_at_utc")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise V6AdapterError(
            f"Invalid created_at_utc at record #{index}"
        ) from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise V6AdapterError(
            f"created_at_utc lacks timezone at record #{index}"
        )

    try:
        DecisionDimension(record["decision_type"])
        outcome = DecisionOutcome(record["outcome"])
    except ValueError as exc:
        raise V6AdapterError(
            f"Unsupported decision type/outcome at record #{index}"
        ) from exc

    evidence = _require_string_list(record, "evidence_refs")
    _require_string_list(record, "resolves_decision_ids")

    if outcome == DecisionOutcome.MANUALLY_VERIFIED and not evidence:
        raise V6AdapterError(
            f"MANUALLY_VERIFIED record #{index} has no evidence"
        )

    if not isinstance(record["payload"], Mapping):
        raise V6AdapterError(f"Invalid payload at record #{index}")

    for key in ("previous_hash", "record_hash"):
        value = record[key]
        if not isinstance(value, str) or not _HEX64.fullmatch(value):
            raise V6AdapterError(f"Invalid {key} at record #{index}")


def adapt_v6_decision_chain(path: str | Path) -> V6AdapterResult:
    """Import a verified V6 chain. Does not resolve evidence or approve events."""
    source = Path(path)

    if not source.is_file():
        raise V6AdapterError(f"Decision chain not found: {source}")

    try:
        raw_records = read_decision_chain(source)
    except DecisionChainError:
        raise
    except Exception as exc:
        raise V6AdapterError("Unable to read V6 decision chain") from exc

    if not raw_records:
        raise V6AdapterError("Refusing to import an empty decision chain")

    seen_ids: set[str] = set()
    subjects: dict[str, tuple[str, str]] = {}
    converted: list[DecisionRecord] = []
    provenance: list[V6DecisionProvenance] = []

    for index, raw in enumerate(raw_records):
        if not isinstance(raw, Mapping):
            raise V6AdapterError(f"Record #{index} is not a mapping")

        _validate_record(raw, index)

        decision_id = raw["decision_id"]
        if decision_id in seen_ids:
            raise V6AdapterError(f"Duplicate decision_id: {decision_id}")

        dimension = DecisionDimension(raw["decision_type"])
        outcome = DecisionOutcome(raw["outcome"])
        subject_id = raw["subject_key"]
        evidence_ids = tuple(raw["evidence_refs"])
        supersedes = tuple(raw["resolves_decision_ids"])

        for target_id in supersedes:
            target = subjects.get(target_id)
            if target is None:
                raise V6AdapterError(
                    f"Unknown or forward supersession target: {target_id}"
                )
            if target != (subject_id, dimension.value):
                raise V6AdapterError(
                    f"Cross-subject/dimension supersession: {target_id}"
                )

        converted.append(
            DecisionRecord(
                decision_id=decision_id,
                subject_id=subject_id,
                dimension=dimension,
                outcome=outcome,
                actor=raw["actor"],
                rationale=raw["rationale"],
                evidence_ids=evidence_ids,
                payload=dict(raw["payload"]),
                supersedes=supersedes,
            )
        )

        provenance.append(
            V6DecisionProvenance(
                decision_id=decision_id,
                schema_version=raw["schema_version"],
                created_at_utc=raw["created_at_utc"],
                previous_hash=raw["previous_hash"],
                record_hash=raw["record_hash"],
                source_path=str(source.resolve()),
                chain_index=index,
            )
        )

        seen_ids.add(decision_id)
        subjects[decision_id] = (subject_id, dimension.value)

    return V6AdapterResult(
        records=tuple(converted),
        provenance=tuple(provenance),
        chain_head_hash=raw_records[-1]["record_hash"],
        source_path=str(source.resolve()),
    )
