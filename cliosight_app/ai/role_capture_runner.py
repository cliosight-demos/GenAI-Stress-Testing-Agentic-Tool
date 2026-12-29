"""Run one claimed local supporting-role evaluation."""

import argparse
import json
import sqlite3
from pathlib import Path

from cliosight_app.ai import role_capture, role_review_queue


def run(database, account_database, identifier, claim):
    queue = role_review_queue.connect(database)
    accounts = None
    try:
        accounts = sqlite3.connect(Path(account_database).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        accounts.row_factory = sqlite3.Row
        row = queue.execute(
            "SELECT * FROM role_evaluation_captures WHERE id=? AND claim=? AND status='running'",
            (identifier, claim),
        ).fetchone()
        if row is None:
            return False
        payload = json.loads(row["request_json"])
        if (row["scope"], payload["task"]["kind"]) not in (
                ("cliosight", "row_summary"), ("genai", "verifier")):
            raise ValueError("Evaluation task does not match the owner's scope")

        def authorized():
            active = queue.execute(
                "SELECT 1 FROM role_evaluation_captures WHERE id=? AND claim=? AND status='running'",
                (identifier, claim),
            ).fetchone()
            if active is None:
                return False
            owner = accounts.execute("SELECT id, username, password_hash FROM users WHERE id=?",
                                     (row["owner_id"],)).fetchone()
            if owner is None or role_review_queue.owner_binding(owner) != row["owner_binding"]:
                return False
            return row["scope"] != "cliosight" or (
                accounts.execute("SELECT MIN(id) FROM users").fetchone()[0] == row["owner_id"])

        try:
            evidence = role_capture.capture(payload, still_authorized=authorized)
        except role_capture.CaptureCancelled:
            role_review_queue.fail_capture(queue, identifier, claim, "Evaluation was cancelled.")
            return False
        if not authorized():
            role_review_queue.fail_capture(queue, identifier, claim, "Evaluation was cancelled.")
            return False
        fingerprint = role_capture._genai("role_routing").fingerprint(evidence)
        return role_review_queue.finish_capture(queue, identifier, claim, evidence, fingerprint) is not None
    finally:
        if accounts is not None:
            accounts.close()
        queue.close()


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
