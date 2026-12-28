import json
import unittest
from copy import deepcopy
from pathlib import Path

from marketsage_adjustment_engine_v5.pa_sc_validation import (
    ValidationInputError,
    validate_pa_sc_cases,
)

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "fixtures/foolad_pa_sc_cases.json").read_text(encoding="utf-8"))
INS = CASES["ins_code"]

PA_ROWS = [
    {"insCode": 46348559193224090, "dEven": 20110214, "pClosing": 2291.0, "pClosingNotAdjusted": 3241.0},
    {"insCode": 46348559193224090, "dEven": 20130727, "pClosing": 3233.0, "pClosingNotAdjusted": 4349.0},
    {"insCode": 46348559193224090, "dEven": 20140806, "pClosing": 2670.0, "pClosingNotAdjusted": 3362.0},
    {"insCode": 46348559193224090, "dEven": 20151018, "pClosing": 1041.0, "pClosingNotAdjusted": 1162.0},
    {"insCode": 46348559193224090, "dEven": 20190219, "pClosing": 2820.0, "pClosingNotAdjusted": 4888.0},
]

SC_ROWS = [
    {"idn": 101, "insCode": INS, "dEven": 20110214, "numberOfShareOld": "15800000000.0", "numberOfShareNew": "25800000000.0"},
    {"idn": 102, "insCode": INS, "dEven": 20130727, "numberOfShareOld": "25800000000.0", "numberOfShareNew": "36000000000.0"},
    {"idn": 103, "insCode": INS, "dEven": 20140806, "numberOfShareOld": "36000000000.0", "numberOfShareNew": "50000000000.0"},
    {"idn": 104, "insCode": INS, "dEven": 20151018, "numberOfShareOld": "50000000000.0", "numberOfShareNew": "75000000000.0"},
    {"idn": 105, "insCode": INS, "dEven": 20190219, "numberOfShareOld": "75000000000.0", "numberOfShareNew": "130000000000.0"},
]

LEDGER_ROWS = [
    {"event_id": row["ledger_event_id"], "event_type": "capital_increase", "event_date_gregorian": row["event_date"], "status": "READY", "notes": "Free text is deliberately ignored by the validator."}
    for row in CASES["events"]
]


def run_validation(pa=None, sc=None, ledger=None, cases=None):
    return validate_pa_sc_cases(
        price_adjust_rows=PA_ROWS if pa is None else pa,
        share_change_rows=SC_ROWS if sc is None else sc,
        ledger_rows=LEDGER_ROWS if ledger is None else ledger,
        evidence_cases=CASES if cases is None else cases,
        expected_ins_code=INS,
    )


class TestFooladPaScValidation(unittest.TestCase):
    def test_all_five_golden_events_pass(self):
        report = run_validation()
        self.assertEqual(report["event_count"], 5)
        self.assertEqual(report["passed_event_count"], 5)
        self.assertEqual(report["failed_event_count"], 0)
        self.assertEqual(report["chronological_share_chain_status"], "EXACT")
        self.assertFalse(report["production_approval"])
        self.assertFalse(report["total_return_computed"])
        self.assertTrue(all(row["overall_status"] == "PASS_RESEARCH_VALIDATION" for row in report["events"]))

    def test_expected_integer_precision_statuses(self):
        report = run_validation()
        statuses = [row["price_formula_status"] for row in report["events"]]
        self.assertEqual(statuses, [
            "MATCH_EXACT",
            "MATCH_FLOOR_TO_INTEGER",
            "MATCH_FLOOR_TO_INTEGER",
            "MATCH_FLOOR_TO_INTEGER",
            "MATCH_EXACT",
        ])
        from decimal import Decimal
        gaps = [Decimal(row["source_integer_rounding_gap_irr"]) for row in report["events"]]
        self.assertEqual(gaps[0], Decimal("0"))
        self.assertEqual(gaps[1], Decimal("0.45"))
        self.assertEqual(gaps[2], Decimal("0.64"))
        self.assertLess(abs(gaps[3] - Decimal(1) / Decimal(3)), Decimal("1e-24"))
        self.assertEqual(gaps[4], Decimal("0"))

    def test_pa_and_sc_are_kept_separate(self):
        report = run_validation()
        for row in report["events"]:
            self.assertEqual(row["price_factor_source"], "TSETMC_PRICE_ADJUST_PA")
            self.assertEqual(row["volume_factor_source"], "TSETMC_SHARE_CHANGE_SC")
            self.assertFalse(row["price_and_volume_factors_multiplied_together"])
            self.assertEqual(row["separation_status"], "PA_SC_SEPARATION_CONFIRMED")

    def test_missing_pa_record_fails_closed(self):
        report = run_validation(pa=PA_ROWS[:-1])
        self.assertEqual(report["failed_event_count"], 1)
        self.assertEqual(report["events"][-1]["pa_source_record_count_status"], "MISSING")

    def test_duplicate_pa_record_fails_closed(self):
        report = run_validation(pa=PA_ROWS + [deepcopy(PA_ROWS[0])])
        self.assertEqual(report["events"][0]["pa_source_record_count_status"], "DUPLICATE")
        self.assertEqual(report["events"][0]["overall_status"], "FAIL_REVIEW_REQUIRED")

    def test_wrong_instrument_is_not_matched(self):
        wrong = deepcopy(PA_ROWS)
        wrong[0]["insCode"] = 999
        report = run_validation(pa=wrong)
        self.assertEqual(report["events"][0]["pa_source_record_count_status"], "MISSING")

    def test_share_chain_mismatch_fails(self):
        wrong = deepcopy(SC_ROWS)
        wrong[2]["numberOfShareNew"] = "50000000001"
        report = run_validation(sc=wrong)
        self.assertEqual(report["events"][2]["share_chain_match"], "MISMATCH")
        self.assertEqual(report["events"][2]["overall_status"], "FAIL_REVIEW_REQUIRED")

    def test_price_formula_mismatch_fails(self):
        wrong = deepcopy(PA_ROWS)
        wrong[1]["pClosing"] = 3235
        report = run_validation(pa=wrong)
        self.assertEqual(report["events"][1]["price_formula_status"], "MISMATCH")
        self.assertEqual(report["events"][1]["overall_status"], "FAIL_REVIEW_REQUIRED")

    def test_ledger_link_and_type_are_required(self):
        wrong = deepcopy(LEDGER_ROWS)
        wrong[0]["event_type"] = "cash_dividend"
        report = run_validation(ledger=wrong)
        self.assertEqual(report["events"][0]["ledger_type_match"], "MISMATCH")
        self.assertEqual(report["events"][0]["overall_status"], "FAIL_REVIEW_REQUIRED")

    def test_free_text_notes_are_not_parsed_for_share_counts(self):
        wrong_cases = deepcopy(CASES)
        wrong_cases["events"][0]["old_shares"] = 1
        report = run_validation(cases=wrong_cases)
        self.assertEqual(report["events"][0]["share_chain_match"], "MISMATCH")

    def test_non_integral_share_count_is_rejected(self):
        wrong = deepcopy(SC_ROWS)
        wrong[0]["numberOfShareOld"] = "15800000000.5"
        with self.assertRaises(ValidationInputError):
            run_validation(sc=wrong)


if __name__ == "__main__":
    unittest.main()
