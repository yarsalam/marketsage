from __future__ import annotations

import csv
import hashlib
import json
import shutil
import tempfile
from collections import defaultdict
from datetime import date as date_type, datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from io import StringIO
from pathlib import Path
from typing import Any, Iterable

ENGINE_VERSION = "4.0.0"
BLOCKING_LEDGER_STATUSES = {"BLOCKED", "QUARANTINED", "REJECTED"}
PRICE_MAP = {
    "open": "priceFirst",
    "high": "priceMax",
    "low": "priceMin",
    "close": "pClosing",
    "last": "pDrCotVal",
    "volume": "qTotTran5J",
}
A0_FIELD_MAP = {"open": 3, "high": 1, "low": 2, "close": 6, "last": 4, "volume": 5}


class InputError(ValueError):
    """Raised when an input source is malformed or internally inconsistent."""


def dec(value: Any) -> Decimal | None:
    """Parse a decimal without treating numeric zero as missing."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        return None
    return result if result.is_finite() else None


def fmt(value: Any) -> Any:
    return format(value, "f") if isinstance(value, Decimal) else value


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_record_hash(row: dict[str, Any]) -> str:
    payload = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_bytes(payload.encode("utf-8"))


def parse_date(value: Any, field_name: str = "date") -> str:
    raw = str(value).strip()
    if len(raw) == 8 and raw.isdigit():
        return datetime.strptime(raw, "%Y%m%d").date().isoformat()
    try:
        return date_type.fromisoformat(raw).isoformat()
    except (ValueError, TypeError):
        raise InputError(f"Invalid {field_name}: {value!r}")


def load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8-sig") as stream:
            return json.load(stream)
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"Cannot read JSON {path}: {exc}") from exc


def resolve_input(symbol_dir: Path, raw_path: str | Path) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = symbol_dir / path
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")
    return path


def _parse_a0_line(record: str, line_no: int) -> dict[str, Any] | None:
    record = record.strip()
    if not record:
        return None
    fields = next(csv.reader(StringIO(record)))
    if len(fields) != 7:
        raise InputError(f"A0 record {line_no}: expected 7 fields, got {len(fields)}")
    d = parse_date(fields[0], "A0 date")
    values = {name: dec(fields[index]) for name, index in A0_FIELD_MAP.items()}
    missing = [name for name, value in values.items() if value is None]
    if missing:
        raise InputError(f"A0 record {line_no} ({d}): missing/non-numeric {missing}")
    for name in ("open", "high", "low", "close", "last"):
        if values[name] <= 0:
            raise InputError(f"A0 record {line_no} ({d}): non-positive {name}={values[name]}")
    if values["volume"] < 0:
        raise InputError(f"A0 record {line_no} ({d}): negative volume")
    if values["high"] < values["low"]:
        raise InputError(f"A0 record {line_no} ({d}): high below low")
    return {"date": d, **values, "source_line": line_no, "source_record_sha256": sha256_bytes(record.encode("utf-8"))}


def load_a0(path: Path) -> dict[str, dict[str, Any]]:
    """Load both legacy semicolon A0 and the downloader's headered CSV output.

    Canonical downloader order is date, high, low, open, last, volume, close.
    Header mapping is used when present; headerless records retain the legacy
    positional contract. Both newline- and semicolon-separated records work.
    """
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        raise InputError(f"A0 source is empty: {path}")

    records = [
        [value.strip() for value in record]
        for record in csv.reader(StringIO(text.replace(";", "\n")))
        if record and any(value.strip() for value in record)
    ]
    if not records:
        raise InputError(f"No A0 records found: {path}")

    required = ("date", "high", "low", "open", "last", "volume", "close")
    header = {name.strip().lower(): index for index, name in enumerate(records[0])}
    headered = all(name in header for name in required)
    data_records = records[1:] if headered else records
    first_data_line = 2 if headered else 1

    rows: dict[str, dict[str, Any]] = {}
    for line_no, record in enumerate(data_records, start=first_data_line):
        if headered:
            if any(header[name] >= len(record) for name in required):
                raise InputError(f"A0 record {line_no}: row is shorter than its header")
            values = [record[header[name]] for name in required]
        else:
            values = record
        if len(values) != 7:
            raise InputError(f"A0 record {line_no}: expected 7 fields, got {len(values)}")
        parsed = _parse_a0_line(",".join(values), line_no)
        if parsed is None:
            continue
        if parsed["date"] in rows:
            raise InputError(f"Duplicate A0 date: {parsed['date']}")
        rows[parsed["date"]] = parsed

    if not rows:
        raise InputError(f"No A0 records found: {path}")
    return dict(sorted(rows.items()))


def records_from_json(path: Path, key: str) -> list[dict[str, Any]]:
    obj = load_json(path)
    if not isinstance(obj, dict) or not isinstance(obj.get(key), list):
        raise InputError(f"{path}: expected a JSON object with list {key!r}")
    if any(not isinstance(row, dict) for row in obj[key]):
        raise InputError(f"{path}: {key!r} contains non-object row")
    return obj[key]


def exact_inscode(row: dict[str, Any], primary_inscode: str) -> bool:
    value = row.get("insCode")
    return value is not None and str(value).strip() == str(primary_inscode).strip()


def load_json_daily(path: Path, primary_inscode: str) -> dict[str, dict[str, Any]]:
    rows = [r for r in records_from_json(path, "closingPriceDaily") if exact_inscode(r, primary_inscode)]
    if not rows:
        raise InputError(f"No closingPriceDaily rows exactly matched primary_insCode={primary_inscode}")
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        d = parse_date(row.get("dEven"), "closingPriceDaily.dEven")
        if d in by_date:
            raise InputError(f"Duplicate JSON daily date for primary instrument: {d}")
        by_date[d] = row
    return dict(sorted(by_date.items()))


def load_ledger(path: Path) -> tuple[dict[str, list[dict[str, str]]], list[dict[str, str]]]:
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    invalid: list[dict[str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"event_date_gregorian", "event_type", "status"}
        fields = set(reader.fieldnames or [])
        if not required.issubset(fields):
            raise InputError(f"Ledger missing columns: {sorted(required - fields)}")
        for index, raw in enumerate(reader, start=2):
            row = {key: (value or "").strip() for key, value in raw.items()}
            raw_date = row.get("event_date_gregorian", "")
            if not raw_date:
                invalid.append({"ledger_line": str(index), "reason": "MISSING_EVENT_DATE", **row})
                continue
            try:
                d = parse_date(raw_date, f"ledger line {index} event_date_gregorian")
            except InputError:
                invalid.append({"ledger_line": str(index), "reason": "INVALID_EVENT_DATE", **row})
                continue
            row["_normalized_date"] = d
            row["_ledger_line"] = str(index)
            grouped[d].append(row)
    return grouped, invalid


def backward_factor(row_date: str, event_factors: dict[str, Decimal]) -> Decimal:
    factor = Decimal("1")
    for event_date in sorted(event_factors):
        if row_date < event_date:
            factor *= event_factors[event_date]
    return factor


def _json_value(row: dict[str, Any] | None, field: str) -> Decimal | None:
    if row is None:
        return None
    return dec(row.get(PRICE_MAP[field]))


def _group_by_date(rows: list[dict[str, Any]], date_field: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[parse_date(row.get(date_field), date_field)].append(row)
    return grouped


def build_price_events(
    path: Path,
    primary: str,
    ledger: dict[str, list[dict[str, str]]],
) -> tuple[dict[str, Decimal], list[dict[str, Any]], int]:
    source_rows = [r for r in records_from_json(path, "priceAdjust") if exact_inscode(r, primary)]
    grouped = _group_by_date(source_rows, "dEven")
    factors: dict[str, Decimal] = {}
    decisions: list[dict[str, Any]] = []
    for d in sorted(grouped):
        same_day = grouped[d]
        ledger_rows = ledger.get(d, [])
        statuses = sorted({r.get("status", "").upper() for r in ledger_rows if r.get("status")})
        event_types = sorted({r.get("event_type", "") for r in ledger_rows if r.get("event_type")})
        blocked = any(status in BLOCKING_LEDGER_STATUSES for status in statuses)
        old = dec(same_day[0].get("pClosingNotAdjusted")) if len(same_day) == 1 else None
        new = dec(same_day[0].get("pClosing")) if len(same_day) == 1 else None
        factor: Decimal | None = None
        if len(same_day) != 1:
            decision, reason = "QUARANTINED", "MULTIPLE_PRICE_ADJUST_ROWS_SAME_D_EVEN"
        elif blocked:
            decision, reason = "QUARANTINED", "LEDGER_HAS_BLOCKING_STATUS"
        elif old is None or new is None or old <= 0 or new <= 0:
            decision, reason = "QUARANTINED", "INVALID_PRICE_ADJUST_PRICES"
        else:
            factor = new / old
            if factor <= 0:
                factor = None
                decision, reason = "QUARANTINED", "NON_POSITIVE_PRICE_FACTOR"
            else:
                factors[d] = factor
                decision = "RESEARCH_APPLIED_NOT_INDEPENDENTLY_VERIFIED"
                reason = "SINGLE_TSETMC_PA_RATIO; EXACT_LEDGER_DATE_MATCH=" + ("YES" if ledger_rows else "NO")
        decisions.append({
            "source_dEven": d,
            "event_source": "TSETMC_PRICE_ADJUST",
            "event_type_ledger": "|".join(event_types),
            "ledger_status": "|".join(statuses),
            "ledger_exact_date_match": bool(ledger_rows),
            "source_record_count": len(same_day),
            "source_record_sha256": "|".join(canonical_record_hash(r) for r in same_day),
            "source_old_price": old,
            "source_new_price": new,
            "factor": factor,
            "decision": decision,
            "reason": reason,
            "boundary_rule": "APPLY_TO_DATES_STRICTLY_BEFORE_SOURCE_dEven",
        })
    return factors, decisions, len(source_rows)


def _share_chain(rows: list[dict[str, Any]]) -> tuple[Decimal | None, str, Decimal | None, Decimal | None]:
    pairs: list[tuple[Decimal, Decimal]] = []
    for row in rows:
        old = dec(row.get("numberOfShareOld"))
        new = dec(row.get("numberOfShareNew"))
        if old is None or new is None or old <= 0 or new <= 0:
            return None, "INVALID_OLD_OR_NEW_SHARE_COUNT", None, None
        pairs.append((old, new))
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        return None, "NO_SHARE_CHANGE_PAIRS", None, None
    starts = [pair for pair in pairs if not any(other[1] == pair[0] for other in pairs if other != pair)]
    if len(pairs) == 1:
        return pairs[0][1] / pairs[0][0], "SINGLE_OLD_TO_NEW_RATIO", pairs[0][0], pairs[0][1]
    if len(starts) != 1:
        return None, "AMBIGUOUS_OR_CYCLIC_SAME_DATE_CHAIN", None, None
    first = starts[0]
    current = first
    used = [first]
    while len(used) < len(pairs):
        candidates = [pair for pair in pairs if pair not in used and pair[0] == current[1]]
        if len(candidates) != 1:
            return None, "DISCONNECTED_OR_BRANCHING_SAME_DATE_CHAIN", first[0], None
        current = candidates[0]
        used.append(current)
    final_old, final_new = first[0], current[1]
    if final_old == final_new:
        return Decimal("1"), "NO_NET_SHARE_COUNT_CHANGE", final_old, final_new
    return final_new / final_old, "CONTIGUOUS_SAME_DATE_OLD_NEW_CHAIN", final_old, final_new


def build_share_events(path: Path, primary: str) -> tuple[dict[str, Decimal], list[dict[str, Any]], int]:
    source_rows = [r for r in records_from_json(path, "instrumentShareChange") if exact_inscode(r, primary)]
    grouped = _group_by_date(source_rows, "dEven")
    factors: dict[str, Decimal] = {}
    decisions: list[dict[str, Any]] = []
    for d in sorted(grouped):
        same_day = grouped[d]
        factor, reason, old, new = _share_chain(same_day)
        if factor is None or factor <= 0:
            factor = None
            decision = "QUARANTINED"
        elif factor == 1:
            decision = "NO_VOLUME_BASIS_CHANGE"
        else:
            factors[d] = factor
            decision = "RESEARCH_APPLIED_TO_VOLUME_ONLY"
        decisions.append({
            "source_dEven": d,
            "event_source": "TSETMC_SHARE_CHANGE",
            "event_type_ledger": "",
            "ledger_status": "",
            "ledger_exact_date_match": "NOT_EVALUATED_AS_CLASSIFICATION",
            "source_record_count": len(same_day),
            "source_record_sha256": "|".join(canonical_record_hash(r) for r in same_day),
            "source_old_shares": old,
            "source_new_shares": new,
            "factor": factor,
            "decision": decision,
            "reason": reason + "; NO_PAID_FREE_MIXED_CLASSIFICATION_INFERRED",
            "boundary_rule": "APPLY_TO_DATES_STRICTLY_BEFORE_SOURCE_dEven",
        })
    return factors, decisions, len(source_rows)


def _field_comparison(a0: dict[str, Any], daily: dict[str, Any] | None) -> tuple[list[str], dict[str, Any]]:
    mismatches: list[str] = []
    details: dict[str, Any] = {}
    if daily is None:
        return mismatches, details
    for field in ("open", "high", "low", "close", "last", "volume"):
        json_value = _json_value(daily, field)
        a0_value = a0[field]
        details[f"json_{field}"] = json_value
        details[f"a0_{field}"] = a0_value
        if json_value is None or json_value != a0_value:
            mismatches.append(field)
    return mismatches, details


def _safe_write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: fmt(value) for key, value in row.items()})


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _input_meta(path: Path, symbol_dir: Path) -> dict[str, Any]:
    try:
        display_path = str(path.relative_to(symbol_dir))
    except ValueError:
        display_path = str(path)
    return {"path": display_path, "sha256": sha256_file(path), "bytes": path.stat().st_size}


def _event_reconciliation(
    ledger: dict[str, list[dict[str, str]]],
    price_decisions: list[dict[str, Any]],
    share_decisions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    pa_by_date = {row["source_dEven"]: row for row in price_decisions}
    sc_by_date = {row["source_dEven"]: row for row in share_decisions}
    dates = sorted(set(ledger) | set(pa_by_date) | set(sc_by_date))
    output = []
    for d in dates:
        ledger_rows = ledger.get(d, [])
        pa = pa_by_date.get(d)
        sc = sc_by_date.get(d)
        if ledger_rows and (pa or sc):
            status = "SAME_DATE_RECORDS_PRESENT_NOT_PROOF_OF_SAME_EVENT"
        elif ledger_rows:
            status = "LEDGER_DATE_WITHOUT_TSETMC_PA_OR_SC_ON_EXACT_DATE"
        else:
            status = "TSETMC_RECORD_WITHOUT_LEDGER_EXACT_DATE_MATCH"
        output.append({
            "date": d,
            "ledger_row_count": len(ledger_rows),
            "ledger_event_ids": "|".join(r.get("event_id", "") for r in ledger_rows),
            "ledger_event_types": "|".join(sorted({r.get("event_type", "") for r in ledger_rows if r.get("event_type")})),
            "ledger_statuses": "|".join(sorted({r.get("status", "") for r in ledger_rows if r.get("status")})),
            "price_adjust_row_count": pa["source_record_count"] if pa else 0,
            "share_change_row_count": sc["source_record_count"] if sc else 0,
            "reconciliation_status": status,
            "interpretation": "Exact calendar-date overlap only; not proof that AGM, registration, entitlement, ex-date and TSETMC dEven are interchangeable",
        })
    return output


def _ensure_output_safety(symbol_dir: Path, output_dir: Path, input_paths: list[Path]) -> None:
    if output_dir == symbol_dir or not output_dir.is_relative_to(symbol_dir):
        raise ValueError("Output directory must be a new child of the symbol evidence directory")
    raw_dir = (symbol_dir / "raw").resolve()
    if output_dir == raw_dir or raw_dir in output_dir.parents:
        raise ValueError("Output directory cannot be inside raw evidence")
    if output_dir in input_paths:
        raise ValueError("Output path overlaps an input file")
    if output_dir.exists():
        raise FileExistsError(f"Output path already exists; V4 never overwrites: {output_dir}")


def build_symbol(
    *,
    symbol_dir: Path,
    a0_file: str | Path,
    daily_json_file: str | Path,
    price_adjust_json_file: str | Path,
    share_change_json_file: str | Path,
    ledger_file: str | Path = "event-ledger.csv",
    output_dir: Path,
    expected_through: str | None = None,
) -> dict[str, Any]:
    symbol_dir = symbol_dir.expanduser().resolve()
    identity_path = symbol_dir / "identity.json"
    if not identity_path.is_file():
        raise FileNotFoundError(identity_path)
    identity = load_json(identity_path)
    if not isinstance(identity, dict) or not identity.get("symbol") or not identity.get("primary_insCode"):
        raise InputError("identity.json must contain symbol and primary_insCode")
    symbol = str(identity["symbol"])
    primary = str(identity["primary_insCode"]).strip()

    inputs = {
        "identity": identity_path.resolve(),
        "ledger": resolve_input(symbol_dir, ledger_file),
        "a0": resolve_input(symbol_dir, a0_file),
        "daily_json": resolve_input(symbol_dir, daily_json_file),
        "price_adjust_json": resolve_input(symbol_dir, price_adjust_json_file),
        "share_change_json": resolve_input(symbol_dir, share_change_json_file),
    }
    out = Path(output_dir).expanduser()
    if not out.is_absolute():
        out = symbol_dir / out
    out = out.resolve()
    _ensure_output_safety(symbol_dir, out, list(inputs.values()))

    # Snapshot hashes before reading, then verify them again before publishing outputs.
    initial_hashes = {name: _input_meta(path, symbol_dir) for name, path in inputs.items()}
    out.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=f".{out.name}.building-", dir=out.parent))
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            a0_all = load_a0(inputs["a0"])
            daily = load_json_daily(inputs["daily_json"], primary)
            ledger, invalid_ledger_rows = load_ledger(inputs["ledger"])
            price_factors, price_decisions, price_count = build_price_events(inputs["price_adjust_json"], primary, ledger)
            share_factors, share_decisions, share_count = build_share_events(inputs["share_change_json"], primary)

            a0_nontrading = {d: row for d, row in a0_all.items() if row["volume"] == 0}
            a0_trading = {d: row for d, row in a0_all.items() if row["volume"] > 0}
            if not a0_trading:
                raise InputError("A0 contains no positive-volume trading sessions")
            json_volume_by_date = {d: dec(row.get(PRICE_MAP["volume"])) for d, row in daily.items()}
            json_invalid_volume = sorted(d for d, v in json_volume_by_date.items() if v is None or v < 0)
            json_zero_volume = sorted(d for d, v in json_volume_by_date.items() if v == 0)
            json_traded = {d for d, v in json_volume_by_date.items() if v is not None and v > 0}
            a0_dates, json_dates = set(a0_all), set(daily)
            json_traded_not_in_a0 = sorted(json_traded - a0_dates)
            a0_without_json = sorted(set(a0_trading) - json_dates)
            json_zero_on_a0_trading = sorted(set(json_zero_volume) & set(a0_trading))
            json_invalid_on_a0_trading = sorted(set(json_invalid_volume) & set(a0_trading))
            a0_zero_with_json_traded = sorted(set(a0_nontrading) & json_traded)

            adjusted_rows: list[dict[str, Any]] = []
            reconciliation_rows: list[dict[str, Any]] = []
            mismatch_counts = {field: 0 for field in ("open", "high", "low", "close", "last", "volume")}
            all_mismatches = 0
            invalid_open_recovered = 0

            for d, market in a0_trading.items():
                source = daily.get(d)
                pf = backward_factor(d, price_factors)
                sf = backward_factor(d, share_factors)
                mismatch_fields, details = _field_comparison(market, source)
                for field in mismatch_fields:
                    mismatch_counts[field] += 1
                all_mismatches += len(mismatch_fields)
                json_open = _json_value(source, "open")
                open_invalid = source is not None and (json_open is None or json_open <= 0)
                if open_invalid:
                    invalid_open_recovered += 1
                if source is None:
                    source_status = "A0_RECOVERED_JSON_MISSING"
                elif d in json_zero_on_a0_trading:
                    source_status = "BLOCKED_JSON_ZERO_VOLUME_CONFLICTS_WITH_A0_TRADING"
                elif d in json_invalid_on_a0_trading:
                    source_status = "BLOCKED_JSON_VOLUME_INVALID"
                elif open_invalid:
                    source_status = "A0_USED_JSON_OPEN_INVALID"
                elif mismatch_fields:
                    source_status = "A0_CANONICAL_JSON_FIELD_MISMATCH"
                else:
                    source_status = "A0_JSON_EXACT_MATCH"

                row = {
                    "date": d,
                    "insCode": primary,
                    "raw_open": market["open"],
                    "raw_high": market["high"],
                    "raw_low": market["low"],
                    "raw_close": market["close"],
                    "raw_last": market["last"],
                    "raw_volume": market["volume"],
                    "price_adjustment_factor_cumulative": pf,
                    "share_volume_factor_cumulative": sf,
                    "adjusted_open": market["open"] * pf,
                    "adjusted_high": market["high"] * pf,
                    "adjusted_low": market["low"] * pf,
                    "adjusted_close": market["close"] * pf,
                    "adjusted_last": market["last"] * pf,
                    "share_normalized_volume": market["volume"] * sf,
                    "price_source": "TSETMC_A0",
                    "volume_source": "TSETMC_A0",
                    "source_status": source_status,
                }
                adjusted_rows.append(row)
                reconciliation_rows.append({
                    "date": d,
                    "a0_present": True,
                    "json_present": source is not None,
                    "json_volume_class": "MISSING" if source is None else (
                        "INVALID" if json_volume_by_date[d] is None or json_volume_by_date[d] < 0 else
                        "ZERO" if json_volume_by_date[d] == 0 else "POSITIVE"
                    ),
                    "json_open_invalid": open_invalid,
                    "mismatch_fields": "|".join(mismatch_fields),
                    "source_status": source_status,
                    **details,
                })

            zero_volume_rows = []
            for d in json_zero_volume:
                source = daily[d]
                zero_volume_rows.append({
                    "date": d,
                    "insCode": primary,
                    **{f"json_{field}": _json_value(source, field) for field in ("open", "high", "low", "close", "last", "volume")},
                    "also_in_a0": d in a0_dates,
                    "classification": "ZERO_VOLUME_JSON_OBSERVATION",
                    "usage": "PRESERVED_SEPARATELY_NOT_INCLUDED_IN_TRADING_OHLCV",
                })

            invalid_volume_rows = []
            for d in json_invalid_volume:
                source = daily[d]
                invalid_volume_rows.append({
                    "date": d,
                    "insCode": primary,
                    "raw_json_volume": source.get(PRICE_MAP["volume"]),
                    "classification": "MISSING_OR_INVALID_JSON_VOLUME",
                    "also_in_a0": d in a0_dates,
                })

            orphan_rows = []
            for d in json_traded_not_in_a0:
                source = daily[d]
                orphan_rows.append({
                    "date": d,
                    "insCode": primary,
                    **{f"json_{field}": _json_value(source, field) for field in ("open", "high", "low", "close", "last", "volume")},
                    "classification": "POSITIVE_VOLUME_JSON_DATE_MISSING_FROM_A0",
                })

            a0_nontrading_rows = [{
                "date": d, "insCode": primary,
                "open": row["open"], "high": row["high"], "low": row["low"],
                "close": row["close"], "last": row["last"], "volume": row["volume"],
                "classification": "A0_ZERO_VOLUME_OBSERVATION_NOT_TRADING_SESSION",
            } for d, row in a0_nontrading.items()]

            # Exact-date reconciliation is a calendar cross-check, not an identity assertion.
            event_reconciliation = _event_reconciliation(ledger, price_decisions, share_decisions)
            all_decisions = sorted(price_decisions + share_decisions, key=lambda row: (row["source_dEven"], row["event_source"]))

            expected = parse_date(expected_through, "expected-through") if expected_through else None
            # Coverage is measured by actual positive-volume sessions, not a trailing zero-volume observation.
            a0_last = max(a0_trading)
            expected_met = expected is None or a0_last >= expected
            blockers = []
            if json_traded_not_in_a0:
                blockers.append("POSITIVE_VOLUME_JSON_DATES_MISSING_FROM_A0")
            if json_invalid_volume:
                blockers.append("JSON_VOLUME_MISSING_OR_INVALID")
            if json_zero_on_a0_trading:
                blockers.append("JSON_ZERO_VOLUME_CONFLICTS_WITH_A0_TRADING")
            if a0_zero_with_json_traded:
                blockers.append("A0_ZERO_VOLUME_CONFLICTS_WITH_JSON_TRADING")
            if invalid_ledger_rows:
                blockers.append("INVALID_LEDGER_DATES")
            if not expected_met:
                blockers.append("A0_SOURCE_ENDS_BEFORE_EXPECTED_THROUGH_DATE")
            warnings = []
            if a0_without_json:
                warnings.append("A0_DATES_RECOVERED_WITHOUT_JSON_DAILY_ROW")
            if invalid_open_recovered:
                warnings.append("INVALID_JSON_OPEN_REPLACED_BY_A0_CANONICAL_VALUE")
            if all_mismatches:
                warnings.append("JSON_AND_A0_FIELD_MISMATCHES_RECORDED_A0_REMAINS_CANONICAL")
            if a0_nontrading:
                warnings.append("A0_ZERO_VOLUME_ROWS_SEPARATED_FROM_TRADING_SERIES")
            if any(row["decision"] == "QUARANTINED" for row in all_decisions):
                warnings.append("ONE_OR_MORE_CORPORATE_ACTION_GROUPS_QUARANTINED")
            if invalid_ledger_rows:
                warnings.append("LEDGER_ROWS_WITH_INVALID_DATES_PRESERVED_IN_REPORT")

            quality_status = "BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES" if blockers else "RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED"
            quality = {
                "engine_version": ENGINE_VERSION,
                "symbol": symbol,
                "primary_insCode": primary,
                "status": quality_status,
                "production_approved": False,
                "counts": {
                    "a0_rows_total": len(a0_all),
                    "a0_trading_rows_positive_volume": len(a0_trading),
                    "a0_zero_volume_rows_separate": len(a0_nontrading),
                    "json_rows_exact_primary_insCode": len(daily),
                    "json_positive_volume_rows": len(json_traded),
                    "json_zero_volume_rows_preserved": len(json_zero_volume),
                    "json_invalid_or_missing_volume_rows": len(json_invalid_volume),
                    "a0_trading_dates_missing_json_recovered": len(a0_without_json),
                    "json_positive_volume_dates_missing_a0": len(json_traded_not_in_a0),
                    "json_zero_volume_dates_conflicting_with_a0_trading": len(json_zero_on_a0_trading),
                    "invalid_json_open_values_recovered_from_a0": invalid_open_recovered,
                    "price_adjust_rows_matched": price_count,
                    "share_change_rows_matched": share_count,
                    "price_factor_dates_applied_for_research": len(price_factors),
                    "share_factor_dates_applied_to_volume_only": len(share_factors),
                    "quarantined_event_groups": sum(1 for row in all_decisions if row["decision"] == "QUARANTINED"),
                    "ledger_rows_with_invalid_dates": len(invalid_ledger_rows),
                    "json_a0_field_mismatches_by_field": mismatch_counts,
                    "total_json_a0_field_mismatches": all_mismatches,
                },
                "date_coverage": {
                    "a0_from": min(a0_trading),
                    "a0_through": a0_last,
                    "a0_zero_volume_dates_separate": sorted(a0_nontrading),
                    "json_from": min(daily),
                    "json_through": max(daily),
                    "expected_through": expected,
                    "expected_through_met": expected_met,
                },
                "blockers": blockers,
                "warnings": warnings,
                "methodology": {
                    "trading_price_volume_source": "Explicitly supplied TSETMC A0; A0 positive-volume rows only",
                    "a0_field_order": "date, high, low, open, pDrCotVal(last), volume, pClosing(close)",
                    "json_daily_role": "Exact-insCode cross-check and separate zero-volume/invalid observations",
                    "a0_without_json": "Retained from A0 and explicitly marked as recovered from JSON gap",
                    "json_positive_volume_without_a0": "Not silently merged; blocks quality status",
                    "zero_volume": "Not coerced from missing/invalid; kept separate from trading OHLCV",
                    "price_adjust_factor": "pClosing / pClosingNotAdjusted; research-only; duplicate same-dEven records quarantined",
                    "price_factor_boundary": "Applied to A0 dates strictly earlier than source dEven; dEven is not assumed to equal AGM or registration date",
                    "share_volume_factor": "newShares / oldShares; volume basis only; no free/paid/mixed inference",
                    "same_date_pa_sc": "Price and share-volume transformations are independent",
                    "event_ledger_match": "Exact date overlap is reported as a reconciliation hint, not proof of event identity",
                    "a1": "Never used to derive or override adjustment factors",
                    "total_return": "Not calculated without verified investor cash flows and their effective/payment dates",
                },
            }

            # Outputs inside the temporary directory; publish only after all hashes and validations succeed.
            _safe_write_csv(temp_dir / "adjusted_ohlcv.csv", [
                "date", "insCode", "raw_open", "raw_high", "raw_low", "raw_close", "raw_last", "raw_volume",
                "price_adjustment_factor_cumulative", "share_volume_factor_cumulative",
                "adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close", "adjusted_last",
                "share_normalized_volume", "price_source", "volume_source", "source_status",
            ], adjusted_rows)
            _safe_write_csv(temp_dir / "adjusted_close.csv", [
                "date", "raw_close", "price_adjustment_factor_cumulative", "adjusted_close",
            ], adjusted_rows)
            _safe_write_csv(temp_dir / "share_normalized_volume.csv", [
                "date", "raw_volume", "share_volume_factor_cumulative", "share_normalized_volume",
            ], adjusted_rows)
            _safe_write_csv(temp_dir / "non_trading_observations.csv", [
                "date", "insCode", "json_open", "json_high", "json_low", "json_close", "json_last", "json_volume",
                "also_in_a0", "classification", "usage",
            ], zero_volume_rows)
            _safe_write_csv(temp_dir / "invalid_json_volume_observations.csv", [
                "date", "insCode", "raw_json_volume", "classification", "also_in_a0",
            ], invalid_volume_rows)
            _safe_write_csv(temp_dir / "a0_zero_volume_observations.csv", [
                "date", "insCode", "open", "high", "low", "close", "last", "volume", "classification",
            ], a0_nontrading_rows)
            _safe_write_csv(temp_dir / "json_trading_not_in_a0.csv", [
                "date", "insCode", "json_open", "json_high", "json_low", "json_close", "json_last", "json_volume", "classification",
            ], orphan_rows)
            recon_fields = [
                "date", "a0_present", "json_present", "json_volume_class", "json_open_invalid", "mismatch_fields", "source_status",
                "json_open", "a0_open", "json_high", "a0_high", "json_low", "a0_low", "json_close", "a0_close",
                "json_last", "a0_last", "json_volume", "a0_volume",
            ]
            _safe_write_csv(temp_dir / "data_reconciliation.csv", recon_fields, reconciliation_rows)
            event_fields = [
                "source_dEven", "event_source", "event_type_ledger", "ledger_status", "ledger_exact_date_match",
                "source_record_count", "source_record_sha256", "source_old_price", "source_new_price",
                "source_old_shares", "source_new_shares", "factor", "decision", "reason", "boundary_rule",
            ]
            _safe_write_csv(temp_dir / "event_decisions.csv", event_fields, all_decisions)
            _safe_write_csv(temp_dir / "event_ledger_reconciliation.csv", [
                "date", "ledger_row_count", "ledger_event_ids", "ledger_event_types", "ledger_statuses",
                "price_adjust_row_count", "share_change_row_count", "reconciliation_status", "interpretation",
            ], event_reconciliation)
            _safe_write_csv(temp_dir / "invalid_ledger_rows.csv", [
                "ledger_line", "reason", "event_id", "event_date_gregorian", "event_type", "status", "source", "source_reference", "notes",
            ], invalid_ledger_rows)
            _safe_write_csv(temp_dir / "total_return.csv", [
                "date", "total_return_index", "status",
            ], [{"date": row["date"], "total_return_index": "", "status": "NOT_COMPUTED_NO_VERIFIED_INVESTOR_CASHFLOW_SERIES"} for row in adjusted_rows])
            _write_json(temp_dir / "quality_report.json", quality)

            # Detect input mutation during the build; never publish a manifest for moving inputs.
            final_hashes = {name: _input_meta(path, symbol_dir) for name, path in inputs.items()}
            if {k: v["sha256"] for k, v in initial_hashes.items()} != {k: v["sha256"] for k, v in final_hashes.items()}:
                raise InputError("One or more input files changed while the engine was running")

            output_meta = {}
            for path in sorted(temp_dir.iterdir()):
                if path.is_file():
                    output_meta[path.name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
            manifest = {
                "engine": "marketsage_adjustment_engine_v4",
                "engine_version": ENGINE_VERSION,
                "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                "symbol": symbol,
                "ticker": identity.get("ticker"),
                "primary_insCode": primary,
                "input_selection": "EXPLICIT_PATHS_NO_GLOB_OR_AUTO_LATEST_DISCOVERY",
                "inputs": final_hashes,
                "outputs": output_meta,
                "quality_status": quality_status,
                "production_approved": False,
                "expected_through": expected,
            }
            _write_json(temp_dir / "manifest.json", manifest)

        # Atomic publication: readers see either no output directory or the complete run.
        temp_dir.rename(out)
        return {
            "symbol": symbol,
            "engine_version": ENGINE_VERSION,
            "primary_insCode": primary,
            "status": quality_status,
            "quality_report": quality,
            "output_dir": str(out),
            "manifest_sha256": sha256_file(out / "manifest.json"),
        }
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
