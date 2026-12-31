#!/usr/bin/env python3
"""Select a deterministic, evidence-backed 60-symbol Iranian equity research pilot.

Input is an enriched, single-snapshot CSV. The candidate catalog alone is
intentionally insufficient. Selection fails closed on missing/stale/mixed data.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from datetime import date
from pathlib import Path

REQUIRED = {
    "as_of_date", "symbol", "slug", "ins_code", "isin", "company_name",
    "sector_code", "avg_daily_turnover_20d", "market_cap",
    "trading_days_20d", "positive_volume_days_20d", "corporate_action_count",
    "corporate_action_types", "data_gap_days", "unresolved_event_count",
    "source_coverage", "last_trade_date", "instrument_status",
}
COVERAGE_SOURCES = {"A0", "A1", "DAILY", "PA", "SC", "TSETMC_CODAL_MIRROR"}


class SelectionError(ValueError):
    """Input is insufficient or inconsistent for a defensible pilot selection."""


def _integer(row: dict[str, str], field: str, *, minimum: int = 0, allow_missing: bool = False) -> int | None:
    raw = row[field].strip()
    if not raw and allow_missing:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise SelectionError(f"{field} must be an integer: {raw!r}") from exc
    if value < minimum:
        raise SelectionError(f"{field} must be >= {minimum}")
    return value


def _number(row: dict[str, str], field: str, *, positive: bool = False, allow_missing: bool = False) -> float | None:
    raw = row[field].strip()
    if not raw and allow_missing:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SelectionError(f"{field} must be numeric: {raw!r}") from exc
    if not math.isfinite(value) or (value <= 0 if positive else value < 0):
        if allow_missing and value == 0:
            return None
        op = "positive" if positive else "non-negative"
        raise SelectionError(f"{field} must be {op}")
    return value


def _coverage(raw: str) -> tuple[str, ...]:
    values = tuple(sorted({part.strip().upper() for part in raw.replace(",", "|").replace(";", "|").split("|") if part.strip()}))
    unknown = set(values) - COVERAGE_SOURCES
    if unknown:
        raise SelectionError(f"unknown source_coverage values: {sorted(unknown)}")
    return values


def load_snapshot(path: Path, expected_as_of_date: str) -> tuple[list[dict], str, str]:
    try:
        expected_date = date.fromisoformat(expected_as_of_date)
    except ValueError as exc:
        raise SelectionError("expected_as_of_date must use YYYY-MM-DD") from exc
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    rows: list[dict] = []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or not REQUIRED.issubset(set(reader.fieldnames)):
            missing = sorted(REQUIRED - set(reader.fieldnames or []))
            raise SelectionError(f"missing required columns: {missing}")
        raw_records = list(reader)

    # Check snapshot coherence before row-level validation so a mixed snapshot
    # is reported even when one row also has an invalid last_trade_date.
    snapshot_dates = []
    for line_no, raw in enumerate(raw_records, 2):
        if not any((raw.get(key) or "").strip() for key in REQUIRED):
            continue
        try:
            snapshot_dates.append(date.fromisoformat((raw.get("as_of_date") or "").strip()))
        except ValueError as exc:
            raise SelectionError(
                f"line {line_no}: as_of_date must use YYYY-MM-DD"
            ) from exc
    if not snapshot_dates:
        raise SelectionError("snapshot is empty")
    snapshots = set(snapshot_dates)
    if len(snapshots) != 1:
        raise SelectionError("mixed as_of_date values; one coherent snapshot is required")
    if next(iter(snapshots)) != expected_date:
        raise SelectionError(
            f"snapshot date {next(iter(snapshots)).isoformat()} does not match required "
            f"as_of_date {expected_date.isoformat()}"
        )

    for line_no, raw in enumerate(raw_records, 2):
            row = {key: (raw.get(key) or "").strip() for key in REQUIRED}
            if not any(row.values()):
                continue
            try:
                as_of = date.fromisoformat(row["as_of_date"])
                last_trade = date.fromisoformat(row["last_trade_date"])
            except ValueError as exc:
                raise SelectionError(f"line {line_no}: dates must use YYYY-MM-DD") from exc
            if last_trade > as_of:
                raise SelectionError(f"line {line_no}: last_trade_date is after as_of_date")
            if row["instrument_status"].upper() not in {"A", "ACTIVE"}:
                raise SelectionError(f"line {line_no}: instrument is not active")
            if not all(row[k] for k in ("symbol", "slug", "ins_code", "isin", "sector_code")):
                raise SelectionError(f"line {line_no}: missing instrument identity or sector")
            if not row["isin"].startswith("IRO1") or not row["ins_code"].isdigit():
                raise SelectionError(f"line {line_no}: invalid ordinary-share identity")
            item = dict(row)
            item["_as_of"] = as_of
            item["_last_trade"] = last_trade
            item["_turnover"] = _number(row, "avg_daily_turnover_20d", allow_missing=True)
            item["_market_cap"] = _number(row, "market_cap", positive=True, allow_missing=True)
            for field in ("trading_days_20d", "positive_volume_days_20d"):
                item["_" + field] = _integer(row, field)
            for field in ("corporate_action_count", "data_gap_days", "unresolved_event_count"):
                item["_" + field] = _integer(row, field, allow_missing=True)
            if item["_trading_days_20d"] > 20 or item["_positive_volume_days_20d"] > item["_trading_days_20d"]:
                raise SelectionError(f"line {line_no}: inconsistent 20-day trading counts")
            item["_coverage"] = _coverage(row["source_coverage"])
            item["_action_types"] = tuple(sorted({
                x.strip().upper() for x in row["corporate_action_types"].replace(",", "|").replace(";", "|").split("|")
                if x.strip()
            }))
            if item["_corporate_action_count"] and item["_corporate_action_count"] > 0 and not item["_action_types"]:
                raise SelectionError(f"line {line_no}: action count exists without action types")
            rows.append(item)
    if not rows:
        raise SelectionError("snapshot is empty")
    snapshots = {r["_as_of"] for r in rows}
    if len(snapshots) != 1:
        raise SelectionError("mixed as_of_date values; one coherent snapshot is required")
    if next(iter(snapshots)) != expected_date:
        raise SelectionError(
            f"snapshot date {next(iter(snapshots)).isoformat()} does not match required "
            f"as_of_date {expected_date.isoformat()}"
        )
    if len({r["ins_code"] for r in rows}) != len(rows):
        raise SelectionError("duplicate ins_code")
    if len({r["isin"] for r in rows}) != len(rows):
        raise SelectionError("duplicate ISIN")
    if len({r["slug"] for r in rows}) != len(rows):
        raise SelectionError("duplicate slug")
    if len({r["symbol"] for r in rows}) != len(rows):
        raise SelectionError("duplicate symbol")
    return rows, next(iter(snapshots)).isoformat(), digest


def select_pilot(rows: list[dict], as_of_date: str, source_sha256: str) -> dict:
    selected: list[dict] = []
    used: set[str] = set()

    def add(cohort: str, ranked: list[dict], count: int, reason):
        chosen = [r for r in ranked if r["ins_code"] not in used][:count]
        if len(chosen) != count:
            raise SelectionError(f"{cohort}: need {count} eligible unique symbols, found {len(chosen)}")
        for rank, row in enumerate(chosen, 1):
            used.add(row["ins_code"])
            selected.append({
                "cohort": cohort, "rank": rank, "symbol": row["symbol"],
                "slug": row["slug"], "ins_code": row["ins_code"], "isin": row["isin"],
                "company_name": row["company_name"], "sector_code": row["sector_code"],
                "reason": reason(row),
                "metrics": {
                    "avg_daily_turnover_20d": row["_turnover"],
                    "market_cap": row["_market_cap"],
                    "trading_days_20d": row["_trading_days_20d"],
                    "positive_volume_days_20d": row["_positive_volume_days_20d"],
                    "corporate_action_count": row["_corporate_action_count"],
                    "corporate_action_types": list(row["_action_types"]),
                    "data_gap_days": row["_data_gap_days"],
                    "unresolved_event_count": row["_unresolved_event_count"],
                    "source_coverage": list(row["_coverage"]),
                    "last_trade_date": row["last_trade_date"],
                },
            })

    liquidity = sorted(
        (r for r in rows if r["_trading_days_20d"] >= 15 and r["_positive_volume_days_20d"] >= 10
         and r["_turnover"] is not None and r["_turnover"] > 0),
        key=lambda r: (-(r["_turnover"] or 0), -(r["_market_cap"] or 0), r["ins_code"]),
    )
    add("LIQUIDITY", liquidity, 20, lambda r: "Top 20 eligible by 20-day average daily turnover; market cap breaks ties.")

    remaining = [r for r in rows if r["ins_code"] not in used]
    sector_ranked = sorted(remaining, key=lambda r: (
        -(r["_turnover"] or 0), -(r["_market_cap"] or 0), r["sector_code"], r["ins_code"]
    ))
    sector_diverse = []
    seen_sectors = set()
    for r in sector_ranked:
        if r["sector_code"] not in seen_sectors:
            seen_sectors.add(r["sector_code"])
            sector_diverse.append(r)
    add("SECTOR_DIVERSITY", sector_diverse, 20,
        lambda r: "First selected symbol from this sector, ranked by turnover then market cap.")

    remaining = [r for r in rows if r["ins_code"] not in used]
    complex_events = sorted((r for r in remaining if r["_corporate_action_count"] is not None
                             and r["_corporate_action_count"] > 0), key=lambda r: (
        -(r["_corporate_action_count"] or 0), -len(r["_action_types"]),
        -(r["_data_gap_days"] or 0), r["ins_code"]
    ))
    add("CORPORATE_ACTION_COMPLEXITY", complex_events, 10,
        lambda r: "Highest historical corporate-action count; action-type diversity and gaps break ties.")

    remaining = [r for r in rows if r["ins_code"] not in used]
    data_challenges = sorted((r for r in remaining if
                              r["_unresolved_event_count"] is None or (r["_unresolved_event_count"] or 0) > 0
                              or r["_data_gap_days"] is None or (r["_data_gap_days"] or 0) > 0
                              or r["_turnover"] is None or r["_market_cap"] is None
                              or len(r["_coverage"]) < len(COVERAGE_SOURCES)), key=lambda r: (
        0 if r["_unresolved_event_count"] is None else 1,
        -(r["_unresolved_event_count"] or 0),
        0 if r["_data_gap_days"] is None else 1,
        -(r["_data_gap_days"] or 0),
        len(r["_coverage"]),
        0 if r["_turnover"] is None else 1,
        0 if r["_market_cap"] is None else 1,
        -(r["_corporate_action_count"] or 0), r["ins_code"]
    ))
    add("DATA_QUALITY_CHALLENGE", data_challenges, 10,
        lambda r: "Highest unresolved-event count, then data gaps, then lowest source coverage.")

    if len(selected) != 60 or len(used) != 60:
        raise SelectionError("internal selection invariant failed: expected exactly 60 unique symbols")
    counts = Counter(item["cohort"] for item in selected)
    return {
        "schema_version": 1,
        "status": "PILOT_60_SELECTED_RESEARCH_ONLY",
        "as_of_date": as_of_date,
        "source_sha256": source_sha256,
        "selection_policy": {
            "cohorts": {"LIQUIDITY": 20, "SECTOR_DIVERSITY": 20,
                        "CORPORATE_ACTION_COMPLEXITY": 10, "DATA_QUALITY_CHALLENGE": 10},
            "exclusive_primary_cohort": True,
            "tie_breaker": "ins_code ascending",
            "liquidity_eligibility": {"trading_days_20d_min": 15, "positive_volume_days_20d_min": 10},
            "data_quality_order": ["unresolved_event_count desc", "data_gap_days desc",
                                   "source_coverage_count asc", "corporate_action_count desc"],
            "limitations": [
                "Selection is a research sampling design, not an investment recommendation.",
                "Candidate coverage is limited to the supplied TSETMC catalog; unlisted new candidates cannot be selected.",
                "Instrument active status is a recent-trading proxy, not a legal listing-status certification.",
                "Corporate-action counts are raw PA/SC source-record counts; duplicate or overlapping records may remain.",
                "Unresolved-event count is the unreconciled PA/SC record count until CODAL legal-event matching is completed.",
                "All inputs must come from one coherent as_of_date snapshot.",
                "Source coverage labels are evidence-presence indicators, not quality approvals.",
                "TSETMC_CODAL_MIRROR is not direct CODAL evidence; direct CODAL documents require a separate acquisition and reconciliation stage.",
                "Selected instruments still require identity, source, event and output QA.",
                "No production approval or accepted adjusted series is implied.",
            ],
        },
        "cohort_counts": dict(sorted(counts.items())),
        "selected_count": len(selected),
        "selected_symbols": selected,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Enriched single-snapshot CSV")
    parser.add_argument("--expected-as-of-date", required=True,
                        help="Exact date of the validated source snapshot (YYYY-MM-DD)")
    parser.add_argument("--output-json", type=Path, required=True)
    args = parser.parse_args()
    rows, as_of, digest = load_snapshot(args.input, args.expected_as_of_date)
    result = select_pilot(rows, as_of, digest)
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("status", "as_of_date", "selected_count", "cohort_counts", "source_sha256")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
