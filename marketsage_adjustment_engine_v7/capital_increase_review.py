"""Evidence-backed review of capital-increase funding mechanics.

This module describes the documented composition of a capital increase. It
does not infer legal classification from price ratios and does not calculate
adjustment factors.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class CapitalIncreaseSource(str, Enum):
    CASH_CONTRIBUTION = "CASH_CONTRIBUTION"
    RECEIVABLES = "RECEIVABLES"
    RETAINED_EARNINGS = "RETAINED_EARNINGS"
    RESERVES = "RESERVES"
    REVALUATION_SURPLUS = "REVALUATION_SURPLUS"
    SHARE_PREMIUM = "SHARE_PREMIUM"
    OTHER = "OTHER"


@dataclass(frozen=True, slots=True)
class ReviewedCapitalIncreaseMechanics:
    event_id: str
    instrument_hash: str
    observation_id: str
    decision_id: str
    currency: str
    total_increase_amount: Decimal
    components: tuple[tuple[CapitalIncreaseSource, Decimal, tuple[str, ...]], ...]
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    policy_version: str = "v7.3"

    def __post_init__(self):
        if not self.event_id.strip() or not self.observation_id.strip() or not self.decision_id.strip():
            raise ValueError("capital-increase review identifiers must be non-empty")
        if self.currency != "IRR":
            raise ValueError("capital-increase review supports IRR amounts only")
        if not self.total_increase_amount.is_finite() or self.total_increase_amount <= 0:
            raise ValueError("total_increase_amount must be finite and positive")
        if not self.components:
            raise ValueError("capital-increase review requires at least one component")
        sources = [item[0] for item in self.components]
        if len(set(sources)) != len(sources):
            raise ValueError("capital-increase component sources must be unique")
        if any(not amount.is_finite() or amount <= 0 for _, amount, _ in self.components):
            raise ValueError("capital-increase component amounts must be finite and positive")
        if sum((amount for _, amount, _ in self.components), Decimal("0")) != self.total_increase_amount:
            raise ValueError("capital-increase components must reconcile to total increase")
        if any(not refs for _, _, refs in self.components):
            raise ValueError("every capital-increase component requires evidence")
        if not self.evidence_ids or not self.evidence_hashes:
            raise ValueError("capital-increase review requires evidence provenance")

    @property
    def mechanism(self) -> str:
        if len(self.components) > 1:
            return "MIXED"
        return self.components[0][0].value
