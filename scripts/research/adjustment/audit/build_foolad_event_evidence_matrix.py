#!/usr/bin/env python3
"""Build a fail-closed CODAL evidence coverage matrix for Foolad TSETMC events.

The tool groups 23 PriceAdjust and 12 ShareChange observations into dated
market-event candidates, joins the existing Event Ledger by exact Gregorian
date, and recognizes CODAL links only from explicit structured reconciliation
records. It never infers legal event identity from date proximity or factor
arithmetic and never changes the Event Ledger or adjustment factors.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_EVIDENCE = (
    REPO_ROOT
    / "data/market-research/iran-equities/adjustment-evidence/foolad"
)
DEFAULT_OUTPUT = Path("foolad-event-evidence-matrix")


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def gregorian_date(raw: Any) -> str:
    value = str(raw or "").strip()
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    if len(value) == 10 and value[4] == "-" and value[7] == "-":
        return value
    raise ValueError(f"unsupported TSETMC/ledger date: {raw!r}")


def load_ledger(path: Path) -> dict[str, dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    result: dict[str, dict[str, str]] = {}
    for row in rows:
        date = gregorian_date(row.get("event_date_gregorian"))
        if date in result:
            raise ValueError(f"duplicate Event Ledger date: {date}")
        result[date] = row
    return result


def _records(payload: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("TSETMC payload must be a JSON object")
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            if not all(isinstance(item, dict) for item in value):
                raise ValueError(f"{key} must contain JSON objects")
            return value
    raise ValueError(f"none of the expected record arrays found: {keys}")


def load_codal_links(paths: list[Path]) -> dict[str, dict[str, Any]]:
    """Read only explicit curated market-event links; raw dates alone do not link."""
    links: dict[str, dict[str, Any]] = {}
    for path in paths:
        payload = read_json(path)
        if not isinstance(payload, dict):
            continue
        market = payload.get("linked_market_event")
        reconciliation = payload.get("reconciliation")
        if not isinstance(market, dict) or not isinstance(reconciliation, dict):
            continue
        date = gregorian_date(market.get("d_even_gregorian"))
        status = str(reconciliation.get("candidate_link_status") or
                     reconciliation.get("link_status") or
                     "STRUCTURED_LINK_STATUS_UNSPECIFIED")
        record = {
            "codal_record_id": str(payload.get("record_id") or path.stem),
            "codal_record_path": str(path),
            "codal_record_sha256": sha256_file(path),
            "codal_link_status": status,
            "reviewer_decision": str(reconciliation.get("reviewer_decision") or "PENDING"),
            "event_ledger_id": str(market.get("event_ledger_id") or ""),
        }
        if date in links and links[date] != record:
            raise ValueError(f"multiple curated CODAL links for market date {date}")
        links[date] = record
    return links


def build_matrix(
    *,
    price_adjust_path: Path,
    share_change_path: Path,
    ledger_path: Path,
    codal_paths: list[Path],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pa_payload = read_json(price_adjust_path)
    sc_payload = read_json(share_change_path)
    pa_rows = _records(pa_payload, ("priceAdjust", "price_adjust", "items"))
    sc_rows = _records(sc_payload, ("instrumentShareChange", "shareChange", "share_change", "items"))
    ledger = load_ledger(ledger_path)
    codal_links = load_codal_links(codal_paths)

    events: dict[str, dict[str, Any]] = {}
    for row in pa_rows:
        date = gregorian_date(row.get("dEven"))
        event = events.setdefault(date, {"date": date, "pa_rows": [], "sc_rows": []})
        event["pa_rows"].append(row)
    for row in sc_rows:
        date = gregorian_date(row.get("dEven"))
        event = events.setdefault(date, {"date": date, "pa_rows": [], "sc_rows": []})
        event["sc_rows"].append(row)

    matrix: list[dict[str, Any]] = []
    for date in sorted(events):
        event = events[date]
        ledger_row = ledger.get(date, {})
        if len(event["pa_rows"]) > 1 or len(event["sc_rows"]) > 1:
            raise ValueError(f"multiple same-feed observations on {date}; manual deduplication required")
        pa = event["pa_rows"][0] if event["pa_rows"] else {}
        sc = event["sc_rows"][0] if event["sc_rows"] else {}
        pa_factor = ""
        if pa:
            adjusted = float(pa.get("pClosing") or 0)
            unadjusted = float(pa.get("pClosingNotAdjusted") or 0)
            if adjusted <= 0 or unadjusted <= 0:
                raise ValueError(f"non-positive PriceAdjust close on {date}")
            pa_factor = f"{adjusted / unadjusted:.12g}"
        old_shares = sc.get("numberOfShareOld", "")
        new_shares = sc.get("numberOfShareNew", "")
        share_ratio = ""
        if sc:
            old_value, new_value = float(old_shares), float(new_shares)
            if old_value <= 0 or new_value <= 0:
                raise ValueError(f"non-positive ShareChange count on {date}")
            share_ratio = f"{new_value / old_value:.12g}"
        link = codal_links.get(date, {})
        ledger_id = ledger_row.get("event_id", "")
        matrix.append({
            "event_date_gregorian": date,
            "event_ledger_id": ledger_id,
            "ledger_event_type": ledger_row.get("event_type", ""),
            "ledger_status": ledger_row.get("status", ""),
            "price_adjust_present": bool(pa),
            "price_adjust_pClosing": pa.get("pClosing", ""),
            "price_adjust_pClosingNotAdjusted": pa.get("pClosingNotAdjusted", ""),
            "price_factor_raw_ratio": pa_factor,
            "share_change_present": bool(sc),
            "shares_old": old_shares,
            "shares_new": new_shares,
            "shares_delta": (float(new_shares) - float(old_shares)) if sc else "",
            "share_factor_new_to_old": share_ratio,
            "codal_record_id": link.get("codal_record_id", ""),
            "codal_record_path": link.get("codal_record_path", ""),
            "codal_record_sha256": link.get("codal_record_sha256", ""),
            "codal_link_status": link.get("codal_link_status", "NO_EXPLICIT_STRUCTURED_CODAL_LINK"),
            "reviewer_decision": link.get("reviewer_decision", "NOT_REVIEWED"),
            "codal_event_ledger_id": link.get("event_ledger_id", ""),
            "review_required": not bool(link) or link.get("reviewer_decision") != "APPROVED",
            "adjustment_policy": (
                "PA_RESEARCH_ONLY_UNVERIFIED" if pa else
                "SC_VOLUME_ONLY_UNTIL_FUNDING_CLASSIFIED"
            ) if pa or sc else "NO_TSETMC_SOURCE",
        })

    pa_dates = {gregorian_date(row["dEven"]) for row in pa_rows}
    sc_dates = {gregorian_date(row["dEven"]) for row in sc_rows}
    ledger_dates = set(ledger)
    event_dates = set(events)
    summary = {
        "schema_version": "1.0.0",
        "symbol": "فولاد",
        "identity_ins_code": "46348559193224090",
        "source_files": {
            "price_adjust": {"path": str(price_adjust_path), "sha256": sha256_file(price_adjust_path), "rows": len(pa_rows)},
            "share_change": {"path": str(share_change_path), "sha256": sha256_file(share_change_path), "rows": len(sc_rows)},
            "event_ledger": {"path": str(ledger_path), "sha256": sha256_file(ledger_path), "rows": len(ledger)},
        },
        "counts": {
            "price_adjust_observations": len(pa_rows),
            "share_change_observations": len(sc_rows),
            "unique_tsetmc_event_dates": len(event_dates),
            "dual_pa_sc_dates": len(pa_dates & sc_dates),
            "event_ledger_rows": len(ledger),
            "tsetmc_dates_without_ledger_match": sorted(event_dates - ledger_dates),
            "ledger_dates_without_tsetmc_match": sorted(ledger_dates - event_dates),
            "explicit_codal_links": len(codal_links),
            "events_without_explicit_codal_link": len(event_dates - set(codal_links)),
            "events_pending_human_review": sum(bool(row["review_required"]) for row in matrix),
        },
        "safety": {
            "date_overlap_is_not_event_identity_proof": True,
            "price_adjust_factors_accepted": False,
            "share_change_funding_source_inferred": False,
            "event_ledger_modified": False,
            "accepted_series_promoted": False,
            "production_approved": False,
        },
        "codal_records": [
            {
                "path": str(path),
                "sha256": sha256_file(path),
            }
            for path in codal_paths
        ],
    }
    return matrix, summary


def write_outputs(matrix: list[dict[str, Any]], summary: dict[str, Any], output_dir: Path) -> None:
    if output_dir.exists():
        raise FileExistsError(f"refusing to overwrite existing output directory: {output_dir}")
    output_dir.mkdir(parents=True)
    csv_path = output_dir / "foolad_event_evidence_matrix.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(matrix[0]) if matrix else [])
        writer.writeheader()
        writer.writerows(matrix)
    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--codal-record", type=Path, action="append", default=None,
                        help="Curated structured CODAL↔TSETMC reconciliation JSON; repeatable.")
    args = parser.parse_args()
    root = args.evidence_root
    codal_paths = args.codal_record
    if codal_paths is None:
        codal_paths = sorted((root / "codal").glob("*.json"))
    matrix, summary = build_matrix(
        price_adjust_path=root / "raw/tsetmc/foolad_price_adjust_raw.json",
        share_change_path=root / "raw/tsetmc/foolad_share_change_raw.json",
        ledger_path=root / "event-ledger.csv",
        codal_paths=codal_paths,
    )
    write_outputs(matrix, summary, args.output_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"matrix_csv={args.output_dir / 'foolad_event_evidence_matrix.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
