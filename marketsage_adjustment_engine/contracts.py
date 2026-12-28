"""Strict, immutable domain contracts for the unified adjustment engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
import re


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _nonempty(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")


def _valid_sha256(value: str, field: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase 64-character SHA-256")


def _valid_instrument(value: object, field: str = "instrument") -> None:
    if not isinstance(value, InstrumentIdentity):
        raise TypeError(f"{field} must be InstrumentIdentity")


def _unique(values: tuple[str, ...], field: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{field} contains duplicate values")


def _valid_date(value: date, field: str) -> None:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{field} must be datetime.date")


def _valid_aware_datetime(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    if value.utcoffset() is None:
        raise ValueError(f"{field} must have a valid UTC offset")


class SourceKind(str, Enum):
    TSETMC_A0 = "TSETMC_A0"
    TSETMC_DAILY = "TSETMC_DAILY"
    TSETMC_PRICE_ADJUST = "TSETMC_PRICE_ADJUST"
    TSETMC_SHARE_CHANGE = "TSETMC_SHARE_CHANGE"
    CODAL = "CODAL"
    MANUAL = "MANUAL"


class EventDateKind(str, Enum):
    ANNOUNCEMENT = "ANNOUNCEMENT"
    MEETING = "MEETING"
    RECORD_DATE = "RECORD_DATE"
    EX_DATE = "EX_DATE"
    FIRST_AFFECTED_SESSION = "FIRST_AFFECTED_SESSION"
    RIGHTS_START = "RIGHTS_START"
    RIGHTS_END = "RIGHTS_END"
    REGISTRATION = "REGISTRATION"
    PAYMENT = "PAYMENT"
    TSETMC_D_EVEN = "TSETMC_D_EVEN"


class DecisionDimension(str, Enum):
    EVENT_CLASSIFICATION = "EVENT_CLASSIFICATION"
    SOURCE_LINK = "SOURCE_LINK"
    LEGAL_DATE_MAPPING = "LEGAL_DATE_MAPPING"
    EVIDENCE_QUALITY = "EVIDENCE_QUALITY"
    PRICE_FACTOR = "PRICE_FACTOR"
    VOLUME_FACTOR = "VOLUME_FACTOR"
    CASHFLOW = "CASHFLOW"


class DecisionOutcome(str, Enum):
    MANUALLY_VERIFIED = "MANUALLY_VERIFIED"
    REJECTED = "REJECTED"
    CONFLICT = "CONFLICT"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    QUARANTINED = "QUARANTINED"


class EventRelationshipType(str, Enum):
    SAME_EVENT = "SAME_EVENT"
    POSSIBLY_RELATED = "POSSIBLY_RELATED"
    NOT_SAME_EVENT = "NOT_SAME_EVENT"
    PRECEDES = "PRECEDES"
    SUPERSEDES = "SUPERSEDES"


class CashflowDirection(str, Enum):
    TO_INVESTOR = "TO_INVESTOR"
    FROM_INVESTOR = "FROM_INVESTOR"


@dataclass(frozen=True)
class InstrumentIdentity:
    symbol: str
    primary_inscode: str
    exchange: str = "TSETMC"

    def __post_init__(self) -> None:
        _nonempty(self.symbol, "symbol")
        _nonempty(self.primary_inscode, "primary_inscode")
        _nonempty(self.exchange, "exchange")


@dataclass(frozen=True)
class EvidenceReference:
    evidence_id: str
    source_kind: SourceKind
    locator: str
    sha256: str
    retrieved_at: datetime
    publisher: str

    def __post_init__(self) -> None:
        _nonempty(self.evidence_id, "evidence_id")
        _nonempty(self.locator, "locator")
        _nonempty(self.publisher, "publisher")
        if not isinstance(self.source_kind, SourceKind):
            raise TypeError("source_kind must be SourceKind")
        _valid_sha256(self.sha256, "sha256")
        _valid_aware_datetime(self.retrieved_at, "retrieved_at")


@dataclass(frozen=True)
class SourceObservation:
    observation_id: str
    source_kind: SourceKind
    instrument: InstrumentIdentity
    payload_sha256: str
    locator: str
    provider_date: date | None = None
    native_key: str | None = None
    native_id_usable: bool = False

    def __post_init__(self) -> None:
        _nonempty(self.observation_id, "observation_id")
        _nonempty(self.locator, "locator")
        if not isinstance(self.source_kind, SourceKind):
            raise TypeError("source_kind must be SourceKind")
        _valid_instrument(self.instrument)
        _valid_sha256(self.payload_sha256, "payload_sha256")
        if self.provider_date is not None:
            _valid_date(self.provider_date, "provider_date")
        if self.native_key is not None:
            _nonempty(self.native_key, "native_key")


@dataclass(frozen=True)
class TypedEventDate:
    value: date
    kind: EventDateKind
    evidence_ids: tuple[str, ...]
    notes: str = ""

    def __post_init__(self) -> None:
        _valid_date(self.value, "value")
        if not isinstance(self.kind, EventDateKind):
            raise TypeError("kind must be EventDateKind")
        if not self.evidence_ids:
            raise ValueError("Typed event dates require evidence")
        for item in self.evidence_ids:
            _nonempty(item, "evidence_id")
        _unique(self.evidence_ids, "evidence_ids")


@dataclass(frozen=True)
class EventRelationship:
    left_event_id: str
    right_event_id: str
    relationship: EventRelationshipType
    evidence_ids: tuple[str, ...]
    rationale: str

    def __post_init__(self) -> None:
        _nonempty(self.left_event_id, "left_event_id")
        _nonempty(self.right_event_id, "right_event_id")
        _nonempty(self.rationale, "rationale")
        if self.left_event_id == self.right_event_id:
            raise ValueError("An event cannot have a relationship with itself")
        if not isinstance(self.relationship, EventRelationshipType):
            raise TypeError("relationship must be EventRelationshipType")
        _unique(self.evidence_ids, "evidence_ids")


@dataclass(frozen=True)
class DecisionRecord:
    decision_id: str
    subject_id: str
    dimension: DecisionDimension
    outcome: DecisionOutcome
    actor: str
    rationale: str
    evidence_ids: tuple[str, ...]
    decided_at: datetime
    payload: tuple[tuple[str, Any], ...] = ()
    supersedes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field in ("decision_id", "subject_id", "actor", "rationale"):
            _nonempty(getattr(self, field), field)
        if not isinstance(self.dimension, DecisionDimension):
            raise TypeError("dimension must be DecisionDimension")
        if not isinstance(self.outcome, DecisionOutcome):
            raise TypeError("outcome must be DecisionOutcome")
        _valid_aware_datetime(self.decided_at, "decided_at")
        _unique(self.evidence_ids, "evidence_ids")
        _unique(self.supersedes, "supersedes")
        if self.decision_id in self.supersedes:
            raise ValueError("A decision cannot supersede itself")
        if self.outcome == DecisionOutcome.MANUALLY_VERIFIED and not self.evidence_ids:
            raise ValueError("MANUALLY_VERIFIED decisions require evidence")
        if not isinstance(self.payload, tuple):
            raise TypeError("payload must be a tuple of (key, value) pairs")

        keys = []
        for index, item in enumerate(self.payload):
            if not isinstance(item, tuple) or len(item) != 2:
                raise TypeError(
                    f"payload[{index}] must be a two-item tuple"
                )
            key, _value = item
            _nonempty(key, f"payload[{index}].key")
            keys.append(key)

        _unique(tuple(keys), "payload keys")


@dataclass(frozen=True)
class CorporateActionEvent:
    event_id: str
    instrument: InstrumentIdentity
    observation_ids: tuple[str, ...]
    dates: tuple[TypedEventDate, ...]
    event_type: str

    def __post_init__(self) -> None:
        _nonempty(self.event_id, "event_id")
        _nonempty(self.event_type, "event_type")
        _valid_instrument(self.instrument)
        if not self.observation_ids:
            raise ValueError("An event requires at least one source observation")
        _unique(self.observation_ids, "observation_ids")
        # Validate element types before accessing their attributes.
        if any(not isinstance(item, TypedEventDate) for item in self.dates):
            raise TypeError("dates must contain TypedEventDate objects")
        kinds = [item.kind for item in self.dates]
        if len(kinds) != len(set(kinds)):
            raise ValueError("An event cannot contain duplicate date kinds")
        # Provider dEven is deliberately not interchangeable with legal dates.

    def dates_of_kind(self, kind: EventDateKind) -> tuple[TypedEventDate, ...]:
        return tuple(item for item in self.dates if item.kind == kind)


@dataclass(frozen=True)
class ApprovedPriceFactor:
    event_id: str
    instrument: InstrumentIdentity
    factor: Decimal
    effective_date: date
    decision_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    convention: str = "MULTIPLY_HISTORICAL_PRICES"

    def __post_init__(self) -> None:
        _nonempty(self.event_id, "event_id")
        _valid_instrument(self.instrument)
        _valid_date(self.effective_date, "effective_date")
        if not isinstance(self.factor, Decimal) or not self.factor.is_finite() or self.factor <= 0:
            raise ValueError("Price factor must be a positive finite Decimal")
        if not self.decision_ids or not self.evidence_ids:
            raise ValueError("Approved factors require decisions and evidence")
        _unique(self.decision_ids, "decision_ids")
        _unique(self.evidence_ids, "evidence_ids")
        _unique(self.evidence_hashes, "evidence_hashes")
        if len(self.evidence_ids) != len(self.evidence_hashes):
            raise ValueError(
                "Each evidence_id must have exactly one corresponding evidence hash"
            )
        for index, digest in enumerate(self.evidence_hashes):
            _valid_sha256(digest, f"evidence_hashes[{index}]")
        _nonempty(self.convention, "convention")


@dataclass(frozen=True)
class ApprovedVolumeFactor:
    event_id: str
    instrument: InstrumentIdentity
    factor: Decimal
    effective_date: date
    decision_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    evidence_hashes: tuple[str, ...]
    convention: str = "MULTIPLY_HISTORICAL_VOLUME_TO_CURRENT_SHARE_BASIS"

    def __post_init__(self) -> None:
        _nonempty(self.event_id, "event_id")
        _valid_instrument(self.instrument)
        _valid_date(self.effective_date, "effective_date")
        if not isinstance(self.factor, Decimal) or not self.factor.is_finite() or self.factor <= 0:
            raise ValueError("Volume factor must be a positive finite Decimal")
        if not self.decision_ids or not self.evidence_ids:
            raise ValueError("Approved factors require decisions and evidence")
        _unique(self.decision_ids, "decision_ids")
        _unique(self.evidence_ids, "evidence_ids")
        _unique(self.evidence_hashes, "evidence_hashes")
        if len(self.evidence_ids) != len(self.evidence_hashes):
            raise ValueError(
                "Each evidence_id must have exactly one corresponding evidence hash"
            )
        for index, digest in enumerate(self.evidence_hashes):
            _valid_sha256(digest, f"evidence_hashes[{index}]")
        _nonempty(self.convention, "convention")


@dataclass(frozen=True)
class VerifiedCashflow:
    event_id: str
    amount: Decimal
    currency: str
    direction: CashflowDirection
    payment_date: date
    decision_id: str
    evidence_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _nonempty(self.event_id, "event_id")
        _nonempty(self.currency, "currency")
        _nonempty(self.decision_id, "decision_id")
        _valid_date(self.payment_date, "payment_date")
        if not isinstance(self.amount, Decimal) or not self.amount.is_finite() or self.amount < 0:
            raise ValueError("Cashflow amount must be a non-negative finite Decimal")
        if not isinstance(self.direction, CashflowDirection):
            raise TypeError("direction must be CashflowDirection")
        if not self.evidence_ids:
            raise ValueError("Verified cashflows require evidence")
        _unique(self.evidence_ids, "evidence_ids")
