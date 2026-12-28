from __future__ import annotations

import csv
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from marketsage_adjustment_engine_v4.core import (
    InputError,
    backward_factor,
    build_price_events,
    build_share_events,
    build_symbol,
    dec,
    load_a0,
)


class DecimalAndDateTests(unittest.TestCase):
    def test_numeric_zero_is_not_missing(self):
        self.assertEqual(dec(0), Decimal("0"))
        self.assertEqual(dec("0"), Decimal("0"))
        self.assertIsNone(dec(None))
        self.assertIsNone(dec(""))

    def test_non_finite_and_boolean_are_missing(self):
        self.assertIsNone(dec("NaN"))
        self.assertIsNone(dec("Infinity"))
        self.assertIsNone(dec(False))

    def test_backward_factor_is_strictly_before_d_even(self):
        factors = {"2020-01-10": Decimal("0.5"), "2021-01-10": Decimal("0.8")}
        self.assertEqual(backward_factor("2020-01-09", factors), Decimal("0.40"))
        self.assertEqual(backward_factor("2020-01-10", factors), Decimal("0.8"))
        self.assertEqual(backward_factor("2021-01-10", factors), Decimal("1"))


class SourceParsingTests(unittest.TestCase):
    def test_a0_field_semantics_last_vs_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a0.csv"
            path.write_text(
                "20200721,24420,22100,22740,22500,778642302,23640",
                encoding="utf-8",
            )
            row = load_a0(path)["2020-07-21"]
            self.assertEqual(row["open"], Decimal("22740"))
            self.assertEqual(row["high"], Decimal("24420"))
            self.assertEqual(row["low"], Decimal("22100"))
            self.assertEqual(row["last"], Decimal("22500"))
            self.assertEqual(row["volume"], Decimal("778642302"))
            self.assertEqual(row["close"], Decimal("23640"))

    def test_headered_a0_csv_from_tsetmc_downloader_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a0_history.csv"
            path.write_text(
                "date,high,low,open,last,volume,close\\n"
                "20200101,110,90,100,105,1000,102\\n"
                "20200102,220,190,200,210,2000,205\\n",
                encoding="utf-8",
            )
            rows = load_a0(path)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows["2020-01-01"]["open"], Decimal("100"))
            self.assertEqual(rows["2020-01-01"]["last"], Decimal("105"))
            self.assertEqual(rows["2020-01-01"]["close"], Decimal("102"))
            self.assertEqual(rows["2020-01-02"]["volume"], Decimal("2000"))

    def test_a0_zero_volume_is_preserved_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a0.csv"
            path.write_text("20200101,110,90,100,105,0,102", encoding="utf-8")
            row = load_a0(path)["2020-01-01"]
            self.assertEqual(row["volume"], Decimal("0"))

    def test_a0_duplicate_date_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a0.csv"
            line = "20200101,110,90,100,105,1000,102"
            path.write_text(line + ";" + line, encoding="utf-8")
            with self.assertRaises(InputError):
                load_a0(path)


class CorporateActionPolicyTests(unittest.TestCase):
    def _json_file(self, path: Path, key: str, rows: list[dict]) -> Path:
        path.write_text(json.dumps({key: rows}), encoding="utf-8")
        return path

    def test_pa_factor_is_research_only_and_records_ledger_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pa.json"
            self._json_file(path, "priceAdjust", [{
                "insCode": "100", "dEven": 20200103,
                "pClosingNotAdjusted": 200, "pClosing": 100,
            }])
            ledger = {"2020-01-03": [{"event_type": "CAPITAL_INCREASE", "status": "PROVISIONAL"}]}
            factors, decisions, count = build_price_events(path, "100", ledger)
            self.assertEqual(count, 1)
            self.assertEqual(factors["2020-01-03"], Decimal("0.5"))
            self.assertEqual(decisions[0]["decision"], "RESEARCH_APPLIED_NOT_INDEPENDENTLY_VERIFIED")
            self.assertTrue(decisions[0]["ledger_exact_date_match"])

    def test_pa_without_exact_ledger_date_is_not_called_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pa.json"
            self._json_file(path, "priceAdjust", [{
                "insCode": "100", "dEven": 20200103,
                "pClosingNotAdjusted": 200, "pClosing": 100,
            }])
            factors, decisions, _ = build_price_events(path, "100", {})
            self.assertEqual(factors["2020-01-03"], Decimal("0.5"))
            self.assertFalse(decisions[0]["ledger_exact_date_match"])
            self.assertIn("EXACT_LEDGER_DATE_MATCH=NO", decisions[0]["reason"])

    def test_blocked_ledger_event_is_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pa.json"
            self._json_file(path, "priceAdjust", [{
                "insCode": "100", "dEven": 20200103,
                "pClosingNotAdjusted": 200, "pClosing": 100,
            }])
            ledger = {"2020-01-03": [{"event_type": "DIVIDEND", "status": "BLOCKED"}]}
            factors, decisions, _ = build_price_events(path, "100", ledger)
            self.assertEqual(factors, {})
            self.assertEqual(decisions[0]["decision"], "QUARANTINED")

    def test_duplicate_pa_same_d_even_is_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pa.json"
            row = {"insCode": "100", "dEven": 20200103, "pClosingNotAdjusted": 200, "pClosing": 100}
            self._json_file(path, "priceAdjust", [row, row])
            factors, decisions, count = build_price_events(path, "100", {})
            self.assertEqual(count, 2)
            self.assertEqual(factors, {})
            self.assertEqual(decisions[0]["decision"], "QUARANTINED")

    def test_exact_inscode_does_not_accept_related_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sc.json"
            self._json_file(path, "instrumentShareChange", [{
                "insCode": "999", "dEven": 20200103,
                "numberOfShareOld": 100, "numberOfShareNew": 200,
            }])
            factors, decisions, count = build_share_events(path, "100")
            self.assertEqual(count, 0)
            self.assertEqual(factors, {})
            self.assertEqual(decisions, [])

    def test_contiguous_share_chain_is_collapsed_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sc.json"
            self._json_file(path, "instrumentShareChange", [
                {"insCode": "100", "dEven": 20200103, "numberOfShareOld": 100, "numberOfShareNew": 200},
                {"insCode": "100", "dEven": 20200103, "numberOfShareOld": 200, "numberOfShareNew": 300},
            ])
            factors, decisions, count = build_share_events(path, "100")
            self.assertEqual(count, 2)
            self.assertEqual(factors["2020-01-03"], Decimal("3"))
            self.assertEqual(decisions[0]["decision"], "RESEARCH_APPLIED_TO_VOLUME_ONLY")
            self.assertIn("NO_PAID_FREE_MIXED_CLASSIFICATION_INFERRED", decisions[0]["reason"])

    def test_ambiguous_share_chain_is_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sc.json"
            self._json_file(path, "instrumentShareChange", [
                {"insCode": "100", "dEven": 20200103, "numberOfShareOld": 100, "numberOfShareNew": 200},
                {"insCode": "100", "dEven": 20200103, "numberOfShareOld": 100, "numberOfShareNew": 300},
            ])
            factors, decisions, _ = build_share_events(path, "100")
            self.assertEqual(factors, {})
            self.assertEqual(decisions[0]["decision"], "QUARANTINED")


class EndToEndTests(unittest.TestCase):
    def _write_json(self, path: Path, key: str, rows: list[dict]) -> None:
        path.write_text(json.dumps({key: rows}), encoding="utf-8")

    def _fixture(self, root: Path) -> tuple[Path, Path]:
        raw = root / "raw" / "tsetmc"
        raw.mkdir(parents=True)
        (root / "identity.json").write_text(json.dumps({
            "symbol": "foolad", "ticker": "فولاد", "primary_insCode": "12345"
        }), encoding="utf-8")
        (root / "event-ledger.csv").write_text(
            "event_id,event_date_gregorian,event_type,status,source_reference,notes\n"
            "E1,2020-01-03,CAPITAL_INCREASE,PROVISIONAL,ref-1,test\n",
            encoding="utf-8",
        )
        a0 = raw / "foolad_raw_a0.csv"
        a0.write_text(
            "20200101,110,90,100,105,1000,102;"
            "20200102,220,190,200,210,2000,205;"
            "20200103,330,290,300,310,3000,305",
            encoding="utf-8",
        )
        self._write_json(raw / "daily.json", "closingPriceDaily", [
            {"insCode": "12345", "dEven": 20200101, "priceFirst": 100,
             "priceMax": 110, "priceMin": 90, "pClosing": 102,
             "pDrCotVal": 105, "qTotTran5J": 1000},
            # Day 2 missing from JSON: must be sourced from A0 and reported.
            # Day 3 has an invalid Open and a differing high: all differences must be audited.
            {"insCode": "12345", "dEven": 20200103, "priceFirst": 0,
             "priceMax": 329, "priceMin": 290, "pClosing": 305,
             "pDrCotVal": 310, "qTotTran5J": 3000},
            # Explicit zero volume must remain zero, not become missing or a trading session.
            {"insCode": "12345", "dEven": 20200104, "priceFirst": 0,
             "priceMax": 0, "priceMin": 0, "pClosing": 305,
             "pDrCotVal": 305, "qTotTran5J": 0},
        ])
        self._write_json(raw / "pa.json", "priceAdjust", [{
            "insCode": "12345", "dEven": 20200103,
            "pClosingNotAdjusted": 200, "pClosing": 100,
        }])
        self._write_json(raw / "sc.json", "instrumentShareChange", [{
            "insCode": "12345", "dEven": 20200103,
            "numberOfShareOld": 100, "numberOfShareNew": 200,
        }])
        return root, raw

    def test_end_to_end_a0_authority_and_audit_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, raw = self._fixture(Path(tmp) / "foolad")
            out = root / "engine-v4"
            result = build_symbol(
                symbol_dir=root,
                a0_file="raw/tsetmc/foolad_raw_a0.csv",
                daily_json_file="raw/tsetmc/daily.json",
                price_adjust_json_file="raw/tsetmc/pa.json",
                share_change_json_file="raw/tsetmc/sc.json",
                output_dir=out,
            )
            self.assertEqual(result["status"], "RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED")
            with (out / "adjusted_ohlcv.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["price_adjustment_factor_cumulative"], "0.5")
            self.assertEqual(rows[0]["share_volume_factor_cumulative"], "2")
            self.assertEqual(rows[1]["source_status"], "A0_RECOVERED_JSON_MISSING")
            self.assertEqual(rows[2]["raw_open"], "300")
            self.assertEqual(rows[2]["source_status"], "A0_USED_JSON_OPEN_INVALID")
            self.assertEqual(rows[2]["price_adjustment_factor_cumulative"], "1")

            with (out / "non_trading_observations.csv").open(encoding="utf-8-sig", newline="") as stream:
                nontrading = list(csv.DictReader(stream))
            self.assertEqual(len(nontrading), 1)
            self.assertEqual(nontrading[0]["json_volume"], "0")

            with (out / "data_reconciliation.csv").open(encoding="utf-8-sig", newline="") as stream:
                reconciliation = list(csv.DictReader(stream))
            day3 = next(row for row in reconciliation if row["date"] == "2020-01-03")
            self.assertIn("high", day3["mismatch_fields"])
            self.assertEqual(day3["json_open"], "0")
            self.assertEqual(day3["a0_open"], "300")
            self.assertTrue((out / "event_ledger_reconciliation.csv").exists())
            self.assertTrue((out / "manifest.json").exists())

    def test_positive_volume_json_date_absent_from_a0_blocks_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, raw = self._fixture(Path(tmp) / "foolad")
            daily_path = raw / "daily.json"
            obj = json.loads(daily_path.read_text(encoding="utf-8"))
            obj["closingPriceDaily"].append({
                "insCode": "12345", "dEven": 20200105, "priceFirst": 100,
                "priceMax": 110, "priceMin": 90, "pClosing": 102,
                "pDrCotVal": 105, "qTotTran5J": 500,
            })
            daily_path.write_text(json.dumps(obj), encoding="utf-8")
            out = root / "engine-v4"
            result = build_symbol(
                symbol_dir=root, a0_file="raw/tsetmc/foolad_raw_a0.csv",
                daily_json_file="raw/tsetmc/daily.json", price_adjust_json_file="raw/tsetmc/pa.json",
                share_change_json_file="raw/tsetmc/sc.json", output_dir=out,
            )
            self.assertEqual(result["status"], "BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES")
            self.assertIn("POSITIVE_VOLUME_JSON_DATES_MISSING_FROM_A0", result["quality_report"]["blockers"])
            with (out / "json_trading_not_in_a0.csv").open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 1)

    def test_missing_json_volume_is_not_misclassified_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, raw = self._fixture(Path(tmp) / "foolad")
            daily_path = raw / "daily.json"
            obj = json.loads(daily_path.read_text(encoding="utf-8"))
            obj["closingPriceDaily"][0].pop("qTotTran5J")
            daily_path.write_text(json.dumps(obj), encoding="utf-8")
            result = build_symbol(
                symbol_dir=root, a0_file="raw/tsetmc/foolad_raw_a0.csv",
                daily_json_file="raw/tsetmc/daily.json", price_adjust_json_file="raw/tsetmc/pa.json",
                share_change_json_file="raw/tsetmc/sc.json", output_dir=root / "engine-v4",
            )
            self.assertEqual(result["status"], "BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES")
            self.assertEqual(result["quality_report"]["counts"]["json_invalid_or_missing_volume_rows"], 1)

    def test_expected_through_blocks_stale_a0_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, raw = self._fixture(Path(tmp) / "foolad")
            result = build_symbol(
                symbol_dir=root, a0_file="raw/tsetmc/foolad_raw_a0.csv",
                daily_json_file="raw/tsetmc/daily.json", price_adjust_json_file="raw/tsetmc/pa.json",
                share_change_json_file="raw/tsetmc/sc.json", output_dir=root / "engine-v4",
                expected_through="2020-01-04",
            )
            self.assertEqual(result["status"], "BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES")
            self.assertIn("A0_SOURCE_ENDS_BEFORE_EXPECTED_THROUGH_DATE", result["quality_report"]["blockers"])

    def test_a0_zero_volume_tail_does_not_satisfy_expected_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, raw = self._fixture(Path(tmp) / "foolad")
            a0_path = raw / "foolad_raw_a0.csv"
            with a0_path.open("a", encoding="utf-8") as stream:
                stream.write(";20200104,330,290,300,310,0,305")
            result = build_symbol(
                symbol_dir=root, a0_file="raw/tsetmc/foolad_raw_a0.csv",
                daily_json_file="raw/tsetmc/daily.json", price_adjust_json_file="raw/tsetmc/pa.json",
                share_change_json_file="raw/tsetmc/sc.json", output_dir=root / "engine-v4",
                expected_through="2020-01-04",
            )
            self.assertEqual(result["status"], "BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES")
            self.assertEqual(result["quality_report"]["date_coverage"]["a0_through"], "2020-01-03")
            self.assertFalse(result["quality_report"]["date_coverage"]["expected_through_met"])

    def test_existing_output_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, raw = self._fixture(Path(tmp) / "foolad")
            out = root / "engine-v4"
            out.mkdir()
            sentinel = out / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                build_symbol(
                    symbol_dir=root, a0_file="raw/tsetmc/foolad_raw_a0.csv",
                    daily_json_file="raw/tsetmc/daily.json", price_adjust_json_file="raw/tsetmc/pa.json",
                    share_change_json_file="raw/tsetmc/sc.json", output_dir=out,
                )
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
