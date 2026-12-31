from __future__ import annotations

import csv
import importlib.util
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/research/run_autonomous_iran_equity_adjustment.py"
SPEC = importlib.util.spec_from_file_location("autonomous_adjustment", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)


class AutonomousFeedAdjustmentTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"date": "20200101", "open": 100, "high": 110, "low": 90,
             "last": 101, "volume": 100, "close": 100},
            {"date": "20200102", "open": 50, "high": 55, "low": 45,
             "last": 51, "volume": 100, "close": 50},
            {"date": "20200103", "open": 60, "high": 66, "low": 54,
             "last": 61, "volume": 100, "close": 60},
        ]

    def test_pa_sc_overlap_applies_pa_once_and_sc_only_separately(self):
        pa = [{"dEven": 20200102, "pClosingNotAdjusted": 100, "pClosing": 50}]
        sc = [
            {"dEven": 20200102, "numberOfShareOld": 100, "numberOfShareNew": 200},
            {"dEven": 20200103, "numberOfShareOld": 200, "numberOfShareNew": 400},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            result = MODULE.build_feed_adjustment(self.rows, pa, sc, Path(tmp))
            with (Path(tmp) / "provisional_adjusted_ohlcv.csv").open(
                encoding="utf-8-sig", newline=""
            ) as f:
                daily = list(csv.DictReader(f))
            self.assertEqual(result["unique_event_dates"], 2)
            self.assertAlmostEqual(float(daily[0]["close_adjusted"]), 25.0)
            self.assertAlmostEqual(float(daily[1]["close_adjusted"]), 25.0)
            self.assertAlmostEqual(float(daily[2]["close_adjusted"]), 60.0)
            self.assertAlmostEqual(float(daily[0]["volume_adjusted"]), 400.0)
            self.assertAlmostEqual(float(daily[1]["volume_adjusted"]), 200.0)
            self.assertAlmostEqual(float(daily[2]["volume_adjusted"]), 100.0)
            with (Path(tmp) / "tsetmc_event_factor_ledger.csv").open(
                encoding="utf-8-sig", newline=""
            ) as f:
                events = list(csv.DictReader(f))
            overlap = next(x for x in events if x["event_date"] == "20200102")
            self.assertEqual(overlap["price_factor_method"], "TSETMC_PA_USED_ONCE")
            self.assertEqual(overlap["classification"],
                             "UNRESOLVED_PENDING_CODAL_DOCUMENT_RECONCILIATION")
            sc_only = next(x for x in events if x["event_date"] == "20200103")
            self.assertEqual(sc_only["price_factor_method"],
                             "SC_ONLY_OLD_OVER_NEW_PROVISIONAL")

    def test_missing_share_change_preserves_raw_volume_and_reports_basis(self):
        pa = [{"dEven": 20200102, "pClosingNotAdjusted": 100, "pClosing": 50}]
        with tempfile.TemporaryDirectory() as tmp:
            result = MODULE.build_feed_adjustment(self.rows, pa, [], Path(tmp))
            self.assertEqual(result["volume_basis_status"], "RAW_VOLUME_UNADJUSTED_NO_SC")
            with (Path(tmp) / "provisional_adjusted_ohlcv.csv").open(
                encoding="utf-8-sig", newline=""
            ) as f:
                daily = list(csv.DictReader(f))
            self.assertTrue(all(float(x["volume_adjusted"]) == 100 for x in daily))

    def test_share_change_chain_discontinuity_is_not_silently_adjusted(self):
        sc = [
            {"dEven": 20200102, "numberOfShareOld": 100, "numberOfShareNew": 200},
            {"dEven": 20200103, "numberOfShareOld": 250, "numberOfShareNew": 400},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "SC share-count chain discontinuity"):
                MODULE.build_feed_adjustment(self.rows, [], sc, Path(tmp))

    def test_duplicate_pa_date_fails_closed(self):
        pa = [
            {"dEven": 20200102, "pClosingNotAdjusted": 100, "pClosing": 50},
            {"dEven": 20200102, "pClosingNotAdjusted": 100, "pClosing": 49},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "Duplicate TSETMC PA"):
                MODULE.build_feed_adjustment(self.rows, pa, [], Path(tmp))

    def test_a1_validation_reports_daily_price_and_volume_reconciliation(self):
        pa = [{"dEven": 20200102, "pClosingNotAdjusted": 100, "pClosing": 50}]
        a1 = [
            {"date": "20200101", "open": 50, "high": 55, "low": 45, "last": 50.5, "volume": 100, "close": 50},
            {"date": "20200102", "open": 50, "high": 55, "low": 45, "last": 51, "volume": 100, "close": 50},
            {"date": "20200103", "open": 60, "high": 66, "low": 54, "last": 61, "volume": 100, "close": 60},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            MODULE.build_feed_adjustment(self.rows, pa, [], out)
            result = MODULE.validate_against_a1(out / "provisional_adjusted_ohlcv.csv", a1, out)
            self.assertEqual(result["compared_rows"], 3)
            self.assertEqual(result["nearest_integer_matches"]["close"], 3)
            self.assertEqual(result["raw_volume_exact_match_count"], 3)
            self.assertTrue((out / "a1_validation_daily.csv").is_file())

    def test_codal_summary_surfaces_failed_and_candidate_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "codal_archive"
            run = root / "فولاد" / "runs" / "autonomous-resumable"
            letters = run / "letters" / "123" / "capital-increase"
            letters.mkdir(parents=True)
            (run / "manifest.json").write_text(
                '{"status":"COMPLETED","discovered_unique_letters":3,'
                '"letters_downloaded_this_invocation":2}',
                encoding="utf-8",
            )
            (run / "errors.jsonl").write_text('{"stage":"download","error":"timeout"}\\n',
                                               encoding="utf-8")
            (letters / "download_manifest.json").write_text(
                '{"files":['
                '{"status":"REJECTED_OR_FAILED"},'
                '{"status":"DOWNLOADED_CANDIDATE"},'
                '{"status":"NO_FILE_LINKS_FOUND"}]}',
                encoding="utf-8",
            )
            result = MODULE.codal_letter_summary(root, "فولاد")
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["letters"], 3)
            self.assertEqual(result["failed_files"], 1)
            self.assertEqual(result["candidate_files"], 1)
            self.assertEqual(result["no_attachment_links"], 1)
            self.assertEqual(result["error_records"], 1)

    def test_chart_parser_rejects_duplicate_or_unsorted_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chart.txt"
            path.write_text(
                "20200102,1,2,1,1,10,1;20200101,1,2,1,1,10,1",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unsorted"):
                MODULE.read_chart(path)


if __name__ == "__main__":
    unittest.main()
