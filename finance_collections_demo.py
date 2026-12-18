"""Create and run an end-to-end synthetic invoice-collections workflow."""

import argparse
import json
import uuid
from datetime import date, datetime
from getpass import getpass
from pathlib import Path
from typing import Optional

import pandas as pd

from automation import ROOT, WorkflowFailed, WorkflowRunner
from cliosight_client import CliosightClient
from finance_demo_data import generate_finance_data


def create_demo_datasets(client: CliosightClient, as_of_date: str, label: str) -> dict:
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
        raise ValueError("Demo label must be nonblank and at most 120 characters.")
    frames = generate_finance_data(as_of_date)
    return {
        key: client.create_dataset(f"{label.strip()} - {name}", frame)
        for key, name, frame in (
            ("history_dataset_id", "invoice history", frames["history"]),
            ("open_dataset_id", "open invoices", frames["open_invoices"]),
            ("worklist_dataset_id", "collections worklist", frames["worklist"]),
            ("forecast_dataset_id", "cash forecast", frames["forecast"]),
        )
    }


def run_demo(client: CliosightClient, dataset_ids: dict, as_of_date: str,
             request_key: str, state_dir: Optional[Path] = None) -> dict:
    workflow = json.loads((ROOT / "examples" / "finance_collections_workflow.json").read_text())
    inputs = {**dataset_ids, "as_of_date": as_of_date}
    return WorkflowRunner(client, state_dir).run(workflow, inputs, request_key)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5000")
    parser.add_argument("--username", required=True)
    parser.add_argument("--as-of-date", default=date.today().isoformat())
    parser.add_argument("--label", default="Finance Demo " + datetime.now().strftime("%Y%m%d-%H%M%S"))
    args = parser.parse_args()
    date.fromisoformat(args.as_of_date)
    client = CliosightClient(args.url)
    client.login(args.username, getpass("Cliosight password: "))
    print("This will add four synthetic CSV datasets to your Cliosight account.")
    print("The workflow only replaces its newly created worklist and forecast datasets.")
    if input("Type CREATE to continue: ").strip() != "CREATE":
        raise SystemExit("Cancelled; no datasets created.")

    dataset_ids = create_demo_datasets(client, args.as_of_date, args.label)
    print("Created finance demo datasets:", dataset_ids)
    request_key = "finance-" + uuid.uuid4().hex
    try:
        run = run_demo(client, dataset_ids, args.as_of_date, request_key)
    except WorkflowFailed as exc:
        runner = WorkflowRunner(client)
        failed = runner.get_run(exc.run_id)
        print("Workflow failed:", failed["error"])
        print(pd.DataFrame(failed["steps"])[["code", "status", "attempts", "error"]].to_string(index=False))
        raise SystemExit(1) from exc

    print(f"Workflow {run['id']} completed.")
    print(pd.DataFrame(run["steps"])[["code", "status", "attempts"]].to_string(index=False))
    print("Open the updated collections worklist and cash forecast datasets in Cliosight.")
    print("AI insights report:", run["outputs"]["ai_report"]["url"])
    print("Run key:", request_key)
    print("Model and run artifacts:", run["artifact_directory"])


if __name__ == "__main__":
    main()
