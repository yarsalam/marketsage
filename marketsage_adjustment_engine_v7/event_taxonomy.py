"""Explicit corporate-action taxonomy and conservative V7 processing policy.

Classification is not an economic conclusion. Only the two explicitly listed
processing paths are currently wired into V7; all other recognized event types
remain evidence-capture/review items and must not generate adjustment factors.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class CorporateActionType(str, Enum):
    CASH_DIVIDEND = "CASH_DIVIDEND"
    CAPITAL_INCREASE = "CAPITAL_INCREASE"
    RIGHTS_ISSUE = "RIGHTS_ISSUE"
    RIGHTS_SUBSCRIPTION = "RIGHTS_SUBSCRIPTION"
    BONUS_ISSUE = "BONUS_ISSUE"
    STOCK_SPLIT = "STOCK_SPLIT"
    SHARE_CONSOLIDATION = "SHARE_CONSOLIDATION"
    MERGER = "MERGER"
    DEMERGER = "DEMERGER"
    SPIN_OFF = "SPIN_OFF"
    NON_CASH_DISTRIBUTION = "NON_CASH_DISTRIBUTION"
    TENDER_OFFER = "TENDER_OFFER"
    SYMBOL_CHANGE = "SYMBOL_CHANGE"
    DELISTING = "DELISTING"
    OTHER = "OTHER"


class ProcessingPath(str, Enum):
    CASHFLOW_GATE = "CASHFLOW_GATE"
    PA_SC_FACTOR_GATE = "PA_SC_FACTOR_GATE"
    EVIDENCE_ONLY_UNSUPPORTED = "EVIDENCE_ONLY_UNSUPPORTED"
    EVIDENCE_REVIEW_GATE = "EVIDENCE_REVIEW_GATE"


@dataclass(frozen=True, slots=True)
class EventTypePolicy:
    event_type: CorporateActionType
    processing_path: ProcessingPath
    note: str


_POLICIES = {
    CorporateActionType.CASH_DIVIDEND: EventTypePolicy(
        CorporateActionType.CASH_DIVIDEND,
        ProcessingPath.CASHFLOW_GATE,
        "Requires the independent CODAL/issuer cashflow gate.",
    ),
    CorporateActionType.CAPITAL_INCREASE: EventTypePolicy(
        CorporateActionType.CAPITAL_INCREASE,
        ProcessingPath.PA_SC_FACTOR_GATE,
        "PA/SC factors remain research-only and require separate manual approvals; "
        "paid/free/mixed legal-economic classification is not inferred.",
    ),
    CorporateActionType.RIGHTS_ISSUE: EventTypePolicy(
        CorporateActionType.RIGHTS_ISSUE,
        ProcessingPath.EVIDENCE_REVIEW_GATE,
        "Reviewed rights/subscription terms are captured as evidence only; no factor is approved.",
    ),
    CorporateActionType.RIGHTS_SUBSCRIPTION: EventTypePolicy(
        CorporateActionType.RIGHTS_SUBSCRIPTION,
        ProcessingPath.EVIDENCE_REVIEW_GATE,
        "Reviewed rights/subscription terms are captured as evidence only; no factor is approved.",
    ),
}

def resolve_event_type(value: str) -> EventTypePolicy:
    """Resolve a known event type; unknown and known-unsupported types fail closed."""
    normalized = value.strip().upper() if isinstance(value, str) else ""
    try:
        event_type = CorporateActionType(normalized)
    except ValueError:
        raise ValueError(f"UNKNOWN_CORPORATE_ACTION_TYPE:{normalized or '<empty>'}") from None
    policy = _POLICIES.get(event_type)
    if policy is None:
        raise ValueError(f"UNSUPPORTED_CORPORATE_ACTION_TYPE:{event_type.value}")
    return policy


def event_type_catalog() -> tuple[dict[str, str], ...]:
    """Stable catalog for diagnostics and review tooling."""
    return tuple(
        {
            "event_type": event_type.value,
            "processing_path": _POLICIES.get(
                event_type,
                EventTypePolicy(
                    event_type,
                    ProcessingPath.EVIDENCE_ONLY_UNSUPPORTED,
                    "Evidence may be collected, but V7 does not calculate or approve factors.",
                ),
            ).processing_path.value,
        }
        for event_type in CorporateActionType
    )
