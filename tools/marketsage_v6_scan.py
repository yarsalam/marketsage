#!/usr/bin/env python3
"""Run a full-history evidence inventory and human-review queue (V6 alpha)."""
from __future__ import annotations

import argparse
import csv
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from marketsage_adjustment_engine_v6 import __version__  # noqa: E402
from marketsage_adjustment_engine_v6.audit import input_file_metadata, runtime_metadata, write_json  # noqa: E402
from marketsage_adjustment_engine_v6.scanner import build_scan  # noqa: E402


def write_csv(path: Path, rows: list[dict]) -> None:
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    # Preserve a useful header for an empty review queue.
    if not columns:
        columns = ["candidate_id", "subject_key", "event_date", "source_type", "event_resolution_status"]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            output = dict(row)
            for key, value in output.items():
                if isinstance(value, (dict, list)):
                    output[key] = __import__("json").dumps(value, ensure_ascii=False, sort_keys=True)
            writer.writerow(output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol-dir", required=True, help="Symbol evidence directory")
    parser.add_argument("--symbol", required=True, help="Display symbol, e.g. فولاد")
    parser.add_argument("--ins-code", required=True, help="Exact TSETMC instrument insCode")
    parser.add_argument("--a0", default="raw/tsetmc/foolad_raw_a0.csv", help="A0 canonical OHLCV CSV, relative to symbol-dir or absolute")
    parser.add_argument("--price-adjust-json", default="raw/tsetmc/foolad_price_adjust_raw.json")
    parser.add_argument("--share-change-json", default="raw/tsetmc/foolad_share_change_raw.json")
    parser.add_argument("--ledger", default="event-ledger.csv")
    parser.add_argument("--daily-json", default=None, help="Optional daily TSETMC JSON, relative to symbol-dir or absolute")
    parser.add_argument("--decisions", default="engine-v6/decisions/decisions.jsonl", help="Append-only human decision log, relative to symbol-dir or absolute")
    parser.add_argument("--manual-events", default="engine-v6/manual-events/manual_events.jsonl", help="Append-only manual evidence event registry, relative to symbol-dir or absolute")
    parser.add_argument("--output-parent", default="engine-v6/runs", help="Output parent, relative to symbol-dir or absolute")
    args = parser.parse_args()

    symbol_dir = Path(args.symbol_dir).expanduser().resolve()
    def resolve(value: str | None) -> Path | None:
        if value is None:
            return None
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (symbol_dir / path).resolve()

    a0_path = resolve(args.a0)
    pa_path = resolve(args.price_adjust_json)
    sc_path = resolve(args.share_change_json)
    ledger_path = resolve(args.ledger)
    daily_path = resolve(args.daily_json)
    decisions_path = resolve(args.decisions)
    manual_events_path = resolve(args.manual_events)
    output_parent = resolve(args.output_parent)

    required = [a0_path, pa_path, sc_path, ledger_path]
    missing = [str(path) for path in required if path is None or not path.is_file()]
    if missing:
        parser.error("Required inputs missing: " + ", ".join(missing))
    if daily_path is not None and not daily_path.is_file():
        parser.error(f"Daily JSON not found: {daily_path}")
    if decisions_path is not None and not decisions_path.is_file():
        decisions_path = None
    if manual_events_path is not None and not manual_events_path.is_file():
        manual_events_path = None

    report = build_scan(
        symbol=args.symbol,
        ins_code=args.ins_code,
        a0_path=a0_path,
        pa_path=pa_path,
        sc_path=sc_path,
        ledger_path=ledger_path,
        daily_json_path=daily_path,
        decisions_path=decisions_path,
        manual_events_path=manual_events_path,
    )

    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%S%fZ")
    output_parent.mkdir(parents=True, exist_ok=True)
    final_dir = output_parent / f"v6-full-history-{run_id}"
    if final_dir.exists():
        raise FileExistsError(f"Refusing to overwrite: {final_dir}")

    source_paths = [a0_path, pa_path, sc_path, ledger_path, daily_path, decisions_path, manual_events_path]
    manifest = {
        "schema_version": "1.0",
        "engine": "MarketSage Adjustment Engine V6",
        "engine_version": __version__,
        "run_id": run_id,
        "generated_at_utc": now.isoformat(),
        "symbol": args.symbol,
        "ins_code": args.ins_code,
        "production_approved": False,
        "adjusted_ohlcv_generated": False,
        "total_return_computed": False,
        "scan_policy": report["scan_policy"],
        "inputs": input_file_metadata(source_paths),
        "runtime_and_code": runtime_metadata(
            ROOT,
            ROOT / "marketsage_adjustment_engine_v6",
            [
                Path(__file__).resolve(),
                (ROOT / "tools/record_v6_review_decision.py").resolve(),
                (ROOT / "tools/register_v6_manual_event.py").resolve(),
            ],
        ),
        "summary": {
            "a0_rows": report["a0_inventory"]["row_count"],
            "a0_first_date": report["a0_inventory"]["first_date"],
            "a0_last_date": report["a0_inventory"]["last_date"],
            "source_record_counts": report["source_record_counts"],
            "source_file_counts": report["source_file_counts"],
            "candidate_count": report["candidate_count"],
            "review_queue_count": report["review_queue_count"],
            "status_counts": report["status_counts"],
            "decision_chain_status": report["decision_chain_status"],
            "decision_chain_verified": report["decision_chain_verified"],
            "manual_event_log_count": report["manual_event_log_count"],
            "manual_event_chain_status": report["manual_event_chain_status"],
        },
    }

    staging = Path(tempfile.mkdtemp(prefix=".v6-scan-", dir=output_parent))
    try:
        write_json(staging / "scan_report.json", report)
        write_csv(staging / "event_candidates.csv", report["candidates"])
        write_csv(staging / "review_queue.csv", report["review_queue"])
        write_json(staging / "manifest.json", manifest)
        os.replace(staging, final_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print("========== MARKETSAGE ADJUSTMENT ENGINE V6 ==========")
    print(f"Version: {__version__}")
    print(f"Output: {final_dir}")
    print(f"A0 rows scanned: {report['a0_inventory']['row_count']}")
    print(f"A0 coverage: {report['a0_inventory']['first_date']} -> {report['a0_inventory']['last_date']}")
    print(f"PA records: {report['source_record_counts'].get('PA', 0)}")
    print(f"SC records: {report['source_record_counts'].get('SC', 0)}")
    print(f"Ledger records: {report['source_record_counts'].get('LEDGER', 0)}")
    print(f"Candidates: {report['candidate_count']}")
    print(f"Review queue: {report['review_queue_count']}")
    print(f"Statuses: {report['status_counts']}")
    print(f"Decision chain: {report['decision_chain_status']}")
    print(f"Manual event registry: {report['manual_event_chain_status']} ({report['manual_event_log_count']} records)")
    print("Production approval: NO")
    print("Adjusted OHLCV: NOT GENERATED")
    print("Total Return: NOT COMPUTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
