"""Evidence-backed rights and subscription terms; no adjustment-factor logic."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import re


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ReviewedRightsSubscriptionMechanics:
    """Immutable, research-only record of reviewed rights subscription terms.

    This contract intentionally contains no theoretical ex-rights price or
    adjustment factor. Such values require a separately validated methodology.
    """

    event_id: str
    instrument_hash: str
    observation_id: str
    decision_id: str
    offered_rights_shares: Decimal
    entitlement_numerator: Decimal
    entitlement_denominator: Decimal
    subscription_price_irr: Decimal
    nominal_value_irr: Decimal
    rights_start_date: date
    rights_end_date: date
    subscription_deadline: date
    registration_date: date | None
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    policy_version: str = "v7.4"

    def __post_init__(self):
        for name in ("event_id", "observation_id", "decision_id", "policy_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")

        if not isinstance(self.instrument_hash, str) or not _SHA256.fullmatch(self.instrument_hash):
            raise ValueError("instrument_hash must be a SHA-256 hex digest")

        numeric_fields = (
            "offered_rights_shares",
            "entitlement_numerator",
            "entitlement_denominator",
            "subscription_price_irr",
            "nominal_value_irr",
        )
        for name in numeric_fields:
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a finite positive Decimal")

        for name in ("rights_start_date", "rights_end_date", "subscription_deadline"):
            value = getattr(self, name)
            if not isinstance(value, date) or isinstance(value, datetime):
                raise ValueError(f"{name} must be a date")
        if not (
            self.rights_start_date
            <= self.rights_end_date
            <= self.subscription_deadline
        ):
            raise ValueError("rights subscription dates are not ordered")

        if self.registration_date is not None:
            if not isinstance(self.registration_date, date) or isinstance(
                self.registration_date, datetime
            ):
                raise ValueError("registration_date must be a date or None")
            if self.registration_date < self.subscription_deadline:
                raise ValueError("registration_date cannot precede subscription_deadline")

        evidence_ids = tuple(self.evidence_ids)
        evidence_hashes = tuple(self.evidence_hashes)
        if not evidence_ids or any(
            not isinstance(item, str) or not item.strip() for item in evidence_ids
        ):
            raise ValueError("rights subscription review requires non-empty evidence IDs")
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("rights subscription evidence IDs must be unique")
        if not evidence_hashes or any(
            not isinstance(item, str) or not _SHA256.fullmatch(item) for item in evidence_hashes
        ):
            raise ValueError("rights subscription review requires SHA-256 evidence hashes")
        if len(set(evidence_hashes)) != len(evidence_hashes):
            raise ValueError("rights subscription evidence hashes must be unique")
        object.__setattr__(self, "evidence_ids", evidence_ids)
        object.__setattr__(self, "evidence_hashes", evidence_hashes)
