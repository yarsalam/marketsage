from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from marketsage_adjustment_engine_v7.actual_total_return import build_actual_total_return_series


HASH = "a" * 64


def event(event_id, day, *, event_type="test", cash=0, shares=0, receivable=0,
          rights=0, external=0, timing="end", status="VERIFIED", source_ref="CODAL:123"):
    return {
        "date": day,
        "event_id": event_id,
        "event_type": event_type,
        "cash_delta_irr": cash,
        "shares_delta": shares,
        "receivable_delta_irr": receivable,
        "rights_asset_delta_irr": rights,
        "external_flow_irr": external,
        "flow_timing": timing,
        "source_ref": source_ref,
        "source_sha256": HASH,
        "verification_status": status,
    }


class ActualTotalReturnTests(unittest.TestCase):
    def test_dividend_record_payment_and_reinvestment_are_separate(self):
        prices = [
            {"date": "2020-01-01", "close_raw_irr": 100},
            {"date": "2020-01-02", "close_raw_irr": 90},
            {"date": "2020-01-03", "close_raw_irr": 95},
            {"date": "2020-01-04", "close_raw_irr": 100},
        ]
        events = [
            event("DPS-RECORD", "2020-01-02", event_type="dividend_record_entitlement", receivable=10),
            event("DPS-PAID", "2020-01-03", event_type="dividend_payment", cash=10, receivable=-10),
            event("DPS-REINVEST", "2020-01-04", event_type="dividend_reinvestment", cash=-10, shares=0.1),
        ]
        daily, audit = build_actual_total_return_series(prices, events)
        self.assertAlmostEqual(daily[1]["actual_total_return_index_base_100"], 100.0, places=9)
        self.assertAlmostEqual(daily[2]["actual_total_return_index_base_100"], 105.0, places=9)
        self.assertAlmostEqual(daily[3]["actual_total_return_index_base_100"], 110.0, places=9)
        self.assertEqual(len(audit), 3)
        self.assertAlmostEqual(daily[-1]["dividend_receivable_irr"], 0.0, places=9)
        self.assertAlmostEqual(daily[-1]["cash_irr"], 0.0, places=9)

    def test_rights_sale_realizes_asset_value_without_external_flow(self):
        prices = [
            {"date": "2020-01-01", "close_raw_irr": 100},
            {"date": "2020-01-02", "close_raw_irr": 100},
            {"date": "2020-01-03", "close_raw_irr": 100},
        ]
        events = [
            event("RIGHT-ENTITLEMENT", "2020-01-02", event_type="rights_entitlement", rights=10),
            event("RIGHT-SALE", "2020-01-03", event_type="rights_sale", rights=-10, cash=10),
        ]
        daily, _ = build_actual_total_return_series(prices, events)
        self.assertAlmostEqual(daily[1]["actual_total_return_index_base_100"], 110.0, places=9)
        self.assertAlmostEqual(daily[2]["actual_total_return_index_base_100"], 110.0, places=9)

    def test_rights_exercise_separates_external_subscription_capital(self):
        prices = [
            {"date": "2020-01-01", "close_raw_irr": 100},
            {"date": "2020-01-02", "close_raw_irr": 100},
            {"date": "2020-01-03", "close_raw_irr": 100},
        ]
        events = [
            event("RIGHT-ENTITLEMENT", "2020-01-02", event_type="rights_entitlement", rights=10),
            event("RIGHT-EXERCISE", "2020-01-03", event_type="rights_exercise",
                  cash=-10, shares=0.2, rights=-10, external=10),
        ]
        daily, _ = build_actual_total_return_series(prices, events)
        self.assertAlmostEqual(daily[1]["actual_total_return_index_base_100"], 110.0, places=9)
        self.assertAlmostEqual(daily[2]["actual_total_return_index_base_100"], 110.0, places=9)
        self.assertAlmostEqual(daily[2]["cash_irr"], 0.0, places=9)

    def test_start_of_session_contribution_is_excluded_from_twr(self):
        prices = [
            {"date": "2020-01-01", "close_raw_irr": 100},
            {"date": "2020-01-02", "close_raw_irr": 110},
        ]
        events = [event("CONTRIBUTION", "2020-01-02", cash=-10, shares=0.1, external=10, timing="start")]
        daily, _ = build_actual_total_return_series(prices, events)
        self.assertAlmostEqual(daily[-1]["actual_total_return_index_base_100"], 110.0, places=9)

    def test_non_trading_event_maps_forward_to_first_chart_session(self):
        prices = [
            {"date": "2020-01-01", "close_raw_irr": 100},
            {"date": "2020-01-03", "close_raw_irr": 100},
        ]
        events = [event("WEEKEND-PAYMENT", "2020-01-02", cash=5)]
        daily, audit = build_actual_total_return_series(prices, events)
        self.assertEqual(audit[0]["effective_chart_session"], "2020-01-03")
        self.assertEqual(daily[1]["event_ids_applied"], "WEEKEND-PAYMENT")
        self.assertAlmostEqual(daily[-1]["actual_total_return_index_base_100"], 105.0, places=9)

    def test_unverified_cashflow_is_rejected_by_default(self):
        prices = [{"date": "2020-01-01", "close_raw_irr": 100}]
        events = [event("UNVERIFIED", "2020-01-01", cash=5, status="PROVISIONAL")]
        with self.assertRaisesRegex(ValueError, "Unverified actual cashflow event"):
            build_actual_total_return_series(prices, events)

    def test_negative_rights_asset_is_rejected(self):
        prices = [{"date": "2020-01-01", "close_raw_irr": 100}]
        events = [event("BAD-RIGHTS", "2020-01-01", rights=-5)]
        with self.assertRaisesRegex(ValueError, "Negative rights asset"):
            build_actual_total_return_series(prices, events)


    def test_actual_total_return_cli_builds_verified_output_bundle(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="actual-tr-cli-") as temp_dir:
            temp = Path(temp_dir)
            prices = temp / "prices.csv"
            cashflows = temp / "cashflows.csv"
            output = temp / "output"
            prices.write_text(
                "date,close_raw_irr\n2020-01-01,100\n2020-01-02,110\n",
                encoding="utf-8",
            )
            with cashflows.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=[
                    "date", "sequence", "event_id", "event_type", "cash_delta_irr",
                    "shares_delta", "receivable_delta_irr", "rights_asset_delta_irr",
                    "external_flow_irr", "flow_timing", "source_ref", "source_sha256",
                    "verification_status", "notes",
                ])
                writer.writeheader()
                writer.writerow({
                    "date": "2020-01-02", "sequence": 1, "event_id": "DPS-PAID",
                    "event_type": "dividend_payment", "cash_delta_irr": 10,
                    "shares_delta": 0, "receivable_delta_irr": 0,
                    "rights_asset_delta_irr": 0, "external_flow_irr": 0,
                    "flow_timing": "end", "source_ref": "CODAL:123",
                    "source_sha256": HASH, "verification_status": "VERIFIED", "notes": "",
                })
            completed = subprocess.run([
                sys.executable, str(root / "scripts/research/build_actual_total_return.py"),
                "--prices", str(prices), "--cashflows", str(cashflows),
                "--output-dir", str(output),
            ], cwd=root, text=True, capture_output=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stdout + "\n" + completed.stderr)
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "SOURCE_VERIFIED")
            self.assertEqual(manifest["cashflow_events"], 1)
            daily = list(csv.DictReader((output / "actual_total_return_index.csv").open(encoding="utf-8-sig")))
            self.assertEqual(len(daily), 2)
            self.assertAlmostEqual(float(daily[-1]["actual_total_return_index_base_100"]), 120.0, places=9)


if __name__ == "__main__":
    unittest.main()
