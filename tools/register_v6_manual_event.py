#!/usr/bin/env python3
"""Append a structured, evidence-referenced manual event to the V6 registry."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from marketsage_adjustment_engine_v6.manual_events import append_manual_event, read_manual_event_chain  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manual-events", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--ins-code", required=True)
    parser.add_argument("--event-type", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--rationale", required=True)
    parser.add_argument("--evidence-ref", action="append", default=[], help="Repeat for each document/archive reference")
    parser.add_argument("--event-json", required=True, help="JSON object with dates[] and facts{}")
    args = parser.parse_args()
    payload = json.loads(args.event_json)
    if not isinstance(payload, dict):
        parser.error("--event-json must decode to a JSON object")
    record = append_manual_event(
        Path(args.manual_events), symbol=args.symbol, ins_code=args.ins_code,
        event_type=args.event_type, actor=args.actor, rationale=args.rationale,
        evidence_refs=args.evidence_ref, dates=payload.get("dates"), facts=payload.get("facts", {}),
    )
    print("APPENDED MANUAL EVENT")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    verified = read_manual_event_chain(Path(args.manual_events))
    print(f"\nManual-event chain verified: {len(verified)} records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
