"""Deterministic business-rule contracts and reference calculators.

Python owns arithmetic, boundary expectations, and function signatures.
LLMs only draft and critique multilingual prompts against these contracts.
"""
import hashlib
import json
import math
from datetime import date, timedelta
from pathlib import Path

DEPOSIT_SOURCE_SHA256 = "2f57b703e5f6987889cb99452564141c319001b17ec2a9d2cd4a10be498ac4af"
DEPOSIT_FACTS = [
    "The annual rate is 2.5% for balances up to and including Rs 10,000, 3.0% above Rs 10,000 through Rs 50,000, and 3.5% above Rs 50,000.",
    "Calculate daily interest using a 365-day year, floor each day's interest to integer paise, and sum the daily amounts.",
    "The opening and closing days are active days, and every active day in the quarter requires a non-negative integer closing balance; all other balance entries, including malformed keys, are ignored.",
    "An account closed before the quarter's last day receives 0; closing on that final day still permits credit.",
    "Return the quarterly sum in paise if it is at least 100 paise, otherwise return 0; invalid or missing required inputs raise ValueError.",
]

LATE_FEE_FACTS = [
    "For a missed payment, a statement balance up to and including Rs 100 incurs no late payment fee.",
    "For a missed payment, an outstanding balance above Rs 100 and up to and including Rs 500 incurs a Rs 100 late fee.",
    "For a missed payment, an outstanding balance above Rs 500 and up to and including Rs 5,000 incurs a Rs 500 late fee.",
    "For a missed payment, an outstanding balance above Rs 5,000 and up to and including Rs 10,000 incurs a Rs 750 late fee.",
    "For a missed payment, an outstanding balance above Rs 10,000 incurs a Rs 1,000 late fee.",
]


def calculate_late_fee(outstanding_balance, payment_missed):
    if not payment_missed:
        return 0
    if outstanding_balance <= 100:
        return 0
    if outstanding_balance <= 500:
        return 100
    if outstanding_balance <= 5000:
        return 500
    if outstanding_balance <= 10000:
        return 750
    return 1000


def validate_reference_contract(reference):
    if not isinstance(reference, dict):
        raise ValueError("Reference contract must be an object")
    function_name = reference.get("function_name")
    if not isinstance(function_name, str) or not function_name.isidentifier():
        raise ValueError("Reference contract has an invalid function_name")
    arguments = reference.get("arguments")
    if not isinstance(arguments, list) or not arguments or any(
        not isinstance(arg, str) or not arg.isidentifier() for arg in arguments
    ):
        raise ValueError("Reference contract must list valid argument names")
    facts = reference.get("facts")
    if not isinstance(facts, list) or not facts or any(
        not isinstance(fact, str) or not fact.strip() for fact in facts
    ):
        raise ValueError("Reference contract must contain non-empty facts")
    tests = reference.get("tests")
    if not isinstance(tests, list) or not tests:
        raise ValueError("Reference contract must contain non-empty tests")
    seen = set()
    for case in tests:
        if not isinstance(case, dict) or set(case) not in ({"args", "expected"}, {"args", "expected_error"}):
            raise ValueError("Reference test case must contain args and exactly one expectation")
        if "expected_error" in case and (
            not isinstance(case["expected_error"], str) or not case["expected_error"].isidentifier()
        ):
            raise ValueError("Reference test expected_error must be an exception name")
        args = case["args"]
        if not isinstance(args, list) or len(args) != len(arguments):
            raise ValueError("Reference test args must match argument count")
        key = json.dumps(args, sort_keys=True, allow_nan=False)
        if key in seen:
            raise ValueError("Reference contract contains duplicate test arguments")
        seen.add(key)
    return reference


def load_late_fee_reference(root=None):
    base = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    reference = json.loads((base / "examples/late_fee_reference.json").read_text(encoding="utf-8"))
    source = (base / "rules/late_fee_calculator.md").read_bytes()
    if hashlib.sha256(source).hexdigest() != reference.get("source_sha256"):
        raise ValueError("Late-fee source changed; review the reference cases and source fingerprint first")
    if (
        reference.get("source") != "rules/late_fee_calculator.md"
        or reference.get("function_name") != "calculate_late_fee"
        or reference.get("arguments") != ["outstanding_balance_at_statement_date", "payment_missed"]
    ):
        raise ValueError("Invalid late-fee reference function contract")
    tests = reference.get("tests")
    if not isinstance(tests, list) or not tests:
        raise ValueError("Invalid late-fee reference cases")
    for case in tests:
        if (
            not isinstance(case, dict)
            or set(case) != {"args", "expected"}
            or not isinstance(case["args"], list)
            or len(case["args"]) != 2
            or type(case["args"][0]) not in (int, float)
            or not math.isfinite(case["args"][0])
            or type(case["args"][1]) is not bool
            or type(case["expected"]) is not int
        ):
            raise ValueError("Invalid late-fee reference cases")
        expected = calculate_late_fee(case["args"][0], case["args"][1])
        if case["expected"] != expected:
            raise ValueError("Late-fee reference case %r does not match deterministic rule (%r)" % (case["args"], expected))
    contract = dict(
        reference, facts=list(LATE_FEE_FACTS), require_int_return=True,
        task_requirements=["If payment_missed is false, return 0."],
    )
    return validate_reference_contract(contract), source


def calculate_quarterly_interest(account, year, quarter):
    if type(year) is not int or not 1 <= year <= 9998 or type(quarter) is not int or quarter not in (1, 2, 3, 4):
        raise ValueError("Invalid year or quarter")
    if not isinstance(account, dict) or set(account) != {"opened", "closed", "balances"} or not isinstance(account["balances"], dict):
        raise ValueError("Invalid account")

    def parse_date(value):
        if not isinstance(value, str):
            raise ValueError("Invalid date")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Invalid date") from exc
        if parsed.isoformat() != value:
            raise ValueError("Invalid date")
        return parsed

    opened = parse_date(account["opened"])
    closed = parse_date(account["closed"]) if account["closed"] is not None else None
    if closed is not None and closed < opened:
        raise ValueError("Closing date precedes opening date")
    start = date(year, 1 + 3 * (quarter - 1), 1)
    end = (date(year + 1, 1, 1) if quarter == 4 else date(year, 1 + 3 * quarter, 1)) - timedelta(days=1)
    day = max(start, opened)
    last = min(end, closed) if closed is not None else end
    total = 0
    while day <= last:
        balance = account["balances"].get(day.isoformat())
        if type(balance) is not int or balance < 0:
            raise ValueError("Missing or invalid required balance for %s" % day.isoformat())
        basis_points = 250 if balance <= 10000 else 300 if balance <= 50000 else 350
        total += balance * basis_points // 36500
        day += timedelta(days=1)
    if closed is not None and closed < end:
        return 0
    return total if total >= 100 else 0


def load_deposit_reference(root=None):
    base = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    source = (base / "rules/deposit_interest.md").read_bytes()
    if hashlib.sha256(source).hexdigest() != DEPOSIT_SOURCE_SHA256:
        raise ValueError("Deposit-interest source changed; review its reference cases and source fingerprint first")

    def account(balance, opened="2026-03-30", closed=None, dates=("2026-03-30", "2026-03-31")):
        return {"opened": opened, "closed": closed, "balances": {day: balance for day in dates}}

    cases = [
        {"args": [account(10000), 2026, 1], "expected": 136},
        {"args": [account(10001), 2026, 1], "expected": 164},
        {"args": [account(50000), 2026, 1], "expected": 820},
        {"args": [account(50001), 2026, 1], "expected": 958},
        {"args": [account(5000), 2026, 1], "expected": 0},
        {"args": [account(15000, opened="2026-03-31", dates=("2026-03-31",)), 2026, 1], "expected": 123},
        {"args": [account(15000, closed="2026-03-31"), 2026, 1], "expected": 246},
        {"args": [account(15000, closed="2026-03-30", dates=("2026-03-30",)), 2026, 1], "expected": 0},
        {"args": [account(15000, dates=("2026-03-30",)), 2026, 1], "expected_error": "ValueError"},
        {"args": [account(-1), 2026, 1], "expected_error": "ValueError"},
        {"args": [{"opened": "2026-03-31", "closed": None,
                   "balances": {"2026-03-31": 15000, "2024-02-30": -1, "bad-date": None}}, 2026, 1],
         "expected": 123},
    ]
    for case in cases:
        try:
            actual = calculate_quarterly_interest(*case["args"])
        except ValueError:
            if case.get("expected_error") != "ValueError":
                raise
        else:
            if "expected_error" in case or actual != case["expected"]:
                raise ValueError("Deposit reference case does not match the calculator")
    contract = {
        "source_sha256": DEPOSIT_SOURCE_SHA256,
        "function_name": "calculate_quarterly_interest",
        "arguments": ["account", "year", "quarter"],
        "facts": DEPOSIT_FACTS,
        "tests": cases,
        "require_int_return": True,
        "task_subject": "the quarterly deposit-interest rules and every tier boundary",
        "output_description": "an integer number of paise",
        "task_requirements": [
            "Describe the account keys opened, closed, and balances; dates use YYYY-MM-DD and balances are integer rupees.",
            "Explain the opening and closing dates are included, and missing required balances raise ValueError.",
            "Ignore all balance entries whose keys are not exact required active dates, including malformed keys and their values.",
            "Explain the 365-day denominator, daily flooring to paise, 100-paise minimum and the quarter-end closure rule.",
        ],
    }
    return validate_reference_contract(contract), source


def match_reference(rule_text, root=None):
    digest = hashlib.sha256(rule_text.encode("utf-8")).hexdigest()
    if digest == DEPOSIT_SOURCE_SHA256:
        return load_deposit_reference(root=root)[0]
    contract, _ = load_late_fee_reference(root=root)
    if contract.get("source_sha256") == digest:
        return contract
    return None
