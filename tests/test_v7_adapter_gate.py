import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from marketsage_adjustment_engine_v6.decisions import GENESIS, _hash_record
from marketsage_adjustment_engine_v7.contracts import (
    CorporateActionEvent,
    DecisionDimension,
    EventDateKind,
    EvidenceReference,
    InstrumentIdentity,
    SourceKind,
    SourceObservation,
    TypedEventDate,
)
from marketsage_adjustment_engine_v7.gate import EvidenceGate
from marketsage_adjustment_engine_v7.v6_adapter import adapt_v6_decision_chain


class V6AdapterGateIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.instrument = InstrumentIdentity("فولاد", "46348559193224090")

        self.evidence = [
            EvidenceReference(
                "evidence-1",
                SourceKind.CODAL,
                "codal://evidence-1",
                "e" * 64,
                datetime(2026, 11, 26, tzinfo=timezone.utc),
            ),
            EvidenceReference(
                "evidence-date",
                SourceKind.CODAL,
                "codal://evidence-date",
                "f" * 64,
                datetime(2026, 11, 26, tzinfo=timezone.utc),
            ),
        ]

        self.event = CorporateActionEvent(
            "evt-1",
            self.instrument,
            "CASH_DIVIDEND",
            ("pa-1",),
            (
                TypedEventDate(
                    date(2024, 1, 3),
                    EventDateKind.FIRST_AFFECTED_SESSION,
                    ("evidence-date",),
                ),
            ),
        )

        self.observation = SourceObservation(
            "pa-1",
            SourceKind.PA,
            self.instrument,
            date(2024, 1, 2),
            "a" * 64,
            "raw/pa.json",
        )

    def _write_v6_chain(self, path):
        specs = (
            (
                "EVENT_CLASSIFICATION",
                {"event_type": "CASH_DIVIDEND"},
                ["evidence-1"],
            ),
            (
                "SOURCE_LINK",
                {"event_id": "evt-1", "observation_id": "pa-1"},
                ["evidence-1"],
            ),
            (
                "LEGAL_DATE_MAPPING",
                {
                    "date_kind": "FIRST_AFFECTED_SESSION",
                    "effective_date": "2024-01-03",
                },
                ["evidence-1", "evidence-date"],
            ),
            (
                "EVIDENCE_QUALITY",
                {"quality_status": "ACCEPTED", "quarantined": False},
                ["evidence-1"],
            ),
            (
                "PRICE_FACTOR",
                {"factor": "0.8"},
                ["evidence-1"],
            ),
        )

        previous_hash = GENESIS
        with path.open("w", encoding="utf-8") as stream:
            for index, (dimension, payload, evidence_refs) in enumerate(specs):
                record = {
                    "schema_version": "1.0",
                    "decision_id": f"d{index}",
                    "created_at_utc": "2026-11-26T10:00:00+00:00",
                    "subject_key": "evt-1",
                    "decision_type": dimension,
                    "outcome": "MANUALLY_VERIFIED",
                    "actor": "reviewer",
                    "rationale": "Reviewed integration fixture evidence",
                    "evidence_refs": evidence_refs,
                    "payload": payload,
                    "resolves_decision_ids": [],
                    "previous_hash": previous_hash,
                }
                record["record_hash"] = _hash_record(record)
                previous_hash = record["record_hash"]
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def test_v6_chain_is_adapted_and_approved_by_v7_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            chain_path = Path(tmp) / "decisions.jsonl"
            self._write_v6_chain(chain_path)

            adapted = adapt_v6_decision_chain(chain_path)

            self.assertEqual(adapted.record_count, 5)
            self.assertEqual(len(adapted.provenance), 5)
            self.assertEqual(
                adapted.records[-1].dimension,
                DecisionDimension.PRICE_FACTOR,
            )
            self.assertEqual(
                adapted.records[-1].evidence_ids,
                ("evidence-1",),
            )
            self.assertEqual(
                adapted.provenance[-1].decision_id,
                "d4",
            )

            result = EvidenceGate().approve_price_factor(
                self.event,
                self.observation,
                adapted.records,
                self.evidence,
            )

            self.assertTrue(result.approved, result.reasons)
            self.assertEqual(str(result.factor), "0.8")
            self.assertEqual(result.decision_id, "d4")
            self.assertEqual(
                result.approved_output.policy_version,
                "v7.1",
            )

    def test_missing_evidence_after_adaptation_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            chain_path = Path(tmp) / "decisions.jsonl"
            self._write_v6_chain(chain_path)

            adapted = adapt_v6_decision_chain(chain_path)

            incomplete_evidence = [
                ref for ref in self.evidence
                if ref.evidence_id != "evidence-1"
            ]

            result = EvidenceGate().approve_price_factor(
                self.event,
                self.observation,
                adapted.records,
                incomplete_evidence,
            )

            self.assertFalse(result.approved)
            self.assertTrue(
                any(
                    reason.startswith("UNRESOLVED_EVIDENCE_REFERENCES:")
                    for reason in result.reasons
                ),
                result.reasons,
            )


if __name__ == "__main__":
    unittest.main()
