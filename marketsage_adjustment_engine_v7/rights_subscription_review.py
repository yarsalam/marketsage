"""Evidence-backed rights and subscription terms; no adjustment-factor logic."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

@dataclass(frozen=True, slots=True)
class ReviewedRightsSubscriptionMechanics:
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
        for name in ("event_id", "instrument_hash", "observation_id", "decision_id"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must be non-empty")
        values = (self.offered_rights_shares, self.entitlement_numerator,
                  self.entitlement_denominator, self.subscription_price_irr,
                  self.nominal_value_irr)
        if any(not value.is_finite() or value <= 0 for value in values):
            raise ValueError("rights subscription numeric terms must be finite and positive")
        if not (self.rights_start_date <= self.rights_end_date <= self.subscription_deadline):
            raise ValueError("rights subscription dates are not ordered")
        if not self.evidence_ids or not self.evidence_hashes:
            raise ValueError("rights subscription review requires evidence provenance")
