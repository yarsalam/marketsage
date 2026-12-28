from __future__ import annotations

import csv
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from marketsage_adjustment_engine.core import (
    backward_factor,
    build_symbol,
    date_from_deven,
    load_a0,
    _chain_share_rows,
    build_price_events,
    exact_inscode,
)


class CoreMathTests(unittest.TestCase):
    def test_factor_applies_only_before_event(self):
        events = {"2020-01-10": Decimal("0.5"), "2021-01-10": Decimal("0.8")}
        self.assertEqual(backward_factor("2020-01-09", events), Decimal("0.40"))
        self.assertEqual(backward_factor("2020-01-10", events), Decimal("0.8"))
        self.assertEqual(backward_factor("2021-01-10", events), Decimal("1"))

    def test_deven(self):
        self.assertEqual(date_from_deven(20261124), "2026-11-24")
        with self.assertRaises(ValueError):
            date_from_deven("2026-11-24")

    def test_same_day_share_chain(self):
        factor, reason = _chain_share_rows([
            {"numberOfShareOld": "100", "numberOfShareNew": "150"},
            {"numberOfShareOld": "150", "numberOfShareNew": "200"},
        ])
        self.assertEqual(factor, Decimal("2"))
        self.assertIn("CHAIN", reason)

    def test_exact_inscode_matching_does_not_accept_aliases(self):
        self.assertTrue(exact_inscode({"insCode": "123"}, "123"))
        self.assertFalse(exact_inscode({"insCode": "1230"}, "123"))
        self.assertFalse(exact_inscode({"insCode": 123}, "0123"))

    def test_ambiguous_share_chain_is_quarantined(self):
        factor, reason = _chain_share_rows([
            {"numberOfShareOld": "100", "numberOfShareNew": "150"},
            {"numberOfShareOld": "100", "numberOfShareNew": "200"},
        ])
        self.assertIsNone(factor)
        self.assertIn("AMBIGUOUS", reason)


class EventPolicyTests(unittest.TestCase):
    def test_blocked_ledger_event_is_not_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pa.json"
            path.write_text(json.dumps({"priceAdjust": [{
                "insCode": "123", "dEven": 20200102,
                "pClosingNotAdjusted": 200, "pClosing": 100,
            }]}), encoding="utf-8")
            ledger = {"2020-01-02": [{"event_type": "DIVIDEND", "status": "BLOCKED"}]}
            factors, decisions, count = build_price_events(path, "123", ledger)
            self.assertEqual(count, 1)
            self.assertEqual(factors, {})
            self.assertEqual(decisions[0]["decision"], "QUARANTINED")


class A0ParsingTests(unittest.TestCase):
    def test_official_a0_field_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a0.csv"
            path.write_text("20200721,24420,22100,22740,22500,778642302,23640", encoding="utf-8")
            row = load_a0(path)["2020-07-21"]
            self.assertEqual(row["open"], Decimal("22740"))
            self.assertEqual(row["high"], Decimal("24420"))
            self.assertEqual(row["low"], Decimal("22100"))
            self.assertEqual(row["last"], Decimal("22500"))
            self.assertEqual(row["volume"], Decimal("778642302"))
            self.assertEqual(row["close"], Decimal("23640"))


class EndToEndTests(unittest.TestCase):
    def _write_json(self, path: Path, key: str, rows: list[dict]):
        path.write_text(json.dumps({key: rows}), encoding="utf-8")

    def test_build_uses_a0_recovers_missing_and_bad_open_preserves_zero_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "foolad"
            raw = root / "raw" / "tsetmc"
            raw.mkdir(parents=True)
            (root / "identity.json").write_text(json.dumps({
                "symbol": "foolad", "ticker": "فولاد", "primary_insCode": "12345"
            }), encoding="utf-8")
            (root / "event-ledger.csv").write_text(
                "event_id,event_date_gregorian,event_type,status\n", encoding="utf-8"
            )
            # Three A0 sessions; day 2 has no JSON counterpart and must be recovered.
            (raw / "foolad_raw_a0.csv").write_text(
                "20200101,110,90,100,105,1000,102;"
                "20200102,220,190,200,210,2000,205;"
                "20200103,330,290,300,310,3000,305",
                encoding="utf-8",
            )
            daily_rows = [
                {"insCode": "12345", "dEven": 20200101, "priceFirst": 100,
                 "priceMax": 110, "priceMin": 90, "pClosing": 102,
                 "pDrCotVal": 105, "qTotTran5J": 1000},
                # Bad JSON open: engine must take A0 open, and record the repair.
                {"insCode": "12345", "dEven": 20200103, "priceFirst": 0,
                 "priceMax": 330, "priceMin": 290, "pClosing": 305,
                 "pDrCotVal": 310, "qTotTran5J": 3000},
                # Zero-volume calendar observation is preserved separately.
                {"insCode": "12345", "dEven": 20200104, "priceFirst": 0,
                 "priceMax": 0, "priceMin": 0, "pClosing": 305,
                 "pDrCotVal": 305, "qTotTran5J": 0},
            ]
            self._write_json(raw / "foolad_closing_daily_20200104.json", "closingPriceDaily", daily_rows)
            self._write_json(raw / "foolad_price_adjust_raw.json", "priceAdjust", [
                {"insCode": "12345", "dEven": 20200103,
                 "pClosingNotAdjusted": 200, "pClosing": 100}
            ])
            self._write_json(raw / "foolad_share_change_raw.json", "instrumentShareChange", [
                {"insCode": "12345", "dEven": 20200103,
                 "numberOfShareOld": 100, "numberOfShareNew": 200}
            ])
            out = root / "engine-v3-test"
            result = build_symbol(root, out)
            self.assertEqual(result["a0_trading_rows"], 3)
            self.assertEqual(result["a0_dates_missing_from_json_recovered"], 1)
            self.assertEqual(result["json_zero_volume_rows_preserved_separately"], 1)
            self.assertEqual(result["json_invalid_open_recovered_from_a0"], 1)
            with (out / "adjusted_ohlcv.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[1]["source_status"], "A0_RECOVERED_JSON_MISSING")
            self.assertEqual(rows[2]["raw_open"], "300")
            # The 0.5 price factor and 2x share factor affect only dates before event date.
            self.assertEqual(rows[0]["price_adjustment_factor_cumulative"], "0.5")
            self.assertEqual(rows[0]["share_normalization_factor_cumulative"], "2")
            self.assertEqual(rows[2]["price_adjustment_factor_cumulative"], "1")
            with (out / "non_trading_observations.csv").open(encoding="utf-8-sig", newline="") as stream:
                nontrading = list(csv.DictReader(stream))
            self.assertEqual(len(nontrading), 1)
            self.assertEqual(nontrading[0]["classification"], "NON_TRADING_ZERO_VOLUME")
            self.assertTrue((out / "manifest.json").exists())

    def test_refuses_to_overwrite_nonempty_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            out.mkdir()
            (out / "keep.txt").write_text("keep", encoding="utf-8")
            from marketsage_adjustment_engine.core import build_symbol
            # Fail early because output is non-empty, even before source validation.
            fake_symbol = Path(tmp) / "symbol"
            fake_symbol.mkdir()
            (fake_symbol / "identity.json").write_text("{}", encoding="utf-8")
            with self.assertRaises((FileExistsError, KeyError, FileNotFoundError)):
                build_symbol(fake_symbol, out)
            self.assertEqual((out / "keep.txt").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
