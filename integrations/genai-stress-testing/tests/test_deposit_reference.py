import unittest
from datetime import date, timedelta
from pathlib import Path

from cliosight import reference


class DepositReference(unittest.TestCase):
    def test_boundary_and_exception_cases_match_contract(self):
        contract, source = reference.load_deposit_reference()
        self.assertEqual(reference.match_reference(source.decode("utf-8"))["tests"], contract["tests"])
        self.assertEqual([case.get("expected") for case in contract["tests"][:8]],
                         [136, 164, 820, 958, 0, 123, 246, 0])
        for case in contract["tests"]:
            if "expected_error" in case:
                with self.assertRaises(ValueError):
                    reference.calculate_quarterly_interest(*case["args"])
            else:
                self.assertEqual(reference.calculate_quarterly_interest(*case["args"]), case["expected"])

    def test_leap_day_opening_and_missing_balance(self):
        account = {"opened": "2024-02-29", "closed": "2024-03-31", "balances": {}}
        with self.assertRaisesRegex(ValueError, "2024-02-29"):
            reference.calculate_quarterly_interest(account, 2024, 1)
        account = {"opened": "2024-03-31", "closed": "2024-03-31",
                   "balances": {"2024-03-31": 15000}}
        self.assertEqual(reference.calculate_quarterly_interest(account, 2024, 1), 123)

    def test_changed_source_does_not_match(self):
        source = (Path(__file__).resolve().parents[1] / "rules/deposit_interest.md").read_text(encoding="utf-8")
        self.assertIsNone(reference.match_reference(source + "\nchanged"))

    def test_exact_credit_minimum_and_leap_day(self):
        account = {"opened": "2026-03-31", "closed": None,
                   "balances": {"2026-03-31": 12166}}
        self.assertEqual(reference.calculate_quarterly_interest(account, 2026, 1), 0)
        account["balances"]["2026-03-31"] = 12167
        self.assertEqual(reference.calculate_quarterly_interest(account, 2026, 1), 100)
        first, last = date(2024, 2, 29), date(2024, 3, 31)
        balances = {(first + timedelta(days=offset)).isoformat(): 15000
                    for offset in range((last - first).days + 1)}
        account = {"opened": first.isoformat(), "closed": last.isoformat(), "balances": balances}
        self.assertEqual(reference.calculate_quarterly_interest(account, 2024, 1), 3936)

    def test_malformed_unused_balance_keys_are_ignored(self):
        account = {"opened": "2026-03-31", "closed": None,
                   "balances": {"2026-03-31": 15000, "bad-date": -1, "2026-02-30": None}}
        self.assertEqual(reference.calculate_quarterly_interest(account, 2026, 1), 123)
        account["opened"] = "2026-02-30"
        with self.assertRaises(ValueError):
            reference.calculate_quarterly_interest(account, 2026, 1)


if __name__ == "__main__":
    unittest.main()
