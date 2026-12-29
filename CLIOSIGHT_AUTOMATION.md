# Cliosight automation

[Back to the guide index](CLIOSIGHT_GUIDE.md).

## Local automation and finance AI/ML demo

The primary example is a **synthetic B2B invoice-collections workflow**. It is
a local, synchronous demonstration built over the existing Cliosight client; it
uses the local workflow runner and does not replace the main application's
JSON contracts. The web app also provides an account-scoped automation config
catalog and local-model draft generator. Install the optional dependencies:

```sh
python -m pip install -r requirements-automation.txt
```

Start the app as usual. Also start your installed Ollama in a separate terminal:

```sh
OLLAMA_HOST=127.0.0.1:11434 "$HOME/.local/bin/ollama" serve
```

If Ollama is already running on that address, do not start a second copy. Use
`ollama serve` instead if that executable is on your PATH. The example requires
the already-installed `nemotron-3-nano:4b` model. It never downloads models or
calls cloud providers.

Open [finance_collections_demo.ipynb](notebooks/finance_collections_demo.ipynb) in Jupyter
with the project's `.venv` kernel (install `requirements-jupyter.txt` if needed).
After an explicit confirmation, it creates four synthetic CSV datasets, then:

1. Checks data quality and cleans whitespace/exact duplicate invoice rows.
2. Splits labeled history into 70/15/15 training, validation and test partitions.
3. Learns median imputation, standard scaling and one-hot categories from
   training; oversamples only the training partition.
4. Trains a baseline late-payment classifier, evaluates validation/test metrics
   against a most-frequent-class baseline, and scores unlabeled open invoices.
5. Calculates days-past-due buckets, transparent priority scores and an
   illustrative expected-cash estimate.
6. Replaces the dedicated collections-worklist dataset first with cleaned rows,
   then with scored rows; replaces a separate grouped cash-forecast dataset.
7. Sends only forecast aggregates (not invoice rows or customer names) to the
   installed local Ollama model and saves its narrative as a private report.
8. Persists step states/artifacts locally and demonstrates replay with the same
   request key without repeating writes.

The source datasets are left unchanged. The notebook creates four datasets and
one report each run; delete the synthetic records in the web app when finished.
The risk scores and cash estimates are illustrative, not calibrated financial
forecasts, accounting records or credit decisions. The generated synthetic
labels are intentionally learnable and cannot establish real-world model quality.

To run the same sample from a terminal:

```sh
python finance_collections_demo.py --username YOUR_USERNAME
```

The password is prompted privately. Type `CREATE` when asked to add the four
datasets. `--url` selects a different local app and `--as-of-date` controls the
invoice-aging reference date. For Python use with an authenticated client:

```python
from datetime import date
from finance_collections_demo import create_demo_datasets, run_demo

ids = create_demo_datasets(client, date.today().isoformat(), "Finance Demo")
run = run_demo(client, ids, date.today().isoformat(), request_key="finance-001")
print(run["id"], run["status"], run["outputs"])
```

### Workflow, persistence and limitations

[The finance JSON](examples/finance_collections_workflow.json) separates a manual
`trigger_definition`, reusable `job_definitions` and a DAG `workflow_definition`.
[The schema](cliosight_app/automation/automation_schema.json) validates structure; Python validates each
operation's parameters and graph references before execution. Bind workflow
inputs with `{"input": "history_dataset_id"}` and upstream outputs with
`{"step": "clean", "output": "table"}`; output references must name a dependency
or ancestor. Operations are allowlisted, not arbitrary scripts.

An `import_external_api` operation can import a controlled HTTPS JSON endpoint
into a workflow table. Configure exact public hosts with
`CLIOSIGHT_EXTERNAL_API_HOSTS`, and provide optional bearer credentials through
an environment variable named by `auth_env`. Tokens never belong in workflow
JSON. Redirects, private addresses, arbitrary ports, oversized responses, and
automatic retries are rejected. See the
[external API example](examples/import_api_workflow.json) and
[API guide](docs/api-guide.md#external-json-api-import).

The app can save and validate an update-trigger config using the tutorial's
`trigger_definition`, `trigger_condition_query` and `trigger_action_query`
fields. Trigger SQL is stored only; the demo does not execute it. The workflow
JSON itself keeps a manual `trigger_definition` and allowlisted jobs; schedules
and events are attached separately as
[workflow triggers](CLIOSIGHT_WORKFLOWS.md#running-workflows-run-now-schedules-events-webhooks-and-email).
A data pipeline is
represented by this same workflow with data-processing jobs; no second engine
is introduced. Logical branches run sequentially in dependency order.

Run definitions, inputs, outputs, timestamps, attempt counts, errors and statuses
are persisted in an account/server-namespaced SQLite ledger under
`instance/automation/`. Each run has private CSV, JSON and joblib artifacts,
including checksums, fitted preprocessing metadata and split data. Keep these
files private; they contain invoice data. Namespacing is not an OS security
boundary. Only load joblib artifacts you trust: loading them can execute code.
The generic sales workflow remains available as a lower-level example in
`examples/local_ai_ml_workflow.json` and `notebooks/automation_demo.ipynb`.

A request key is scoped to the account/server's local ledger. Reusing it with
the same definition and inputs returns the successful original run without
repeating dataset writes. Changed inputs/definitions with the same key are
rejected.

Only explicitly configured safe reads may be retried; report creation
and dataset replacement cannot be automatically retried. Paused runs can
resume; failed or interrupted runs are not automatically replayed.

Inspect the stored error and Cliosight datasets before choosing a new key.

This is **not an atomic transaction across Cliosight and the local ledger**: a
crash or timeout after the server commits a replacement but before the local
success record leaves an uncertain stage. Earlier completed writes are not
rolled back. Replacements overwrite rows (they do not append), but a new key
can create new datasets/report when rerunning the setup.

### Account automation configs and drafts

The **Automation** page and `/api/automation/configs` provide account-scoped
create, list, read, update and delete operations for trigger, job and workflow
JSON. `CliosightClient` exposes matching methods. The natural-language draft
endpoint uses the server-configured local Ollama model (by default
`CLIOSIGHT_OLLAMA_MODEL`, or `nemotron-3-nano:4b`); it never downloads a
model or sends the prompt to a cloud service.

#### Review before saving

A draft is not stored or run until the user reviews and saves it.
Job drafts include all supported parameters
for the selected operation with blank placeholders; required values must be
completed, and unused optional placeholders must be replaced or removed before
saving. `max_attempts` stays at 1, and workflow data inputs are bound separately.
Saved trigger SQL is not executed.

#### Existing Easy scores and day summaries

- **Configure Easy model scores:** runs previously saved, reviewed cases.
  It does not generate cases or send A2A reports.
- **Configure GenAI day summary:** reads one detailed dataset and saves a
  separate summary. Supply `{"dataset_id": 123}` under workflow inputs.

The summary defaults to yesterday in `Asia/Kolkata`. Change its job's `day`
for another closed date. Check late arrivals and other datasets before relying
on it; it cannot establish completeness and never deletes anything.
