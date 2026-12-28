from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class V6CliEndToEndTests(unittest.TestCase):
    def test_scan_manual_event_decision_and_audit_flow(self):
        with tempfile.TemporaryDirectory(prefix="marketsage-v6-cli-") as temp_dir:
            base = Path(temp_dir)
            raw = base / "raw" / "tsetmc"
            raw.mkdir(parents=True)
            symbol_dir = base / "symbol"
            symbol_dir.mkdir()
            a0 = raw / "a0.csv"
            with a0.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["date", "high", "low", "open", "pDrCotVal", "volume", "pClosing"],
                )
                writer.writeheader()
                writer.writerows([
                    {"date": "20200101", "high": 12, "low": 9, "open": 10, "pDrCotVal": 11, "volume": 100, "pClosing": 10},
                    {"date": "20200102", "high": 13, "low": 10, "open": 11, "pDrCotVal": 12, "volume": 200, "pClosing": 12},
                ])
            pa = raw / "pa.json"
            pa.write_text(json.dumps({"priceAdjust": [{
                "insCode": "123456", "dEven": 20200102, "pClosing": 900,
                "pClosingNotAdjusted": 1000, "corporateTypeCode": None, "instrument": None,
            }]}), encoding="utf-8")
            sc = raw / "sc.json"
            sc.write_text(json.dumps({"instrumentShareChange": [{
                "idn": 0, "insCode": "123456", "dEven": 20200102,
                "numberOfShareOld": 1000, "numberOfShareNew": 1500,
                "lVal30": None, "lVal18AFC": None,
            }]}), encoding="utf-8")
            ledger = symbol_dir / "event-ledger.csv"
            with ledger.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=["event_id", "event_date_gregorian", "event_type", "status"])
                writer.writeheader()
                writer.writerow({"event_id": "E-1", "event_date_gregorian": "2020-01-02", "event_type": "capital_increase", "status": "READY"})

            scan_command = [
                sys.executable, str(ROOT / "tools/marketsage_v6_scan.py"),
                "--symbol-dir", str(symbol_dir), "--symbol", "TEST", "--ins-code", "123456",
                "--a0", str(a0), "--price-adjust-json", str(pa),
                "--share-change-json", str(sc), "--ledger", str(ledger),
            ]

            first = subprocess.run(scan_command, check=True, capture_output=True, text=True)
            first_output = self._output_path(first.stdout)
            first_report = json.loads((first_output / "scan_report.json").read_text(encoding="utf-8"))
            self.assertEqual(first_report["a0_inventory"]["row_count"], 2)
            self.assertEqual(first_report["source_record_counts"], {"PA": 1, "SC": 1, "LEDGER": 1})
            self.assertTrue(any(row["source_type"] == "DATE_ONLY_COINCIDENCE" for row in first_report["candidates"]))
            sc_candidate = next(row for row in first_report["candidates"] if row["source_type"] == "SC")
            self.assertEqual(sc_candidate["source_native_id"], 0)
            self.assertFalse(sc_candidate["source_native_id_usable"])

            manual_path = symbol_dir / "engine-v6/manual-events/manual_events.jsonl"
            manual_command = [
                sys.executable, str(ROOT / "tools/register_v6_manual_event.py"),
                "--manual-events", str(manual_path), "--symbol", "TEST", "--ins-code", "123456",
                "--event-type", "CASH_DIVIDEND", "--actor", "smoke-test",
                "--rationale", "Synthetic end-to-end event registration",
                "--evidence-ref", "evidence://smoke/dividend",
                "--event-json", json.dumps({
                    "dates": [{"date_type": "EX_DATE", "calendar": "GREGORIAN", "date_value": "2020-01-01"}],
                    "facts": {"dps": {"value": 100, "unit": "IRR_PER_SHARE"}},
                }),
            ]
            subprocess.run(manual_command, check=True, capture_output=True, text=True)

            second = subprocess.run(scan_command, check=True, capture_output=True, text=True)
            second_output = self._output_path(second.stdout)
            second_report = json.loads((second_output / "scan_report.json").read_text(encoding="utf-8"))
            manual_candidate = next(row for row in second_report["candidates"] if row["source_type"] == "MANUAL_EVENT")
            self.assertEqual(manual_candidate["event_type_claimed"], "CASH_DIVIDEND")
            self.assertEqual(manual_candidate["event_date"], "2020-01-01")
            self.assertEqual(second_report["manual_event_log_count"], 1)

            decisions_path = symbol_dir / "engine-v6/decisions/decisions.jsonl"
            decision_command = [
                sys.executable, str(ROOT / "tools/record_v6_review_decision.py"),
                "--decisions", str(decisions_path), "--subject-key", manual_candidate["subject_key"],
                "--decision-type", "EVENT_CLASSIFICATION", "--outcome", "MANUALLY_VERIFIED",
                "--actor", "smoke-reviewer", "--rationale", "Synthetic classification review",
                "--evidence-ref", "evidence://smoke/dividend",
                "--payload-json", json.dumps({"event_type": "CASH_DIVIDEND"}),
            ]
            subprocess.run(decision_command, check=True, capture_output=True, text=True)

            third = subprocess.run(scan_command, check=True, capture_output=True, text=True)
            third_output = self._output_path(third.stdout)
            third_report = json.loads((third_output / "scan_report.json").read_text(encoding="utf-8"))
            final_manual = next(row for row in third_report["candidates"] if row["source_type"] == "MANUAL_EVENT")
            self.assertEqual(final_manual["decision_statuses"]["EVENT_CLASSIFICATION"], "MANUALLY_VERIFIED")
            self.assertEqual(final_manual["decision_statuses"]["PRICE_FACTOR"], "REVIEW_REQUIRED")
            self.assertEqual(final_manual["decision_statuses"]["CASHFLOW"], "REVIEW_REQUIRED")
            self.assertEqual(third_report["decision_chain_status"], "VERIFIED")
            self.assertEqual(third_report["manual_event_chain_status"], "VERIFIED")

            manifest = json.loads((third_output / "manifest.json").read_text(encoding="utf-8"))
            code_paths = [row["path"] for row in manifest["runtime_and_code"]["code_files"]]
            self.assertTrue(any(path.endswith("register_v6_manual_event.py") for path in code_paths))
            self.assertFalse(manifest["production_approved"])
            self.assertFalse(manifest["adjusted_ohlcv_generated"])
            self.assertFalse(manifest["total_return_computed"])

    @staticmethod
    def _output_path(stdout: str) -> Path:
        for line in stdout.splitlines():
            if line.startswith("Output: "):
                return Path(line.split(": ", 1)[1])
        raise AssertionError(f"CLI did not print output directory:\n{stdout}")


if __name__ == "__main__":
    unittest.main()
