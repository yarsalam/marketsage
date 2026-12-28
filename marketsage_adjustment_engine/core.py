from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Any, Iterable

ENGINE_VERSION = "3.0.0"
PRICE_FIELDS = ("open", "high", "low", "last", "volume", "close")
BLOCKING_LEDGER_STATUSES = {"BLOCKED", "QUARANTINED", "REJECTED"}


def dec(value: Any) -> Decimal | None:
    if value is None or value is False or value == "":
        return None
    try:
        result = Decimal(str(value).strip())
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        return None


def fmt_decimal(value: Any) -> Any:
    return format(value, "f") if isinstance(value, Decimal) else value


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def date_from_deven(value: Any) -> str:
    raw = str(value).strip()
    if len(raw) != 8 or not raw.isdigit():
        raise ValueError(f"Invalid TSETMC dEven/date: {value!r}")
    return datetime.strptime(raw, "%Y%m%d").date().isoformat()


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8-sig") as stream:
        return json.load(stream)


def records_from_json(path: Path, key: str) -> list[dict[str, Any]]:
    obj = load_json(path)
    if not isinstance(obj, dict) or not isinstance(obj.get(key), list):
        raise ValueError(f"{path}: expected an object containing list {key!r}")
    rows = obj[key]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{path}: {key!r} contains a non-object record")
    return rows


def exact_inscode(row: dict[str, Any], primary_inscode: str) -> bool:
    value = row.get("insCode")
    return value is not None and str(value).strip() == str(primary_inscode).strip()


def load_a0(path: Path) -> dict[str, dict[str, Any]]:
    """Parse TSETMC chart A0 records: date, high, low, open, pDrCotVal, volume, pClosing."""
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise ValueError(f"A0 file is empty: {path}")
    result: dict[str, dict[str, Any]] = {}
    for line_no, record in enumerate(text.split(";"), start=1):
        record = record.strip()
        if not record:
            continue
        fields = next(csv.reader(StringIO(record)))
        if len(fields) != 7:
            raise ValueError(f"A0 line {line_no}: expected 7 fields, got {len(fields)}")
        date = date_from_deven(fields[0])
        if date in result:
            raise ValueError(f"A0 duplicate date: {date}")
        # Official TSETMC A0 order: date, high, low, open, last, volume, close.
        values = {
            "open": dec(fields[3]),
            "high": dec(fields[1]),
            "low": dec(fields[2]),
            "last": dec(fields[4]),
            "volume": dec(fields[5]),
            "close": dec(fields[6]),
        }
        if any(v is None for v in values.values()):
            raise ValueError(f"A0 line {line_no} ({date}): non-numeric or missing field")
        if any(values[k] <= 0 for k in ("open", "high", "low", "last", "close")):
            raise ValueError(f"A0 line {line_no} ({date}): non-positive OHLC/last price")
        if values["volume"] < 0:
            raise ValueError(f"A0 line {line_no} ({date}): negative volume")
        result[date] = {"date": date, **values, "source_line": line_no}
    if not result:
        raise ValueError(f"No A0 data rows parsed from {path}")
    return dict(sorted(result.items()))


def load_json_daily(path: Path, primary_inscode: str) -> dict[str, dict[str, Any]]:
    rows = records_from_json(path, "closingPriceDaily")
    matched = [row for row in rows if exact_inscode(row, primary_inscode)]
    if not matched:
        raise ValueError(f"No closingPriceDaily rows matched primary insCode {primary_inscode}")
    result: dict[str, dict[str, Any]] = {}
    for row in matched:
        date = date_from_deven(row.get("dEven"))
        if date in result:
            raise ValueError(f"Duplicate JSON daily dEven for primary instrument: {date}")
        result[date] = row
    return dict(sorted(result.items()))


def load_ledger(path: Path) -> dict[str, list[dict[str, str]]]:
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    if not path.exists():
        return grouped
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            date = (row.get("event_date_gregorian") or "").strip()
            if date:
                grouped[date].append({k: (v or "") for k, v in row.items()})
    return grouped


def backward_factor(row_date: str, event_factors: dict[str, Decimal]) -> Decimal:
    """Apply each event's factor only to observations strictly before its event date."""
    factor = Decimal("1")
    for event_date, event_factor in event_factors.items():
        if row_date < event_date:
            factor *= event_factor
    return factor


def _ledger_info(rows: list[dict[str, str]]) -> tuple[str, str, bool]:
    event_types = "|".join(sorted({r.get("event_type", "") for r in rows if r.get("event_type")}))
    statuses = "|".join(sorted({r.get("status", "") for r in rows if r.get("status")}))
    blocked = any((r.get("status", "").strip().upper() in BLOCKING_LEDGER_STATUSES) for r in rows)
    return event_types, statuses, blocked


def build_price_events(path: Path, primary: str, ledger: dict[str, list[dict[str, str]]]):
    rows = [r for r in records_from_json(path, "priceAdjust") if exact_inscode(r, primary)]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[date_from_deven(row.get("dEven"))].append(row)
    factors: dict[str, Decimal] = {}
    decisions: list[dict[str, Any]] = []
    for date in sorted(grouped):
        same_day = grouped[date]
        old = dec(same_day[0].get("pClosingNotAdjusted")) if len(same_day) == 1 else None
        new = dec(same_day[0].get("pClosing")) if len(same_day) == 1 else None
        event_type, ledger_status, blocked = _ledger_info(ledger.get(date, []))
        factor = None
        if len(same_day) > 1:
            decision, reason = "QUARANTINED", "MULTIPLE_PRICE_ADJUST_RECORDS_SAME_DATE"
        elif blocked:
            decision, reason = "QUARANTINED", "LEDGER_BLOCKED_OR_REJECTED"
        elif old is None or new is None or old <= 0 or new <= 0:
            decision, reason = "QUARANTINED", "INVALID_PRICE_ADJUST_VALUES"
        else:
            factor = new / old
            if factor <= 0:
                factor = None
                decision, reason = "QUARANTINED", "NON_POSITIVE_PRICE_FACTOR"
            else:
                factors[date] = factor
                decision, reason = "APPLIED_FOR_RESEARCH", "TSETMC_PRICE_ADJUST_RATIO_NOT_INDEPENDENTLY_REPROVEN_HERE"
        decisions.append({
            "event_date": date, "event_source": "TSETMC_PRICE_ADJUST",
            "event_type_ledger": event_type, "ledger_status": ledger_status,
            "source_old_price": old, "source_new_price": new,
            "price_factor": factor, "share_factor": "",
            "decision": decision, "reason": reason,
            "source_record_count": len(same_day),
        })
    return factors, decisions, len(rows)


def _chain_share_rows(rows: list[dict[str, Any]]) -> tuple[Decimal | None, str]:
    """Collapse a uniquely connected old->new same-day chain; reject ambiguous parallel legs."""
    pairs: list[tuple[Decimal, Decimal]] = []
    for row in rows:
        old, new = dec(row.get("numberOfShareOld")), dec(row.get("numberOfShareNew"))
        if old is None or new is None or old <= 0 or new <= 0:
            return None, "INVALID_SHARE_COUNTS"
        pairs.append((old, new))
    # Exact repeated provider rows do not represent an additional transformation.
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        return None, "NO_VALID_SHARE_CHANGE_ROWS"
    if len(pairs) == 1:
        return pairs[0][1] / pairs[0][0], "SINGLE_SHARE_COUNT_RATIO"
    starts = [pair for pair in pairs if not any(other[1] == pair[0] for other in pairs if other != pair)]
    if len(starts) != 1:
        return None, "AMBIGUOUS_SAME_DATE_SHARE_CHANGE_CHAIN"
    current = starts[0]
    used = [current]
    while len(used) < len(pairs):
        next_rows = [pair for pair in pairs if pair not in used and pair[0] == current[1]]
        if len(next_rows) != 1:
            return None, "NON_CONTIGUOUS_OR_AMBIGUOUS_SAME_DATE_SHARE_CHANGE_CHAIN"
        current = next_rows[0]
        used.append(current)
    return current[1] / starts[0][0], "CONTIGUOUS_SAME_DATE_SHARE_CHANGE_CHAIN"


def build_share_events(path: Path, primary: str):
    rows = [r for r in records_from_json(path, "instrumentShareChange") if exact_inscode(r, primary)]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[date_from_deven(row.get("dEven"))].append(row)
    factors: dict[str, Decimal] = {}
    decisions: list[dict[str, Any]] = []
    for date in sorted(grouped):
        same_day = grouped[date]
        factor, chain_reason = _chain_share_rows(same_day)
        if factor is None or factor <= 0:
            decision, reason = "QUARANTINED", chain_reason
            factor = None
        else:
            factors[date] = factor
            decision, reason = "APPLIED_FOR_VOLUME_BASIS_ONLY", chain_reason
        decisions.append({
            "event_date": date, "event_source": "TSETMC_SHARE_CHANGE",
            "event_type_ledger": "", "ledger_status": "",
            "source_old_price": "", "source_new_price": "",
            "price_factor": "", "share_factor": factor,
            "decision": decision, "reason": reason,
            "source_record_count": len(same_day),
        })
    return factors, decisions, len(rows)


def _daily_value(row: dict[str, Any] | None, field: str) -> Decimal | None:
    if row is None:
        return None
    provider_field = {
        "open": "priceFirst", "high": "priceMax", "low": "priceMin",
        "last": "pDrCotVal", "volume": "qTotTran5J", "close": "pClosing",
    }[field]
    return dec(row.get(provider_field))


def _write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: fmt_decimal(value) for key, value in row.items()})


def _discover_input(symbol_dir: Path, symbol: str, pattern: str, fallback: str | None = None) -> Path:
    matches = sorted(symbol_dir.glob(pattern))
    if matches:
        return matches[-1]
    if fallback:
        candidate = symbol_dir / fallback
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"No input matched {pattern!r} in {symbol_dir}")


def build_symbol(symbol_dir: Path, output_dir: Path | None = None) -> dict[str, Any]:
    symbol_dir = symbol_dir.resolve()
    identity_path = symbol_dir / "identity.json"
    ledger_path = symbol_dir / "event-ledger.csv"
    if not identity_path.exists():
        raise FileNotFoundError(identity_path)
    identity = load_json(identity_path)
    symbol = identity["symbol"]
    primary = str(identity["primary_insCode"])
    raw_dir = symbol_dir / "raw" / "tsetmc"
    daily_path = _discover_input(raw_dir, symbol, f"{symbol}_closing_daily_*.json", f"{symbol}_daily_raw.json")
    a0_path = raw_dir / f"{symbol}_raw_a0.csv"
    price_path = raw_dir / f"{symbol}_price_adjust_raw.json"
    share_path = raw_dir / f"{symbol}_share_change_raw.json"
    required = [identity_path, ledger_path, daily_path, a0_path, price_path, share_path]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing required inputs: " + ", ".join(missing))

    out = (output_dir or (symbol_dir / "engine-v3")).resolve()
    if out == symbol_dir or symbol_dir in out.parents and out == symbol_dir:
        raise ValueError("Output directory cannot be the symbol evidence directory")
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"Refusing to overwrite non-empty output directory: {out}")
    out.mkdir(parents=True, exist_ok=True)

    a0 = load_a0(a0_path)
    daily_json = load_json_daily(daily_path, primary)
    ledger = load_ledger(ledger_path)
    price_factors, price_decisions, price_count = build_price_events(price_path, primary, ledger)
    share_factors, share_decisions, share_count = build_share_events(share_path, primary)

    a0_dates, json_dates = set(a0), set(daily_json)
    json_traded = {
        date for date, row in daily_json.items()
        if (dec(row.get("qTotTran5J")) or Decimal("0")) > 0
    }
    json_zero_volume = json_dates - json_traded
    json_traded_not_in_a0 = sorted(json_traded - a0_dates)
    a0_without_json = sorted(a0_dates - json_dates)

    adjusted_rows: list[dict[str, Any]] = []
    reconciliation_rows: list[dict[str, Any]] = []
    for date, market in a0.items():
        source_json = daily_json.get(date)
        pf = backward_factor(date, price_factors)
        sf = backward_factor(date, share_factors)
        source_status = "A0_AND_JSON_MATCHED" if source_json else "A0_RECOVERED_JSON_MISSING"
        json_open = _daily_value(source_json, "open")
        a0_open = market["open"]
        open_invalid_recovered = bool(source_json and (json_open is None or json_open <= 0) and a0_open > 0)
        if open_invalid_recovered:
            source_status = "A0_OPEN_USED_JSON_OPEN_INVALID"
        row: dict[str, Any] = {
            "date": date, "insCode": primary,
            "raw_open": market["open"], "raw_high": market["high"],
            "raw_low": market["low"], "raw_close": market["close"],
            "raw_last": market["last"], "raw_volume": market["volume"],
            "price_adjustment_factor_cumulative": pf,
            "share_normalization_factor_cumulative": sf,
            "adjusted_open": market["open"] * pf,
            "adjusted_high": market["high"] * pf,
            "adjusted_low": market["low"] * pf,
            "adjusted_close": market["close"] * pf,
            "adjusted_last": market["last"] * pf,
            "share_normalized_volume": market["volume"] * sf,
            "raw_source": "TSETMC_A0",
            "source_status": source_status,
        }
        adjusted_rows.append(row)
        reconciliation_rows.append({
            "date": date,
            "a0_present": True,
            "json_present": source_json is not None,
            "json_volume": _daily_value(source_json, "volume"),
            "json_open": json_open,
            "a0_open": a0_open,
            "json_open_invalid": open_invalid_recovered,
            "json_high": _daily_value(source_json, "high"),
            "a0_high": market["high"],
            "json_low": _daily_value(source_json, "low"),
            "a0_low": market["low"],
            "json_close": _daily_value(source_json, "close"),
            "a0_close": market["close"],
            "json_last": _daily_value(source_json, "last"),
            "a0_last": market["last"],
            "source_status": source_status,
        })

    non_trading_rows = []
    for date in sorted(json_zero_volume):
        source = daily_json[date]
        non_trading_rows.append({
            "date": date, "insCode": primary,
            "json_open": _daily_value(source, "open"),
            "json_high": _daily_value(source, "high"),
            "json_low": _daily_value(source, "low"),
            "json_close": _daily_value(source, "close"),
            "json_last": _daily_value(source, "last"),
            "json_volume": _daily_value(source, "volume"),
            "classification": "NON_TRADING_ZERO_VOLUME",
            "note": "Preserved as a calendar observation; excluded from trading OHLCV series",
        })

    orphan_rows = []
    for date in json_traded_not_in_a0:
        source = daily_json[date]
        orphan_rows.append({
            "date": date, "insCode": primary,
            "json_open": _daily_value(source, "open"),
            "json_high": _daily_value(source, "high"),
            "json_low": _daily_value(source, "low"),
            "json_close": _daily_value(source, "close"),
            "json_last": _daily_value(source, "last"),
            "json_volume": _daily_value(source, "volume"),
            "classification": "TRADING_JSON_NOT_IN_A0_REQUIRES_REVIEW",
        })

    decisions = sorted(price_decisions + share_decisions, key=lambda row: (row["event_date"], row["event_source"]))
    event_fields = [
        "event_date", "event_source", "event_type_ledger", "ledger_status",
        "source_old_price", "source_new_price", "price_factor", "share_factor",
        "decision", "reason", "source_record_count",
    ]
    price_fields = [
        "date", "insCode", "raw_open", "raw_high", "raw_low", "raw_close",
        "raw_last", "raw_volume", "price_adjustment_factor_cumulative",
        "share_normalization_factor_cumulative", "adjusted_open", "adjusted_high",
        "adjusted_low", "adjusted_close", "adjusted_last", "share_normalized_volume",
        "raw_source", "source_status",
    ]
    _write_csv(out / "adjusted_ohlcv.csv", price_fields, adjusted_rows)
    _write_csv(out / "adjusted_close.csv", ["date", "raw_close", "price_adjustment_factor_cumulative", "adjusted_close"], adjusted_rows)
    _write_csv(out / "share_normalized_volume.csv", ["date", "raw_volume", "share_normalization_factor_cumulative", "share_normalized_volume"], adjusted_rows)
    _write_csv(out / "non_trading_observations.csv", [
        "date", "insCode", "json_open", "json_high", "json_low", "json_close",
        "json_last", "json_volume", "classification", "note",
    ], non_trading_rows)
    _write_csv(out / "data_reconciliation.csv", [
        "date", "a0_present", "json_present", "json_volume", "json_open", "a0_open",
        "json_open_invalid", "json_high", "a0_high", "json_low", "a0_low",
        "json_close", "a0_close", "json_last", "a0_last", "source_status",
    ], reconciliation_rows)
    _write_csv(out / "json_trading_not_in_a0.csv", [
        "date", "insCode", "json_open", "json_high", "json_low", "json_close",
        "json_last", "json_volume", "classification",
    ], orphan_rows)
    _write_csv(out / "event_decisions.csv", event_fields, decisions)
    _write_csv(out / "total_return.csv", ["date", "total_return_index", "status"], [
        {"date": row["date"], "total_return_index": "", "status": "NOT_COMPUTED_NO_VERIFIED_INVESTOR_CASHFLOW_SERIES"}
        for row in adjusted_rows
    ])

    quarantined = sum(1 for row in decisions if row["decision"] == "QUARANTINED")
    open_recovered = sum(1 for row in reconciliation_rows if row["json_open_invalid"])
    blocking = bool(json_traded_not_in_a0)
    quality = {
        "engine_version": ENGINE_VERSION,
        "symbol": symbol,
        "primary_insCode": primary,
        "status": "RESEARCH_OUTPUT_REQUIRES_REVIEW" if not blocking else "BLOCKED_TRADING_JSON_ROWS_NOT_IN_A0",
        "a0_trading_rows": len(a0),
        "json_daily_rows_for_primary_insCode": len(daily_json),
        "json_traded_rows": len(json_traded),
        "json_zero_volume_rows_preserved_separately": len(json_zero_volume),
        "a0_dates_missing_from_json_recovered": len(a0_without_json),
        "a0_dates_missing_from_json": a0_without_json,
        "json_traded_dates_missing_from_a0": json_traded_not_in_a0,
        "json_invalid_open_recovered_from_a0": open_recovered,
        "price_adjust_records_matched": price_count,
        "share_change_records_matched": share_count,
        "price_factor_dates_applied_for_research": len(price_factors),
        "share_factor_dates_applied_to_volume_only": len(share_factors),
        "quarantined_event_groups": quarantined,
        "date_range": {"from": min(a0), "to": max(a0)},
        "source_policy": {
            "trading_ohlcv": "TSETMC A0 chart data is canonical for trading-session OHLCV",
            "json_role": "Exact-insCode reconciliation and separate zero-volume calendar observations",
            "a0_only_date": "Included from A0 and marked A0_RECOVERED_JSON_MISSING",
            "invalid_json_open": "A0 value used; discrepancy explicitly recorded",
            "zero_volume_json": "Preserved separately, excluded from trading OHLCV",
            "price_adjust": "TSETMC pClosing / pClosingNotAdjusted, applied backward before event date for research only",
            "share_change": "TSETMC newShares / oldShares, applied to historical volume basis only; never inferred as a free capital increase",
            "same_date_price_and_share_change": "Independent price and volume transformations; no duplicate price factor",
            "total_return": "Not computed without verified investor cash-flow/payment series",
        },
        "production_approved": False,
    }
    (out / "quality_report.json").write_text(json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")

    input_files = {}
    for path in required:
        input_files[path.name] = {
            "path": str(path.relative_to(symbol_dir)),
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size,
        }
    output_files = {}
    for path in sorted(out.iterdir()):
        if path.is_file() and path.name != "manifest.json":
            output_files[path.name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
    manifest = {
        "engine": "marketsage_independent_adjustment_engine",
        "engine_version": ENGINE_VERSION,
        "symbol": symbol,
        "ticker": identity.get("ticker"),
        "primary_insCode": primary,
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "input_files": input_files,
        "output_files": output_files,
        "quality_status": quality["status"],
        "production_approved": False,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"symbol": symbol, **quality, "output_dir": str(out)}
