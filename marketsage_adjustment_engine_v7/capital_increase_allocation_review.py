"""Evidence-backed paid/free/mixed allocation for a capital increase; no factor logic."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ReviewedCapitalIncreaseAllocation:
    """Reviewed share allocation split. Amounts are shares, not monetary funding."""

    event_id: str
    instrument_hash: str
    observation_id: str
    decision_id: str
    paid_shares: Decimal
    free_shares: Decimal
    total_new_shares: Decimal
    subscription_price_irr: Decimal | None
    entitlement_numerator: Decimal
    entitlement_denominator: Decimal
    paid_evidence_ids: tuple[str, ...]
    free_evidence_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    policy_version: str = "v7.8"

    def __post_init__(self):
        for name in ("event_id", "observation_id", "decision_id", "policy_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.instrument_hash, str) or not _SHA256.fullmatch(self.instrument_hash):
            raise ValueError("instrument_hash must be a SHA-256 hex digest")
        for name in ("paid_shares", "free_shares", "total_new_shares",
                     "entitlement_numerator", "entitlement_denominator"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be a finite non-negative Decimal")
        if self.total_new_shares <= 0 or self.paid_shares + self.free_shares != self.total_new_shares:
            raise ValueError("paid_shares + free_shares must equal positive total_new_shares")
        if self.entitlement_denominator <= 0 or self.entitlement_numerator <= 0:
            raise ValueError("entitlement ratio numerator and denominator must be positive")
        if self.subscription_price_irr is not None:
            if (not isinstance(self.subscription_price_irr, Decimal)
                    or not self.subscription_price_irr.is_finite()
                    or self.subscription_price_irr <= 0):
                raise ValueError("subscription_price_irr must be a finite positive Decimal or None")
        if self.paid_shares > 0 and self.subscription_price_irr is None:
            raise ValueError("paid allocation requires an evidenced subscription price")
        if self.paid_shares == 0 and self.subscription_price_irr is not None:
            raise ValueError("free-only allocation must not carry a subscription price")
        for name in ("paid_evidence_ids", "free_evidence_ids", "evidence_ids"):
            refs = tuple(getattr(self, name))
            if not refs or any(not isinstance(x, str) or not x.strip() for x in refs):
                raise ValueError(f"{name} requires non-empty evidence IDs")
            if len(set(refs)) != len(refs):
                raise ValueError(f"{name} must be unique")
            object.__setattr__(self, name, refs)
        hashes = tuple(self.evidence_hashes)
        if not hashes or any(not isinstance(x, str) or not _SHA256.fullmatch(x) for x in hashes):
            raise ValueError("evidence_hashes requires SHA-256 digests")
        if len(set(hashes)) != len(hashes):
            raise ValueError("evidence_hashes must be unique")
        object.__setattr__(self, "evidence_hashes", hashes)
