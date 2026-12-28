#!/usr/bin/env python3
"""Append a human review decision to the V6 hash-chained audit log."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from marketsage_adjustment_engine_v6.decisions import append_decision, read_decision_chain  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decisions", required=True, help="Path to decisions.jsonl")
    parser.add_argument("--subject-key", required=True)
    parser.add_argument("--decision-type", required=True)
    parser.add_argument("--outcome", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--rationale", required=True)
    parser.add_argument("--evidence-ref", action="append", default=[], help="Repeat for each source-document reference")
    parser.add_argument("--payload-json", default="{}", help="JSON object with structured approved values/links")
    parser.add_argument("--resolves-decision-id", action="append", default=[], help="Repeat to explicitly supersede earlier decisions for this subject")
    args = parser.parse_args()
    payload = json.loads(args.payload_json)
    if not isinstance(payload, dict):
        parser.error("--payload-json must decode to a JSON object")
    record = append_decision(
        Path(args.decisions), subject_key=args.subject_key,
        decision_type=args.decision_type, outcome=args.outcome,
        actor=args.actor, rationale=args.rationale,
        evidence_refs=args.evidence_ref, payload=payload,
        resolves_decision_ids=args.resolves_decision_id,
    )
    print("APPENDED DECISION")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    verified = read_decision_chain(Path(args.decisions))
    print(f"\nDecision chain verified: {len(verified)} records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
