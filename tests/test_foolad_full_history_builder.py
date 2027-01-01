"""End-to-end regression for the immutable Foolad full-history research builder."""
from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "data/market-research/iran-equities/adjustment-evidence"
SYMBOL_DIR = EVIDENCE / "foolad"
CHART = EVIDENCE / "_shared/official_chart_validation"
RAW_A0 = CHART / "foolad_official_chart_raw.decoded.csv"
A1 = CHART / "foolad_official_chart_adjusted.decoded.csv"
PA = SYMBOL_DIR / "raw/tsetmc/foolad_price_adjust_raw.json"
SC = SYMBOL_DIR / "raw/tsetmc/foolad_share_change_raw.json"
LEDGER = SYMBOL_DIR / "event-ledger.csv"
TR_EVENT_LEDGER = SYMBOL_DIR / "theoretical_total_return_event_ledger.csv"
RIGHTS_VALUATION = SYMBOL_DIR / "rights_theoretical_valuation_ledger.csv"
BUILDER = ROOT / "scripts/research/build_foolad_final_adjustment.py"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


class FooladFullHistoryBuilderTests(unittest.TestCase):
    def test_replays_adjusted_close_volume_and_theoretical_total_return(self):
        inputs = (RAW_A0, A1, PA, SC, LEDGER, TR_EVENT_LEDGER, RIGHTS_VALUATION)
        before = {str(path): sha256(path) for path in inputs}
        with tempfile.TemporaryDirectory(prefix="foolad-engine-") as temp_dir:
            output = Path(temp_dir) / "foolad-full-history"
            command = [
                sys.executable, str(BUILDER),
                "--symbol-dir", str(SYMBOL_DIR),
                "--output-dir", str(output),
                "--raw-a0", str(RAW_A0),
                "--adjusted-a1", str(A1),
                "--price-adjust", str(PA),
                "--share-change", str(SC),
                "--event-ledger", str(LEDGER),
                "--tr-event-ledger", str(TR_EVENT_LEDGER),
                "--rights-valuation-ledger", str(RIGHTS_VALUATION),
            ]
            completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stdout + "\\n" + completed.stderr)

            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["symbol"], "فولاد")
            self.assertEqual(manifest["insCode"], "46348559193224090")
            self.assertEqual(manifest["snapshot"], {
                "first_date": "2007-03-11", "last_date": "2026-11-11",
                "a0_rows": 4266, "a1_rows": 4266, "common_rows": 4266,
            })
            self.assertEqual(manifest["corporate_actions"]["ledger_events"], 30)
            self.assertEqual(manifest["corporate_actions"]["price_adjust_records"], 23)
            self.assertEqual(manifest["corporate_actions"]["share_change_records"], 12)
            self.assertEqual(manifest["corporate_actions"]["dividend_events_with_dps"], 18)
            self.assertEqual(manifest["corporate_actions"]["capital_increase_events"], 12)
            self.assertTrue(manifest["validation"]["all_dps_reconcile_exactly_to_tsetmc_price_difference"])
            self.assertEqual(manifest["validation"]["raw_volume_exact_match_count_vs_a1"], 4266)
            self.assertEqual(manifest["validation"]["raw_ohlc_quality_exception_rows"], 285)
            self.assertEqual(manifest["release_status"], "PROVISIONAL_NOT_ACCEPTED_FOR_SCORING")

            adjusted = read_csv(output / "adjusted_ohlcv_full_history.csv")
            price_only = read_csv(output / "price_only_adjusted_close.csv")
            tr_gross = read_csv(output / "total_return_index_declared_dps_sensitivity.csv")
            tr_cash = read_csv(output / "total_return_index_cash_dps_sensitivity.csv")
            tr_portfolio = read_csv(output / "theoretical_total_return_portfolio_v2.csv")
            tr_audit = read_csv(output / "theoretical_total_return_event_audit.csv")
            factors = read_csv(output / "corporate_action_factor_ledger.csv")
            dividends = read_csv(output / "dividend_reconciliation_ledger.csv")
            capital = read_csv(output / "capital_rights_entitlement_ledger.csv")
            quality = read_csv(output / "raw_ohlc_quality_exceptions.csv")

            for rows in (adjusted, price_only, tr_gross, tr_cash, tr_portfolio):
                self.assertEqual(len(rows), 4266)
            self.assertEqual(len(factors), 30)
            self.assertEqual(len(dividends), 18)
            self.assertEqual(len(capital), 12)
            self.assertEqual(len(quality), 285)
            self.assertEqual(len(tr_audit), 30)
            self.assertEqual(tr_gross[0]["gross_declared_dps_index_base_100"], "100")
            self.assertEqual(tr_cash[0]["cash_only_dps_index_base_100"], "100")
            self.assertAlmostEqual(float(tr_portfolio[0]["theoretical_total_return_index_base_100"]), 100.0, places=9)
            self.assertAlmostEqual(float(tr_portfolio[-1]["portfolio_shares"]), 582.642528, places=5)
            self.assertAlmostEqual(float(tr_portfolio[-1]["restricted_rights_funding_asset_irr"]), 0.0, places=8)
            self.assertTrue(all(row["actual_payment_dates_used"] == "false" for row in tr_portfolio))
            self.assertTrue(all(row["investor_realized_return"] == "false" for row in tr_portfolio))
            self.assertTrue(all(row["pre_state_matches_event_ledger"] == "true" for row in tr_audit))
            self.assertTrue(all(row["event_math_matches"] == "true" for row in tr_audit))
            self.assertTrue(all(row["event_state_matches_ledger"] == "true" for row in tr_audit))
            self.assertTrue(all("event_state_matches_ledger" in row for row in tr_audit))

            # Same-date PA+SC: PA is applied once to price; SC remains an
            # independent share/volume factor. Never multiply PA and SC for price.
            overlaps = [row for row in factors if row["price_adjust_and_share_change_same_date"] == "true"]
            self.assertEqual(len(overlaps), 5)
            for row in overlaps:
                self.assertEqual(row["price_factor_used_once"], row["price_adjust_factor"])
                self.assertEqual(row["do_not_multiply_pa_and_sc_for_price"], "true")
                self.assertTrue(row["volume_share_multiplier"])

            # Four mixed rights issues, eight free capital actions, and two
            # dividend-reserve links must survive the independent TR replay.
            by_event = {row["event_id"]: row for row in capital}
            self.assertEqual(by_event["EV-FOOLAD-2011-02"]["paid_increase_billion"], "7.9")
            self.assertEqual(by_event["EV-FOOLAD-2013-07-C"]["paid_increase_billion"], "4.2")
            self.assertEqual(by_event["EV-FOOLAD-2014-08"]["paid_increase_billion"], "12.5")
            self.assertEqual(by_event["EV-FOOLAD-2015-10"]["paid_increase_billion"], "20")
            self.assertEqual(by_event["EV-FOOLAD-2014-08"]["linked_reserved_dps_irr"], "347")
            self.assertEqual(by_event["EV-FOOLAD-2015-10"]["linked_reserved_dps_irr"], "400")
            self.assertEqual(sum(r["event_type"] == "mixed_paid_free_capital_increase" for r in tr_audit), 4)
            self.assertEqual(sum(r["event_type"] == "free_capital_increase" for r in tr_audit), 8)
            self.assertIn("83.553738B retained earnings + 0.446262B reserves",
                          {r["event_id"]: r for r in factors}["EV-FOOLAD-2021-05"]["funding_and_economic_notes"])

        self.assertEqual(before, {str(path): sha256(path) for path in inputs})


if __name__ == "__main__":
    unittest.main()
