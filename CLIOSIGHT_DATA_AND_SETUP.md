# Cliosight data and setup

[Back to the guide index](CLIOSIGHT_GUIDE.md).

## Read-only agent

The Cliosight agent's default model choices are recorded in
[`agent_models.json`](cliosight_app/ai/agent_models.json): Qwen3.6 27B as primary and Phi-4 as
reviewer. The server administrator can override these and the automation/summary
model through the [model settings API](docs/api-guide.md#server-wide-ai-model-settings).
The local agent uses the configured primary model to select one
read-only tool by default, or up to three in an explicitly enabled batch, then
has the reviewer check every response. It can list datasets and reports or read a limited
preview by an explicitly supplied ID:

```python
result = client.ask_agent("List my reports.")
print(result["answer"])
# Optional: client.ask_agent("Compare report 7 and dataset 8.", max_tools=2)
```

Answers still require human review; a model reviewer cannot guarantee
correctness or safety. A flagged answer is withheld, and an unavailable reviewer
causes the request to fail. A table preview is not a full-table analysis.

Model calls can take several minutes. Account-scoped, metadata-only query events
provide limited history; cooperative cancellation takes effect at checkpoints,
not during an in-flight model call. A reviewer-approved answer can be explicitly
proposed and approved as a new report; the agent cannot approve it or choose
other writes. See the [API guide](docs/api-guide.md) for retention, expiry and
workflow effects. Existing summary and workflow model settings are separate and
unchanged. Batch selection happens before any data is read; it is not adaptive
multi-step planning.

## GenAI result reporting (A2A receiver)

The local A2A reporting receiver accepts validated aggregate metrics and
detailed test records with rules and cases. Each accepted run is saved to a
daily SQLite dataset and, for complete-run reports, an individual report. The
day is the local date of the latest record's timestamp; older grouped v1/v2
reports use their UTC end date. A2A task history is stored separately.

The receiver is off unless all four settings are present when the app starts:
`CLIOSIGHT_A2A_REPORTING_DATABASE`, `CLIOSIGHT_A2A_REPORT_TOKEN`,
`CLIOSIGHT_A2A_REPORT_OWNER_ID` and `CLIOSIGHT_A2A_PUBLIC_BASE_URL`. See
[receiver setup and limitations](docs/A2A_REPORTING_RECEIVER.md). Detailed records
contain prompts and responses and may trigger configured dataset workflows.
No old runs are automatically backfilled. The receiver does not run tests,
call models or send email. Its A2A TCK conformance tests have not been run.

## Partial data integrity check

The workspace provides configurable, read-only integrity checks. Select SQLite
structure, foreign keys, selected cross-account references, existence of owned
SQLite dataset tables, and/or stored notebook format. In Automation, choose
**Configure integrity checks**, review and save the workflow, then run it
manually or schedule it using the existing worker. A run fails when selected
checks report issues. No schedule is created by default. These checks do not
repair or back up data. Optional checks read owned MySQL datasets and validate
their CSV format, and validate configured A2A reporting history for its owner.

Notebook working copies, workflow-runner files and backup archives are not checked. These
checks use separate snapshots and do not prove authenticity or completeness.
A clean result applies only to the listed checks, not all account data or
notebook code safety.

## Database data export

Below the integrity checks, each database type with saved datasets offers a
download of the current account's live dataset tables as CSV files in a ZIP,
with a manifest mapping filenames to dataset names. Exports are limited to
1,000 datasets and 50 MiB of data per download. They are unencrypted and may
contain spreadsheet formulas; store and open them carefully.

This is a manual data export, not a full backup or automated restore: report
snapshots, drafts, database schema details, notebooks and workflow state are
not included, and CSV does not distinguish SQL NULL from an empty value.
MySQL datasets are read independently, so their contents do not
share a coordinated point-in-time snapshot.

The authenticated API and `backup_account_database` workflow job create a
separate verified account-database archive; they do not relabel this CSV export.
In Automation, choose **Configure database backup** to review and save a workflow,
then run it or add a schedule. No backup schedule is enabled automatically.

The archive can be preflighted and restored to a fresh, initialized SQLite
target, but MySQL datasets are recreated as SQLite data. Jupyter working files,
separate WorkflowRunner state, A2A reporting history, and MySQL schema or
credentials are explicitly outside its scope, not assumed absent. This is not
a coordinated or full instance backup. See [account backups](docs/account-backups.md)
for coverage, API/SDK methods, and restore limitations.

## GitHub and single-VM installation

See [the deployment guide](deploy/README.md) before staging notebooks or
installing the locked Ubuntu 24.04 demo. Git filter configuration is local
to each checkout. Never publish the local instance or notebook outputs.

## Local setup

Python 3.9 was used to test this prototype:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000, create an account, and upload a UTF-8 CSV with a
header row (up to 5 MB). App data and the session signing key are stored in the
local `instance/` directory. Set `CLIOSIGHT_INSTANCE` to use another directory.
Keep this directory private: it contains uploaded data and the signing key.
Local browser visits to `http://localhost:5000` redirect to `127.0.0.1:5000`
so the reporting and GenAI apps use the same sign-in session.

## App security controls

The local app has request, sign-in and data-transfer limits, security response
headers, and optional public-link expiry. Set `CLIOSIGHT_HOSTED=1` when it runs
through the VM's reverse proxy. That safe hosted mode closes public
registration, enables secure cookies, expects one trusted proxy, and expires
new public links after 30 days.

| Environment variable | Local default | Hosted default / hard range |
| --- | ---: | ---: |
| `CLIOSIGHT_ALLOW_REGISTRATION` | `1` | `0`; use `1` only to open registration deliberately |
| `CLIOSIGHT_SESSION_HOURS` | 12 | 12; range 1-168 |
| `CLIOSIGHT_PUBLIC_LINK_DAYS` | 0 (no expiry) | 30; range 0-365 |
| `CLIOSIGHT_LIMIT_ACCOUNT_REQUESTS_PER_MINUTE` | 300 | 300; range 1-6,000 |
| `CLIOSIGHT_LIMIT_ADDRESS_REQUESTS_PER_MINUTE` | 120 | 120; range 1-6,000 |
| `CLIOSIGHT_LIMIT_ACCOUNT_MB_PER_HOUR` | 500 MB | 500 MB; range 1-10,240 |
| `CLIOSIGHT_LIMIT_ADDRESS_MB_PER_HOUR` | 100 MB | 100 MB; range 1-10,240 |
| `CLIOSIGHT_LIMIT_FAILED_LOGINS` | 5 per 15 minutes for one address/name pair | 5; range 1-20 |

Requests that hit a cap receive `429` and `Retry-After`. Counts are stored in
`instance/limits.sqlite3`, so they remain shared between web processes. The
automation worker's in-process app calls are trusted and do not consume browser
limits. AI draft generation and webhooks have their own lower per-minute caps.

Hosted mode alone is not a production deployment. The Linux bootstrap includes
account creation and user services but not a public reverse proxy or TLS.

## CSVs and SQL

Choose SQLite or MySQL when uploading a CSV. Each dataset is stored in the
selected database; existing datasets remain in SQLite. MySQL datasets use a
separate schema and restricted account per dataset. SQLite also retains a copy
of uploaded content for local metadata and recovery, so MySQL is not the only
place where its data is stored.

The workspace lists uploads and saved SQL snapshots together under **Reports**.
Uploads display `SELECT * FROM data`; snapshot rows display their saved query.
Each row has separate view, share, download and delete actions. View and share
open in a new tab. A snapshot displays its source database, which can differ
from the SQLite database where the snapshot itself is stored; legacy snapshots
with no known source show `Unknown`. Deleting an upload removes its source data
but does not delete snapshots made from it.

Dataset, report and SQL-result tables scroll horizontally and vertically as
needed. Expand long cells to see the full value, or use the copy icon to copy
it. Beside the SQL editor, the JSON formatter can paste clipboard text and
format valid JSON locally in the browser. Formatting does not change the SQL,
table data or downloaded files. Clipboard access depends on browser permissions;
keyboard paste remains available.

Open a dataset and query the `data` table using the selected database's syntax.
The editor supports single SELECT, INSERT, UPDATE, and DELETE statements.
Columns are text; use `CAST(column AS REAL)` for SQLite or
`CAST(column AS DECIMAL(20,2))` for MySQL numeric comparisons. SQL errors are
shown in the page. Edits remain in a working copy until **Save changes** or
**Discard changes** is selected. Downloads and public views use the saved
version. SQL on report snapshots and public links still uses SQLite syntax,
even when the source dataset is stored in MySQL.

To create a report, open a dataset, enter a read-only SQL query and a report
name, then select **Create report from SQL**. The report stores a snapshot of
the results and the SQL used to create it. Each report keeps its own SQL. Running
SQL on a report re-executes it against that report's source dataset and replaces
the snapshot. Comparisons with numeric literals, such as `unit_price > 300`, use
numeric values even though stored values are text.

Reports created through the
Python client or API from a DataFrame have no SQL, because the filtering happened
in pandas. Their source dataset is the DataFrame itself, so their saved SQL is
`SELECT * FROM data`. To save a real filter query, create the report from SQL on a
dataset in the web app. The report
appears under Reports with its own private link,
download, read-only SQL editor, and public sharing options.

Save or discard
dataset edits first. Snapshots do not change when the original dataset changes
or is deleted. Report results are limited to 100,000 rows and 5 MB; exceeding
either limit is reported as an error rather than saving a truncated report.

Column names must be unique and non-empty; use SQL aliases if needed. SQL NULL
values are saved as empty CSV fields.

## Data preparation

The dataset page shows exact duplicate row counts and blank or whitespace-only
cell counts per column. **Prepare data** creates a separate dataset in the same
database, leaving the source unchanged. Save or discard any working copy first.

Optional operations run in order: trim cells, fill blank cells with a chosen
value, remove exact duplicate rows, and randomly duplicate existing rows with a
specified seed. Row duplication is resampling, not new synthetic data. For ML,
split the data first and resample training data only to avoid data leakage.

Output is limited to 100,000 rows and 5 MB. No PyTorch or TensorFlow is used.

The local API also supports `POST /api/datasets/<id>/prepare` with an
authenticated session and CSRF token. Its JSON body contains `name` and
`options` (`trim`, `deduplicate`, `fill_missing`, `duplicate_rows`, and
`seed`). The response includes the new dataset ID, URL and before/after
quality counts. For example:

```python
result = client.prepare_dataset(1, "Cleaned training data", {
    "trim": True, "deduplicate": True, "fill_missing": "unknown",
    "duplicate_rows": 10, "seed": 42,
})
print(result["url"], result["summary"])
```

These are basic tabular operations, not a complete validation or augmentation
suite. The optional local workflow below adds a small classifier-training demo;
image processing and production automation remain future work.

### Preparing data for ML

The dataset page also offers **Prepare data for machine learning**. It creates
separate training, validation and test datasets without changing the source:

1. Shuffle and split using configurable percentages and seed (default 70/15/15).
2. Optionally fill missing numeric values using the training mean or median,
   then standardize using training population deviation or use min-max scaling.
3. Optionally one-hot encode selected categorical columns using training
   categories. Validation/test values absent from training use an `__unknown`
   indicator; category-to-column mappings are shown in the results.
4. Optionally oversample minority classes to the largest class, **only in the
   training split**. Choose a target column and do not select it as a feature.

The split is random, not stratified, group-aware or time-aware. Review
duplicates and related records before splitting; random splitting can leak
information between partitions. Each partition must contain at least one row,
and balancing fails if any source class is missing from training. Scaling a
constant training column is rejected. Numeric calculations use floating-point
precision.

Each output is limited to 100,000 rows and 5 MB; processing is
limited to 2,000,000 cells. The results page displays learned parameters and
category mappings, but reusable preprocessing models are not yet saved.

The equivalent local endpoint is `POST /api/datasets/<id>/ml-prepare`; its
response includes three dataset IDs and the learned parameters. Example:

```python
result = client.prepare_ml_datasets(1, "Sales ML", {
    "train_percent": 70, "validation_percent": 15, "seed": 42,
    "numeric_columns": ["amount"], "imputation": "median", "scaling": "standard",
    "categorical_columns": ["region"], "target_column": "outcome", "balance": True,
})
training = client.read_dataset(result["datasets"]["train"]["id"])
```

Owners can generate and revoke a public link for a dataset or report. Anyone
with the link can view and download its saved data; optionally, the owner can
allow read-only SQL.

Public queries run against a temporary in-memory SQLite database containing only that
CSV, with restricted SQL operations, a two-second execution limit, and at most
500 returned rows. The prototype is intended for local, trusted testing, not as
a hardened public SQL service. Since the server listens on localhost, these
links are accessible only on this computer by default.

Previously saved external report links remain available. The real Cliosight
API, JSON structure, data, and permissions are not integrated yet. Prototype
reports do not create or delete reports in Cliosight.

### Keep a copy of a public report

In the account workspace, use **Reports > Add a report**, enter a name and a full
public report URL from this server, then select **Save report copy**. This creates
a private snapshot and a separate SQLite source dataset owned by your account,
containing all saved report rows (not just the browser preview).

You can download,
query or share your copy independently. Changes to the original, revoking its
link or deleting it do not affect your copy. Original SQL, source dataset access
and public-sharing permissions are not copied; your copy starts with
`SELECT * FROM data` against its own source dataset.

The original link must still be public when copied. External URLs, private report
URLs and URLs with query strings or fragments are rejected. No external URL is
fetched. Copies must fit the 100,000-row and 5 MB CSV limits. This is a
browser-only operation, not a new JSON API endpoint.
