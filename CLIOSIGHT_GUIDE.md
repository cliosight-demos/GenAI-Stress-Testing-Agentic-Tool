# Cliosight detailed user guide

For the architectural overview, see the [main README](README.md).

Cliosight here is a **simpler customized implementation of Template #6,
[Data Engineering](https://cliosight.co.in/migration.html), of
[cliosight.co.in](https://cliosight.co.in/)**, extended with reporting for
GenAI stress-test runs. One of Cliosight's goals is to make capabilities and
limitations measurable and trustworthy through continuous, evidence-based
evaluation. This project demonstrates that Cliosight can be an instrument for
achieving that goal, bringing together multilingual stress testing, model
evaluation and reporting to support better-informed model choices. By keeping
each run's results, teams can see how models' performance changes over time.
It is a GHCI 2027 Hackathon project: a local prototype,
**not the production Cliosight platform**, and not ready for deployment on the
public internet.

**The GenAI testing project:**
[GenAI stress testing](integrations/genai-stress-testing/README.md) is the
companion tool that tests models and sends its results to Cliosight. It has its
own README. This README covers the Cliosight sample project only.

### Find what you need

- [Run Cliosight locally](#local-setup)
- [Start the manual GenAI pipeline](#manual-genai-pipeline)
- [Use Python and notebooks](#python-sdk)
- [Run tests](#tests)

## Solution overview and key features

This Cliosight template turns data into queryable, shareable reports and automates the steps
in between. GenAI test results arrive as ordinary datasets and reports, so the
same tools work on them.

- Upload CSV files into SQLite or MySQL datasets and query them with SQL.
- Save report snapshots and share them with revocable public links.
- Clean data and build training, validation and test splits.
- Define jobs and workflows as JSON and run them on demand, on a schedule or
  from events, webhooks and email.
- Use a Python client, a CLI and Jupyter notebooks.
- Use local AI models for a read-only agent, workflow drafts and summaries.
- Back up an account's database, export data and check its integrity.
- Receive GenAI stress-test results over A2A, one report per completed run.
- Open **Stress scoreboard** for a table and chart of received complete runs
  and marked demo aggregates. Both refresh every 15 seconds and link to their
  reports. Filtered counts distinguish received runs from historical demo
  groups; model colors and demo difficulty badges identify individual results,
  not matched-case comparisons. The table and chart share pages of up to 15
  results. Demo dates are relabeled; they are not the
  actual run dates. Scores are descriptive, coverage is unknown without the
  original test plan, and older aggregate-only A2A reports are excluded.
  Filter by model or source; difficulty and language filters apply only to the
  labeled demo groups and exclude received runs because those breakdowns are
  not available here.

### The two apps, connected by A2A

```mermaid
flowchart LR
    G["GenAI stress-testing tool"] -->|"A2A: completed results"| C["Cliosight: datasets and reports"]
    C -->|"Task status and report artifact"| G
```

The testing tool evaluates models. Cliosight stores and presents their results.
The reporting receiver uses fixed validation rules, not an AI planner.

The GenAI web workspace is shared, so only its configured Cliosight owner can
open it after signing in. Use the header buttons to move between GenAI stress
testing and Cliosight home. The links use `127.0.0.1`; other signed-in
accounts cannot access the GenAI UI or its HTTP API.

### Template #6 coverage

The website lists Data Engineering as a planned, advanced template: moving,
transforming and sharing data across databases and processing pipelines, using
Automation, SQL and Python. This is how far the prototype goes.

| Template #6 item | In this project | Not included |
|---|---|---|
| Storage integration | SQLite and MySQL datasets, CSV upload, allowlisted HTTPS JSON import | Cloud storage, PostgreSQL, MariaDB |
| Cliosight API in Python | `cliosight_client.py`, CLI and example notebooks against the local API | The production Cliosight API, a published package |
| Database backup | Verified account-database archive, CSV export, integrity checks | Full-instance or MySQL-native backup, production restore |
| TensorFlow and PyTorch | Not implemented; tabular ML uses scikit-learn | TensorFlow, PyTorch |
| Data pipeline setup | JSON jobs and workflows, a worker queue, triggers, results written back to datasets | Parallel steps within one workflow, SQL trigger dispatch |
| Project portability | CSV export, JSON workflow definitions, notebook download, single-VM install scripts | Whole-project export and import |
| Sharing with role-based access | Separate accounts, owner-scoped data, public read-only links | Role-based access control |

The GenAI result reporting is an addition to the template.

## Technology stack and system architecture

| Layer | Technology |
|---|---|
| Web app and API | Python, Flask, HTML, CSS and JavaScript |
| Storage | SQLite; optional local MySQL |
| Data and ML | pandas, sqlglot, scikit-learn |
| Automation | Background worker with a SQLite queue, JSON schema validation |
| Notebooks | Optional managed JupyterLab |
| AI models | Local Ollama |
| Agent integration | A2A 1.0.0 JSON-RPC receiver |

```mermaid
flowchart LR
    UI["Browser or Python SDK"] --> APP["Flask app"]
    GEN["GenAI testing tool"] -->|"A2A"| RX["Reporting receiver"]
    RX --> APP
    RX --> HIST[("Private A2A history")]
    APP --> DB[("SQLite or optional MySQL")]
    APP --> OL["Local Ollama"]
    Q["Workflow queue"] --> WK["Worker"]
    WK --> APP
    WK -->|"Isolated GenAI pipeline"| GEN
```

The testing tool sends results over A2A to the local receiver, which stores
the task and imports it as an owner-scoped dataset and report. See the
[receiver guide](docs/A2A_REPORTING_RECEIVER.md) for protocol and recovery details.

## GenAI models and components used

| Component | Default model | Safeguard |
|---|---|---|
| Read-only agent | `qwen3.6:27b` | `phi4` reviews every answer; flagged answers are withheld |
| Workflow drafts and AI summaries | `nemotron-3-nano:4b` | The user reviews before saving or relying on them |
| Tabular ML (not generative AI) | Logistic, ridge and k-means models | Separate test data for evaluation |
| A2A reporting receiver | No model | Fixed validation rules |

The server administrator can change the models. All of them run locally.
The separate GenAI pipeline also uses Copilot cloud models after explicit opt-in.

For the hackathon, the testing tool retains Copilot because it is already
integrated and provides access to multiple model providers through one account.
Its usage shares the account's Copilot credits with other Copilot activity.
OpenRouter is a possible future alternative with a broader catalog, not a
current integration. See the [provider and cost comparison](integrations/genai-stress-testing/README.md#cloud-provider-choice).

The automation worker also checks model catalogs in the background daily;
interrupted checks are retried. The server administrator can inspect the status with
`GET /api/ai/model-discovery`; see the [API guide](docs/api-guide.md#server-wide-ai-model-settings).
Discovery does not run, download or select models.

**Adaptive-routing scope:** Cliosight routes only local row-summary jobs; its
other use cases are not routed. GenAI routes only the local answer verifier for
web `run` and `fix` jobs; its other roles and use cases are not routed. GenAI
targets, Copilot models, baseline creation and workflow pipelines are excluded.
The apps have separate switches, and changes apply only to new work. See the
[API guide](docs/api-guide.md#supporting-role-evidence-review) for evidence,
review and switch limitations. No spending budget is enforced.

**Easy baseline review:** The separate baseline-creation pilot uses Gemini 4
Hydrogen as its sole AI answer-language reviewer. Uncertainty, identified
issues and inconsistent reviews are flagged for human attention, and every
answer requires human review before reporting. This does not change the
separate AI review of the generated case set or rewrite past runs. See the
[baseline workflow](integrations/genai-stress-testing/README.md#baseline-creation).

```mermaid
flowchart LR
    U["User"] --> AG["Read-only agent"]
    AG --> T["Read datasets and reports"]
    T --> RV["Reviewer checks answer"]
    U --> D["Workflow drafts and summaries"]
    D --> HR["User reviews"]
    RX["A2A receiver: no model"] --> RP["Datasets and reports"]
```

## Data sources and processing approach

Data comes from CSV uploads, saved public reports from the same server,
allowlisted HTTPS JSON APIs used in workflows, and GenAI test results sent over
A2A. The demos use synthetic sample data.

Datasets and reports are limited to 100,000 rows and 5 MB. Limits are reported
as errors rather than truncating data.

```mermaid
flowchart LR
    CSV["CSV uploads"] --> DS["Datasets"]
    API["Allowlisted JSON API"] --> WF["Workflow"]
    WF --> DS
    G["GenAI results"] --> V["A2A validation"]
    V --> DS
    DS --> SQL["SQL and data preparation"]
    SQL --> RP["Report snapshots"]
    RP --> SH["Download or share"]
```

## Security, privacy, and responsible AI considerations

- Passwords are hashed; write requests need a CSRF token.
- Requests, sign-ins and data transfer are rate limited.
- Data is scoped to its owner. Public links are read-only and revocable.
- The A2A receiver accepts loopback requests with a report-only token and keeps
  its history in a separate private database.
- Cliosight's own AI models run locally. The separate GenAI pipeline requires
  explicit consent for Copilot cloud calls. AI output still needs review.
- The notebook code checks are best-effort, **not a sandbox**.

## Scalability and potential real-world application

The same pattern of datasets, SQL, workflows and reports fits finance
operations such as invoice collections (included as a synthetic demo),
operational reporting and tracking AI model quality. Today it runs on one
machine. Production use would need the items below.

Production would require stronger isolation and access controls, distributed
workers, additional connectors and independent model evaluation.

```mermaid
flowchart LR
    NOW["Local prototype"] -.-> W["Distributed workers"]
    NOW -.-> C["More connectors"]
    NOW -.-> A["Stronger isolation and access controls"]
    NOW -.-> E["Independent model evaluation"]
```

## Python SDK

`CliosightClient` in [cliosight_client.py](cliosight_client.py) covers datasets,
reports, data preparation, ML jobs, automation, summaries, the agent,
notebooks, integrity checks and backups. It is a local module, not a published
package, and its reference is a work in progress.

- In the app, **Python SDK Docs** (`/python-sdk`) describes it.
- [cliosight_methods_demo.ipynb](notebooks/cliosight_methods_demo.ipynb): datasets,
  reports and data preparation.
- [automation_demo.ipynb](notebooks/automation_demo.ipynb): automation and AI/ML.
- [finance_collections_demo.ipynb](notebooks/finance_collections_demo.ipynb): an
  end-to-end finance workflow on synthetic data.
- [genai_automation_explorer.ipynb](notebooks/genai_automation_explorer.ipynb): account
  and automation inventory, with account access off by default.

See [CLI and Python client](#cli-and-python-client) for examples.

## Repository layout

| Path | Contents |
|---|---|
| Repository root | Cliosight entry points, the Python client, and public notebook helpers |
| `cliosight_app/` | Internal modules grouped by accounts, AI, automation, data, GenAI and notebooks |
| `notebooks/` | Demo and SDK notebooks |
| `templates/`, `static/` | Web interface |
| `examples/`, `docs/` | Workflow examples, API guide and OpenAPI files |
| `deploy/` | Single-VM installation |
| `tests/` | Cliosight tests |
| `integrations/genai-stress-testing/` | The GenAI testing project, with its own README |

Use **Switch to dark mode** in the header to change themes. The choice is saved
in the current browser; light mode is the default.

## API documentation

See the [API guide](docs/api-guide.md) for authentication, endpoint references,
examples and limitations. The [current OpenAPI specification](docs/openapi-current.yaml)
documents the implemented local API. A separate
[platform OpenAPI draft](docs/openapi-platform-draft.yaml) proposes future SDK,
reports, AI, cloud integrations and jobs; those endpoints are not implemented.
The main application's existing authentication, report, SPA and app JSON
contracts remain authoritative; the draft is not a replacement for them.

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
numeric values even though stored values are text. Reports created through the
Python client or API from a DataFrame have no SQL, because the filtering happened
in pandas. Their source dataset is the DataFrame itself, so their saved SQL is
`SELECT * FROM data`. To save a real filter query, create the report from SQL on a
dataset in the web app. The report
appears under Reports with its own private link,
download, read-only SQL editor, and public sharing options. Save or discard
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
precision. Each output is limited to 100,000 rows and 5 MB; processing is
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
allow read-only SQL. Public
queries run against a temporary in-memory SQLite database containing only that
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
containing all saved report rows (not just the browser preview). You can download,
query or share your copy independently. Changes to the original, revoking its
link or deleting it do not affect your copy. Original SQL, source dataset access
and public-sharing permissions are not copied; your copy starts with
`SELECT * FROM data` against its own source dataset.

The original link must still be public when copied. External URLs, private report
URLs and URLs with query strings or fragments are rejected. No external URL is
fetched. Copies must fit the 100,000-row and 5 MB CSV limits. This is a
browser-only operation, not a new JSON API endpoint.

## CLI and Python client

Start the web app and create an account first. Then:

```sh
python cli.py login YOUR_USERNAME
python cli.py upload path/to/data.csv
python cli.py upload path/to/data.csv --database mysql
python cli.py list
python cli.py read 1
```

The CLI stores its login cookie in `~/.cliosight-demo/cookies.txt` with
owner-only permissions. Delete this file to sign out of the CLI. `--url` and
`--cookies` can be specified before the command.

### Jupyter notebook

#### Create and manage notebooks

Under **Reports**, the **Python notebooks** list shows the three local demos
and your private notebooks. **Add a Python notebook** takes a name, adds
`.ipynb` if needed and creates one empty Python code cell. Locally, it opens
a working copy in a new JupyterLab tab. **Upload a notebook** stores a
source-only copy of an existing file. Both share the 10-notebook limit;
the provided demos do not count. Use **Manage** to inspect, replace or delete a notebook. See the
[upload limits and SDK](docs/api-guide.md#private-notebooks).
The administrator can lower the account notebook count, stored size and upload
size limits with the environment settings documented there. They do not enforce
limits on the separately running JupyterLab server or its working copies.

**Download** on each notebook row saves the demo original or the stored upload.
For unsynced edits to an uploaded notebook, download its working copy from JupyterLab.
**Delete** on an uploaded notebook asks for confirmation and removes only the
stored upload. Local JupyterLab copies remain. On a demo, **Delete** hides it
from your account's list without changing the original
file or anyone else's list.

#### Verify before execution

On a private notebook's **Manage** page, **Verify Python code** checks each code
cell with the current Cliosight Python compiler and static imports/API policy,
without executing it. It reports syntax and compile-time scope errors, rejects
imports outside the configured allowlist, and flags selected risky calls such
as dynamic evaluation, process launch, IPython shell methods, network requests
and destructive file operations. It cannot reliably identify all unsafe or
indirect behavior. A passing result is not a safety assessment or execution
isolation. Review code and only run trusted notebooks.

#### Managed kernels and isolation limits

**Open in JupyterLab** targets a verified managed server on
`http://localhost:8889` and may require a separate Jupyter sign-in. Its Python
kernel applies the same best-effort static policy before execution, including
across cells in the same kernel. The policy is not a sandbox and cannot prevent
all unsafe or indirect behavior. Terminals and arbitrary external kernels are
disabled. An administrator may explicitly set `CLIOSIGHT_GENAI_PYTHON` to an
absolute Python executable path before starting the managed server to expose
one additional checked kernel, **Cliosight GenAI (checked)**; restart a running
managed server safely to load the setting. The normal checked kernel is
unchanged, and both kernels use the same policy.
An independent JupyterLab server, including any existing server on port 8888,
is outside these checks; it is not stopped or modified.
#### Sign-in and working copies

Sign in to JupyterLab in the same browser first. The primary account can use
**Change JupyterLab password** to set one server-wide password after verifying
their Cliosight account password. Saving restarts only the managed process
and signs out its Lab sessions. An independently running Lab may retain its
previous in-memory password until restarted. There are no separate per-notebook
passwords. This password does not add sharing, file encryption or code isolation.
Demo links open the original files. Opening an upload creates a local working
copy under `notebook-work/` and reopens it without overwriting edits. Use
Replace to save edits back to Cliosight. Working copies are outside account
quotas and remain after replacement or deletion; remove them in Lab when done.
This integration is for a single trusted local user only. Lab can access
project files and is not an isolated runtime. Never run untrusted notebooks.
Local links are disabled in hosted mode.

#### Install and check the demo

Install the optional notebook tools in the project virtual environment and
start managed JupyterLab from the project directory:

```sh
python -m pip install -r requirements-jupyter.txt
.venv/bin/python -m managed_jupyter --root "$PWD" --port 8889
```

Open `notebooks/cliosight_methods_demo.ipynb` and select the managed Python kernel.
It demonstrates the client's dataset/report and native data-preparation workflows
(upload, quality checks, cleaning, ML splits, augmentation, reports, dataset
writes and MySQL) and verifies the results with assertions. The notebook uses
the local `cliosight_client.py` module; it is not a separately published
package. It prompts for your username and a hidden password. Each run adds new
datasets and reports to your account; there is no dataset-delete API yet, so
remove extras in the web app.

The three demo notebooks also include individually selectable SDK examples.
Set `EXAMPLE` to the desired method and run its cell. Some require the worker,
an installed model, a local SMTP server, or an account with the appropriate
permissions. Email and destructive examples require confirmation.

#### Read and write reports from Python

In Python or Jupyter, a user can read a report link, process its data, and
create a new report without saving a CSV file locally:

```python
from getpass import getpass

import pandas as pd
from cliosight_client import CliosightClient

client = CliosightClient()
client.login("username", getpass("Password: "))

# Use a private report link from your account or a public report link.
df = client.read_report("http://127.0.0.1:5000/reports/1")
df["total"] = pd.to_numeric(df["total"], errors="raise")
processed = df[df["total"] > 100]

created = client.create_report("Processed sales", processed, database_id="mysql")
print(created["url"])  # Open this private report link in the web app.
```

The new report also creates a source dataset; `created["dataset_id"]` identifies
it. Other client operations:

```python
client.reports()                              # List your reports.
client.session_info()                         # Current username and CSRF token; do not log the token.
client.read_dataset(created["dataset_id"])    # Read a source dataset.
client.write_dataset(created["dataset_id"], processed, mode="replace")
client.write_dataset(created["dataset_id"], processed, mode="append")
client.append_report(created["url"], processed)
client.delete_report(created["url"])
```

`write_dataset` replaces data by default; `mode="append"` adds rows instead.
Both require the same columns in the same order. Writes fail if a dataset has
unsaved web-editor changes. `append_report` explicitly adds rows to the report
snapshot; it does not change its source dataset. Deleting a report leaves its
source dataset intact. Creating or updating a dataset does not automatically
change existing report snapshots.

The client uses a local session and handles CSRF tokens for write requests.
Values are stored as text, and missing values become empty CSV fields; convert
columns with pandas when numeric types are needed. Columns must be named
strings. Data and reports are limited to 100,000 rows and 5 MB. No production
authentication, network deployment, or real Cliosight API integration is
provided. The local API's JSON format is provisional and is not the existing
Cliosight API format.

The prototype API provides `GET /api/datasets`, `GET` and `PUT
/api/datasets/<id>`, `GET` and `POST /api/reports`, `GET` and `DELETE
/api/reports/<id>`, `POST /api/reports/<id>/rows`, and `GET
/api/public/reports/<token>`. JSON data uses `columns` and `rows` arrays;
writes require a session and the `X-CSRF-Token` returned by `GET /api/session`.
Public report reads require a valid public link, but no login.

### Background machine learning

With `requirements-automation.txt` installed and `python automation_worker.py`
running for the same instance, the Python client can train logistic classifiers
and ridge regressors, predict, evaluate, and run k-means clustering. Work is
queued and account-scoped:

```python
job = client.train_classifier(train_id, "outcome", ["amount", "region"])
model_id = client.wait_for_ml_job(job["id"])["result"]["model_id"]
job = client.evaluate_model(model_id, test_id, "outcome")
print(client.wait_for_ml_job(job["id"])["result"])
```

Use separate training and test datasets. See the [API guide](docs/api-guide.md#machine-learning-jobs)
for all methods, preprocessing, limits, results, model deletion, and backups.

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
[workflow triggers](#running-workflows-run-now-schedules-events-webhooks-and-email).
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

### Manual GenAI pipeline

In **Automation**, choose **GenAI pipeline** as the draft source and select
**Generate draft** to load an editable Easy → Medium →
Hard workflow. Save it to your account. Saving does **not** run or schedule it.

```mermaid
flowchart LR
    START["Run manually"] --> EASY["Easy"]
    EASY --> MED["Medium"]
    MED --> HARD["Hard"]
    subgraph LEVEL["Each level"]
        G["Preflight and generate"] --> R["Two AI reviews and human approval"]
        R --> T["Run configured targets"]
        T --> A["Archive and A2A report"]
    end
```

#### Configure models and review requirements

Each level's job contains `languages`, `review_policies`, `roles`, `targets`
and `dual_copilot_review`.
The example uses these editable defaults:

| Level | Targets | Review requirements |
|---|---|---|
| Easy | Local Ollama `qwen3:8b` | Two Copilot reviewers and human approval for English, Hindi and Hinglish |
| Medium | Copilot Claude Sonnet 5.5 | Two Copilot reviewers and human approval for English, Hindi and Hinglish |
| Hard | Copilot Gemini 4 Carbon | Two Copilot reviewers and human approval for English, Hindi and Hinglish |

In the new draft, Claude Opus 5.5 and GPT-6.3 Astra must both approve the cases.
Gemini 4 Hydrogen and GPT-6.3 Astra independently review each answer.
Disagreements pause before reporting and require your pass/fail decision.
These cloud calls use credits even for Easy. Human approval is separate.
Existing saved workflows retain their settings; create and save a new draft
to enable dual review. Review the target and language selections before running;
cloud usage increases with each target and language.

These are saved workflow settings, separate from the GenAI page's interactive
language dropdowns. The pipeline generates a fresh shared case set for each
level; Kannada and Kannlish are also selectable. It does not depend on the older
Easy case files.

#### Prepare the worker

Configure the [A2A receiver](docs/A2A_REPORTING_RECEIVER.md) for the same account
that owns the workflow. The worker needs the matching reporting token and
base URL in its environment.

Install the GenAI integration's dependencies in a Python 3.11+ environment.
If the worker uses a different interpreter, set this before starting it:

```sh
export CLIOSIGHT_GENAI_PYTHON=/absolute/path/to/genai-venv/bin/python
python automation_worker.py
```

Ollama models, the code-check Docker image, Copilot CLI login and model access
must already be available. The standalone GenAI web server need not be running:
the worker launches isolated subprocesses without changing that UI's cases,
models or review settings.

#### Run and approve

1. Select the saved pipeline under **Run and schedule workflows**.
2. Leave **How should it start?** on **Run now**.
3. Use `{"allow_copilot": true}` only after accepting cloud data transfer and
   credit usage. Even Easy generation requires Copilot preflight and AI review.
4. Select **Run now**, then inspect **Runs → Details**.
5. When paused for human review, read the rule, facts, tests and required
   translations. Confirm and select **Approve required languages**, then
   **Resume**. Approval is tied to those exact cases.
6. If answer reviewers disagree, decide each disputed answer in **Runs →
   Details**, save the reviews, then **Resume**. No disputed answer is reported
   as a pass or failure before your decision.

#### Check results and recover

Completed targets appear in **Reports** and **Stress scoreboard**. Run outputs
include their `run_id` and A2A `task_id`.

An A2A delivery error pauses the pipeline. Fix the connection and **Resume**
to resend the same archived run, without repeating its model calls. The
receiver's existing run-ID deduplication handles uncertain delivery.

Generation, rejected review, infrastructure errors and interrupted model calls
fail explicitly. Inspect the private pipeline log named in run details before
using **Retry**, which starts a new run and may spend credits again.

Pause/stop is cooperative at target boundaries, not during an in-flight call.
Completed reports are not rolled back. **No daily schedule or cleanup is
created by this setup.**

See the [tutorial-shaped trigger](examples/tutorial_update_trigger.json),
[simple clean job](examples/clean_report_job.json),
[detailed machine-learning job](examples/prepare_ml_splits_job.json), and
[manual workflow](examples/simple_manual_workflow.json). The clean job example
is intentionally small because that operation has only two settings; the
[API guide](docs/api-guide.md#what-a-job-definition-contains) explains the
operation-specific job structure with a complete machine-learning example.
These demo contracts remain separate from the production Cliosight app's final
JSON formats.

### Running workflows: run now, schedules, events, webhooks and email

The [automation design and status](docs/automation-design.md) distinguishes
working building blocks from planned SQL, notebook execution and verified cleanup.

A saved workflow config can be started from the **Automation** page or from
Python. Runs are executed by a background worker, so start it beside the web app
(in a second terminal):

```sh
python automation_worker.py
```

```text
Run now (page or Python) ──┐
Schedule (cron / interval / once) ─┤
Event ─────────────────────┤──> run queue ──> worker ──> run history
  ├ report or dataset created/updated      (one run of a workflow at a
  ├ custom.<name> published by your code    time; later runs wait)
  ├ signed webhook from another system
  └ email received by the local mail server
```

A **workflow trigger** says when a saved workflow starts and which inputs it
gets. It is stored separately from the workflow JSON. Three kinds exist:

| Kind | Starts the workflow | Example file entry |
| --- | --- | --- |
| `schedule` | At cron times in a timezone, every N seconds, or once at a date and time | `cron`, `interval`, `one_time` |
| `event` | When a matching event is published | `event`, `email` |
| `webhook` | When another system sends a signed HTTP request | `webhook` |

[examples/workflow_triggers.json](examples/workflow_triggers.json) has one
definition of each form; the [API guide](docs/api-guide.md#current-prototype-running-workflows)
explains every field. From Python:

```python
import json

workflow = client.create_automation_config(
    "workflow", "Email report", json.load(open("examples/email_report_workflow.json")))
client.schedule_workflow("Weekday report", workflow["id"], {"report": 12},
                         cron="0 9 * * 1-5", timezone="Asia/Kolkata")
run = client.run_workflow(workflow["id"], {"report": 12})
print(client.wait_for_automation_run(run["id"])["status"])
```

How it behaves:

- **Queue.** If a workflow is still running, its next run waits. Different
  workflows run at the same time only when more than one worker is started.
- **Events are recorded with the data change.** A report or dataset change and
  its event are saved in the same database transaction, so neither is lost
  without the other. An event with an ID that was already seen is ignored.
- **No loops.** Changes made by a workflow are listed as events with source
  `workflow`, but they start nothing. One workflow cannot yet start another.
- **Schedules.** Cron uses five numeric fields. If the worker was stopped,
  missed times are not replayed: the schedule runs once and continues.
- **Run controls.** Pause or stop takes effect before the next step, not
  mid-operation. A final step that finishes successfully completes the run.
  Resume reuses completed steps and verified local artifacts. Pausing one run
  does not pause others. Stop does not undo writes or emails.
- **Disable workflow.** Blocks new starts and holds queued work, without
  interrupting an active run. Enabling skips missed schedule occurrences and
  leaves individually paused triggers and runs paused.
- **Failures.** A failed run is not repeated automatically, because some steps
  may already have written data or sent email. Use **Retry** after checking.
  A run whose worker process died is marked failed on the next worker pass.
- **Event archives.** Under Recent events, archive all recent events and choose
  1-3650 days of retention for that archive. View, download as JSON, or delete
  an archive early after confirmation.
  Expired archives are hidden immediately and deleted when the worker next
  cleans up (normally hourly). Keep the worker running for deletion. Downloads
  and account backups are separate copies and do not expire automatically.
  Archived events still support deduplication and agent records until deleted;
  deletion also removes event links from associated workflow runs.
- **Limits.** 50 triggers and 200 waiting runs per account; event data up to
  64 KB; unarchived events are kept for 30 days while the worker is running.

#### Email through a mail server on the same VM

The framework talks only to a mail server on the same machine, so the app never
stores a mail password or contacts an outside provider.

| Direction | How it works | Setting |
| --- | --- | --- |
| Sending | The `send_email` job operation sends a table (CSV attachment) through SMTP on localhost | `CLIOSIGHT_SMTP_HOST` (default `127.0.0.1`), `CLIOSIGHT_SMTP_PORT` (default `25`), `CLIOSIGHT_MAIL_FROM` (default `cliosight@localhost`) |
| Receiving | The mail server delivers into a Maildir folder; the worker turns each new message into an `email.received` event | `CLIOSIGHT_MAILDIR` (unset = off) |
| Allowed recipients | Only listed domains can be emailed; `*` allows any | `CLIOSIGHT_MAIL_ALLOWED_DOMAINS` (default `localhost`) |

On a Debian or Ubuntu VM, [deploy/install_mail_server.sh](deploy/install_mail_server.sh)
installs Postfix for this: it listens on 127.0.0.1 only, delivers into the
service user's `~/Maildir`, enables `+` address tags
(`cliosight+reports@localhost`), and does not relay mail to outside addresses.
Run the worker as that same user so it can read the mailbox. **This script has
only been syntax-checked; it has not yet been run on a VM.** The automated tests
exercise the email code against a stand-in SMTP server and a temporary Maildir,
not against Postfix.

An email trigger names the receiving address in `filter.to`; each address can
belong to only one account. The address is matched against the recipient the
mail server recorded, not the `To:` line. A sender address can be forged, so
`filter.from` is a convenience, not a security check: anyone who can deliver
mail to that address can start the workflow. Event data includes the sender,
subject, first 4,000 characters of text and attachment names, never attachment
contents.

### AI summaries of reports, datasets and DataFrames

The local Ollama model can write one summary of a whole table, or one summary
for each row. This is separate from automation: call it from Python or the API,
or use the `summarize_table` and `summarize_rows` workflow steps to run it on a
schedule or event. Ollama must be running, and the worker must be running for
row summaries.

```python
result = client.summarize_report(
    12, instructions="Two sentences for a finance manager. Mention the total open balance.")
print(result["summary"])

notes = client.summarize_report_rows(
    12, instructions="One sentence per invoice. Start with the open balance.",
    summary_column="collector_note", limit=20,
    save_as={"kind": "report", "name": "Open invoices with notes"})

emailed = client.email_report_summary(
    12, ["manager@localhost"],
    instructions="Two sentences for a finance manager. Mention the total open balance.")
print(emailed["email"])
```

The same calls exist for a dataset ID (`summarize_dataset`,
`summarize_dataset_rows`) and for a DataFrame built in your own code
(`summarize_table`, `summarize_table_rows`). `instructions` describes in plain
words how to summarize.

- A whole-table summary is written from statistics. Name `columns` to let the
  model also read the first 50 rows of those columns.
- Row summaries make one model call per row (about 10 seconds a row with the
  default model on the development Mac), are limited to 100 rows per request,
  and are queued for the worker. The source report or dataset is never changed.
- Summaries are marked `review_required` and are not fact-checked. Text inside
  a cell can sometimes steer a small model, so review before relying on them.
- Whole-table summaries use the email body, with subjects formatted as
  `Summary: <report name>`. Row-summary emails show a preview in the body and
  attach the complete table as `cliosight-row-summaries.csv`.

The [API guide](docs/api-guide.md#current-prototype-ai-summaries) lists every
field, limit and caution; [examples/summarize_report_workflow.json](examples/summarize_report_workflow.json)
shows the workflow summary steps, and
[examples/email_summary_workflow.json](examples/email_summary_workflow.json)
shows a summary sent through the local mail server.

Artifacts are limited to 100,000 rows, 200 columns and 5 MiB CSV; the server's
existing 5 MB dataset limit still applies. The native ML splitter caps work at
2,000,000 cells. The classifier requires nonblank labels and enough rows for
each partition; numeric values must be finite and training features need at
least one observed value.

AI output is schema-validated but **not fact-checked**; review it against saved
aggregates. The sample's random split and toy invoice labels are not evidence of
real performance. Real deployment would need chronological validation, leakage
review, probability calibration, monitoring, domain review and data governance.
No registered database trigger, distributed worker, hard timeout, cloud
inference, neural training or tensor export is implemented.

## Not included yet

PostgreSQL and MariaDB connectors, the real Cliosight API, SQL trigger dispatch,
distributed workers, forcibly interrupting an active step, hard process
deadlines, workflows that start other workflows, and cloud integrations are
future work. The prototype does not save SQL query history or execute arbitrary
scripts. The queue and worker use the app's SQLite database on one machine; they
are a demonstration, not a production job service.

## Local MySQL

The original development Mac uses MySQL Community Server 8.4.11 under
`instance/mysql-server/`, with its data and generated credentials under
`instance/`. It listens only on a private Unix socket, not TCP. Keep the
instance directory private: its credentials allow local MySQL administration.
The app and MySQL are local prototypes, not hardened production services.

MySQL must be running to view or modify MySQL datasets. After restarting the
computer, start it from the project directory in a terminal:

```sh
instance/mysql-server/bin/mysqld --no-defaults \
  --basedir="$PWD/instance/mysql-server" \
  --datadir="$PWD/instance/mysql-data" \
  --socket="$PWD/instance/mysql.sock" \
  --pid-file="$PWD/instance/mysql.pid" \
  --log-error="$PWD/instance/mysql.log" --skip-networking
```

Keep that terminal open, then start the app in another terminal. Do not rerun
`setup_mysql.py` on an existing instance. The Python client accepts
`database_id="mysql"` in `create_report` and `upload_csv`; its default remains
`sqlite`.

## Tests

```sh
python -m unittest discover -s tests -v
```

Automation tests need `requirements-automation.txt` and are skipped if those
optional dependencies are absent; notebook dependencies are not needed for them.
To run just these tests, including a real installed-model
call through a temporary HTTP app/database, start Ollama and run:

```sh
CLIOSIGHT_TEST_OLLAMA=1 python -m unittest discover -s tests -p test_automation.py -v
```

Without that flag the live-model test is skipped; other AI tests mock transport.
The integration test uses synthetic sample data and never modifies your account.

To include the tests that create temporary datasets in the local MySQL server:

```sh
CLIOSIGHT_TEST_MYSQL_INSTANCE="$PWD/instance" python -m unittest discover -s tests -v
```
