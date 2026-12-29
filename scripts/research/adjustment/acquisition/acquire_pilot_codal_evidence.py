#!/usr/bin/env python3
"""Resume-safe direct CODAL acquisition for a deterministic MarketSage pilot-60 selection.

The existing downloader has a global per-invocation search budget. This wrapper
reuses its immutable per-symbol run checkpoints over bounded invocations and
reports complete only when all five corporate-action query plans are complete
for all selected symbols. It never classifies legal events or approves factors.
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

from scripts.research.adjustment.acquisition.download_codal_corporate_actions import (
    QUERY_PLAN,
    safe_component,
)

COLLECTOR = Path(__file__).with_name("download_codal_corporate_actions.py")
REQUIRED_QUERIES = tuple(item["id"] for item in QUERY_PLAN)


class PilotCodalError(RuntimeError):
    pass


def load_selection(path: Path) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PilotCodalError(f"cannot read pilot selection: {exc}") from exc
    if payload.get("status") != "PILOT_60_SELECTED_RESEARCH_ONLY":
        raise PilotCodalError("selection is not a research-only Pilot 60 artifact")
    symbols = payload.get("selected_symbols")
    if not isinstance(symbols, list) or len(symbols) != 60:
        raise PilotCodalError("selection must contain exactly 60 symbols")
    required = ("symbol", "company_name", "ins_code", "isin", "slug")
    seen_codes: set[str] = set()
    seen_symbols: set[str] = set()
    for item in symbols:
        if not isinstance(item, dict) or any(not str(item.get(k, "")).strip() for k in required):
            raise PilotCodalError("selected symbol is missing identity fields")
        code, symbol = str(item["ins_code"]), str(item["symbol"])
        if code in seen_codes or symbol in seen_symbols:
            raise PilotCodalError("selection contains duplicate ins_code or symbol")
        seen_codes.add(code)
        seen_symbols.add(symbol)
        if not str(item["isin"]).startswith("IRO1") or not code.isdigit():
            raise PilotCodalError(f"invalid ordinary-share identity for {symbol}")
    return symbols


def write_symbols_csv(symbols: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["symbol", "company_name", "ins_code"])
        writer.writeheader()
        for item in symbols:
            writer.writerow({key: item[key] for key in ("symbol", "company_name", "ins_code")})


def inspect_progress(symbols: list[dict], output_root: Path, run_id: str) -> dict:
    complete, incomplete, failed = [], [], []
    for item in symbols:
        run_dir = output_root / safe_component(item["symbol"]) / "runs" / safe_component(run_id)
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.exists():
            incomplete.append(item["symbol"])
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            failed.append({"symbol": item["symbol"], "reason": f"invalid manifest: {exc}"})
            continue
        progress = manifest.get("query_progress") or {}
        bad_status = manifest.get("status") in {
            "PAUSED_RATE_LIMIT", "PAUSED_NETWORK_OR_PARSE_ERROR", "FAILED_HTTP"
        }
        if bad_status:
            failed.append({"symbol": item["symbol"], "reason": manifest.get("stopped_reason", manifest.get("status"))})
        elif all(bool(progress.get(query, {}).get("completed")) for query in REQUIRED_QUERIES):
            complete.append(item["symbol"])
        else:
            incomplete.append(item["symbol"])
    return {
        "complete_count": len(complete),
        "incomplete_count": len(incomplete),
        "failed_count": len(failed),
        "complete_symbols": complete,
        "incomplete_symbols": incomplete,
        "failures": failed,
        "status": "CODAL_DISCOVERY_COMPLETE" if len(complete) == 60 and not failed
                  else "CODAL_ACQUISITION_BLOCKED" if failed else "CODAL_ACQUISITION_INCOMPLETE",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--max-rounds", type=int, default=20)
    parser.add_argument("--max-search-requests", type=int, default=20)
    parser.add_argument("--delay", type=float, default=3.0)
    parser.add_argument("--download-delay", type=float, default=1.0)
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--symbols-csv", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    args = parser.parse_args()
    if args.max_rounds < 1 or args.max_search_requests < 1 or args.timeout < 1:
        raise SystemExit("max-rounds, max-search-requests and timeout must be positive")
    symbols = load_selection(args.selection)
    write_symbols_csv(symbols, args.symbols_csv)
    args.output_root.mkdir(parents=True, exist_ok=True)

    rounds = []
    progress = inspect_progress(symbols, args.output_root, args.run_id)
    for round_no in range(1, args.max_rounds + 1):
        if progress["status"] != "CODAL_ACQUISITION_INCOMPLETE":
            break
        before = progress["complete_count"]
        command = [
            sys.executable, str(COLLECTOR),
            "--symbols-file", str(args.symbols_csv),
            "--scope", "corporate-actions",
            "--output-root", str(args.output_root),
            "--run-id", args.run_id,
            "--max-search-requests", str(args.max_search_requests),
            "--delay", str(args.delay),
            "--download-delay", str(args.download_delay),
            "--timeout", str(args.timeout),
        ]
        result = subprocess.run(command, check=False)
        progress = inspect_progress(symbols, args.output_root, args.run_id)
        rounds.append({
            "round": round_no,
            "collector_returncode": result.returncode,
            "completed_symbols_before": before,
            "completed_symbols_after": progress["complete_count"],
            "incomplete_symbols_after": progress["incomplete_count"],
            "failed_symbols_after": progress["failed_count"],
        })
        if progress["status"] == "CODAL_ACQUISITION_BLOCKED":
            break
        if progress["complete_count"] == before and result.returncode != 0:
            break

    summary = {
        "schema": "marketsage.pilot60.direct-codal-acquisition.v1",
        "run_id": args.run_id,
        "selection_file": str(args.selection),
        "selected_symbol_count": len(symbols),
        "required_query_ids": list(REQUIRED_QUERIES),
        "max_rounds": args.max_rounds,
        "rounds_executed": rounds,
        **progress,
        "legal_event_classification": "NOT_PERFORMED",
        "adjustment_factor_approval": False,
        "production_approved": False,
    }
    args.summary_json.parent.mkdir(parents=True, exist_ok=True)
    args.summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                 encoding="utf-8")
    print(json.dumps({key: summary[key] for key in (
        "status", "selected_symbol_count", "complete_count", "incomplete_count",
        "failed_count", "rounds_executed"
    )}, ensure_ascii=False, indent=2))
    return 0 if progress["status"] == "CODAL_DISCOVERY_COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
