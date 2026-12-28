from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


ENGINE_VERSION = "2.0.0"
PRICE_FIELDS = {
    "open": "priceFirst",
    "high": "priceMax",
    "low": "priceMin",
    "close": "pClosing",
    "last": "pDrCotVal",
}
VOLUME_FIELD = "qTotTran5J"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def dec(value: Any) -> Decimal | None:
    if value is None or value is False or value == "":
        return None
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            return None
        return result
    except (InvalidOperation, ValueError, TypeError):
        return None


def date_from_deven(value: Any) -> str:
    raw = str(value)
    if not raw.isdigit() or len(raw) != 8:
        raise ValueError(f"Invalid dEven: {value!r}")
    return datetime.strptime(raw, "%Y%m%d").date().isoformat()


def load_json(path: Path) -> Any:
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                k: (format(v, "f") if isinstance(v, Decimal) else v)
                for k, v in row.items()
            })


def _records(obj: Any, key: str, path: Path) -> list[dict[str, Any]]:
    if not isinstance(obj, dict) or not isinstance(obj.get(key), list):
        raise ValueError(f"{path}: expected JSON object with list key {key!r}")
    return obj[key]


def _same_inscode(row: dict[str, Any], primary: str) -> bool:
    # json.load preserves integer precision; never route through float.
    value = row.get("insCode")
    return value is not None and str(value).strip() == str(primary).strip()


def _ledger_by_date(path: Path) -> dict[str, list[dict[str, str]]]:
    result: dict[str, list[dict[str, str]]] = defaultdict(list)
    if not path.exists():
        return result
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            raw_date = (row.get("event_date_gregorian") or "").strip()
            if raw_date:
                result[raw_date].append(row)
    return result


def _raw_daily_rows(path: Path, primary: str) -> list[dict[str, Any]]:
    obj = load_json(path)
    rows = _records(obj, "closingPriceDaily", path)
    accepted = [r for r in rows if _same_inscode(r, primary)]
    if not accepted:
        raise ValueError(f"No daily rows matched primary_insCode={primary}")
    dates = [date_from_deven(r.get("dEven")) for r in accepted]
    if len(dates) != len(set(dates)):
        raise ValueError("Duplicate daily dEven rows for primary instrument")
    return sorted(accepted, key=lambda r: date_from_deven(r["dEven"]))


def _price_events(path: Path, primary: str, ledger: dict[str, list[dict[str, str]]]):
    obj = load_json(path)
    rows = _records(obj, "priceAdjust", path)
    matched = [r for r in rows if _same_inscode(r, primary)]
    date_counts = Counter(date_from_deven(r.get("dEven")) for r in matched)
    factors: dict[str, Decimal] = {}
    decisions: list[dict[str, Any]] = []
    for row in matched:
        d = date_from_deven(row["dEven"])
        old = dec(row.get("pClosingNotAdjusted"))
        new = dec(row.get("pClosing"))
        ledger_rows = ledger.get(d, [])
        blocked = any((x.get("status") or "").upper() == "BLOCKED" for x in ledger_rows)
        reason = ""
        factor = None
        status = "ACCEPTED_FOR_RESEARCH"
        if date_counts[d] > 1:
            status, reason = "QUARANTINED", "MULTIPLE_PRICE_ADJUST_RECORDS_SAME_DATE"
        elif blocked:
            status, reason = "QUARANTINED", "LEDGER_EXPLICITLY_BLOCKED"
        elif old is None or new is None or old <= 0 or new <= 0:
            status, reason = "QUARANTINED", "INVALID_PRICE_ADJUST_VALUES"
        else:
            factor = new / old
            if factor <= 0:
                status, reason, factor = "QUARANTINED", "NON_POSITIVE_FACTOR", None
            else:
                factors[d] = factor
                reason = "TSETMC_PRICE_ADJUST_RATIO"
        decisions.append({
            "event_date": d, "event_source": "TSETMC_PRICE_ADJUST",
            "event_type_ledger": "|".join(x.get("event_type", "") for x in ledger_rows),
            "source_old_price": old, "source_new_price": new,
            "price_factor": factor, "share_factor": "",
            "decision": status, "reason": reason,
        })
    return factors, decisions, len(matched)


def _share_events(path: Path, primary: str):
    obj = load_json(path)
    rows = _records(obj, "instrumentShareChange", path)
    matched = [r for r in rows if _same_inscode(r, primary)]
    date_counts = Counter(date_from_deven(r.get("dEven")) for r in matched)
    factors: dict[str, Decimal] = {}
    decisions: list[dict[str, Any]] = []
    for row in matched:
        d = date_from_deven(row["dEven"])
        old = dec(row.get("numberOfShareOld"))
        new = dec(row.get("numberOfShareNew"))
        factor = None
        status = "ACCEPTED_FOR_RESEARCH"
        if date_counts[d] > 1:
            status, reason = "QUARANTINED", "MULTIPLE_SHARE_CHANGE_RECORDS_SAME_DATE"
        elif old is None or new is None or old <= 0 or new <= 0:
            status, reason = "QUARANTINED", "INVALID_SHARE_COUNTS"
        else:
            factor = new / old
            factors[d] = factor
            reason = "SHARE_COUNT_RATIO_VOLUME_BASIS_ONLY"
        decisions.append({
            "event_date": d, "event_source": "TSETMC_SHARE_CHANGE",
            "event_type_ledger": "", "source_old_price": "",
            "source_new_price": "", "price_factor": "",
            "share_factor": factor, "decision": status, "reason": reason,
        })
    return factors, decisions, len(matched)


def _backward_factor(row_date: str, event_factors: dict[str, Decimal]) -> Decimal:
    factor = Decimal("1")
    for event_date, event_factor in event_factors.items():
        if row_date < event_date:
            factor *= event_factor
    return factor


def build_symbol(symbol_dir: Path, output_dir: Path | None = None) -> dict[str, Any]:
    symbol_dir = symbol_dir.resolve()
    tsetmc = symbol_dir / "raw" / "tsetmc"
    identity_path = symbol_dir / "identity.json"
    ledger_path = symbol_dir / "event-ledger.csv"
    identity = load_json(identity_path)
    symbol = identity["symbol"]
    primary = str(identity["primary_insCode"])

    # Prefer the dated closing-daily snapshot when present; it is newer than
    # the older daily_raw snapshot in the current research evidence folders.
    dated_daily_path = tsetmc / f"{symbol}_closing_daily_20261118.json"
    daily_path = dated_daily_path if dated_daily_path.exists() else (tsetmc / f"{symbol}_daily_raw.json")
    price_path = tsetmc / f"{symbol}_price_adjust_raw.json"
    share_path = tsetmc / f"{symbol}_share_change_raw.json"
    required = [identity_path, ledger_path, daily_path, price_path, share_path]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise FileNotFoundError("Missing required inputs: " + ", ".join(missing))

    ledger = _ledger_by_date(ledger_path)
    daily = _raw_daily_rows(daily_path, primary)
    price_factors, price_decisions, price_count = _price_events(price_path, primary, ledger)
    share_factors, share_decisions, share_count = _share_events(share_path, primary)

    # A date can have both PA and SC. Price is adjusted once from PA;
    # SC independently controls the share-count basis for volume.
    output_rows = []
    for raw in daily:
        d = date_from_deven(raw["dEven"])
        pf = _backward_factor(d, price_factors)
        sf = _backward_factor(d, share_factors)
        row: dict[str, Any] = {
            "date": d,
            "insCode": primary,
            "raw_open": dec(raw.get("priceFirst")),
            "raw_high": dec(raw.get("priceMax")),
            "raw_low": dec(raw.get("priceMin")),
            "raw_close": dec(raw.get("pClosing")),
            "raw_last": dec(raw.get("pDrCotVal")),
            "raw_volume": dec(raw.get(VOLUME_FIELD)),
            "price_adjustment_factor_cumulative": pf,
            "share_normalization_factor_cumulative": sf,
            "adjusted_open": None, "adjusted_high": None,
            "adjusted_low": None, "adjusted_close": None,
            "adjusted_last": None, "share_normalized_volume": None,
        }
        for field in ("open", "high", "low", "close", "last"):
            raw_value = row[f"raw_{field}"]
            row[f"adjusted_{field}"] = raw_value * pf if raw_value is not None else None
        raw_volume = row["raw_volume"]
        row["share_normalized_volume"] = raw_volume * sf if raw_volume is not None else None
        output_rows.append(row)

    # Keep the total-return concept separate. This engine version deliberately
    # does not infer DPS/payment dates from a price-adjust factor.
    total_return_rows = [{
        "date": r["date"], "total_return_index": "",
        "status": "NOT_COMPUTED_NO_VERIFIED_INVESTOR_CASHFLOW_SERIES",
    } for r in output_rows]

    decisions = sorted(price_decisions + share_decisions, key=lambda x: (x["event_date"], x["event_source"]))
    out = output_dir or (symbol_dir / "engine-v2")
    out.mkdir(parents=True, exist_ok=True)

    price_fields = [
        "date", "insCode", "raw_open", "raw_high", "raw_low", "raw_close",
        "raw_last", "raw_volume", "price_adjustment_factor_cumulative",
        "share_normalization_factor_cumulative", "adjusted_open",
        "adjusted_high", "adjusted_low", "adjusted_close", "adjusted_last",
        "share_normalized_volume",
    ]
    write_csv(out / "adjusted_ohlcv.csv", price_fields, output_rows)
    write_csv(out / "adjusted_close.csv", [
        "date", "raw_close", "price_adjustment_factor_cumulative", "adjusted_close"
    ], output_rows)
    write_csv(out / "share_normalized_volume.csv", [
        "date", "raw_volume", "share_normalization_factor_cumulative",
        "share_normalized_volume"
    ], output_rows)
    write_csv(out / "total_return.csv", [
        "date", "total_return_index", "status"
    ], total_return_rows)
    write_csv(out / "event_decisions.csv", [
        "event_date", "event_source", "event_type_ledger",
        "source_old_price", "source_new_price", "price_factor",
        "share_factor", "decision", "reason"
    ], decisions)

    hashes = {p.name: sha256_file(p) for p in required}
    quarantined = sum(1 for x in decisions if x["decision"] == "QUARANTINED")
    quality = {
        "symbol": symbol,
        "primary_insCode": primary,
        "daily_rows": len(daily),
        "price_adjust_records_matched": price_count,
        "share_change_records_matched": share_count,
        "accepted_price_factor_dates": len(price_factors),
        "accepted_share_factor_dates": len(share_factors),
        "quarantined_event_records": quarantined,
        "duplicate_daily_dates": 0,
        "status": "RESEARCH_OUTPUT_GENERATED_NOT_PRODUCTION_APPROVED",
        "rules": [
            "Exact primary_insCode matching only",
            "PriceAdjust ratio applied once per accepted event date",
            "ShareChange affects volume normalization only",
            "Multiple same-date records are quarantined",
            "Explicit BLOCKED ledger dates quarantine PriceAdjust factors",
            "Total return is not computed without verified cashflow data",
        ],
    }
    (out / "quality_report.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    manifest = {
        "engine": "marketsage_adjustment_engine",
        "engine_version": ENGINE_VERSION,
        "symbol": symbol,
        "ticker": identity.get("ticker"),
        "primary_insCode": primary,
        "generated_at_utc": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "input_files": {p.name: {"path": str(p.relative_to(symbol_dir)), "sha256": hashes[p.name]} for p in required},
        "output_files": {},
        "daily_rows": len(daily),
        "price_adjust_records": price_count,
        "share_change_records": share_count,
        "production_approved": False,
        "acceptance_status": "RESEARCH_ONLY",
    }
    for p in sorted(out.iterdir()):
        if p.is_file() and p.name != "manifest.json":
            manifest["output_files"][p.name] = {"sha256": sha256_file(p), "bytes": p.stat().st_size}
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"symbol": symbol, **quality, "output_dir": str(out)}


def run_repository(repo_root: Path, symbols: list[str]) -> list[dict[str, Any]]:
    base = repo_root / "data" / "market-research" / "iran-equities" / "adjustment-evidence"
    results = []
    for symbol in symbols:
        results.append(build_symbol(base / symbol))
    return results
