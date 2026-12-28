from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from marketsage_adjustment_engine_v6.decisions import _hash_record, GENESIS
from marketsage_adjustment_engine_v7.v6_adapter import (
    V6AdapterError,
    adapt_v6_decision_chain,
)


def make_record(
    decision_id,
    outcome="MANUALLY_VERIFIED",
    evidence_refs=None,
    resolves=None,
    previous_hash=GENESIS,
):
    record = {
        "schema_version": "1.0",
        "decision_id": decision_id,
        "created_at_utc": "2026-11-26T12:00:00+00:00",
        "subject_key": "TEST_EVENT_001",
        "decision_type": "EVENT_CLASSIFICATION",
        "outcome": outcome,
        "actor": "test-actor",
        "rationale": "Synthetic adapter test",
        "evidence_refs": (
            ["TEST_EVIDENCE_001"] if evidence_refs is None else evidence_refs
        ),
        "payload": {"event_type": "CASH_DIVIDEND"},
        "resolves_decision_ids": [] if resolves is None else resolves,
        "previous_hash": previous_hash,
    }
    record["record_hash"] = _hash_record(record)
    return record


def write_chain(path, records):
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )


class TestV7Adapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_mapping_and_provenance(self):
        path = self.root / "decisions.jsonl"
        first = make_record("decision-001")
        write_chain(path, [first])

        result = adapt_v6_decision_chain(path)

        self.assertEqual(result.record_count, 1)
        self.assertEqual(result.records[0].decision_id, "decision-001")
        self.assertEqual(result.records[0].subject_id, "TEST_EVENT_001")
        self.assertEqual(result.records[0].dimension.value, "EVENT_CLASSIFICATION")
        self.assertEqual(result.records[0].outcome.value, "MANUALLY_VERIFIED")
        self.assertEqual(result.records[0].evidence_ids, ("TEST_EVIDENCE_001",))
        self.assertEqual(result.records[0].payload["event_type"], "CASH_DIVIDEND")
        self.assertEqual(result.provenance[0].record_hash, first["record_hash"])
        self.assertEqual(result.provenance[0].chain_index, 0)
        self.assertEqual(result.chain_head_hash, first["record_hash"])

    def test_supersession_mapping(self):
        path = self.root / "decisions.jsonl"
        first = make_record("decision-001")
        second = make_record(
            "decision-002",
            outcome="REJECTED",
            evidence_refs=[],
            resolves=["decision-001"],
            previous_hash=first["record_hash"],
        )
        write_chain(path, [first, second])

        result = adapt_v6_decision_chain(path)
        self.assertEqual(result.records[1].supersedes, ("decision-001",))

    def test_unknown_supersession_rejected(self):
        path = self.root / "decisions.jsonl"
        record = make_record(
            "decision-001",
            outcome="REJECTED",
            evidence_refs=[],
            resolves=["unknown-decision"],
        )
        write_chain(path, [record])

        with self.assertRaises(V6AdapterError):
            adapt_v6_decision_chain(path)

    def test_empty_chain_rejected(self):
        path = self.root / "decisions.jsonl"
        path.write_text("", encoding="utf-8")

        with self.assertRaises(V6AdapterError):
            adapt_v6_decision_chain(path)

    def test_missing_chain_rejected(self):
        with self.assertRaises(V6AdapterError):
            adapt_v6_decision_chain(self.root / "missing.jsonl")


if __name__ == "__main__":
    unittest.main()
