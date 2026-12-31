"""Fail-closed evidence gate with decision-chain, evidence and legal-date validation."""
from dataclasses import dataclass
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Iterable, Tuple
from .contracts import (
    ApprovedCashflow, ApprovedPriceFactor, ApprovedVolumeFactor, CorporateActionEvent,
    DecisionDimension, DecisionOutcome, DecisionRecord, EvidenceReference,
    EventDateKind, SourceKind, SourceObservation,
)
from .capital_increase_review import ReviewedCapitalIncreaseMechanics, CapitalIncreaseSource
from .rights_subscription_review import ReviewedRightsSubscriptionMechanics
from .rights_allocation_review import ReviewedRightsAllocationLifecycle
from .rights_trading_review import ReviewedRightsTradingMechanics
from .capital_increase_allocation_review import ReviewedCapitalIncreaseAllocation

@dataclass(frozen=True, slots=True)
class GateResult:
    approved: bool
    subject_id: str
    dimension: DecisionDimension
    reasons: Tuple[str, ...]
    factor: Decimal | None = None
    decision_id: str | None = None
    approved_output: ApprovedPriceFactor | ApprovedVolumeFactor | ApprovedCashflow | ReviewedCapitalIncreaseMechanics | ReviewedRightsSubscriptionMechanics | ReviewedRightsAllocationLifecycle | ReviewedRightsTradingMechanics | ReviewedCapitalIncreaseAllocation | None = None

class EvidenceGate:
    """Approves only fully evidenced, uniquely resolved decisions for one observation."""
    COMMON = (
        DecisionDimension.EVENT_CLASSIFICATION,
        DecisionDimension.SOURCE_LINK,
        DecisionDimension.LEGAL_DATE_MAPPING,
        DecisionDimension.EVIDENCE_QUALITY,
    )
    POLICY_VERSION = "v7.1"

    @staticmethod
    def _decision_index(records):
        index = {}
        duplicates = set()
        for record in records:
            if not isinstance(record, DecisionRecord):
                raise TypeError("records must contain DecisionRecord values")
            if record.decision_id in index:
                duplicates.add(record.decision_id)
            index[record.decision_id] = record
        return index, duplicates

    @classmethod
    def _active(cls, records, subject, dimension):
        """Return active decisions only after validating the complete local supersession graph."""
        selected = [r for r in records if r.subject_id == subject and r.dimension is dimension]
        index, duplicates = cls._decision_index(records)
        errors = []
        if duplicates:
            errors.append("DUPLICATE_DECISION_IDS")
        selected_ids = {r.decision_id for r in selected}
        superseded = set()
        successor_count = {}
        graph = {}
        for record in selected:
            graph[record.decision_id] = []
            for target_id in record.supersedes:
                target = index.get(target_id)
                if target is None:
                    errors.append(f"UNKNOWN_SUPERSESSION_TARGET:{target_id}")
                    continue
                if target.subject_id != subject or target.dimension is not dimension:
                    errors.append(f"CROSS_SUBJECT_OR_DIMENSION_SUPERSESSION:{target_id}")
                    continue
                if target_id == record.decision_id:
                    errors.append("SELF_SUPERSESSION")
                    continue
                if record.outcome is not DecisionOutcome.MANUALLY_VERIFIED:
                    errors.append(f"UNVERIFIED_DECISION_SUPERSEDES:{record.decision_id}")
                    continue
                graph[record.decision_id].append(target_id)
                superseded.add(target_id)
                successor_count[target_id] = successor_count.get(target_id, 0) + 1
        if any(count > 1 for count in successor_count.values()):
            errors.append("SUPERSESSION_FORK")
        visiting, visited = set(), set()
        def visit(node):
            if node in visiting:
                errors.append("SUPERSESSION_CYCLE")
                return
            if node in visited:
                return
            visiting.add(node)
            for target in graph.get(node, ()):
                if target in selected_ids:
                    visit(target)
            visiting.remove(node)
            visited.add(node)
        for node in graph:
            visit(node)
        active = [r for r in selected if r.decision_id not in superseded]
        return active, tuple(dict.fromkeys(errors))

    def _check(self, records, subject, dimension, evidence_by_id):
        active, integrity_errors = self._active(records, subject, dimension)
        errors = list(integrity_errors)
        if not active:
            errors.append(f"MISSING_DECISION:{dimension.value}")
            return None, errors
        if len(active) != 1:
            errors.append(f"AMBIGUOUS_ACTIVE_DECISIONS:{dimension.value}")
            return None, errors
        record = active[0]
        if record.outcome is not DecisionOutcome.MANUALLY_VERIFIED:
            errors.append(f"NOT_MANUALLY_VERIFIED:{dimension.value}:{record.outcome.value}")
            return None, errors
        if not record.evidence_ids:
            errors.append(f"MISSING_EVIDENCE:{dimension.value}")
        missing = [ref for ref in record.evidence_ids if ref not in evidence_by_id]
        if missing:
            errors.append(f"UNRESOLVED_EVIDENCE_REFERENCES:{dimension.value}")
        return (record if not errors else None), errors

    @staticmethod
    def _effective_date(event, decision, evidence_by_id, reasons):
        dates = [d for d in event.typed_dates if d.kind is EventDateKind.FIRST_AFFECTED_SESSION]
        if len(dates) != 1:
            reasons.append("REQUIRES_EXACTLY_ONE_FIRST_AFFECTED_SESSION_DATE")
            return None
        typed = dates[0]
        payload = decision.payload
        expected = {
            "date_kind": EventDateKind.FIRST_AFFECTED_SESSION.value,
            "effective_date": typed.value.isoformat(),
        }
        if payload.get("date_kind") != expected["date_kind"] or payload.get("effective_date") != expected["effective_date"]:
            reasons.append("LEGAL_DATE_DECISION_DOES_NOT_MATCH_TYPED_EVENT_DATE")
        if not set(typed.evidence_ids).issubset(set(decision.evidence_ids)):
            reasons.append("LEGAL_DATE_DECISION_MISSING_TYPED_DATE_EVIDENCE")
        if any(ref not in evidence_by_id for ref in typed.evidence_ids):
            reasons.append("UNRESOLVED_TYPED_DATE_EVIDENCE")
        return typed.value

    @staticmethod
    def _validate_decision_payloads(accepted, event, observation, reasons):
        classification = accepted.get(DecisionDimension.EVENT_CLASSIFICATION)
        if classification and classification.payload.get("event_type") != event.event_type:
            reasons.append("EVENT_CLASSIFICATION_PAYLOAD_MISMATCH")
        source_link = accepted.get(DecisionDimension.SOURCE_LINK)
        if source_link:
            linked_observation_ids = source_link.payload.get("observation_ids")
            observation_linked = (
                source_link.payload.get("observation_id") == observation.observation_id
                or (
                    isinstance(linked_observation_ids, (list, tuple))
                    and observation.observation_id in linked_observation_ids
                )
            )
            if source_link.payload.get("event_id") != event.event_id or not observation_linked:
                reasons.append("SOURCE_LINK_PAYLOAD_MISMATCH")
        quality = accepted.get(DecisionDimension.EVIDENCE_QUALITY)
        if quality:
            if quality.payload.get("quality_status") != "ACCEPTED" or quality.payload.get("quarantined", False) is not False:
                reasons.append("EVIDENCE_QUALITY_NOT_ACCEPTED")

    def approve_price_factor(self, event, observation, records, evidence_refs=()):
        return self._approve(event, observation, records, evidence_refs, SourceKind.PA,
                             DecisionDimension.PRICE_FACTOR, ApprovedPriceFactor)

    def approve_volume_factor(self, event, observation, records, evidence_refs=()):
        return self._approve(event, observation, records, evidence_refs, SourceKind.SC,
                             DecisionDimension.VOLUME_FACTOR, ApprovedVolumeFactor)

    def review_capital_increase_mechanics(self, event, observation, records, evidence_refs=()):
        """Review the documented funding composition of a capital increase.

        This gate records reviewed mechanics only. It does not calculate or
        approve a price/volume adjustment factor.
        """
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        dimension = DecisionDimension.CAPITAL_INCREASE_MECHANICS
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), dimension,
                              ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        if event.event_type != "CAPITAL_INCREASE":
            reasons.append("UNSUPPORTED_CAPITAL_INCREASE_MECHANICS_EVENT_TYPE")
        if observation.source_kind not in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}:
            reasons.append("WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")

        evidence_by_id = {}
        for evidence in evidence_refs:
            if not isinstance(evidence, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if evidence.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{evidence.evidence_id}")
            evidence_by_id[evidence.evidence_id] = evidence

        accepted = {}
        for required_dimension in (
            DecisionDimension.EVENT_CLASSIFICATION,
            DecisionDimension.SOURCE_LINK,
            DecisionDimension.EVIDENCE_QUALITY,
            DecisionDimension.CAPITAL_INCREASE_MECHANICS,
        ):
            decision, errors = self._check(records, event.event_id, required_dimension, evidence_by_id)
            reasons.extend(errors)
            if decision is not None:
                accepted[required_dimension] = decision
        self._validate_decision_payloads(accepted, event, observation, reasons)

        decision = accepted.get(DecisionDimension.CAPITAL_INCREASE_MECHANICS)
        if decision is None:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))

        payload = decision.payload
        currency = str(payload.get("currency", "")).strip().upper()
        if currency != "IRR":
            reasons.append("UNSUPPORTED_CAPITAL_INCREASE_CURRENCY")
        try:
            total = Decimal(str(payload["total_increase_amount"]))
            if not total.is_finite() or total <= 0:
                raise ValueError
        except (KeyError, InvalidOperation, TypeError, ValueError):
            reasons.append("INVALID_OR_MISSING_CAPITAL_INCREASE_TOTAL")
            total = None

        raw_components = payload.get("components")
        components = []
        seen_sources = set()
        component_evidence_ids = set()
        if not isinstance(raw_components, (list, tuple)) or not raw_components:
            reasons.append("CAPITAL_INCREASE_COMPONENTS_REQUIRED")
        else:
            for index, item in enumerate(raw_components):
                if not isinstance(item, Mapping):
                    reasons.append(f"INVALID_CAPITAL_INCREASE_COMPONENT:{index}")
                    continue
                try:
                    source = CapitalIncreaseSource(str(item.get("source", "")).strip().upper())
                except ValueError:
                    reasons.append(f"UNSUPPORTED_CAPITAL_INCREASE_SOURCE:{index}")
                    continue
                if source.value in seen_sources:
                    reasons.append(f"DUPLICATE_CAPITAL_INCREASE_SOURCE:{source.value}")
                seen_sources.add(source.value)
                try:
                    amount = Decimal(str(item["amount"]))
                    if not amount.is_finite() or amount <= 0:
                        raise ValueError
                except (KeyError, InvalidOperation, TypeError, ValueError):
                    reasons.append(f"INVALID_CAPITAL_INCREASE_COMPONENT_AMOUNT:{index}")
                    continue
                refs = item.get("evidence_ids")
                if not isinstance(refs, (list, tuple)) or not refs:
                    reasons.append(f"CAPITAL_INCREASE_COMPONENT_EVIDENCE_REQUIRED:{index}")
                    refs = ()
                refs = tuple(str(ref).strip() for ref in refs)
                if len(set(refs)) != len(refs) or any(not ref for ref in refs):
                    reasons.append(f"INVALID_CAPITAL_INCREASE_COMPONENT_EVIDENCE:{index}")
                if not set(refs).issubset(set(decision.evidence_ids)):
                    reasons.append(f"COMPONENT_EVIDENCE_NOT_COVERED_BY_MECHANICS_DECISION:{index}")
                if any(ref not in evidence_by_id for ref in refs):
                    reasons.append(f"UNRESOLVED_COMPONENT_EVIDENCE:{index}")
                component_evidence_ids.update(refs)
                components.append((source, amount, refs))

        if total is not None and components and sum((item[1] for item in components), Decimal("0")) != total:
            reasons.append("CAPITAL_INCREASE_COMPONENTS_DO_NOT_RECONCILE_TO_TOTAL")
        if reasons:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))

        all_evidence_ids = set()
        for required_dimension in (
            DecisionDimension.EVENT_CLASSIFICATION,
            DecisionDimension.SOURCE_LINK,
            DecisionDimension.EVIDENCE_QUALITY,
            DecisionDimension.CAPITAL_INCREASE_MECHANICS,
        ):
            all_evidence_ids.update(accepted[required_dimension].evidence_ids)
        all_evidence_ids.update(component_evidence_ids)
        ordered_ids = tuple(sorted(all_evidence_ids))
        output = ReviewedCapitalIncreaseMechanics(
            event_id=event.event_id,
            instrument_hash=event.instrument.identity_hash,
            observation_id=observation.observation_id,
            decision_id=decision.decision_id,
            currency=currency,
            total_increase_amount=total,
            components=tuple(components),
            evidence_ids=ordered_ids,
            evidence_hashes=tuple(sorted({evidence_by_id[x].sha256 for x in ordered_ids})),
        )
        return GateResult(True, event.event_id, dimension, (), None, decision.decision_id, output)

    def review_rights_subscription_mechanics(self, event, observation, records, evidence_refs=()):
        """Review rights/subscription terms as evidence only; never calculate a factor."""
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        dimension = DecisionDimension.RIGHTS_SUBSCRIPTION_MECHANICS
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), dimension,
                              ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        if event.event_type not in {"RIGHTS_ISSUE", "RIGHTS_SUBSCRIPTION"}:
            reasons.append("UNSUPPORTED_RIGHTS_SUBSCRIPTION_EVENT_TYPE")
        if observation.source_kind not in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}:
            reasons.append("WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")
        evidence_by_id = {}
        for item in evidence_refs:
            if not isinstance(item, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if item.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{item.evidence_id}")
            evidence_by_id[item.evidence_id] = item
        accepted = {}
        for required in (DecisionDimension.EVENT_CLASSIFICATION, DecisionDimension.SOURCE_LINK,
                         DecisionDimension.EVIDENCE_QUALITY, dimension):
            decision, errors = self._check(records, event.event_id, required, evidence_by_id)
            reasons.extend(errors)
            if decision is not None:
                accepted[required] = decision
        self._validate_decision_payloads(accepted, event, observation, reasons)
        decision = accepted.get(dimension)
        if decision is None:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        payload = decision.payload
        try:
            offered = Decimal(str(payload["offered_rights_shares"]))
            ratio_num = Decimal(str(payload["entitlement_numerator"]))
            ratio_den = Decimal(str(payload["entitlement_denominator"]))
            subscription_price = Decimal(str(payload["subscription_price_irr"]))
            nominal_value = Decimal(str(payload["nominal_value_irr"]))
            if any(not x.is_finite() or x <= 0 for x in
                   (offered, ratio_num, ratio_den, subscription_price, nominal_value)):
                raise ValueError
        except (KeyError, InvalidOperation, TypeError, ValueError):
            reasons.append("INVALID_OR_MISSING_RIGHTS_SUBSCRIPTION_NUMERIC_TERMS")
            offered = ratio_num = ratio_den = subscription_price = nominal_value = None
        if subscription_price is not None and nominal_value is not None and subscription_price < nominal_value:
            reasons.append("SUBSCRIPTION_PRICE_BELOW_NOMINAL_VALUE_REQUIRES_EXPLICIT_REVIEW")
        dates = {}
        for kind in (EventDateKind.RIGHTS_START_DATE, EventDateKind.RIGHTS_END_DATE,
                     EventDateKind.SUBSCRIPTION_DEADLINE, EventDateKind.REGISTRATION_DATE):
            matches = [item for item in event.typed_dates if item.kind is kind]
            if len(matches) > 1:
                reasons.append(f"DUPLICATE_TYPED_RIGHTS_DATE:{kind.value}")
            if len(matches) == 1:
                dates[kind.value] = matches[0]
                if not set(matches[0].evidence_ids).issubset(set(decision.evidence_ids)):
                    reasons.append(f"RIGHTS_DECISION_MISSING_DATE_EVIDENCE:{kind.value}")
                if any(ref not in evidence_by_id for ref in matches[0].evidence_ids):
                    reasons.append(f"UNRESOLVED_RIGHTS_DATE_EVIDENCE:{kind.value}")
        start, end = dates.get(EventDateKind.RIGHTS_START_DATE.value), dates.get(EventDateKind.RIGHTS_END_DATE.value)
        deadline = dates.get(EventDateKind.SUBSCRIPTION_DEADLINE.value)
        if start is None or end is None or deadline is None:
            reasons.append("REQUIRES_RIGHTS_START_END_AND_SUBSCRIPTION_DEADLINE")
        elif not (start.value <= end.value <= deadline.value):
            reasons.append("INVALID_RIGHTS_SUBSCRIPTION_DATE_ORDER")
        if reasons:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        all_ids = set()
        for item in accepted.values():
            all_ids.update(item.evidence_ids)
        for item in dates.values():
            all_ids.update(item.evidence_ids)
        ordered = tuple(sorted(all_ids))
        output = ReviewedRightsSubscriptionMechanics(
            event_id=event.event_id, instrument_hash=event.instrument.identity_hash,
            observation_id=observation.observation_id, decision_id=decision.decision_id,
            offered_rights_shares=offered, entitlement_numerator=ratio_num,
            entitlement_denominator=ratio_den, subscription_price_irr=subscription_price,
            nominal_value_irr=nominal_value,
            rights_start_date=start.value, rights_end_date=end.value,
            subscription_deadline=deadline.value,
            registration_date=dates.get(EventDateKind.REGISTRATION_DATE.value).value
                if dates.get(EventDateKind.REGISTRATION_DATE.value) else None,
            evidence_ids=ordered,
            evidence_hashes=tuple(sorted({evidence_by_id[x].sha256 for x in ordered})),
        )
        return GateResult(True, event.event_id, dimension, (), None, decision.decision_id, output)


    def review_rights_allocation_lifecycle(self, event, observation, records, evidence_refs=()):
        """Review each rights allocation quantity independently, without inferred reconciliation."""
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        dimension = DecisionDimension.RIGHTS_ALLOCATION_LIFECYCLE
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), dimension,
                              ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        if event.event_type not in {"RIGHTS_ISSUE", "RIGHTS_SUBSCRIPTION"}:
            reasons.append("UNSUPPORTED_RIGHTS_ALLOCATION_EVENT_TYPE")
        if observation.source_kind not in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}:
            reasons.append("WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")

        evidence_by_id = {}
        for item in evidence_refs:
            if not isinstance(item, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if item.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{item.evidence_id}")
            evidence_by_id[item.evidence_id] = item

        decision, errors = self._check(records, event.event_id, dimension, evidence_by_id)
        reasons.extend(errors)
        if decision is None:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))

        payload = decision.payload
        quantity_fields = (
            ("offered_rights_shares", "offered_evidence_ids"),
            ("subscribed_rights_shares", "subscribed_evidence_ids"),
            ("allotted_shares", "allotted_evidence_ids"),
            ("unallocated_rights_shares", "unallocated_evidence_ids"),
            ("registered_shares", "registered_evidence_ids"),
        )
        quantities, refs_by_field, all_ids = {}, {}, set()
        for quantity_key, refs_key in quantity_fields:
            try:
                quantity = Decimal(str(payload[quantity_key]))
                if not quantity.is_finite() or quantity < 0 or quantity != quantity.to_integral_value():
                    raise ValueError
            except (KeyError, InvalidOperation, TypeError, ValueError):
                reasons.append(f"INVALID_OR_MISSING_RIGHTS_ALLOCATION_QUANTITY:{quantity_key}")
                continue
            refs = payload.get(refs_key)
            if not isinstance(refs, (list, tuple)) or not refs:
                reasons.append(f"RIGHTS_ALLOCATION_EVIDENCE_REQUIRED:{quantity_key}")
                refs = ()
            refs = tuple(str(ref).strip() for ref in refs)
            if any(not ref for ref in refs) or len(set(refs)) != len(refs):
                reasons.append(f"INVALID_RIGHTS_ALLOCATION_EVIDENCE:{quantity_key}")
            if not set(refs).issubset(set(decision.evidence_ids)):
                reasons.append(f"RIGHTS_ALLOCATION_EVIDENCE_NOT_COVERED:{quantity_key}")
            if any(ref not in evidence_by_id for ref in refs):
                reasons.append(f"UNRESOLVED_RIGHTS_ALLOCATION_EVIDENCE:{quantity_key}")
            quantities[quantity_key] = quantity
            refs_by_field[refs_key] = refs
            all_ids.update(refs)

        registration_dates = [
            item for item in event.typed_dates if item.kind is EventDateKind.REGISTRATION_DATE
        ]
        if len(registration_dates) > 1:
            reasons.append("DUPLICATE_TYPED_RIGHTS_REGISTRATION_DATE")
        registration_date = registration_dates[0].value if registration_dates else None
        if registration_dates:
            date_refs = set(registration_dates[0].evidence_ids)
            if not date_refs.issubset(set(decision.evidence_ids)):
                reasons.append("RIGHTS_ALLOCATION_DECISION_MISSING_REGISTRATION_DATE_EVIDENCE")
            if any(ref not in evidence_by_id for ref in date_refs):
                reasons.append("UNRESOLVED_RIGHTS_ALLOCATION_REGISTRATION_DATE_EVIDENCE")
            all_ids.update(date_refs)

        if reasons:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        all_ids.update(decision.evidence_ids)
        ordered_ids = tuple(sorted(all_ids))
        output = ReviewedRightsAllocationLifecycle(
            event_id=event.event_id,
            instrument_hash=event.instrument.identity_hash,
            observation_id=observation.observation_id,
            decision_id=decision.decision_id,
            offered_rights_shares=quantities["offered_rights_shares"],
            subscribed_rights_shares=quantities["subscribed_rights_shares"],
            allotted_shares=quantities["allotted_shares"],
            unallocated_rights_shares=quantities["unallocated_rights_shares"],
            registered_shares=quantities["registered_shares"],
            offered_evidence_ids=refs_by_field["offered_evidence_ids"],
            subscribed_evidence_ids=refs_by_field["subscribed_evidence_ids"],
            allotted_evidence_ids=refs_by_field["allotted_evidence_ids"],
            unallocated_evidence_ids=refs_by_field["unallocated_evidence_ids"],
            registered_evidence_ids=refs_by_field["registered_evidence_ids"],
            evidence_hashes=tuple(sorted({evidence_by_id[x].sha256 for x in ordered_ids})),
            registration_date=registration_date,
        )
        return GateResult(True, event.event_id, dimension, (), None, decision.decision_id, output)


    def review_rights_trading_mechanics(self, event, observation, records, evidence_refs=()):
        """Review the separately traded rights instrument and its trading window."""
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        dimension = DecisionDimension.RIGHTS_TRADING_MECHANICS
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), dimension,
                              ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        if event.event_type not in {"RIGHTS_ISSUE", "RIGHTS_SUBSCRIPTION"}:
            reasons.append("UNSUPPORTED_RIGHTS_TRADING_EVENT_TYPE")
        if observation.source_kind not in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}:
            reasons.append("WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")
        evidence_by_id = {}
        for item in evidence_refs:
            if not isinstance(item, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if item.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{item.evidence_id}")
            evidence_by_id[item.evidence_id] = item
        accepted = {}
        for required in (DecisionDimension.EVENT_CLASSIFICATION, DecisionDimension.SOURCE_LINK,
                         DecisionDimension.EVIDENCE_QUALITY, dimension):
            decision, errors = self._check(records, event.event_id, required, evidence_by_id)
            reasons.extend(errors)
            if decision is not None:
                accepted[required] = decision
        self._validate_decision_payloads(accepted, event, observation, reasons)
        decision = accepted.get(dimension)
        if decision is None:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        payload = decision.payload
        rights_symbol = payload.get("rights_instrument_symbol")
        rights_ins_code = payload.get("rights_instrument_ins_code")
        if not isinstance(rights_symbol, str) or not rights_symbol.strip():
            reasons.append("MISSING_RIGHTS_INSTRUMENT_SYMBOL")
        if not isinstance(rights_ins_code, str) or not rights_ins_code.strip():
            reasons.append("MISSING_RIGHTS_INSTRUMENT_INS_CODE")
        dates = {}
        for kind in (EventDateKind.RIGHTS_TRADING_START_DATE, EventDateKind.RIGHTS_TRADING_END_DATE):
            matches = [item for item in event.typed_dates if item.kind is kind]
            if len(matches) != 1:
                reasons.append(f"REQUIRES_EXACTLY_ONE_TYPED_DATE:{kind.value}")
                continue
            typed = matches[0]
            dates[kind] = typed
            if not set(typed.evidence_ids).issubset(set(decision.evidence_ids)):
                reasons.append(f"RIGHTS_TRADING_DECISION_MISSING_DATE_EVIDENCE:{kind.value}")
            if any(ref not in evidence_by_id for ref in typed.evidence_ids):
                reasons.append(f"UNRESOLVED_RIGHTS_TRADING_DATE_EVIDENCE:{kind.value}")
        start, end = dates.get(EventDateKind.RIGHTS_TRADING_START_DATE), dates.get(EventDateKind.RIGHTS_TRADING_END_DATE)
        if start and end and start.value > end.value:
            reasons.append("INVALID_RIGHTS_TRADING_DATE_ORDER")
        if reasons:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        all_ids = set()
        for item in accepted.values():
            all_ids.update(item.evidence_ids)
        for item in dates.values():
            all_ids.update(item.evidence_ids)
        ordered = tuple(sorted(all_ids))
        output = ReviewedRightsTradingMechanics(
            event_id=event.event_id, instrument_hash=event.instrument.identity_hash,
            observation_id=observation.observation_id, decision_id=decision.decision_id,
            rights_instrument_symbol=rights_symbol.strip(),
            rights_instrument_ins_code=rights_ins_code.strip(),
            trading_start_date=start.value, trading_end_date=end.value,
            evidence_ids=ordered,
            evidence_hashes=tuple(sorted({evidence_by_id[x].sha256 for x in ordered})),
        )
        return GateResult(True, event.event_id, dimension, (), None, decision.decision_id, output)

    def approve_cashflow(self, event, observation, records, evidence_refs=()):
        """Approve a CODAL/issuer-evidenced cash dividend without using PA/SC factors."""
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        dimension = DecisionDimension.CASHFLOW
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), dimension,
                              ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        if observation.source_kind not in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}:
            reasons.append("WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")

        evidence_by_id = {}
        for evidence in evidence_refs:
            if not isinstance(evidence, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if evidence.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{evidence.evidence_id}")
            evidence_by_id[evidence.evidence_id] = evidence

        accepted = {}
        for required_dimension in (
            DecisionDimension.EVENT_CLASSIFICATION,
            DecisionDimension.SOURCE_LINK,
            DecisionDimension.EVIDENCE_QUALITY,
            DecisionDimension.CASHFLOW,
        ):
            decision, errors = self._check(records, event.event_id, required_dimension, evidence_by_id)
            reasons.extend(errors)
            if decision is not None:
                accepted[required_dimension] = decision

        self._validate_decision_payloads(accepted, event, observation, reasons)
        ex_dates = [x for x in event.typed_dates if x.kind is EventDateKind.EX_DATE]
        payment_dates = [x for x in event.typed_dates if x.kind is EventDateKind.PAYMENT_DATE]
        if len(ex_dates) != 1:
            reasons.append("REQUIRES_EXACTLY_ONE_EX_DATE")
        if len(payment_dates) != 1:
            reasons.append("REQUIRES_EXACTLY_ONE_PAYMENT_DATE")

        decision = accepted.get(DecisionDimension.CASHFLOW)
        if decision is None:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        payload = decision.payload
        if event.event_type != "CASH_DIVIDEND":
            reasons.append("UNSUPPORTED_CASHFLOW_EVENT_TYPE")
        if payload.get("flow_type") != "CASH_DIVIDEND":
            reasons.append("UNSUPPORTED_CASHFLOW_PAYLOAD_TYPE")
        if len(ex_dates) == 1 and payload.get("entitlement_date") != ex_dates[0].value.isoformat():
            reasons.append("CASHFLOW_ENTITLEMENT_DATE_MISMATCH")
        if len(payment_dates) == 1 and payload.get("payment_date") != payment_dates[0].value.isoformat():
            reasons.append("CASHFLOW_PAYMENT_DATE_MISMATCH")
        if len(ex_dates) == 1 and len(payment_dates) == 1:
            if payment_dates[0].value < ex_dates[0].value:
                reasons.append("PAYMENT_DATE_PRECEDES_ENTITLEMENT_DATE")
            required_date_evidence = set(ex_dates[0].evidence_ids) | set(payment_dates[0].evidence_ids)
            if not required_date_evidence.issubset(set(decision.evidence_ids)):
                reasons.append("CASHFLOW_DECISION_MISSING_DATE_EVIDENCE")

        try:
            amount = Decimal(str(payload["amount_per_share"]))
            if not amount.is_finite() or amount <= 0:
                raise ValueError
        except (KeyError, InvalidOperation, TypeError, ValueError):
            reasons.append("INVALID_OR_MISSING_CASH_DIVIDEND_AMOUNT")
            amount = None
        amount_unit = str(payload.get("amount_unit", "")).strip().upper()
        if amount_unit != "IRR_PER_SHARE":
            reasons.append("UNSUPPORTED_CASHFLOW_AMOUNT_UNIT")
        amount_basis = str(payload.get("amount_basis", "")).strip().upper()
        if amount_basis != "GROSS":
            reasons.append("UNSUPPORTED_CASHFLOW_AMOUNT_BASIS")
        currency = str(payload.get("currency", "")).strip().upper()
        if currency != "IRR":
            reasons.append("UNSUPPORTED_CASHFLOW_CURRENCY")
        direction = str(payload.get("direction", "")).strip().upper()
        if direction != "TO_INVESTOR":
            reasons.append("UNSUPPORTED_CASHFLOW_DIRECTION")

        if reasons or amount is None or len(ex_dates) != 1 or len(payment_dates) != 1:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))

        evidence_ids = set()
        for required_dimension in (
            DecisionDimension.EVENT_CLASSIFICATION,
            DecisionDimension.SOURCE_LINK,
            DecisionDimension.EVIDENCE_QUALITY,
            DecisionDimension.CASHFLOW,
        ):
            evidence_ids.update(accepted[required_dimension].evidence_ids)
        evidence_ids.update(ex_dates[0].evidence_ids)
        evidence_ids.update(payment_dates[0].evidence_ids)
        ordered_ids = tuple(sorted(evidence_ids))
        output = ApprovedCashflow(
            event_id=event.event_id,
            amount_per_share=amount,
            amount_unit=amount_unit,
            amount_basis=amount_basis,
            currency=currency,
            direction=direction,
            entitlement_date=ex_dates[0].value,
            payment_date=payment_dates[0].value,
            decision_id=decision.decision_id,
            instrument_hash=event.instrument.identity_hash,
            observation_id=observation.observation_id,
            evidence_ids=ordered_ids,
            evidence_hashes=tuple(sorted({evidence_by_id[x].sha256 for x in ordered_ids})),
            flow_type="CASH_DIVIDEND",
            policy_version="v7.2",
        )
        return GateResult(True, event.event_id, dimension, (), output.amount_per_share,
                          output.decision_id, output)

    def _approve(self, event: CorporateActionEvent, observation: SourceObservation,
                 records: Iterable[DecisionRecord], evidence_refs: Iterable[EvidenceReference],
                 source_kind: SourceKind, factor_dimension: DecisionDimension, output_type):
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), factor_dimension, ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        evidence_by_id = {}
        for evidence in evidence_refs:
            if not isinstance(evidence, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if evidence.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{evidence.evidence_id}")
            evidence_by_id[evidence.evidence_id] = evidence
        if observation.source_kind is not source_kind:
            reasons.append(f"WRONG_SOURCE_KIND:EXPECTED_{source_kind.value}")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")

        accepted = {}
        for dimension in (*self.COMMON, factor_dimension):
            decision, errors = self._check(records, event.event_id, dimension, evidence_by_id)
            reasons.extend(errors)
            if decision is not None:
                accepted[dimension] = decision

        self._validate_decision_payloads(accepted, event, observation, reasons)
        effective_date = None
        date_decision = accepted.get(DecisionDimension.LEGAL_DATE_MAPPING)
        if date_decision:
            effective_date = self._effective_date(event, date_decision, evidence_by_id, reasons)

        factor_decision = accepted.get(factor_dimension)
        factor = None
        if factor_decision is not None:
            try:
                factor = Decimal(str(factor_decision.payload["factor"]))
                if not factor.is_finite() or factor <= 0:
                    raise ValueError
            except (KeyError, InvalidOperation, TypeError, ValueError):
                reasons.append(f"INVALID_OR_MISSING_FACTOR:{factor_dimension.value}")
                factor = None

        if reasons or factor_decision is None or factor is None or effective_date is None:
            return GateResult(False, event.event_id, factor_dimension, tuple(dict.fromkeys(reasons)))
        evidence_ids = set()
        for dimension in (*self.COMMON, factor_dimension):
            evidence_ids.update(accepted[dimension].evidence_ids)
        ordered_evidence_ids = tuple(sorted(evidence_ids))
        evidence_hashes = tuple(sorted({evidence_by_id[eid].sha256 for eid in ordered_evidence_ids}))
        output = output_type(
            event.event_id, factor, factor_decision.decision_id, event.instrument.identity_hash,
            observation.observation_id, effective_date, ordered_evidence_ids, evidence_hashes,
            self.POLICY_VERSION,
        )
        return GateResult(True, event.event_id, factor_dimension, (), output.factor,
                          output.decision_id, output)

    def review_capital_increase_allocation(self, event, observation, records, evidence_refs=()):
        """Review paid/free/mixed share allocation independently from funding sources."""
        records, evidence_refs = tuple(records), tuple(evidence_refs)
        dimension = DecisionDimension.CAPITAL_INCREASE_ALLOCATION
        reasons = []
        if not isinstance(event, CorporateActionEvent) or not isinstance(observation, SourceObservation):
            return GateResult(False, getattr(event, "event_id", ""), dimension,
                              ("INVALID_EVENT_OR_OBSERVATION_TYPE",))
        if event.event_type != "CAPITAL_INCREASE":
            reasons.append("UNSUPPORTED_CAPITAL_INCREASE_ALLOCATION_EVENT_TYPE")
        if observation.source_kind not in {SourceKind.CODAL, SourceKind.ISSUER_NOTICE}:
            reasons.append("WRONG_SOURCE_KIND:EXPECTED_CODAL_OR_ISSUER_NOTICE")
        if observation.observation_id not in event.source_observation_ids:
            reasons.append("OBSERVATION_NOT_LINKED_TO_EVENT")
        if observation.instrument != event.instrument:
            reasons.append("INSTRUMENT_IDENTITY_MISMATCH")
        evidence_by_id = {}
        for item in evidence_refs:
            if not isinstance(item, EvidenceReference):
                reasons.append("INVALID_EVIDENCE_REFERENCE_TYPE")
                continue
            if item.evidence_id in evidence_by_id:
                reasons.append(f"DUPLICATE_EVIDENCE_ID:{item.evidence_id}")
            evidence_by_id[item.evidence_id] = item
        accepted = {}
        for required in (DecisionDimension.EVENT_CLASSIFICATION, DecisionDimension.SOURCE_LINK,
                         DecisionDimension.EVIDENCE_QUALITY, dimension):
            decision, errors = self._check(records, event.event_id, required, evidence_by_id)
            reasons.extend(errors)
            if decision is not None:
                accepted[required] = decision
        self._validate_decision_payloads(accepted, event, observation, reasons)
        decision = accepted.get(dimension)
        if decision is None:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        payload = decision.payload

        def quantity(key):
            try:
                value = Decimal(str(payload[key]))
                if not value.is_finite() or value < 0 or value != value.to_integral_value():
                    raise ValueError
                return value
            except (KeyError, InvalidOperation, TypeError, ValueError):
                reasons.append(f"INVALID_OR_MISSING_ALLOCATION_QUANTITY:{key}")
                return None

        paid = quantity("paid_shares")
        free = quantity("free_shares")
        total = quantity("total_new_shares")
        numerator = quantity("entitlement_numerator")
        denominator = quantity("entitlement_denominator")
        if numerator == 0 or denominator == 0:
            reasons.append("INVALID_ALLOCATION_ENTITLEMENT_RATIO")
        if paid is not None and free is not None and total is not None:
            if total <= 0 or paid + free != total:
                reasons.append("PAID_FREE_SHARES_DO_NOT_RECONCILE_TO_TOTAL")
        price = None
        raw_price = payload.get("subscription_price_irr")
        if paid is not None and paid > 0:
            try:
                price = Decimal(str(raw_price))
                if not price.is_finite() or price <= 0:
                    raise ValueError
            except (InvalidOperation, TypeError, ValueError):
                reasons.append("PAID_ALLOCATION_REQUIRES_POSITIVE_SUBSCRIPTION_PRICE")
                price = None
        elif raw_price is not None:
            reasons.append("FREE_ONLY_ALLOCATION_MUST_NOT_DECLARE_SUBSCRIPTION_PRICE")

        component_ids = set()
        component_refs = {}
        for field in ("paid", "free"):
            key = f"{field}_evidence_ids"
            refs = payload.get(key)
            if not isinstance(refs, (list, tuple)) or not refs:
                reasons.append(f"MISSING_ALLOCATION_COMPONENT_EVIDENCE:{field}")
                refs = ()
            refs = tuple(str(x).strip() for x in refs)
            if any(not x for x in refs) or len(set(refs)) != len(refs):
                reasons.append(f"INVALID_ALLOCATION_COMPONENT_EVIDENCE:{field}")
            if not set(refs).issubset(set(decision.evidence_ids)):
                reasons.append(f"ALLOCATION_COMPONENT_EVIDENCE_NOT_COVERED:{field}")
            if any(x not in evidence_by_id for x in refs):
                reasons.append(f"UNRESOLVED_ALLOCATION_COMPONENT_EVIDENCE:{field}")
            component_refs[key] = refs
            component_ids.update(refs)
        if reasons:
            return GateResult(False, event.event_id, dimension, tuple(dict.fromkeys(reasons)))
        all_ids = set()
        for item in accepted.values():
            all_ids.update(item.evidence_ids)
        all_ids.update(component_ids)
        ordered = tuple(sorted(all_ids))
        output = ReviewedCapitalIncreaseAllocation(
            event_id=event.event_id, instrument_hash=event.instrument.identity_hash,
            observation_id=observation.observation_id, decision_id=decision.decision_id,
            paid_shares=paid, free_shares=free, total_new_shares=total,
            subscription_price_irr=price, entitlement_numerator=numerator,
            entitlement_denominator=denominator,
            paid_evidence_ids=component_refs["paid_evidence_ids"],
            free_evidence_ids=component_refs["free_evidence_ids"],
            evidence_ids=ordered,
            evidence_hashes=tuple(sorted({evidence_by_id[x].sha256 for x in ordered})),
        )
        return GateResult(True, event.event_id, dimension, (), None, decision.decision_id, output)

