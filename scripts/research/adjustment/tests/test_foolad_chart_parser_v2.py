import gzip
import importlib.util
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("foolad_six_point_offline_audit_v2.py")
spec = importlib.util.spec_from_file_location("audit_v2", SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

class ChartParserTests(unittest.TestCase):
    def test_semicolon_delimited_single_line(self):
        payload = (
            "20070311,1938,1900,1900,1900,468077431,1900;"
            "20070312,1938,1938,1938,1938,100041000,1938;"
        ).encode()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "chart.csv"
            p.write_bytes(payload)
            result = audit.read_chart(p)
        self.assertEqual(result["summary"]["valid_rows"], 2)
        self.assertEqual(result["summary"]["invalid_rows"], 0)
        self.assertEqual(result["summary"]["record_format"], "semicolon_records")
        self.assertEqual(result["summary"]["first_date"], "2007-03-11")
        self.assertEqual(result["summary"]["last_date"], "2007-03-12")

    def test_gzip_semicolon_delimited(self):
        payload = b"20070311,1938,1900,1900,1900,468077431,1900;"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "chart.raw"
            p.write_bytes(gzip.compress(payload))
            result = audit.read_chart(p)
        self.assertEqual(result["summary"]["valid_rows"], 1)
        self.assertEqual(result["summary"]["decoded_sha256"], audit.sha(payload))

    def test_newline_delimited_csv_compatibility(self):
        payload = (
            "20070311,1938,1900,1900,1900,468077431,1900\n"
            "20070312,1938,1938,1938,1938,100041000,1938\n"
        ).encode()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "chart.csv"
            p.write_bytes(payload)
            result = audit.read_chart(p)
        self.assertEqual(result["summary"]["valid_rows"], 2)
        self.assertEqual(result["summary"]["record_format"], "newline_records")

    def test_candidate_comparison_handles_unadjusted_volume_field(self):
        from datetime import date
        from decimal import Decimal
        chart = {"rows": {date(2007, 3, 11): {
            "pmax": Decimal("10"), "pmin": Decimal("8"), "pf": Decimal("9"),
            "pl": Decimal("9"), "tvol": Decimal("100"), "pc": Decimal("9")
        }}, "summary": {"valid_rows": 1}}
        candidate = [{"date": "2007-03-11", "high_raw": "10", "low_raw": "8",
                      "open_raw": "9", "last_raw": "9", "volume_raw": "100",
                      "close_raw": "9", "high_adjusted": "5", "low_adjusted": "4",
                      "open_adjusted": "4.5", "last_adjusted": "4.5", "close_adjusted": "4.5"}]
        result = audit.chart_comparison(chart, chart, candidate)
        self.assertIsNone(result["a0_vs_candidate_exact_value_matches"]["tvol"]["exact_match_to_candidate_adjusted"])
        self.assertEqual(result["a0_vs_candidate_exact_value_matches"]["tvol"]["adjusted_overlap_rows"], 0)

    def test_empty_or_malformed_input_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.csv"
            p.write_text("not,a,valid,seven,field,row;", encoding="utf-8")
            with self.assertRaises(ValueError):
                audit.read_chart(p)

if __name__ == "__main__":
    unittest.main(verbosity=2)
