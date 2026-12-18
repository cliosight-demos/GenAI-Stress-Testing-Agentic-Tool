"""Deterministic synthetic B2B receivables data for the local workflow demo."""

import math
import random
from datetime import date, timedelta
from typing import Dict

import pandas as pd


FEATURE_COLUMNS = [
    "invoice_amount", "prior_late_payments_12m", "account_age_months",
    "customer_segment", "payment_terms", "region",
]
HISTORY_COLUMNS = ["invoice_id"] + FEATURE_COLUMNS + ["late_payment"]
OPEN_COLUMNS = [
    "invoice_id", "customer_name", "invoice_amount", "open_balance", "due_date",
    "prior_late_payments_12m", "account_age_months", "customer_segment",
    "payment_terms", "region",
]
WORKLIST_FIELDS = [
    "late_payment_probability", "days_past_due", "aging_bucket",
    "expected_cash_by_due_date", "priority_score", "collection_priority",
    "as_of_date", "priority_rank",
]
FORECAST_COLUMNS = [
    "due_month", "aging_bucket", "invoice_count", "open_balance",
    "expected_cash_by_due_date", "average_late_payment_probability",
]


def _features(rng: random.Random) -> dict:
    return {
        "invoice_amount": round(rng.uniform(250, 24000), 2),
        "prior_late_payments_12m": rng.choices([0, 1, 2, 3, 4], [35, 28, 19, 12, 6])[0],
        "account_age_months": rng.randint(2, 144),
        "customer_segment": rng.choice(["Small business", "Mid-market", "Enterprise"]),
        "payment_terms": rng.choice(["Net 15", "Net 30", "Net 60"]),
        "region": rng.choice(["North", "South", "East", "West"]),
    }


def _late_probability(features: dict) -> float:
    log_odds = (
        -1.65
        + 0.46 * features["prior_late_payments_12m"]
        + 0.42 * (features["payment_terms"] == "Net 60")
        + 0.24 * (features["customer_segment"] == "Small business")
        + 0.22 * (features["invoice_amount"] > 14000)
        - 0.003 * min(features["account_age_months"], 100)
    )
    return 1 / (1 + math.exp(-log_odds))


def generate_finance_data(as_of_date: str = "2026-12-13") -> Dict[str, pd.DataFrame]:
    reference = date.fromisoformat(as_of_date)
    rng = random.Random(2413)

    history = []
    for index in range(1, 361):
        features = _features(rng)
        late = "late" if rng.random() < _late_probability(features) else "on_time"
        row = {"invoice_id": f"H-{index:04d}", **features, "late_payment": late}
        if index % 37 == 0:
            row["invoice_amount"] = ""
        if index % 43 == 0:
            row["region"] = ""
        if index % 29 == 0:
            row["customer_segment"] = f" {row['customer_segment']} "
        history.append(row)
    history.append(dict(history[16]))

    open_invoices = []
    for index in range(1, 61):
        features = _features(rng)
        due_offset = rng.randint(-120, 35)
        balance_fraction = rng.uniform(0.2, 1.0)
        row = {
            "invoice_id": f"R-{index:04d}",
            "customer_name": f"Business customer {index:03d}",
            **features,
            "open_balance": round(features["invoice_amount"] * balance_fraction, 2),
            "due_date": (reference + timedelta(days=due_offset)).isoformat(),
        }
        if index % 23 == 0:
            row["invoice_amount"] = ""
        if index % 19 == 0:
            row["prior_late_payments_12m"] = ""
        if index % 17 == 0:
            row["region"] = ""
        if index % 13 == 0:
            row["customer_segment"] = f" {row['customer_segment']} "
        open_invoices.append(row)
    open_invoices.append(dict(open_invoices[8]))

    return {
        "history": pd.DataFrame(history, columns=HISTORY_COLUMNS),
        "open_invoices": pd.DataFrame(open_invoices, columns=OPEN_COLUMNS),
        "worklist": pd.DataFrame(columns=OPEN_COLUMNS + WORKLIST_FIELDS),
        "forecast": pd.DataFrame(columns=FORECAST_COLUMNS),
    }
