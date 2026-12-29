#!/usr/bin/env python3
"""Build a source-verified holder-level Total Return series from actual cashflows."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from marketsage_adjustment_engine_v7.actual_total_return import build_actual_total_return_series


def read_rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_rows(path: Path, rows: list[dict]):
    if not rows:
        raise ValueError(f"No rows to write: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prices", type=Path, required=True,
                        help="Daily raw-price CSV with date and close_raw_irr")
    parser.add_argument("--cashflows", type=Path, required=True,
                        help="Verified actual cashflow event CSV matching the documented schema")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--initial-shares", type=float, default=1.0)
    parser.add_argument("--initial-cash-irr", type=float, default=0.0)
    parser.add_argument("--base-index", type=float, default=100.0)
    args = parser.parse_args()

    prices_path = args.prices.resolve()
    cashflows_path = args.cashflows.resolve()
    output_dir = args.output_dir.resolve()
    prices = read_rows(prices_path)
    events = read_rows(cashflows_path)
    if not events:
        raise ValueError("Actual cashflow ledger is empty")

    daily, audit = build_actual_total_return_series(
        prices, events,
        initial_shares=args.initial_shares,
        initial_cash_irr=args.initial_cash_irr,
        base_index=args.base_index,
        require_verified=True,
    )
    write_rows(output_dir / "actual_total_return_index.csv", daily)
    write_rows(output_dir / "actual_total_return_event_audit.csv", audit)
    manifest = {
        "engine": "marketsage_adjustment_engine_v7.actual_total_return",
        "model": "SOURCE_VERIFIED_HOLDER_LEVEL_TIME_WEIGHTED_TOTAL_RETURN",
        "status": "SOURCE_VERIFIED",
        "price_rows": len(prices),
        "cashflow_events": len(events),
        "first_date": daily[0]["date"],
        "last_date": daily[-1]["date"],
        "initial_shares": args.initial_shares,
        "base_index": args.base_index,
        "ending_index_base_100": daily[-1]["actual_total_return_index_base_100"],
        "actual_payment_dates_used": True,
        "holder_level_cashflows_used": True,
        "source_hashes": {
            "prices_sha256": sha256(prices_path),
            "cashflows_sha256": sha256(cashflows_path),
        },
        "source_verification": {
            "all_events_verified": all(str(e.get("verification_status", "")).upper() in {"VERIFIED", "ACCEPTED"} for e in events),
            "all_events_have_source_ref": all(bool(str(e.get("source_ref", "")).strip()) for e in events),
            "all_events_have_sha256": all(len(str(e.get("source_sha256", "")).strip()) == 64 for e in events),
        },
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
