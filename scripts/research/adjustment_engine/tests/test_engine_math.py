import unittest
from decimal import Decimal
from scripts.research.adjustment_engine.core import _backward_factor, date_from_deven

class EngineMathTests(unittest.TestCase):
    def test_backward_factor_applies_only_before_event(self):
        events = {"2020-01-10": Decimal("0.5"), "2021-01-10": Decimal("0.8")}
        self.assertEqual(_backward_factor("2020-01-09", events), Decimal("0.40"))
        self.assertEqual(_backward_factor("2020-01-10", events), Decimal("0.8"))
        self.assertEqual(_backward_factor("2021-01-10", events), Decimal("1"))

    def test_dEven_parsing(self):
        self.assertEqual(date_from_deven(20261124), "2026-11-24")

if __name__ == "__main__":
    unittest.main()
