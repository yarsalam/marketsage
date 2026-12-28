"""Immutable decision registry and factor-approval gate."""

from __future__ import annotations

from types import MappingProxyType
from typing import Iterable, Mapping

from .contracts import (
    DecisionDimension,
    DecisionOutcome,
    DecisionRecord,
)
from .evidence import (
    EvidenceNotFoundError,
    EvidenceRegistry,
)


class DecisionError(Exception):
    """Base exception for decision validation failures."""


class DuplicateDecisionError(DecisionError):
    pass


class InvalidSupersessionError(DecisionError):
    pass


class DecisionEvidenceError(DecisionError):
    pass


class FactorApprovalError(DecisionError):
    pass


_FACTOR_BASE_DIMENSIONS = (
    DecisionDimension.EVENT_CLASSIFICATION,
    DecisionDimension.SOURCE_LINK,
    DecisionDimension.LEGAL_DATE_MAPPING,
    DecisionDimension.EVIDENCE_QUALITY,
)


class DecisionRegistry:
    """Immutable, append-only decision history.

    append() returns a new registry. Existing records are never modified.
    Durable persistence and hash chaining belong to the audit layer.
    """

    __slots__ = ("_records", "_by_id", "_evidence", "_sealed")

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("DecisionRegistry is immutable")
        object.__setattr__(self, name, value)

    def __init__(
        self,
        evidence_registry: EvidenceRegistry,
        records: Iterable[DecisionRecord] = (),
    ) -> None:
        if not isinstance(evidence_registry, EvidenceRegistry):
            raise TypeError("evidence_registry must be EvidenceRegistry")

        ordered = []
        by_id = {}
        superseded_by = {}

        for record in records:
            if not isinstance(record, DecisionRecord):
                raise TypeError("records must contain DecisionRecord objects")

            if record.decision_id in by_id:
                raise DuplicateDecisionError(
                    f"Duplicate decision_id: {record.decision_id}"
                )

            self._validate_evidence(record, evidence_registry)

            for target_id in record.supersedes:
                target = by_id.get(target_id)
                if target is None:
                    raise InvalidSupersessionError(
                        f"Superseded decision must already exist: {target_id}"
                    )
                if target.subject_id != record.subject_id:
                    raise InvalidSupersessionError(
                        "A decision cannot supersede a different subject"
                    )
                if target.dimension != record.dimension:
                    raise InvalidSupersessionError(
                        "A decision cannot supersede a different dimension"
                    )
                if target_id in superseded_by:
                    raise InvalidSupersessionError(
                        f"Decision already superseded: {target_id}"
                    )
                superseded_by[target_id] = record.decision_id

            ordered.append(record)
            by_id[record.decision_id] = record

        self._records = tuple(ordered)
        self._by_id: Mapping[str, DecisionRecord] = MappingProxyType(by_id)
        self._evidence = evidence_registry
        self._sealed = True

    @staticmethod
    def _validate_evidence(
        record: DecisionRecord,
        evidence_registry: EvidenceRegistry,
    ) -> None:
        for evidence_id in record.evidence_ids:
            try:
                evidence_registry.get(evidence_id)
            except EvidenceNotFoundError as exc:
                raise DecisionEvidenceError(
                    f"Decision {record.decision_id} references unknown "
                    f"evidence: {evidence_id}"
                ) from exc

        if (
            record.outcome == DecisionOutcome.MANUALLY_VERIFIED
            and not record.evidence_ids
        ):
            raise DecisionEvidenceError(
                "MANUALLY_VERIFIED decisions require registered evidence"
            )

    def __len__(self) -> int:
        return len(self._records)

    def __contains__(self, decision_id: str) -> bool:
        return decision_id in self._by_id

    def get(self, decision_id: str) -> DecisionRecord:
        try:
            return self._by_id[decision_id]
        except KeyError as exc:
            raise DecisionError(
                f"Unknown decision_id: {decision_id}"
            ) from exc

    def all(self) -> tuple[DecisionRecord, ...]:
        return self._records

    def append(self, record: DecisionRecord) -> "DecisionRegistry":
        if not isinstance(record, DecisionRecord):
            raise TypeError("record must be a DecisionRecord")
        if record.decision_id in self._by_id:
            raise DuplicateDecisionError(
                f"Duplicate decision_id: {record.decision_id}"
            )
        return DecisionRegistry(
            self._evidence,
            (*self._records, record),
        )

    def active_for_subject(
        self,
        subject_id: str,
    ) -> tuple[DecisionRecord, ...]:
        superseded = {
            target
            for record in self._records
            for target in record.supersedes
        }
        return tuple(
            record
            for record in self._records
            if record.subject_id == subject_id
            and record.decision_id not in superseded
        )

    def require_factor_approval(
        self,
        subject_id: str,
        factor_dimension: DecisionDimension,
    ) -> tuple[DecisionRecord, ...]:
        if factor_dimension not in (
            DecisionDimension.PRICE_FACTOR,
            DecisionDimension.VOLUME_FACTOR,
        ):
            raise ValueError(
                "factor_dimension must be PRICE_FACTOR or VOLUME_FACTOR"
            )

        required = (*_FACTOR_BASE_DIMENSIONS, factor_dimension)
        active = self.active_for_subject(subject_id)
        selected = []

        for dimension in required:
            matches = tuple(
                record for record in active
                if record.dimension == dimension
            )

            if len(matches) != 1:
                raise FactorApprovalError(
                    f"{subject_id}: expected exactly one active decision "
                    f"for {dimension.value}; found {len(matches)}"
                )

            record = matches[0]
            if record.outcome != DecisionOutcome.MANUALLY_VERIFIED:
                raise FactorApprovalError(
                    f"{subject_id}: {dimension.value} is not MANUALLY_VERIFIED"
                )

            selected.append(record)

        return tuple(selected)

    def verify_evidence_files(
        self,
        paths: Mapping[str, str],
    ) -> None:
        """Verify actual local bytes for every referenced evidence item."""
        if not isinstance(paths, Mapping):
            raise TypeError("paths must map evidence IDs to local file paths")

        used = {
            evidence_id
            for record in self._records
            for evidence_id in record.evidence_ids
        }

        for evidence_id in sorted(used):
            if evidence_id not in paths:
                raise DecisionEvidenceError(
                    f"Missing local verification path for {evidence_id}"
                )
            self._evidence.verify_local_file(evidence_id, paths[evidence_id])
