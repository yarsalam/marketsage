from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from marketsage_adjustment_engine_v6.canonical import normalize_date
from marketsage_adjustment_engine_v6.decisions import (
    DecisionChainError,
    append_decision,
    read_decision_chain,
    resolve_subject_status,
)
from marketsage_adjustment_engine_v6.scanner import build_scan
from marketsage_adjustment_engine_v6.manual_events import append_manual_event, read_manual_event_chain


class V6CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.a0 = self.base / "a0.csv"
        self.pa = self.base / "pa.json"
        self.sc = self.base / "sc.json"
        self.ledger = self.base / "ledger.csv"
        self.decisions = self.base / "decisions.jsonl"
        self.manual_events = self.base / "manual_events.jsonl"
        with self.a0.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["date", "high", "low", "open", "pDrCotVal", "volume", "pClosing"])
            writer.writeheader()
            writer.writerows([
                {"date": "20200101", "high": 12, "low": 9, "open": 10, "pDrCotVal": 11, "volume": 100, "pClosing": 10},
                {"date": "20200102", "high": 13, "low": 10, "open": 11, "pDrCotVal": 12, "volume": 200, "pClosing": 12},
                {"date": "20200103", "high": 14, "low": 11, "open": 12, "pDrCotVal": 13, "volume": 300, "pClosing": 13},
            ])
        ins = "123456789"
        self.pa_rows = [
            {"insCode": ins, "dEven": 20200102, "pClosing": 900, "pClosingNotAdjusted": 1000, "corporateTypeCode": None, "instrument": None}
        ]
        self.sc_rows = [
            {"idn": 0, "insCode": ins, "dEven": 20200102, "numberOfShareOld": 1000.0, "numberOfShareNew": 1500.0, "lVal30": None, "lVal18AFC": None}
        ]
        self.pa.write_text(json.dumps({"priceAdjust": self.pa_rows}), encoding="utf-8")
        self.sc.write_text(json.dumps({"instrumentShareChange": self.sc_rows}), encoding="utf-8")
        with self.ledger.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["event_id", "event_type", "event_date_gregorian", "status", "notes"])
            writer.writeheader()
            writer.writerow({"event_id": "EV-1", "event_type": "capital_increase", "event_date_gregorian": "2020-01-02", "status": "READY", "notes": "Do not parse this free text."})
        self.ins = ins

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self, decisions=None, pa_path=None, sc_path=None, ledger_path=None, manual_events=None):
        return build_scan(
            symbol="TEST", ins_code=self.ins,
            a0_path=self.a0,
            pa_path=self.pa if pa_path is None else pa_path,
            sc_path=self.sc if sc_path is None else sc_path,
            ledger_path=self.ledger if ledger_path is None else ledger_path,
            daily_json_path=None,
            decisions_path=decisions,
            manual_events_path=manual_events,
        )

    def test_full_history_a0_no_arbitrary_cutoff(self):
        report = self.scan()
        self.assertEqual(report["a0_inventory"]["row_count"], 3)
        self.assertEqual(report["a0_inventory"]["first_date"], "2020-01-01")
        self.assertEqual(report["a0_inventory"]["last_date"], "2020-01-03")
        self.assertEqual(report["a0_inventory"]["coverage_mode"], "FULL_FILE_NO_DATE_OR_EVENT_LIMIT")
        self.assertEqual(report["decision_chain_status"], "NOT_PRESENT_NO_PRIOR_DECISIONS")
        self.assertIsNone(report["decision_chain_verified"])

    def test_headerless_semicolon_a0_format(self):
        self.a0.write_text(
            "20200101,12,9,10,11,100,10;"
            "20200102,13,10,11,12,200,12;"
            "20200103,14,11,12,13,300,13",
            encoding="utf-8",
        )
        report = self.scan()
        inventory = report["a0_inventory"]
        self.assertEqual(inventory["row_count"], 3)
        self.assertEqual(inventory["input_format"], "HEADERLESS_SEMICOLON_RECORDS")
        self.assertEqual(inventory["malformed_column_count_rows"], 0)
        self.assertEqual(inventory["invalid_date_rows"], 0)
        self.assertEqual(inventory["bad_numeric_rows"], 0)

    def test_a0_malformed_column_count_is_reported(self):
        self.a0.write_text(
            "20200101,12,9,10,11,100,10;"
            "20200102,13,10,11,12,200;"
            "20200103,14,11,12,13,300,13",
            encoding="utf-8",
        )
        report = self.scan()
        self.assertEqual(
            report["a0_inventory"]["malformed_column_count_rows"], 1
        )

    def test_a0_invalid_numeric_value_is_reported(self):
        self.a0.write_text(
            "20200101,not-a-number,9,10,11,100,10",
            encoding="utf-8",
        )
        report = self.scan()
        self.assertEqual(report["a0_inventory"]["bad_numeric_rows"], 1)

    def test_sc_zero_native_id_uses_composite_key(self):
        report = self.scan()
        sc = next(row for row in report["candidates"] if row["source_type"] == "SC")
        self.assertEqual(sc["source_native_id"], 0)
        self.assertFalse(sc["source_native_id_usable"])
        self.assertIn("SC|123456789|2020-01-02|1000|1500", sc["source_record_key"])
        self.assertIn("NATIVE_ID_UNUSABLE_COMPOSITE_KEY_USED", sc["source_validation_issues"])

    def test_same_date_is_only_a_review_lead(self):
        report = self.scan()
        date_candidates = [row for row in report["candidates"] if row["source_type"] == "DATE_ONLY_COINCIDENCE"]
        self.assertEqual(len(date_candidates), 1)
        self.assertEqual(date_candidates[0]["event_resolution_status"], "NOT_APPLICABLE_RELATION_ONLY")
        self.assertEqual(date_candidates[0]["linkage_status"], "REVIEW_REQUIRED")
        self.assertEqual(date_candidates[0]["linkage_rule"], "DATE_ONLY_COINCIDENCE_NOT_PROOF_OF_SAME_EVENT")

    def test_ledger_ready_does_not_mean_manually_verified(self):
        report = self.scan()
        ledger = next(row for row in report["candidates"] if row["source_type"] == "LEDGER")
        self.assertEqual(ledger["event_resolution_status"], "REVIEW_REQUIRED")
        self.assertEqual(ledger["event_type_claimed"], "capital_increase")
        self.assertIn("EVENT_CLASSIFICATION", ledger["pending_decision_types"])

    def test_source_fingerprint_change_creates_new_review_subject(self):
        first = self.scan()
        first_pa = next(row for row in first["candidates"] if row["source_type"] == "PA")
        changed = self.base / "changed_pa.json"
        changed_rows = [dict(self.pa_rows[0], instrument="updated metadata")]
        changed.write_text(json.dumps({"priceAdjust": changed_rows}), encoding="utf-8")
        second = self.scan(pa_path=changed)
        second_pa = next(row for row in second["candidates"] if row["source_type"] == "PA")
        self.assertNotEqual(first_pa["source_record_fingerprint"], second_pa["source_record_fingerprint"])
        self.assertNotEqual(first_pa["subject_key"], second_pa["subject_key"])

    def test_invalid_sc_is_quarantined(self):
        broken = self.base / "broken_sc.json"
        rows = [dict(self.sc_rows[0], numberOfShareNew="not-a-number")]
        broken.write_text(json.dumps({"instrumentShareChange": rows}), encoding="utf-8")
        report = self.scan(sc_path=broken)
        sc = next(row for row in report["candidates"] if row["source_type"] == "SC")
        self.assertEqual(sc["source_validation_status"], "QUARANTINED")
        self.assertEqual(sc["event_resolution_status"], "QUARANTINED")

    def test_duplicate_sc_composite_key_is_conflict(self):
        duplicate = self.base / "duplicate_sc.json"
        duplicate.write_text(json.dumps({"instrumentShareChange": self.sc_rows * 2}), encoding="utf-8")
        report = self.scan(sc_path=duplicate)
        sc = [row for row in report["candidates"] if row["source_type"] == "SC"]
        self.assertEqual(len(sc), 2)
        self.assertTrue(all(row["event_resolution_status"] == "CONFLICT" for row in sc))

    def test_decision_requires_evidence_for_manual_verification(self):
        with self.assertRaises(ValueError):
            append_decision(
                self.decisions, subject_key="abc", decision_type="EVENT_CLASSIFICATION",
                outcome="MANUALLY_VERIFIED", actor="reviewer", rationale="looks right",
                evidence_refs=[], payload={"event_type": "capital_increase"},
            )

    def test_hash_chained_decisions_are_append_only_and_applied(self):
        subject = "subject-1"
        record = append_decision(
            self.decisions, subject_key=subject, decision_type="EVENT_CLASSIFICATION",
            outcome="MANUALLY_VERIFIED", actor="reviewer", rationale="checked the EGM notice",
            evidence_refs=["evidence://egm-1"], payload={"event_type": "capital_increase"},
        )
        records = read_decision_chain(self.decisions)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["record_hash"], record["record_hash"])
        self.assertEqual(resolve_subject_status(subject, records)[0], "MANUALLY_VERIFIED")

    def test_conflicting_manual_approvals_are_not_last_write_wins(self):
        append_decision(
            self.decisions, subject_key="subject-2", decision_type="EVENT_CLASSIFICATION",
            outcome="MANUALLY_VERIFIED", actor="reviewer-a", rationale="document A",
            evidence_refs=["evidence://a"], payload={"event_type": "capital_increase"},
        )
        append_decision(
            self.decisions, subject_key="subject-2", decision_type="EVENT_CLASSIFICATION",
            outcome="MANUALLY_VERIFIED", actor="reviewer-b", rationale="document B says dividend",
            evidence_refs=["evidence://b"], payload={"event_type": "cash_dividend"},
        )
        records = read_decision_chain(self.decisions)
        status, _ = resolve_subject_status("subject-2", records)
        self.assertEqual(status, "CONFLICT")

    def test_factor_approval_does_not_mark_event_classification_verified(self):
        report = self.scan()
        pa = next(row for row in report["candidates"] if row["source_type"] == "PA")
        append_decision(
            self.decisions, subject_key=pa["subject_key"], decision_type="PRICE_FACTOR",
            outcome="MANUALLY_VERIFIED", actor="reviewer", rationale="factor arithmetic reviewed",
            evidence_refs=["evidence://price-factor"], payload={"factor": "0.9"},
        )
        report = self.scan(decisions=self.decisions)
        pa = next(row for row in report["candidates"] if row["source_type"] == "PA")
        self.assertEqual(pa["decision_statuses"]["PRICE_FACTOR"], "MANUALLY_VERIFIED")
        self.assertEqual(pa["event_resolution_status"], "REVIEW_REQUIRED")
        self.assertIn("EVENT_CLASSIFICATION", pa["pending_decision_types"])

    def test_conflict_can_only_be_resolved_by_explicit_supersession(self):
        first = append_decision(
            self.decisions, subject_key="subject-4", decision_type="EVENT_CLASSIFICATION",
            outcome="MANUALLY_VERIFIED", actor="reviewer-a", rationale="first document",
            evidence_refs=["evidence://first"], payload={"event_type": "capital_increase"},
        )
        second = append_decision(
            self.decisions, subject_key="subject-4", decision_type="EVENT_CLASSIFICATION",
            outcome="MANUALLY_VERIFIED", actor="reviewer-b", rationale="conflicting document",
            evidence_refs=["evidence://second"], payload={"event_type": "cash_dividend"},
        )
        records = read_decision_chain(self.decisions)
        self.assertEqual(resolve_subject_status("subject-4", records)[0], "CONFLICT")
        final = append_decision(
            self.decisions, subject_key="subject-4", decision_type="EVENT_CLASSIFICATION",
            outcome="MANUALLY_VERIFIED", actor="senior-reviewer", rationale="reviewed both documents and resolved conflict",
            evidence_refs=["evidence://resolution"], payload={"event_type": "capital_increase"},
            resolves_decision_ids=[first["decision_id"], second["decision_id"]],
        )
        records = read_decision_chain(self.decisions)
        self.assertEqual(resolve_subject_status("subject-4", records)[0], "MANUALLY_VERIFIED")
        self.assertEqual(final["resolves_decision_ids"], [first["decision_id"], second["decision_id"]])

    def test_cannot_supersede_decision_from_another_dimension(self):
        previous = append_decision(
            self.decisions, subject_key="subject-5", decision_type="PRICE_FACTOR",
            outcome="MANUALLY_VERIFIED", actor="reviewer", rationale="factor checked",
            evidence_refs=["evidence://factor"], payload={"factor": "0.9"},
        )
        with self.assertRaises(ValueError):
            append_decision(
                self.decisions, subject_key="subject-5", decision_type="EVENT_CLASSIFICATION",
                outcome="MANUALLY_VERIFIED", actor="reviewer", rationale="classification checked",
                evidence_refs=["evidence://event"], payload={"event_type": "capital_increase"},
                resolves_decision_ids=[previous["decision_id"]],
            )

    def test_tampered_decision_chain_fails_closed(self):
        append_decision(
            self.decisions, subject_key="subject-3", decision_type="EVIDENCE_QUALITY",
            outcome="INSUFFICIENT_EVIDENCE", actor="reviewer", rationale="missing source document",
            evidence_refs=["evidence://ledger-row"], payload={},
        )
        text = self.decisions.read_text(encoding="utf-8")
        self.decisions.write_text(text.replace("missing source document", "altered rationale"), encoding="utf-8")
        with self.assertRaises(DecisionChainError):
            read_decision_chain(self.decisions)

    def test_invalid_pa_date_is_preserved_as_quarantined(self):
        broken = self.base / "broken_pa.json"
        rows = [dict(self.pa_rows[0], dEven=20200230)]
        broken.write_text(json.dumps({"priceAdjust": rows}), encoding="utf-8")
        report = self.scan(pa_path=broken)
        pa = next(row for row in report["candidates"] if row["source_type"] == "PA")
        self.assertEqual(pa["event_resolution_status"], "QUARANTINED")
        self.assertIn("INVALID_OR_MISSING_D_EVEN", pa["source_validation_issues"])

    def test_non_numeric_sc_idn_is_not_marked_usable(self):
        broken = self.base / "bad_idn_sc.json"
        rows = [dict(self.sc_rows[0], idn="not-an-id")]
        broken.write_text(json.dumps({"instrumentShareChange": rows}), encoding="utf-8")
        report = self.scan(sc_path=broken)
        sc = next(row for row in report["candidates"] if row["source_type"] == "SC")
        self.assertFalse(sc["source_native_id_usable"])
        self.assertIn("NATIVE_ID_UNUSABLE_COMPOSITE_KEY_USED", sc["source_validation_issues"])

    def test_manual_event_registry_adds_a_reviewable_unmatched_event(self):
        record = append_manual_event(
            self.manual_events, symbol="TEST", ins_code=self.ins,
            event_type="CASH_DIVIDEND", actor="researcher",
            rationale="historical newspaper notice and meeting result",
            evidence_refs=["archive://newspaper/issue-1", "archive://agm/minutes-1"],
            dates=[
                {"date_type": "AGM_APPROVAL", "calendar": "JALALI", "date_value": "1398/04/20", "evidence_ref": "archive://agm/minutes-1"},
                {"date_type": "EX_DATE", "calendar": "GREGORIAN", "date_value": "2020-01-02", "evidence_ref": "tsetmc://daily/20200102"},
            ],
            facts={"dps": {"value": 250, "unit": "IRR_PER_SHARE"}},
        )
        self.assertEqual(len(read_manual_event_chain(self.manual_events)), 1)
        report = self.scan(manual_events=self.manual_events)
        manual = next(row for row in report["candidates"] if row["source_type"] == "MANUAL_EVENT")
        self.assertEqual(manual["manual_event_id"], record["manual_event_id"])
        self.assertEqual(manual["event_type_claimed"], "CASH_DIVIDEND")
        self.assertEqual(manual["event_resolution_status"], "REVIEW_REQUIRED")
        self.assertEqual(manual["event_date"], "2020-01-02")
        self.assertIn("CASHFLOW", manual["pending_decision_types"])
        self.assertEqual(manual["facts"]["dps"]["unit"], "IRR_PER_SHARE")

    def test_manual_event_requires_document_reference(self):
        with self.assertRaises(ValueError):
            append_manual_event(
                self.manual_events, symbol="TEST", ins_code=self.ins,
                event_type="CASH_DIVIDEND", actor="researcher", rationale="test",
                evidence_refs=[], dates=[{"date_type": "EX_DATE", "calendar": "GREGORIAN", "date_value": "2020-01-02"}],
                facts={},
            )

    def test_invalid_ledger_date_is_preserved_as_quarantined(self):
        malformed = self.base / "malformed_ledger.csv"
        with malformed.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["event_id", "event_type", "event_date_gregorian", "status"])
            writer.writeheader()
            writer.writerow({"event_id": "EV-BAD", "event_type": "capital_increase", "event_date_gregorian": "", "status": "READY"})
        report = self.scan(ledger_path=malformed)
        ledger = next(row for row in report["candidates"] if row["source_type"] == "LEDGER")
        self.assertEqual(ledger["event_resolution_status"], "QUARANTINED")
        self.assertIn("INVALID_OR_MISSING_GREGORIAN_DATE", ledger["source_validation_issues"])

    def test_date_normalization_checks_calendar(self):
        self.assertEqual(normalize_date("20200102"), "2020-01-02")
        with self.assertRaises(ValueError):
            normalize_date("20200230")


if __name__ == "__main__":
    unittest.main()
