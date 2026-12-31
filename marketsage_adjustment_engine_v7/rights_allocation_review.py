"""Evidence-backed rights allocation lifecycle; no adjustment-factor logic."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import re


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ReviewedRightsAllocationLifecycle:
    """Separately reviewed share counts across rights allocation stages.

    Counts are deliberately not reconciled arithmetically: allotment rules,
    rejected subscriptions, excess applications and registration timing can
    make simplistic equalities invalid. Every stage must have its own evidence.
    """

    event_id: str
    instrument_hash: str
    observation_id: str
    decision_id: str
    offered_rights_shares: Decimal
    subscribed_rights_shares: Decimal
    allotted_shares: Decimal
    unallocated_rights_shares: Decimal
    registered_shares: Decimal
    offered_evidence_ids: tuple[str, ...]
    subscribed_evidence_ids: tuple[str, ...]
    allotted_evidence_ids: tuple[str, ...]
    unallocated_evidence_ids: tuple[str, ...]
    registered_evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    registration_date: date | None = None
    policy_version: str = "v7.6"

    def __post_init__(self):
        for name in ("event_id", "observation_id", "decision_id", "policy_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.instrument_hash, str) or not _SHA256.fullmatch(self.instrument_hash):
            raise ValueError("instrument_hash must be a SHA-256 hex digest")

        for name in (
            "offered_rights_shares", "subscribed_rights_shares", "allotted_shares",
            "unallocated_rights_shares", "registered_shares",
        ):
            value = getattr(self, name)
            if (not isinstance(value, Decimal) or not value.is_finite()
                    or value < 0 or value != value.to_integral_value()):
                raise ValueError(f"{name} must be a non-negative integer Decimal")

        for name in (
            "offered_evidence_ids", "subscribed_evidence_ids", "allotted_evidence_ids",
            "unallocated_evidence_ids", "registered_evidence_ids",
        ):
            refs = tuple(getattr(self, name))
            if not refs or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
                raise ValueError(f"{name} must contain non-empty evidence IDs")
            if len(set(refs)) != len(refs):
                raise ValueError(f"{name} must contain unique evidence IDs")
            object.__setattr__(self, name, refs)

        hashes = tuple(self.evidence_hashes)
        if not hashes or any(not isinstance(item, str) or not _SHA256.fullmatch(item) for item in hashes):
            raise ValueError("evidence_hashes must contain SHA-256 hex digests")
        if len(set(hashes)) != len(hashes):
            raise ValueError("evidence_hashes must be unique")
        object.__setattr__(self, "evidence_hashes", hashes)

        if self.registration_date is not None and (
            not isinstance(self.registration_date, date)
            or isinstance(self.registration_date, datetime)
        ):
            raise ValueError("registration_date must be a date or None")
