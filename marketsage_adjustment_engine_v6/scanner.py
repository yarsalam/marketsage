from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping

from .canonical import normalize_date, normalized_integer, sha256_value
from .decisions import read_decision_chain, resolve_subject_status
from .manual_events import read_manual_event_chain


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object at root: {path}")
    return value


def _rows(value: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError(f"{label}: expected a JSON array")
    if any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{label}: every array item must be an object")
    return value


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


_A0_COLUMNS = (
    "date",
    "high",
    "low",
    "open",
    "pDrCotVal",
    "volume",
    "pClosing",
)


def _read_a0(
    path: Path,
) -> tuple[list[dict[str, Any]], set[str], str, int, int]:
    """
    Read A0 in either header-based CSV format or headerless
    positional format.

    Historical Foolad A0 format:
      - comma between fields
      - semicolon between records
      - no header
      - seven fields per record
    """
    content = path.read_text(encoding="utf-8-sig")

    if not content.strip():
        return [], set(), "EMPTY", 1, len(_A0_COLUMNS)

    # Convert compact semicolon-separated records into CSV lines.
    normalized_content = content.replace(";", "\n")

    parsed_rows = [
        [value.strip() for value in row]
        for row in csv.reader(io.StringIO(normalized_content))
        if row and any(value.strip() for value in row)
    ]

    if not parsed_rows:
        return [], set(), "EMPTY", 1, len(_A0_COLUMNS)

    first_row = parsed_rows[0]

    # Header-based format.
    if set(_A0_COLUMNS).issubset(set(first_row)):
        headers = first_row
        rows: list[dict[str, Any]] = []

        for values in parsed_rows[1:]:
            row = {
                name: values[index] if index < len(values) else ""
                for index, name in enumerate(headers)
            }
            row["__field_count"] = str(len(values))
            rows.append(row)

        input_format = (
            "HEADERED_SEMICOLON_RECORDS"
            if ";" in content
            else "HEADERED_CSV"
        )

        return rows, set(headers), input_format, 2, len(headers)

    # Headerless positional format.
    rows = []

    for values in parsed_rows:
        row = {
            name: values[index] if index < len(values) else ""
            for index, name in enumerate(_A0_COLUMNS)
        }
        row["__field_count"] = str(len(values))
        rows.append(row)

    input_format = (
        "HEADERLESS_SEMICOLON_RECORDS"
        if ";" in content
        else "HEADERLESS_CSV_ROWS"
    )

    return rows, set(_A0_COLUMNS), input_format, 1, len(_A0_COLUMNS)


def _source_observation(
    *, symbol: str, ins_code: str, source_type: str, source_path: str,
    source_index: int, row: Mapping[str, Any], date_value: Any,
) -> dict[str, Any]:
    date_iso = normalize_date(date_value, f"{source_type}.dEven")
    fingerprint = sha256_value(dict(row))
    normalized_key_parts: list[str] = [source_type, ins_code, date_iso]
    native_id = None
    native_id_usable = False
    if source_type == "SC":
        from decimal import Decimal, InvalidOperation
        native_id = row.get("idn")
        try:
            old = normalized_integer(row.get("numberOfShareOld"), "numberOfShareOld")
            new = normalized_integer(row.get("numberOfShareNew"), "numberOfShareNew")
            normalized_key_parts.extend([old, new])
        except ValueError:
            normalized_key_parts.extend(["INVALID_OLD", "INVALID_NEW"])
        try:
            native_number = Decimal(str(native_id))
            native_id_usable = native_number.is_finite() and native_number == native_number.to_integral_value() and native_number != 0
        except (InvalidOperation, ValueError, TypeError):
            native_id_usable = False
    elif source_type == "PA":
        from decimal import Decimal, InvalidOperation
        def decimal_key(value: Any) -> str:
            try:
                number = Decimal(str(value))
                return format(number.normalize(), "f") if number.is_finite() else str(value)
            except (InvalidOperation, ValueError, TypeError):
                return str(value)
        normalized_key_parts.extend([
            decimal_key(row.get("pClosing", "")),
            decimal_key(row.get("pClosingNotAdjusted", "")),
            str(row.get("corporateTypeCode", "")),
            str(row.get("instrument", "")),
        ])
    elif source_type == "LEDGER":
        normalized_key_parts.append(str(row.get("event_id", "")))

    source_record_key = "|".join(normalized_key_parts)
    subject_key = sha256_value({
        "symbol": symbol, "ins_code": ins_code,
        "source_record_key": source_record_key,
        "source_record_fingerprint": fingerprint,
    })
    observation_id = sha256_value({
        "source_path": source_path, "source_row_index": source_index,
        "source_record_fingerprint": fingerprint,
    })
    quality = "AUTO_VALIDATED"
    issues: list[str] = []
    if source_type in {"PA", "SC"} and str(row.get("insCode", "")).strip() != ins_code:
        quality = "QUARANTINED"
        issues.append("INS_CODE_MISMATCH")
    if source_type == "SC":
        try:
            old = normalized_integer(row.get("numberOfShareOld"), "numberOfShareOld")
            new = normalized_integer(row.get("numberOfShareNew"), "numberOfShareNew")
            if int(old) <= 0 or int(new) <= 0 or int(new) == int(old):
                quality = "QUARANTINED"
                issues.append("INVALID_SHARE_TRANSITION")
        except ValueError:
            quality = "QUARANTINED"
            issues.append("INVALID_SHARE_COUNTS")
        if not native_id_usable:
            issues.append("NATIVE_ID_UNUSABLE_COMPOSITE_KEY_USED")
    if source_type == "PA":
        try:
            from decimal import Decimal
            p_close = Decimal(str(row.get("pClosing")))
            p_unadjusted = Decimal(str(row.get("pClosingNotAdjusted")))
            if not p_close.is_finite() or not p_unadjusted.is_finite() or p_close <= 0 or p_unadjusted <= 0:
                raise ValueError
        except Exception:
            quality = "QUARANTINED"
            issues.append("INVALID_PA_PRICE_FIELDS")
    if source_type == "LEDGER":
        if not str(row.get("event_id", "")).strip():
            quality = "QUARANTINED"
            issues.append("MISSING_LEDGER_EVENT_ID")
        if not str(row.get("event_type", "")).strip():
            quality = "QUARANTINED"
            issues.append("MISSING_LEDGER_EVENT_TYPE")

    return {
        "candidate_id": observation_id[:24],
        "source_observation_id": observation_id,
        "subject_key": subject_key,
        "symbol": symbol,
        "ins_code": ins_code,
        "event_date": date_iso,
        "source_type": source_type,
        "source_path": source_path,
        "source_row_index": source_index,
        "source_record_fingerprint": fingerprint,
        "source_record_key": source_record_key,
        "source_native_id": native_id,
        "source_native_id_usable": native_id_usable,
        "source_validation_status": quality,
        "source_validation_issues": issues,
        "event_type_claimed": row.get("event_type") if source_type == "LEDGER" else None,
        "ledger_event_id": row.get("event_id") if source_type == "LEDGER" else None,
        "event_resolution_status": "REVIEW_REQUIRED" if quality == "AUTO_VALIDATED" else quality,
        "decision_ids": [],
        "source_date_field": "dEven",
        "source_date_semantics": "TSETMC_D_EVEN_CLAIM_NOT_LEGAL_DATE_EQUIVALENCE",
        "linkage_rule": "SOURCE_RECORD_ONLY_NOT_LINKED_TO_OTHER_DATED_RECORDS",
    }


def _quarantined_source_observation(
    *, symbol: str, ins_code: str, source_type: str, source_path: str,
    source_index: int, row: Mapping[str, Any], issue: str,
) -> dict[str, Any]:
    fingerprint = sha256_value(dict(row))
    subject_key = sha256_value({
        "symbol": symbol, "ins_code": ins_code, "source_type": source_type,
        "source_path": source_path, "source_index": source_index,
        "fingerprint": fingerprint,
    })
    observation_id = sha256_value({
        "source_path": source_path, "source_row_index": source_index,
        "source_record_fingerprint": fingerprint,
    })
    return {
        "candidate_id": observation_id[:24], "source_observation_id": observation_id, "subject_key": subject_key,
        "symbol": symbol, "ins_code": ins_code, "event_date": None,
        "source_type": source_type, "source_path": source_path,
        "source_row_index": source_index, "source_record_fingerprint": fingerprint,
        "source_record_key": f"{source_type}|{ins_code}|INVALID_DATE|{fingerprint}",
        "source_native_id": row.get("idn") if source_type == "SC" else None,
        "source_native_id_usable": False,
        "source_validation_status": "QUARANTINED",
        "source_validation_issues": [issue],
        "event_type_claimed": None, "ledger_event_id": None,
        "event_resolution_status": "QUARANTINED", "decision_ids": [],
        "source_date_field": "dEven",
        "source_date_semantics": "INVALID_OR_UNVERIFIED_TSETMC_DATE",
        "linkage_rule": "SOURCE_RECORD_WITH_INVALID_DATE",
    }


def _a0_inventory(path: Path) -> dict[str, Any]:
    rows, fields, input_format, first_row_number, expected_width = _read_a0(path)

    required = set(_A0_COLUMNS)
    missing_fields = sorted(required - fields)

    dates: list[str] = []
    invalid_dates = 0
    duplicate_dates: list[str] = []
    seen: set[str] = set()
    non_positive_volume = 0
    bad_numeric_rows = 0
    malformed_column_count_rows = 0

    for index, row in enumerate(rows, first_row_number):
        try:
            actual_width = int(row.get("__field_count", expected_width))
            if actual_width != expected_width:
                malformed_column_count_rows += 1
        except (TypeError, ValueError):
            malformed_column_count_rows += 1

        try:
            day = normalize_date(row.get("date"), f"A0 row {index}.date")
            dates.append(day)

            if day in seen:
                duplicate_dates.append(day)

            seen.add(day)

        except ValueError:
            invalid_dates += 1

        try:
            from decimal import Decimal

            values = [
                Decimal(str(row.get(key, "")))
                for key in (
                    "high",
                    "low",
                    "open",
                    "pDrCotVal",
                    "volume",
                    "pClosing",
                )
            ]

            if any(not value.is_finite() for value in values):
                raise ValueError("Non-finite numeric value")

            if values[-2] <= 0:
                non_positive_volume += 1

        except Exception:
            bad_numeric_rows += 1

    return {
        "path": str(path),
        "row_count": len(rows),
        "input_format": input_format,
        "expected_column_count": expected_width,
        "malformed_column_count_rows": malformed_column_count_rows,
        "required_columns_present": not missing_fields,
        "missing_columns": missing_fields,
        "first_date": min(dates) if dates else None,
        "last_date": max(dates) if dates else None,
        "invalid_date_rows": invalid_dates,
        "duplicate_trading_dates": sorted(set(duplicate_dates)),
        "non_positive_volume_rows": non_positive_volume,
        "bad_numeric_rows": bad_numeric_rows,
        "coverage_mode": "FULL_FILE_NO_DATE_OR_EVENT_LIMIT",
    }


def _generic_json_shape(path: Path) -> dict[str, Any]:
    value = _read_json(path)
    return {
        "path": str(path),
        "root_keys": sorted(value.keys()),
        "root_array_counts": {key: len(item) for key, item in value.items() if isinstance(item, list)},
        "note": "Shape inventory only; this file is not used to infer corporate-action classification.",
    }


def build_scan(
    *, symbol: str, ins_code: str, a0_path: Path, pa_path: Path | None,
    sc_path: Path | None, ledger_path: Path | None, daily_json_path: Path | None,
    decisions_path: Path | None, manual_events_path: Path | None = None,
) -> dict[str, Any]:
    if not symbol.strip() or not ins_code.strip():
        raise ValueError("symbol and ins_code are required")
    a0 = _a0_inventory(a0_path)
    candidates: list[dict[str, Any]] = []
    source_counts: Counter[str] = Counter()
    source_file_counts: dict[str, dict[str, int]] = {}
    source_date_types: dict[str, set[str]] = defaultdict(set)

    if pa_path:
        pa_payload = _read_json(pa_path)
        pa_rows = _rows(pa_payload.get("priceAdjust"), "priceAdjust")
        source_file_counts["PA"] = {"total_rows": len(pa_rows), "target_ins_code_rows": 0, "other_ins_code_rows": 0}
        for index, row in enumerate(pa_rows):
            if str(row.get("insCode", "")).strip() != ins_code:
                source_file_counts["PA"]["other_ins_code_rows"] += 1
                continue
            source_file_counts["PA"]["target_ins_code_rows"] += 1
            try:
                obs = _source_observation(
                    symbol=symbol, ins_code=ins_code, source_type="PA", source_path=str(pa_path),
                    source_index=index, row=row, date_value=row.get("dEven"),
                )
            except ValueError:
                obs = _quarantined_source_observation(
                    symbol=symbol, ins_code=ins_code, source_type="PA", source_path=str(pa_path),
                    source_index=index, row=row, issue="INVALID_OR_MISSING_D_EVEN",
                )
            candidates.append(obs)
            source_counts["PA"] += 1
            if obs["event_date"]:
                source_date_types[obs["event_date"]].add("PA")

    if sc_path:
        sc_payload = _read_json(sc_path)
        sc_rows = _rows(sc_payload.get("instrumentShareChange"), "instrumentShareChange")
        source_file_counts["SC"] = {"total_rows": len(sc_rows), "target_ins_code_rows": 0, "other_ins_code_rows": 0}
        for index, row in enumerate(sc_rows):
            if str(row.get("insCode", "")).strip() != ins_code:
                source_file_counts["SC"]["other_ins_code_rows"] += 1
                continue
            source_file_counts["SC"]["target_ins_code_rows"] += 1
            try:
                obs = _source_observation(
                    symbol=symbol, ins_code=ins_code, source_type="SC", source_path=str(sc_path),
                    source_index=index, row=row, date_value=row.get("dEven"),
                )
            except ValueError:
                obs = _quarantined_source_observation(
                    symbol=symbol, ins_code=ins_code, source_type="SC", source_path=str(sc_path),
                    source_index=index, row=row, issue="INVALID_OR_MISSING_D_EVEN",
                )
            candidates.append(obs)
            source_counts["SC"] += 1
            if obs["event_date"]:
                source_date_types[obs["event_date"]].add("SC")

    if ledger_path:
        ledger_rows = _read_csv(ledger_path)
        for index, row in enumerate(ledger_rows):
            date_value = row.get("event_date_gregorian")
            try:
                obs = _source_observation(
                    symbol=symbol, ins_code=ins_code, source_type="LEDGER", source_path=str(ledger_path),
                    source_index=index, row=row, date_value=date_value,
                )
            except ValueError:
                # Keep malformed Ledger evidence visible instead of silently dropping it.
                obs = {
                    "candidate_id": sha256_value({"ledger_row": row, "index": index})[:24],
                    "subject_key": sha256_value({"symbol": symbol, "ledger_row": row, "index": index}),
                    "symbol": symbol, "ins_code": ins_code, "event_date": None,
                    "source_type": "LEDGER", "source_path": str(ledger_path),
                    "source_row_index": index, "source_record_fingerprint": sha256_value(row),
                    "source_record_key": str(row.get("event_id", "")),
                    "source_native_id": row.get("event_id"), "source_native_id_usable": bool(row.get("event_id")),
                    "source_validation_status": "QUARANTINED", "source_validation_issues": ["INVALID_OR_MISSING_GREGORIAN_DATE"],
                    "event_type_claimed": row.get("event_type"), "ledger_event_id": row.get("event_id"),
                    "event_resolution_status": "QUARANTINED", "decision_ids": [],
                    "linkage_rule": "LEDGER_ROW_WITHOUT_VALID_GREGORIAN_DATE",
                }
            obs["source_date_field"] = "event_date_gregorian"
            obs["source_date_semantics"] = "LEDGER_FIELD_SEMANTICS_UNVERIFIED_NOT_ASSUMED_LEGAL_DATE"
            candidates.append(obs)
            source_counts["LEDGER"] += 1
            if obs["event_date"]:
                source_date_types[obs["event_date"]].add("LEDGER")

    manual_event_log_present = bool(manual_events_path and manual_events_path.is_file())
    manual_event_records = read_manual_event_chain(manual_events_path) if manual_event_log_present else []
    for index, record in enumerate(manual_event_records):
        if str(record.get("symbol", "")).strip() != symbol or str(record.get("ins_code", "")).strip() != ins_code:
            continue
        raw_dates = record.get("dates", [])
        eligible_dates = [
            item for item in raw_dates
            if isinstance(item, Mapping)
            and str(item.get("calendar", "")).upper() == "GREGORIAN"
            and str(item.get("date_type", "")).upper() in {
                "TSETMC_D_EVEN", "PRICE_EFFECTIVE", "EX_DATE", "EFFECTIVE_DATE"
            }
        ]
        event_date = None
        date_issue = None
        if len(eligible_dates) == 1:
            try:
                event_date = normalize_date(eligible_dates[0].get("date_value"), "manual_event.effective_date")
            except ValueError:
                date_issue = "INVALID_TYPED_EFFECTIVE_DATE"
        elif len(eligible_dates) > 1:
            date_issue = "MULTIPLE_EFFECTIVE_DATE_CANDIDATES_REQUIRE_REVIEW"
        fingerprint = str(record.get("record_hash") or sha256_value(record))
        subject_key = sha256_value({
            "symbol": symbol, "ins_code": ins_code,
            "manual_event_id": record.get("manual_event_id"),
            "manual_event_fingerprint": fingerprint,
        })
        observation_id = sha256_value({
            "manual_event_id": record.get("manual_event_id"),
            "manual_event_fingerprint": fingerprint,
            "registry_row_index": index,
        })
        issues = [date_issue] if date_issue else []
        source_quality = "QUARANTINED" if date_issue == "INVALID_TYPED_EFFECTIVE_DATE" else "AUTO_VALIDATED"
        candidate = {
            "candidate_id": observation_id[:24],
            "source_observation_id": observation_id,
            "subject_key": subject_key,
            "symbol": symbol,
            "ins_code": ins_code,
            "event_date": event_date,
            "source_type": "MANUAL_EVENT",
            "source_path": str(manual_events_path),
            "source_row_index": index,
            "source_record_fingerprint": fingerprint,
            "source_record_key": f"MANUAL_EVENT|{record.get('manual_event_id', '')}",
            "source_native_id": record.get("manual_event_id"),
            "source_native_id_usable": bool(record.get("manual_event_id")),
            "source_validation_status": source_quality,
            "source_validation_issues": issues,
            "event_type_claimed": record.get("event_type_claimed"),
            "ledger_event_id": None,
            "manual_event_id": record.get("manual_event_id"),
            "event_dates": raw_dates,
            "facts": record.get("facts", {}),
            "evidence_refs": record.get("evidence_refs", []),
            "registered_by": record.get("actor"),
            "registration_rationale": record.get("rationale"),
            "event_resolution_status": "QUARANTINED" if source_quality == "QUARANTINED" else "REVIEW_REQUIRED",
            "decision_ids": [],
            "source_date_field": "dates[]_typed_effective_date",
            "source_date_semantics": "HUMAN_TYPED_DATE_NOT_AUTO_INTERPRETED_AS_LEGAL_OR_EX_DATE",
            "linkage_rule": "MANUAL_EVIDENCE_CANDIDATE_REQUIRES_SEPARATE_VERIFICATION",
        }
        candidates.append(candidate)
        source_counts["MANUAL_EVENT"] += 1
        if event_date:
            source_date_types[event_date].add("MANUAL_EVENT")

    # A same-date collision is a review lead only; never treat date equality as event identity.
    for event_date, types in sorted(source_date_types.items()):
        if len(types) < 2:
            continue
        keys = sorted(
            row["subject_key"] for row in candidates
            if row["event_date"] == event_date and row["source_type"] in types
        )
        subject_key = sha256_value({"symbol": symbol, "date": event_date, "source_subjects": keys})
        candidates.append({
            "candidate_id": subject_key[:24], "subject_key": subject_key,
            "symbol": symbol, "ins_code": ins_code, "event_date": event_date,
            "source_type": "DATE_ONLY_COINCIDENCE", "source_path": None,
            "source_row_index": None, "source_record_fingerprint": None,
            "source_record_key": "|".join(keys), "source_native_id": None,
            "source_native_id_usable": False, "source_validation_status": "AUTO_VALIDATED",
            "source_validation_issues": [], "event_type_claimed": None,
            "ledger_event_id": None, "event_resolution_status": "REVIEW_REQUIRED",
            "decision_ids": [],
            "source_date_field": "derived_from_source_dates",
            "source_date_semantics": "DATE_ONLY_JOIN_KEY_NOT_EVENT_DATE_EQUIVALENCE",
            "linkage_rule": "DATE_ONLY_COINCIDENCE_NOT_PROOF_OF_SAME_EVENT",
            "component_subject_keys": keys,
            "source_types_on_date": sorted(types),
        })

    decision_log_present = bool(decisions_path and decisions_path.is_file())
    decision_records = read_decision_chain(decisions_path) if decision_log_present else []
    decision_chain_status = "VERIFIED" if decision_log_present else "NOT_PRESENT_NO_PRIOR_DECISIONS"
    required_dimensions = {
        "PA": ["EVENT_CLASSIFICATION", "SOURCE_LINK", "EVIDENCE_QUALITY", "PRICE_FACTOR"],
        "SC": ["EVENT_CLASSIFICATION", "SOURCE_LINK", "EVIDENCE_QUALITY", "VOLUME_FACTOR"],
        "LEDGER": ["EVENT_CLASSIFICATION", "SOURCE_LINK", "EVIDENCE_QUALITY", "LEGAL_DATE_MAPPING"],
        "MANUAL_EVENT": ["EVENT_CLASSIFICATION", "SOURCE_LINK", "EVIDENCE_QUALITY", "LEGAL_DATE_MAPPING"],
        "DATE_ONLY_COINCIDENCE": ["SOURCE_LINK", "EVIDENCE_QUALITY"],
    }
    for item in candidates:
        if item["source_validation_status"] == "QUARANTINED":
            item["decision_statuses"] = {}
            item["pending_decision_types"] = required_dimensions.get(item["source_type"], [])
            continue
        dimensions = list(required_dimensions.get(item["source_type"], ["EVENT_CLASSIFICATION"]))
        if item["source_type"] == "MANUAL_EVENT":
            event_type = str(item.get("event_type_claimed", "UNKNOWN")).upper()
            factor_dimensions = {
                "CASH_DIVIDEND": ["PRICE_FACTOR", "CASHFLOW"],
                "CAPITAL_INCREASE": ["PRICE_FACTOR", "VOLUME_FACTOR"],
                "RIGHTS_ACTION": ["PRICE_FACTOR", "VOLUME_FACTOR", "CASHFLOW"],
                "STOCK_SPLIT": ["PRICE_FACTOR", "VOLUME_FACTOR"],
                "REVERSE_SPLIT": ["PRICE_FACTOR", "VOLUME_FACTOR"],
                "MERGER": ["PRICE_FACTOR", "VOLUME_FACTOR", "CASHFLOW"],
                "SYMBOL_CHANGE": ["PRICE_FACTOR"],
                "SPIN_OFF_OR_DISTRIBUTION": ["PRICE_FACTOR", "VOLUME_FACTOR", "CASHFLOW"],
                "DELISTING_OR_CANCELLATION": ["PRICE_FACTOR", "CASHFLOW"],
            }
            dimensions.extend(factor_dimensions.get(event_type, []))
        statuses: dict[str, str] = {}
        decision_ids_by_type: dict[str, list[str]] = {}
        for decision_type in dimensions:
            status, decision_ids = resolve_subject_status(
                item["subject_key"], decision_records, decision_type
            )
            statuses[decision_type] = status
            if decision_ids:
                decision_ids_by_type[decision_type] = decision_ids
        item["decision_statuses"] = statuses
        item["decision_ids_by_type"] = decision_ids_by_type
        item["pending_decision_types"] = [
            decision_type for decision_type in dimensions
            if statuses[decision_type] not in {"MANUALLY_VERIFIED", "REJECTED", "AUTO_VALIDATED"}
        ]
        if item["source_type"] == "DATE_ONLY_COINCIDENCE":
            item["linkage_status"] = statuses.get("SOURCE_LINK", "REVIEW_REQUIRED")
            item["event_resolution_status"] = "NOT_APPLICABLE_RELATION_ONLY"
        else:
            item["linkage_status"] = statuses.get("SOURCE_LINK", "REVIEW_REQUIRED")
            item["event_resolution_status"] = statuses.get("EVENT_CLASSIFICATION", "REVIEW_REQUIRED")
        item["decision_ids"] = sorted({d for ids in decision_ids_by_type.values() for d in ids})

    duplicate_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in candidates:
        if item["source_type"] in {"PA", "SC"}:
            duplicate_groups[item["source_record_key"]].append(item)
    duplicate_keys = {key for key, group in duplicate_groups.items() if len(group) > 1}
    for item in candidates:
        if item.get("source_record_key") in duplicate_keys and item["source_type"] in {"PA", "SC"}:
            item["source_validation_status"] = "CONFLICT"
            item["event_resolution_status"] = "CONFLICT"
            item["source_validation_issues"] = list(item["source_validation_issues"]) + ["DUPLICATE_COMPOSITE_SOURCE_KEY"]

    review_queue = [
        item for item in candidates
        if (
            item["source_validation_status"] in {"CONFLICT", "QUARANTINED"}
            or item.get("pending_decision_types")
            or any(status in {"CONFLICT", "INSUFFICIENT_EVIDENCE", "QUARANTINED"}
                   for status in item.get("decision_statuses", {}).values())
        )
    ]
    daily_shape = _generic_json_shape(daily_json_path) if daily_json_path else None
    return {
        "schema_version": "1.0",
        "engine_version": "6.0.0-alpha.1",
        "symbol": symbol,
        "ins_code": ins_code,
        "scan_policy": "FULL_HISTORY_NO_DATE_EVENT_OR_MATERIALITY_LIMIT",
        "a0_inventory": a0,
        "daily_json_inventory": daily_shape,
        "source_record_counts": dict(source_counts),
        "source_file_counts": source_file_counts,
        "candidate_count": len(candidates),
        "review_queue_count": len(review_queue),
        "decision_log_count": len(decision_records),
        "decision_chain_status": decision_chain_status,
        "manual_event_log_count": len(manual_event_records),
        "manual_event_chain_status": "VERIFIED" if manual_event_log_present else "NOT_PRESENT_NO_MANUAL_EVENTS",

        "decision_chain_verified": True if decision_log_present else None,
        "status_counts": dict(Counter(item["event_resolution_status"] for item in candidates)),
        "pending_decision_type_counts": dict(Counter(
            decision_type for item in candidates for decision_type in item.get("pending_decision_types", [])
        )),
        "source_validation_counts": dict(Counter(item["source_validation_status"] for item in candidates)),
        "candidates": candidates,
        "review_queue": review_queue,
        "methodology": [
            "The scanner processes every row in each supplied source file; no arbitrary date, event-count or materiality cutoff is used.",
            "PA, SC and Ledger records are kept as separate source observations.",
            "An exact date coincidence is a review lead only, not proof that records describe the same legal or economic event.",
            "SC idn=0 is preserved as the native source value but is not treated as a unique identifier; a composite key and SHA-256 fingerprint are used.",
            "A valid source row may pass structural validation while its corporate-action classification remains REVIEW_REQUIRED.",
            "Ledger READY does not by itself grant factor approval or legal-event verification.",
            "Manual events enter through a separate append-only evidence registry; registration does not itself approve classification or factors.",
            "No adjusted OHLCV or Total Return series is produced by this inventory/review component.",
        ],
    }
