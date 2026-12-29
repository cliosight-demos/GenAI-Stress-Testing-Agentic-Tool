"""Run one claimed committee review in the GenAI Python environment."""

import argparse
import importlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from cliosight_app.ai import role_review_queue


def run(database, account_database, identifier, claim):
    committee = importlib.import_module("integrations.genai-stress-testing.cliosight.role_committee")
    connection = sqlite3.connect(database, timeout=30)
    connection.row_factory = sqlite3.Row
    accounts = None
    try:
        accounts = sqlite3.connect(Path(account_database).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        accounts.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM role_evidence_reviews WHERE id=? AND claim=? AND status='reviewing'",
            (identifier, claim),
        ).fetchone()
        if row is None:
            return False
        evidence = json.loads(row["evidence_json"])
        if committee.fingerprint(evidence) != row["evidence_fingerprint"]:
            raise ValueError("The submitted evidence changed after confirmation")

        def still_pending():
            if not role_review_queue.still_claimed(connection, identifier, claim):
                return False
            owner = accounts.execute("SELECT id, username, password_hash FROM users WHERE id=?",
                                     (row["owner_id"],)).fetchone()
            if owner is None or role_review_queue.owner_binding(owner) != row["owner_binding"]:
                return False
            if row["scope"] == "cliosight":
                return accounts.execute("SELECT MIN(id) FROM users").fetchone()[0] == row["owner_id"]
            return True

        def record_progress(reviews):
            return role_review_queue.record_progress(connection, identifier, claim, reviews)

        try:
            result = committee.review(
                evidence, pending_since=datetime.fromisoformat(row["submitted_at"]),
                owner_review_status="pending", synthetic_confirmed=True, cloud_consent=True,
                still_pending=still_pending, record_progress=record_progress,
            )
        except committee.ReviewCancelled:
            role_review_queue.fail(connection, identifier, claim, "Committee review was cancelled.")
            return False
        if not still_pending():
            role_review_queue.fail(connection, identifier, claim, "Committee review was cancelled.")
            return False
        if not role_review_queue.finish(connection, identifier, claim, result):
            if still_pending():
                raise ValueError("The committee result does not match the submitted evidence")
            return False
        return True
    finally:
        if accounts is not None:
            accounts.close()
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--account-database", required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--claim", required=True)
    args = parser.parse_args()
    run(args.database, args.account_database, args.id, args.claim)


if __name__ == "__main__":
    main()
