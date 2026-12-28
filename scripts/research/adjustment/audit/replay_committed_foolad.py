#!/usr/bin/env python3
"""Replay committed Foolad TSETMC evidence through V4 without network access.

The source capture and Event Ledger are read-only. V4 writes only into a fresh
temporary child of the symbol directory; the resulting research artifacts are
copied to a caller-supplied new output directory.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from marketsage_adjustment_engine_v4.core import build_symbol
EVIDENCE = ROOT / "data/market-research/iran-equities/adjustment-evidence"
SYMBOL_DIR = EVIDENCE / "foolad"
A0 = EVIDENCE / "_shared/official_chart_validation/foolad_official_chart_raw.decoded.csv"
INPUTS = {
    "identity": SYMBOL_DIR / "identity.json",
    "event_ledger": SYMBOL_DIR / "event-ledger.csv",
    "a0": A0,
    "daily": SYMBOL_DIR / "raw/tsetmc/foolad_closing_daily_20261118.json",
    "price_adjust": SYMBOL_DIR / "raw/tsetmc/foolad_price_adjust_raw.json",
    "share_change": SYMBOL_DIR / "raw/tsetmc/foolad_share_change_raw.json",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def replay(output_dir: Path) -> dict:
    missing = [name for name, path in INPUTS.items() if not path.is_file() or path.stat().st_size == 0]
    if missing:
        raise FileNotFoundError(f"missing committed Foolad inputs: {missing}")
    before = {name: sha256(path) for name, path in INPUTS.items()}
    if output_dir.exists():
        raise FileExistsError(f"refusing to overwrite output directory: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=False)

    with tempfile.TemporaryDirectory(prefix=".ci-v4-committed-replay-", dir=SYMBOL_DIR) as temp:
        engine_output = Path(temp) / "engine-v4"
        result = build_symbol(
            symbol_dir=SYMBOL_DIR,
            a0_file=str(A0),
            daily_json_file="raw/tsetmc/foolad_closing_daily_20261118.json",
            price_adjust_json_file="raw/tsetmc/foolad_price_adjust_raw.json",
            share_change_json_file="raw/tsetmc/foolad_share_change_raw.json",
            ledger_file="event-ledger.csv",
            output_dir=engine_output,
        )
        adjusted = read_rows(engine_output / "adjusted_ohlcv.csv")
        decisions = read_rows(engine_output / "event_decisions.csv")
        reconciliation = read_rows(engine_output / "event_ledger_reconciliation.csv")
        manifest = json.loads((engine_output / "manifest.json").read_text(encoding="utf-8"))
        if len(adjusted) < 4000 or not decisions or not reconciliation:
            raise RuntimeError("V4 replay did not produce the expected research artifacts")
        if result.get("production_approved") is True or manifest.get("production_approved") is not False:
            raise RuntimeError("V4 research replay must not approve production")
        shutil.copytree(engine_output, output_dir / "engine-v4")

    after = {name: sha256(path) for name, path in INPUTS.items()}
    if before != after:
        raise RuntimeError("committed source evidence changed during replay")
    summary = {
        "schema_version": 1,
        "symbol": "فولاد",
        "ins_code": "46348559193224090",
        "source_snapshot": {\n            "a0_through": result.get("quality_report", {}).get("date_coverage", {}).get("a0_through"),\n            "daily_json_through": result.get("quality_report", {}).get("date_coverage", {}).get("json_through"),\n        },
        "source_sha256": before,
        "engine_version": result.get("engine_version"),
        "engine_status": result.get("status"),
        "production_approved": False,
        "accepted_series_promoted": False,
        "total_return_computed": False,
        "quality_counts": result.get("quality_report", {}).get("counts", {}),
        "date_coverage": result.get("quality_report", {}).get("date_coverage", {}),
        "blockers": result.get("quality_report", {}).get("blockers", []),
        "warnings": result.get("quality_report", {}).get("warnings", []),
        "adjusted_ohlcv_rows": len(adjusted),
        "event_decision_rows": len(decisions),
        "reconciliation_rows": len(reconciliation),
        "price_adjustment_events": sum(x.get("event_source") == "TSETMC_PRICE_ADJUST" for x in decisions),
        "share_change_events": sum(x.get("event_source") == "TSETMC_SHARE_CHANGE" for x in decisions),
        "source_evidence_mutated": False,
        "note": "Offline replay of committed evidence; research-only and not independently approved.",
    }
    (output_dir / "replay_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    summary = replay(args.output_dir.expanduser().resolve())
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
