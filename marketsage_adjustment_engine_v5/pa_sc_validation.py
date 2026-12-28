"""Independent validation of TSETMC PA and SC records against structured evidence.

This module does not adjust prices or volumes. It validates source records and
reconstructs the theoretical ex-right price for mixed paid/free capital increases.
It deliberately does not parse free-text Ledger notes.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from typing import Any, Iterable, Mapping


ZERO = Decimal("0")
ONE = Decimal("1")


class ValidationInputError(ValueError):
    """Raised when an input payload is structurally invalid."""


def _decimal(value: Any, field: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValidationInputError(f"{field}: expected a numeric value")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationInputError(f"{field}: invalid decimal value {value!r}") from exc
    if not result.is_finite():
        raise ValidationInputError(f"{field}: value must be finite")
    return result


def _positive_decimal(value: Any, field: str) -> Decimal:
    result = _decimal(value, field)
    if result <= ZERO:
        raise ValidationInputError(f"{field}: value must be greater than zero")
    return result


def _date8(value: Any, field: str) -> str:
    raw = str(value or "").strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        raw = raw.replace("-", "")
    if len(raw) != 8 or not raw.isdigit():
        raise ValidationInputError(f"{field}: expected YYYYMMDD or YYYY-MM-DD, got {value!r}")
    return raw


def _iso_date(value: Any, field: str) -> str:
    compact = _date8(value, field)
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _as_int_exact(value: Any, field: str) -> int:
    number = _decimal(value, field)
    integral = number.to_integral_value()
    if number != integral:
        raise ValidationInputError(f"{field}: expected an integer share count, got {value!r}")
    return int(integral)


def _index_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    expected_ins_code: str,
    date_field: str,
    value_label: str,
) -> dict[str, list[Mapping[str, Any]]]:
    indexed: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        row_ins_code = str(row.get("insCode", "")).strip()
        if row_ins_code != expected_ins_code:
            continue
        date = _date8(row.get(date_field), f"{value_label}.{date_field}")
        indexed.setdefault(date, []).append(row)
    return indexed


def _one(index: Mapping[str, list[Mapping[str, Any]]], date: str) -> tuple[Mapping[str, Any] | None, str]:
    found = index.get(date, [])
    if len(found) == 1:
        return found[0], "ONE_RECORD"
    if not found:
        return None, "MISSING"
    return None, "DUPLICATE"


def validate_pa_sc_cases(
    *,
    price_adjust_rows: Iterable[Mapping[str, Any]],
    share_change_rows: Iterable[Mapping[str, Any]],
    ledger_rows: Iterable[Mapping[str, Any]],
    evidence_cases: Mapping[str, Any],
    expected_ins_code: str,
    price_precision_policy: str = "floor_to_integer_irr",
) -> dict[str, Any]:
    """Validate PA/SC source records for explicitly linked evidence cases.

    ``evidence_cases`` must contain an ``events`` list. Each case supplies
    structured old/new/paid share counts and an explicit ``ledger_event_id``.
    Ledger free-text notes are never parsed or used as numeric evidence.

    The supported price precision policy is ``floor_to_integer_irr``. This
    reproduces the observed source convention for the five supplied Foolad
    cases; it is a configurable validation assumption, not a universal claim
    about every exchange, symbol, or historical period.
    """
    if price_precision_policy != "floor_to_integer_irr":
        raise ValidationInputError(
            "unsupported price_precision_policy; supported: floor_to_integer_irr"
        )

    expected_ins_code = str(expected_ins_code).strip()
    if not expected_ins_code:
        raise ValidationInputError("expected_ins_code must not be blank")

    cases = evidence_cases.get("events")
    if not isinstance(cases, list) or not cases:
        raise ValidationInputError("evidence_cases.events must be a non-empty list")

    pa_by_date = _index_rows(
        price_adjust_rows,
        expected_ins_code=expected_ins_code,
        date_field="dEven",
        value_label="price_adjust",
    )
    sc_by_date = _index_rows(
        share_change_rows,
        expected_ins_code=expected_ins_code,
        date_field="dEven",
        value_label="share_change",
    )

    ledger_by_id: dict[str, list[Mapping[str, Any]]] = {}
    for row in ledger_rows:
        event_id = str(row.get("event_id", "")).strip()
        if event_id:
            ledger_by_id.setdefault(event_id, []).append(row)

    results: list[dict[str, Any]] = []
    normalized_for_chain: list[tuple[str, int, int, dict[str, Any]]] = []

    for case in cases:
        event_id = str(case.get("ledger_event_id", "")).strip()
        event_date = _iso_date(case.get("event_date"), "evidence.event_date")
        d_even = _date8(case.get("d_even"), "evidence.d_even")
        date_match = event_date == f"{d_even[:4]}-{d_even[4:6]}-{d_even[6:8]}"

        old_evidence = _as_int_exact(case.get("old_shares"), "evidence.old_shares")
        new_evidence = _as_int_exact(case.get("new_shares"), "evidence.new_shares")
        paid_evidence = _as_int_exact(case.get("paid_shares"), "evidence.paid_shares")
        subscription_price = _positive_decimal(
            case.get("subscription_price_irr", 1000), "evidence.subscription_price_irr"
        )
        if old_evidence <= 0 or new_evidence <= old_evidence:
            raise ValidationInputError(f"{event_id}: invalid old/new share-count relationship")
        if paid_evidence < 0 or paid_evidence > (new_evidence - old_evidence):
            raise ValidationInputError(f"{event_id}: paid_shares is outside the capital-increase range")

        result: dict[str, Any] = {
            "event_date": event_date,
            "source_dEven": d_even,
            "ledger_event_id": event_id,
            "source_ins_code": expected_ins_code,
            "date_match": "EXACT" if date_match else "MISMATCH",
            "old_shares_evidence": old_evidence,
            "new_shares_evidence": new_evidence,
            "paid_shares_evidence": paid_evidence,
            "subscription_price_irr": str(subscription_price),
            "evidence_basis": case.get("evidence_basis", "NOT_SPECIFIED"),
            "price_factor_source": "TSETMC_PRICE_ADJUST_PA",
            "volume_factor_source": "TSETMC_SHARE_CHANGE_SC",
            "price_and_volume_factors_multiplied_together": False,
            "legal_event_verification": "USER_SUPPLIED_PRIOR_DOCUMENTS_NOT_RECHECKED_IN_THIS_RUN",
        }

        ledger_matches = ledger_by_id.get(event_id, [])
        ledger_ok = len(ledger_matches) == 1
        ledger_date_match = False
        if ledger_ok:
            ledger = ledger_matches[0]
            ledger_type = str(ledger.get("event_type", "")).strip().lower()
            ledger_date = _iso_date(
                ledger.get("event_date_gregorian"), f"ledger[{event_id}].event_date_gregorian"
            )
            ledger_date_match = ledger_date == event_date
            result["ledger_event_type"] = ledger_type
            result["ledger_event_date_gregorian"] = ledger_date
            result["ledger_status"] = ledger.get("status", "")
            result["ledger_event_id_match"] = "EXACT"
            result["ledger_type_match"] = "EXACT" if ledger_type == "capital_increase" else "MISMATCH"
        else:
            result["ledger_event_id_match"] = "MISSING" if not ledger_matches else "DUPLICATE"
            result["ledger_type_match"] = "NOT_EVALUATED"
        result["ledger_date_match"] = "EXACT" if ledger_date_match else "MISMATCH"

        pa_row, pa_state = _one(pa_by_date, d_even)
        sc_row, sc_state = _one(sc_by_date, d_even)
        result["pa_source_record_count_status"] = pa_state
        result["sc_source_record_count_status"] = sc_state

        pa_ok = False
        if pa_row is not None:
            source_close = _positive_decimal(pa_row.get("pClosing"), "PA.pClosing")
            reference_price = _positive_decimal(
                pa_row.get("pClosingNotAdjusted"), "PA.pClosingNotAdjusted"
            )
            source_pa = source_close / reference_price
            theoretical_post_price = (
                Decimal(old_evidence) * reference_price
                + Decimal(paid_evidence) * subscription_price
            ) / Decimal(new_evidence)
            floored_theoretical = theoretical_post_price.to_integral_value(rounding=ROUND_FLOOR)
            if source_close == theoretical_post_price:
                price_formula_status = "MATCH_EXACT"
            elif source_close == floored_theoretical and ZERO <= theoretical_post_price - source_close < ONE:
                price_formula_status = "MATCH_FLOOR_TO_INTEGER"
            else:
                price_formula_status = "MISMATCH"
            theoretical_pa = theoretical_post_price / reference_price
            result.update({
                "pa_source_pClosing": str(source_close),
                "pa_source_pClosingNotAdjusted": str(reference_price),
                "pa_source_factor": str(source_pa),
                "theoretical_post_price_irr": str(theoretical_post_price),
                "theoretical_post_price_floor_irr": str(floored_theoretical),
                "theoretical_pa_factor": str(theoretical_pa),
                "pa_factor_difference_source_minus_theoretical": str(source_pa - theoretical_pa),
                "source_integer_rounding_gap_irr": str(theoretical_post_price - source_close),
                "price_formula_status": price_formula_status,
            })
            pa_ok = price_formula_status in {"MATCH_EXACT", "MATCH_FLOOR_TO_INTEGER"}

        sc_ok = False
        if sc_row is not None:
            sc_old = _as_int_exact(sc_row.get("numberOfShareOld"), "SC.numberOfShareOld")
            sc_new = _as_int_exact(sc_row.get("numberOfShareNew"), "SC.numberOfShareNew")
            sc_factor = Decimal(sc_old) / Decimal(sc_new)
            chain_match = sc_old == old_evidence and sc_new == new_evidence
            result.update({
                "source_sc_event_id": sc_row.get("idn"),
                "old_shares_source": sc_old,
                "new_shares_source": sc_new,
                "share_normalization_factor": str(sc_factor),
                "share_chain_match": "EXACT" if chain_match else "MISMATCH",
            })
            sc_ok = chain_match

        event_ok = (
            date_match
            and ledger_ok
            and ledger_date_match
            and result.get("ledger_type_match") == "EXACT"
            and pa_state == "ONE_RECORD"
            and sc_state == "ONE_RECORD"
            and pa_ok
            and sc_ok
        )
        result["source_reconciliation"] = "MATCHED" if event_ok else "REVIEW_REQUIRED"
        result["price_validation_status"] = (
            "PRICE_FORMULA_VALIDATED_TO_SOURCE_INTEGER_PRECISION" if pa_ok else "NOT_VALIDATED"
        )
        result["volume_validation_status"] = "SHARE_CHAIN_MATCHED" if sc_ok else "NOT_VALIDATED"
        result["separation_status"] = (
            "PA_SC_SEPARATION_CONFIRMED" if event_ok else "NOT_CONFIRMED"
        )
        result["overall_status"] = "PASS_RESEARCH_VALIDATION" if event_ok else "FAIL_REVIEW_REQUIRED"
        results.append(result)
        normalized_for_chain.append((event_date, old_evidence, new_evidence, result))

    normalized_for_chain.sort(key=lambda item: item[0])
    for index, (_, old_shares, new_shares, result) in enumerate(normalized_for_chain):
        if index == 0:
            result["chronological_share_chain_match"] = "FIRST_CASE"
        else:
            previous_new = normalized_for_chain[index - 1][2]
            match = previous_new == old_shares
            result["chronological_share_chain_match"] = "EXACT" if match else "MISMATCH"
            if not match:
                result["overall_status"] = "FAIL_REVIEW_REQUIRED"
                result["source_reconciliation"] = "REVIEW_REQUIRED"

    passed = sum(1 for row in results if row["overall_status"] == "PASS_RESEARCH_VALIDATION")
    chain_links = [
        row["chronological_share_chain_match"]
        for row in results
        if row["chronological_share_chain_match"] != "FIRST_CASE"
    ]
    return {
        "schema_version": "1.0",
        "symbol": evidence_cases.get("symbol", ""),
        "ins_code": expected_ins_code,
        "validation_scope": "PA_SC_MIXED_CAPITAL_INCREASE_FORMULA_AND_SOURCE_RECONCILIATION",
        "price_precision_policy": price_precision_policy,
        "event_count": len(results),
        "passed_event_count": passed,
        "failed_event_count": len(results) - passed,
        "chronological_share_chain_status": (
            "EXACT" if all(value == "EXACT" for value in chain_links) else "MISMATCH"
        ),
        "production_approval": False,
        "total_return_computed": False,
        "methodology_notes": [
            "PA is validated as the price-adjustment source; SC is validated as the share-count/volume source.",
            "PA and SC are never multiplied together to produce a price factor.",
            "Theoretical ex-right price = (old_shares * reference_price + paid_shares * subscription_price) / new_shares.",
            "The floor-to-integer-IRR rule is validated for these five Foolad cases only; do not assume it universally.",
            "Ledger notes are not parsed. Numeric old/new/paid share counts come from explicit structured evidence cases.",
            "Date and source-record reconciliation does not independently prove every legal date or legal classification.",
            "This module validates factors; it does not create adjusted OHLCV or Total Return outputs.",
        ],
        "events": results,
    }
