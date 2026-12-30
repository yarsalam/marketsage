"""Evidence-backed review of the separately traded rights instrument."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import re

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ReviewedRightsTradingMechanics:
    """Research-only mapping of a rights instrument and its trading window."""

    event_id: str
    instrument_hash: str
    observation_id: str
    decision_id: str
    rights_instrument_symbol: str
    rights_instrument_ins_code: str
    trading_start_date: date
    trading_end_date: date
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    policy_version: str = "v7.7"

    def __post_init__(self):
        for name in ("event_id", "observation_id", "decision_id", "rights_instrument_symbol", "rights_instrument_ins_code", "policy_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.instrument_hash, str) or not _SHA256.fullmatch(self.instrument_hash):
            raise ValueError("instrument_hash must be a SHA-256 hex digest")
        for name in ("trading_start_date", "trading_end_date"):
            value = getattr(self, name)
            if not isinstance(value, date) or isinstance(value, datetime):
                raise ValueError(f"{name} must be a date")
        if self.trading_start_date > self.trading_end_date:
            raise ValueError("rights trading dates are not ordered")
        ids, hashes = tuple(self.evidence_ids), tuple(self.evidence_hashes)
        if not ids or any(not isinstance(x, str) or not x.strip() for x in ids) or len(set(ids)) != len(ids):
            raise ValueError("evidence_ids must contain unique non-empty values")
        if not hashes or any(not isinstance(x, str) or not _SHA256.fullmatch(x) for x in hashes) or len(set(hashes)) != len(hashes):
            raise ValueError("evidence_hashes must contain unique SHA-256 digests")
        object.__setattr__(self, "evidence_ids", ids)
        object.__setattr__(self, "evidence_hashes", hashes)
