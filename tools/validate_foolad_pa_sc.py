#!/usr/bin/env python3
"""Run V5 PA/SC validation against the existing Foolad evidence files."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from marketsage_adjustment_engine_v5.pa_sc_validation import validate_pa_sc_cases  # noqa: E402


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object at root: {path}")
    return value


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_events_csv(path: Path, events: list[dict]) -> None:
    fields = []
    seen = set()
    for row in events:
        for key in row:
            if key not in seen:
                fields.append(key)
                seen.add(key)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(events)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbol-dir",
        default="data/market-research/iran-equities/adjustment-evidence/foolad",
        help="Foolad evidence directory relative to the repository root, unless absolute",
    )
    parser.add_argument(
        "--cases",
        default=str(ROOT / "fixtures/foolad_pa_sc_cases.json"),
        help="Structured evidence cases JSON",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Output parent directory (default: <symbol-dir>/engine-v5/pa-sc-validation)",
    )
    args = parser.parse_args()

    repo_root = Path.cwd().resolve()
    symbol_dir = Path(args.symbol_dir)
    if not symbol_dir.is_absolute():
        symbol_dir = (repo_root / symbol_dir).resolve()
    cases_path = Path(args.cases).resolve()
    raw_dir = symbol_dir / "raw/tsetmc"
    pa_path = raw_dir / "foolad_price_adjust_raw.json"
    sc_path = raw_dir / "foolad_share_change_raw.json"
    ledger_path = symbol_dir / "event-ledger.csv"

    required = [pa_path, sc_path, ledger_path, cases_path]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        parser.error("Required input file(s) missing: " + ", ".join(missing))

    pa_payload = read_json(pa_path)
    sc_payload = read_json(sc_path)
    price_rows = pa_payload.get("priceAdjust")
    share_rows = sc_payload.get("instrumentShareChange")
    if not isinstance(price_rows, list):
        raise ValueError("PA JSON must contain list key 'priceAdjust'")
    if not isinstance(share_rows, list):
        raise ValueError("SC JSON must contain list key 'instrumentShareChange'")

    with ledger_path.open(encoding="utf-8-sig", newline="") as handle:
        ledger_rows = list(csv.DictReader(handle))
    cases = read_json(cases_path)
    ins_code = str(cases.get("ins_code", "")).strip()
    if not ins_code:
        raise ValueError("Cases JSON must contain ins_code")

    report = validate_pa_sc_cases(
        price_adjust_rows=price_rows,
        share_change_rows=share_rows,
        ledger_rows=ledger_rows,
        evidence_cases=cases,
        expected_ins_code=ins_code,
        price_precision_policy=cases.get("price_precision_policy", "floor_to_integer_irr"),
    )

    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    output_parent = Path(args.output_dir) if args.output_dir else symbol_dir / "engine-v5/pa-sc-validation"
    if not output_parent.is_absolute():
        output_parent = (repo_root / output_parent).resolve()
    output_parent.mkdir(parents=True, exist_ok=True)
    final_dir = output_parent / f"foolad-pa-sc-{run_id}"
    if final_dir.exists():
        raise FileExistsError(f"Refusing to overwrite existing output: {final_dir}")

    source_files = [pa_path, sc_path, ledger_path, cases_path]
    manifest = {
        "engine_component": "marketsage_adjustment_engine_v5.pa_sc_validation",
        "run_id": run_id,
        "generated_at_utc": now.isoformat(),
        "symbol": report["symbol"],
        "ins_code": ins_code,
        "production_approved": False,
        "input_files": [
            {"path": str(path), "sha256": sha256(path), "size_bytes": path.stat().st_size}
            for path in source_files
        ],
        "report_summary": {
            "event_count": report["event_count"],
            "passed_event_count": report["passed_event_count"],
            "failed_event_count": report["failed_event_count"],
            "chronological_share_chain_status": report["chronological_share_chain_status"],
        },
    }

    # Publish atomically and never overwrite an earlier research run.
    staging = Path(tempfile.mkdtemp(prefix=".pa-sc-validation-", dir=output_parent))
    try:
        write_json(staging / "validation_report.json", report)
        write_events_csv(staging / "event_validation.csv", report["events"])
        write_json(staging / "manifest.json", manifest)
        os.replace(staging, final_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print("========== V5 FOOLAD PA/SC VALIDATION ==========")
    print(f"Output: {final_dir}")
    print(f"Events: {report['event_count']}")
    print(f"Passed: {report['passed_event_count']}")
    print(f"Failed: {report['failed_event_count']}")
    print(f"Share-chain status: {report['chronological_share_chain_status']}")
    print("\ndate       | PA formula                    | SC chain | source reconciliation")
    print("-----------+-------------------------------+----------+-----------------------")
    for row in report["events"]:
        print(
            f"{row['event_date']} | "
            f"{row.get('price_formula_status', 'MISSING'):29} | "
            f"{row.get('share_chain_match', 'MISSING'):8} | "
            f"{row['source_reconciliation']}"
        )
    print("\nProduction approval: NO (research validation only)")
    print("Total Return: NOT COMPUTED")
    return 0 if report["failed_event_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
