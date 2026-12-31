"""Immutable contracts for the MarketSage corporate-action evidence pipeline."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
import hashlib, json, math, re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Tuple

_SHA = re.compile(r"^[0-9a-f]{64}$")

def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()

def _hash(value: str, name: str = "sha256") -> str:
    value = _text(value, name).lower()
    if not _SHA.fullmatch(value):
        raise ValueError(f"{name} must be a 64-character SHA-256 hex digest")
    return value

def _decimal(value: Any, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{name} must be a finite decimal") from None
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result

def _freeze(value: Any) -> Any:
    """Recursively freeze JSON-like decision payloads to prevent post-review mutation."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, set):
        return frozenset(_freeze(v) for v in value)
    return value

def _jsonable(value: Any) -> Any:
    """Convert supported values into deterministic, strict JSON-compatible data."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("Non-finite float is not valid canonical JSON")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise TypeError("Non-finite Decimal is not valid canonical JSON")
        return format(value, "f")
    if isinstance(value, Enum):
        return _jsonable(value.value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        items = [_jsonable(v) for v in value]
        return sorted(items, key=lambda item: json.dumps(
            item, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ))
    if hasattr(value, "to_dict"):
        return _jsonable(value.to_dict())
    raise TypeError(f"Unsupported canonical JSON value: {type(value).__name__}")

def canonical_json(value: Any) -> str:
    return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()

class SourceKind(str, Enum):
    A0="A0"; PA="PA"; SC="SC"; LEDGER="LEDGER"; CODAL="CODAL"
    ISSUER_NOTICE="ISSUER_NOTICE"; PRESS_ARCHIVE="PRESS_ARCHIVE"; MANUAL="MANUAL"

class EventDateKind(str, Enum):
    PUBLICATION_DATE="PUBLICATION_DATE"; MEETING_DATE="MEETING_DATE"
    RECORD_DATE="RECORD_DATE"; EX_DATE="EX_DATE"; FIRST_AFFECTED_SESSION="FIRST_AFFECTED_SESSION"
    RIGHTS_START_DATE="RIGHTS_START_DATE"; RIGHTS_END_DATE="RIGHTS_END_DATE"
    RIGHTS_TRADING_START_DATE="RIGHTS_TRADING_START_DATE"; RIGHTS_TRADING_END_DATE="RIGHTS_TRADING_END_DATE"
    SUBSCRIPTION_DEADLINE="SUBSCRIPTION_DEADLINE"; REGISTRATION_DATE="REGISTRATION_DATE"
    PAYMENT_DATE="PAYMENT_DATE"; PROVIDER_D_EVEN="PROVIDER_D_EVEN"

class DecisionDimension(str, Enum):
    EVENT_CLASSIFICATION="EVENT_CLASSIFICATION"; SOURCE_LINK="SOURCE_LINK"
    LEGAL_DATE_MAPPING="LEGAL_DATE_MAPPING"; PRICE_FACTOR="PRICE_FACTOR"
    VOLUME_FACTOR="VOLUME_FACTOR"; CASHFLOW="CASHFLOW"; EVIDENCE_QUALITY="EVIDENCE_QUALITY"
    CAPITAL_INCREASE_MECHANICS="CAPITAL_INCREASE_MECHANICS"; RIGHTS_SUBSCRIPTION_MECHANICS="RIGHTS_SUBSCRIPTION_MECHANICS"; RIGHTS_ALLOCATION_LIFECYCLE="RIGHTS_ALLOCATION_LIFECYCLE"; RIGHTS_TRADING_MECHANICS="RIGHTS_TRADING_MECHANICS"; CAPITAL_INCREASE_ALLOCATION="CAPITAL_INCREASE_ALLOCATION"

class DecisionOutcome(str, Enum):
    MANUALLY_VERIFIED="MANUALLY_VERIFIED"; REJECTED="REJECTED"; CONFLICT="CONFLICT"
    INSUFFICIENT_EVIDENCE="INSUFFICIENT_EVIDENCE"; QUARANTINED="QUARANTINED"

class EventRelationshipType(str, Enum):
    SAME_EVENT="SAME_EVENT"; COMPONENT_OF="COMPONENT_OF"; AMENDS="AMENDS"
    SUPERSEDES="SUPERSEDES"; REVERSES_OR_WITHDRAWS="REVERSES_OR_WITHDRAWS"
    ROUND_TRIP_OR_TEMPORARY="ROUND_TRIP_OR_TEMPORARY"; INDEPENDENT_EVENT="INDEPENDENT_EVENT"
    UNRELATED="UNRELATED"; UNRESOLVED="UNRESOLVED"

@dataclass(frozen=True, slots=True)
class InstrumentIdentity:
    symbol: str
    ins_code: str
    exchange: str = "TSE"
    currency: str = "IRR"
    def __post_init__(self):
        for n in ("symbol","exchange","currency"):
            object.__setattr__(self,n,_text(getattr(self,n),n))
        object.__setattr__(self,"ins_code",_text(str(self.ins_code),"ins_code"))
    @property
    def identity_hash(self):
        return canonical_hash({"symbol":self.symbol,"ins_code":self.ins_code,"exchange":self.exchange,"currency":self.currency})

@dataclass(frozen=True, slots=True)
class EvidenceReference:
    evidence_id: str
    source_kind: SourceKind
    locator: str
    sha256: str
    retrieved_at: datetime
    publisher: str = ""
    def __post_init__(self):
        object.__setattr__(self,"evidence_id",_text(self.evidence_id,"evidence_id"))
        object.__setattr__(self,"locator",_text(self.locator,"locator"))
        object.__setattr__(self,"sha256",_hash(self.sha256))
        if not isinstance(self.source_kind,SourceKind): object.__setattr__(self,"source_kind",SourceKind(self.source_kind))
        if not isinstance(self.retrieved_at,datetime) or self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
            raise ValueError("retrieved_at must be timezone-aware with a valid UTC offset")
        object.__setattr__(self,"publisher",self.publisher.strip())

@dataclass(frozen=True, slots=True)
class SourceObservation:
    observation_id: str
    source_kind: SourceKind
    instrument: InstrumentIdentity
    provider_date: date | None
    payload_sha256: str
    source_locator: str
    native_key: str = ""
    native_id_usable: bool = True
    def __post_init__(self):
        object.__setattr__(self,"observation_id",_text(self.observation_id,"observation_id"))
        object.__setattr__(self,"payload_sha256",_hash(self.payload_sha256,"payload_sha256"))
        object.__setattr__(self,"source_locator",_text(self.source_locator,"source_locator"))
        if not isinstance(self.source_kind,SourceKind): object.__setattr__(self,"source_kind",SourceKind(self.source_kind))
        if not isinstance(self.instrument,InstrumentIdentity): raise ValueError("instrument must be InstrumentIdentity")
        if self.provider_date is not None and (not isinstance(self.provider_date,date) or isinstance(self.provider_date,datetime)): raise ValueError("provider_date must be a date, not a datetime")
        object.__setattr__(self,"native_key",self.native_key.strip())
        if not isinstance(self.native_id_usable,bool): raise ValueError("native_id_usable must be bool")

@dataclass(frozen=True, slots=True)
class TypedEventDate:
    value: date
    kind: EventDateKind
    evidence_ids: Tuple[str,...]
    notes: str = ""
    def __post_init__(self):
        if not isinstance(self.value,date) or isinstance(self.value,datetime): raise ValueError("value must be a date, not a datetime")
        if not isinstance(self.kind,EventDateKind): object.__setattr__(self,"kind",EventDateKind(self.kind))
        refs=tuple(_text(x,"evidence_id") for x in self.evidence_ids)
        if not refs or len(set(refs)) != len(refs): raise ValueError("typed event dates require unique evidence references")
        object.__setattr__(self,"evidence_ids",refs)
        object.__setattr__(self,"notes",self.notes.strip())

@dataclass(frozen=True, slots=True)
class EventRelationship:
    left_event_id: str
    right_event_id: str
    relationship: EventRelationshipType
    decision_id: str
    def __post_init__(self):
        for n in ("left_event_id","right_event_id","decision_id"): object.__setattr__(self,n,_text(getattr(self,n),n))
        if self.left_event_id==self.right_event_id: raise ValueError("event cannot relate to itself")
        if not isinstance(self.relationship,EventRelationshipType): object.__setattr__(self,"relationship",EventRelationshipType(self.relationship))

@dataclass(frozen=True, slots=True)
class CorporateActionEvent:
    event_id: str
    instrument: InstrumentIdentity
    event_type: str
    source_observation_ids: Tuple[str,...]
    typed_dates: Tuple[TypedEventDate,...] = field(default_factory=tuple)
    def __post_init__(self):
        object.__setattr__(self,"event_id",_text(self.event_id,"event_id"))
        object.__setattr__(self,"event_type",_text(self.event_type,"event_type").upper())
        object.__setattr__(self,"source_observation_ids",tuple(_text(x,"source_observation_id") for x in self.source_observation_ids))
        object.__setattr__(self,"typed_dates",tuple(self.typed_dates))
        if not self.source_observation_ids or len(set(self.source_observation_ids)) != len(self.source_observation_ids):
            raise ValueError("event must reference unique source observations")
        if not isinstance(self.instrument,InstrumentIdentity): raise ValueError("instrument must be InstrumentIdentity")
        if any(not isinstance(d,TypedEventDate) for d in self.typed_dates): raise ValueError("typed_dates must contain TypedEventDate values")

@dataclass(frozen=True, slots=True)
class DecisionRecord:
    decision_id: str
    subject_id: str
    dimension: DecisionDimension
    outcome: DecisionOutcome
    actor: str
    rationale: str
    evidence_ids: Tuple[str,...]
    payload: Mapping[str,Any] = field(default_factory=dict)
    supersedes: Tuple[str,...] = field(default_factory=tuple)
    def __post_init__(self):
        for n in ("decision_id","subject_id","actor","rationale"): object.__setattr__(self,n,_text(getattr(self,n),n))
        if not isinstance(self.dimension,DecisionDimension): object.__setattr__(self,"dimension",DecisionDimension(self.dimension))
        if not isinstance(self.outcome,DecisionOutcome): object.__setattr__(self,"outcome",DecisionOutcome(self.outcome))
        evidence=tuple(_text(x,"evidence_id") for x in self.evidence_ids)
        supersedes=tuple(_text(x,"supersedes") for x in self.supersedes)
        if len(set(evidence)) != len(evidence): raise ValueError("evidence_ids must be unique")
        if len(set(supersedes)) != len(supersedes): raise ValueError("supersedes must be unique")
        object.__setattr__(self,"evidence_ids",evidence)
        object.__setattr__(self,"supersedes",supersedes)
        if self.outcome is DecisionOutcome.MANUALLY_VERIFIED and not evidence:
            raise ValueError("MANUALLY_VERIFIED decisions require evidence_ids")
        if not isinstance(self.payload,Mapping): raise ValueError("payload must be a mapping")
        object.__setattr__(self,"payload",_freeze(self.payload))

@dataclass(frozen=True, slots=True)
class ApprovedPriceFactor:
    event_id: str
    factor: Decimal
    decision_id: str
    instrument_hash: str
    observation_id: str
    effective_date: date
    evidence_ids: Tuple[str,...]
    evidence_hashes: Tuple[str,...]
    policy_version: str = "v7.1"
    def __post_init__(self):
        object.__setattr__(self,"event_id",_text(self.event_id,"event_id"))
        object.__setattr__(self,"factor",_decimal(self.factor,"factor"))
        if self.factor<=0: raise ValueError("price factor must be positive")
        object.__setattr__(self,"decision_id",_text(self.decision_id,"decision_id"))
        object.__setattr__(self,"instrument_hash",_hash(self.instrument_hash,"instrument_hash"))
        object.__setattr__(self,"observation_id",_text(self.observation_id,"observation_id"))
        if not isinstance(self.effective_date,date) or isinstance(self.effective_date,datetime): raise ValueError("effective_date must be date")
        object.__setattr__(self,"evidence_ids",tuple(_text(x,"evidence_id") for x in self.evidence_ids))
        if not self.evidence_ids or len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("approved factor requires unique evidence IDs")
        object.__setattr__(self,"evidence_hashes",tuple(_hash(x,"evidence_hash") for x in self.evidence_hashes))
        if not self.evidence_hashes: raise ValueError("approved factor requires evidence hashes")
        object.__setattr__(self,"policy_version",_text(self.policy_version,"policy_version"))

@dataclass(frozen=True, slots=True)
class ApprovedVolumeFactor:
    event_id: str
    factor: Decimal
    decision_id: str
    instrument_hash: str
    observation_id: str
    effective_date: date
    evidence_ids: Tuple[str,...]
    evidence_hashes: Tuple[str,...]
    policy_version: str = "v7.1"
    def __post_init__(self):
        object.__setattr__(self,"event_id",_text(self.event_id,"event_id"))
        object.__setattr__(self,"factor",_decimal(self.factor,"factor"))
        if self.factor<=0: raise ValueError("volume factor must be positive")
        object.__setattr__(self,"decision_id",_text(self.decision_id,"decision_id"))
        object.__setattr__(self,"instrument_hash",_hash(self.instrument_hash,"instrument_hash"))
        object.__setattr__(self,"observation_id",_text(self.observation_id,"observation_id"))
        if not isinstance(self.effective_date,date) or isinstance(self.effective_date,datetime): raise ValueError("effective_date must be date")
        object.__setattr__(self,"evidence_ids",tuple(_text(x,"evidence_id") for x in self.evidence_ids))
        if not self.evidence_ids or len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("approved factor requires unique evidence IDs")
        object.__setattr__(self,"evidence_hashes",tuple(_hash(x,"evidence_hash") for x in self.evidence_hashes))
        if not self.evidence_hashes: raise ValueError("approved factor requires evidence hashes")
        object.__setattr__(self,"policy_version",_text(self.policy_version,"policy_version"))

@dataclass(frozen=True, slots=True)
class VerifiedCashflow:
    """Legacy unbound cashflow record; not accepted by the V7 gate or Total Return engine."""
    event_id: str
    amount: Decimal
    currency: str
    direction: str
    payment_date: date
    decision_id: str
    evidence_ids: Tuple[str,...]
    def __post_init__(self):
        object.__setattr__(self,"event_id",_text(self.event_id,"event_id"))
        object.__setattr__(self,"amount",_decimal(self.amount,"amount"))
        if self.amount<0: raise ValueError("amount must be non-negative; direction carries sign")
        object.__setattr__(self,"currency",_text(self.currency,"currency"))
        direction=_text(self.direction,"direction").upper()
        if direction not in {"TO_INVESTOR","FROM_INVESTOR"}: raise ValueError("invalid cashflow direction")
        object.__setattr__(self,"direction",direction)
        if not isinstance(self.payment_date,date) or isinstance(self.payment_date,datetime): raise ValueError("payment_date must be a date, not a datetime")
        object.__setattr__(self,"decision_id",_text(self.decision_id,"decision_id"))
        refs=tuple(_text(x,"evidence_id") for x in self.evidence_ids)
        if not refs or len(set(refs)) != len(refs): raise ValueError("cashflow requires unique evidence references")
        object.__setattr__(self,"evidence_ids",refs)


@dataclass(frozen=True, slots=True)
class ApprovedCashflow:
    """Human-approved per-share cash dividend with explicit entitlement/payment dates."""

    event_id: str
    amount_per_share: Decimal
    amount_unit: str
    amount_basis: str
    currency: str
    direction: str
    entitlement_date: date
    payment_date: date
    decision_id: str
    instrument_hash: str
    observation_id: str
    evidence_ids: Tuple[str, ...]
    evidence_hashes: Tuple[str, ...]
    flow_type: str = "CASH_DIVIDEND"
    policy_version: str = "v7.2"

    def __post_init__(self):
        object.__setattr__(self, "event_id", _text(self.event_id, "event_id"))
        object.__setattr__(self, "amount_per_share", _decimal(self.amount_per_share, "amount_per_share"))
        if self.amount_per_share <= 0:
            raise ValueError("cash dividend amount_per_share must be positive")
        amount_unit = _text(self.amount_unit, "amount_unit").upper()
        if amount_unit != "IRR_PER_SHARE":
            raise ValueError("V7.2 supports only IRR_PER_SHARE cash dividend amounts")
        object.__setattr__(self, "amount_unit", amount_unit)
        amount_basis = _text(self.amount_basis, "amount_basis").upper()
        if amount_basis != "GROSS":
            raise ValueError("V7.2 supports gross cash dividends only")
        object.__setattr__(self, "amount_basis", amount_basis)
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        direction = _text(self.direction, "direction").upper()
        if direction != "TO_INVESTOR":
            raise ValueError("V7.2 supports only cash dividends paid to the investor")
        object.__setattr__(self, "direction", direction)
        if not isinstance(self.entitlement_date, date) or isinstance(self.entitlement_date, datetime):
            raise ValueError("entitlement_date must be a date")
        if not isinstance(self.payment_date, date) or isinstance(self.payment_date, datetime):
            raise ValueError("payment_date must be a date")
        if self.payment_date < self.entitlement_date:
            raise ValueError("payment_date cannot precede entitlement_date")
        object.__setattr__(self, "decision_id", _text(self.decision_id, "decision_id"))
        object.__setattr__(self, "instrument_hash", _hash(self.instrument_hash, "instrument_hash"))
        object.__setattr__(self, "observation_id", _text(self.observation_id, "observation_id"))
        evidence_ids = tuple(_text(x, "evidence_id") for x in self.evidence_ids)
        if not evidence_ids or len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("approved cashflow requires unique evidence IDs")
        object.__setattr__(self, "evidence_ids", evidence_ids)
        evidence_hashes = tuple(_hash(x, "evidence_hash") for x in self.evidence_hashes)
        if not evidence_hashes:
            raise ValueError("approved cashflow requires evidence hashes")
        object.__setattr__(self, "evidence_hashes", evidence_hashes)
        flow_type = _text(self.flow_type, "flow_type").upper()
        if flow_type != "CASH_DIVIDEND":
            raise ValueError("unsupported approved cashflow type")
        object.__setattr__(self, "flow_type", flow_type)
        object.__setattr__(self, "policy_version", _text(self.policy_version, "policy_version"))
