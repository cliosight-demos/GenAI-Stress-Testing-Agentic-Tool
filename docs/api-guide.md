# Cliosight API guide and platform proposal

## 1. Read this first

This documentation deliberately separates **what works now** from **what we
propose to build**. It is not documentation for an existing production
Cliosight API.

| Document | Status | Purpose |
| --- | --- | --- |
| [Current OpenAPI reference](openapi-current.yaml) | Implemented local prototype | All current `/api` operations and supporting authentication POSTs |
| [Platform OpenAPI specification](openapi-platform-draft.yaml) | Proposed, not implemented | Workspace-based datasets, reports, integrations, AI and jobs |
| This guide | Reference + design discussion | Workflows, semantics, examples, limitations and decisions |

Both specifications use OpenAPI 3.0.3. They can be opened in an OpenAPI-compatible
editor or documentation viewer. Use a local viewer for private specifications;
do not upload private code, credentials or instance data to public tools.

The proposed `/v1` paths, token authentication and future SDK examples do not
work against the local app. All `example.invalid` addresses are placeholders.
Specification versions are documentation identifiers, not released package
versions.

The main Cliosight application's authentication, reports, SPA and app
contracts already exist and remain authoritative. The corresponding draft
sections here are illustrative local proposals, not replacements for those
contracts.

### Product boundary

Cliosight is the system of record and integration platform. Its Python SDK
should provide convenient access to the same backend capabilities used by the
web app:

```text
Python SDK ----+
               +--> authenticated API --> storage, processing, integrations, AI
Web app -------+
               +--> web rendering: tables, charts and visual editors
```

An API can create a report layout; the web application provides visualization
experiences. Python users should not need to automate browser clicks for
supported platform operations.

Pandas/Polars and Excel readers are optional client conveniences. Heavy
processing, cloud credentials and provider calls belong on the backend when a
user explicitly requests platform processing. Local DataFrame processing should
not upload data automatically.

## 2. Current prototype: authentication

Base URL: `http://127.0.0.1:5000`.

Authentication uses a Flask session cookie, not an API key or bearer token.

1. `GET /api/session` obtains an anonymous cookie and `csrf_token`.
2. Keep that cookie and `POST /login` with URL-encoded username/password and
   the CSRF token, either as `X-CSRF-Token` or the `csrf_token` request field.
3. Successful login returns `302` and rotates the CSRF token.
4. Fetch `/api/session` again and check `username` to verify authentication.
5. Send the authenticated cookie on private reads and writes. Send the current
   CSRF token on **every POST, PUT, PATCH and DELETE**, including logout.

The authentication routes return HTML, not JSON. Incorrect credentials return
an HTML page with status `200`, so `raise_for_status()` alone cannot establish
login success. API paths return `401` when authentication is required, but
CSRF validation runs first: an unauthenticated write without a valid token
returns `400`.

Create an account in the web app, or use the same registration flow at `/register`.
Registration trims the username (1-80 characters), requires a password of at
least 8 characters and redirects to `/login` on success. Validation and
duplicate-user errors return HTML status `200`; registration does not sign in.
`GET /login` and `GET /register` display the login and registration pages.

### Server-wide AI model settings

The first registered account is the server administrator. Only that account
can read or replace settings with `GET` and `PUT /api/ai/model-config`.
The PUT requires CSRF and a complete JSON object:

```json
{
  "provider": "ollama",
  "primary_model": "qwen3.6:27b",
  "reviewer_model": "phi4:latest",
  "automation_model": "nemotron-3-nano:4b"
}
```

Each model name must be 1-100 characters without surrounding whitespace.
`primary_model` and `reviewer_model` apply to the agent; `automation_model`
applies to automation drafts and summaries. The Python client provides
`get_model_config()` and
`set_model_config(primary_model, reviewer_model, automation_model)`.

The settings are server-wide, stored in `ai-models.json` under
`CLIOSIGHT_INSTANCE` (default `instance/`), and replace all previous settings.
Before the first API update, the agent defaults come from `agent_models.json`,
and the automation/summary model comes from `CLIOSIGHT_OLLAMA_MODEL` (default
`nemotron-3-nano:4b`). After an update, the saved settings take precedence over
both. The web app and worker must use the same `CLIOSIGHT_INSTANCE`. New work
reads the settings; work already in progress may continue using its previous
model. Concurrent updates are last-write-wins.

Saving does not check that models are installed or download them. Model calls
still check the local Ollama installation and fail explicitly if unavailable.
Only the local Ollama provider is supported; remote providers, credentials,
and per-account settings are not configured by this API.

### Account integrity checks

`POST /api/integrity-check` requires authentication and CSRF. Its JSON body
must contain only `checks`, a nonempty list of distinct values from
`sqlite_integrity`, `foreign_keys`, `dataset_tables`, `notebook_format` and
`ownership`, `reporting_history` and `mysql_datasets`. It returns `checks_performed`, `issues`, and counts for the
selected dataset and notebook checks; counts are `null` when not selected.
`mysql_datasets_unchecked` counts MySQL-backed datasets only when dataset
tables are checked, less those actually read by the MySQL check.
`mysql_datasets_checked` counts owned MySQL datasets successfully read and
validated as CSV. Shared storage keys are reported without reading the data;
a failed connection or invalid dataset fails the request.
The SQLite structure and foreign-key checks cover the
whole application database but do not disclose another account's records;
the remaining checks use the authenticated account. The optional
`reporting_history` check validates the separate reporting database's SQLite
structure and the authenticated owner's retained task records. It fails if
reporting is not configured for that account or cannot be verified; it does
not validate historical completeness or authenticity.

These are partial, read-only checks, not backups or notebook code safety
checks. They do not examine Jupyter working copies, separate
workflow databases, or backup archives. The reporting database and application
database and MySQL datasets are checked in separate snapshots. MySQL
readability does not establish a coordinated snapshot or compare against
stored application CSV. The
`check_integrity` workflow job accepts the same `checks` list, and fails its
run if findings are present. The automation page includes a reviewable
workflow example; scheduling requires the existing automation worker.

### Account database backups

`POST /api/account-backups` (authenticated, CSRF protected) creates and verifies
a private version-3 logical database archive. It accepts only `{}` and returns
`backup` metadata plus `verification`. `GET /api/account-backups` lists this
account's artifacts; `GET /api/account-backups/{id}` reads verification;
`POST /api/account-backups/{id}/verify` re-verifies the stored artifact; and
`GET /api/account-backups/{id}/download` downloads the ZIP. IDs belonging to
other accounts are not disclosed. The server verifies its app-key-signed
metadata and the archive before listing, verifying or downloading it. The
archive itself is not encrypted or authenticated once copied elsewhere.

The explicit archive scope includes account-owned application database rows,
live SQLite dataset tables, live MySQL dataset rows, app-managed notebooks and
app-managed automation. Its coverage map explicitly marks Jupyter working
files, separate WorkflowRunner state, separate A2A reporting history, and
MySQL schema/credential state, unregistered MySQL schemas, and prior backup
artifacts as `not_included`; these are not claimed to be absent. Registered
MySQL dataset rows are logical CSV-encoded values and restore as SQLite
datasets, not as MySQL schemas. Restore is available only through the constrained
library primitive to a preinitialized, empty SQLite target; no live restore API
exists. App SQLite rows, MySQL reads, and filesystem writes are not coordinated
into one point-in-time snapshot. A failure to read or verify any included
account data fails the request and stores no artifact. Existing CSV exports
remain data exports and are not restorable backups.
SQLite backups reject NULL or non-text dataset values rather than changing them.
MySQL's CSV reader cannot distinguish NULL from an empty string if its usual
non-null dataset schema has been altered. Dataset indexes and schema details
are not preserved.

The `backup_account_database` workflow job takes no inputs, creates one durable
artifact, and returns its metadata and verification summary. Automatic job
retries are disallowed to avoid duplicate archives on uncertain timeouts.
Use **Configure database backup** on the Automation page to review and save a
workflow, then run it manually or schedule it using the existing worker.
Creating backups is opt-in; no schedule or retention deletion is enabled.
Artifacts are limited to 2 GiB total per account, and a full store refuses a
new backup rather than deleting older ones.

### Read-only agent

`POST /api/agent/query` accepts `{"goal": "..."}` (1-2,000 characters) and
an optional `max_tools` integer from 1 to 3; it requires an authenticated
session and CSRF token. An optional `request_id` must be a canonical UUID and
must not have been used by the same account within the retained history.
The default allows one tool. If explicitly enabled,
the model may select up to `max_tools` tools in one plan before seeing any
tool results. It can list owned reports or datasets, or
read an owned report or dataset whose numeric ID is named in the goal (for
example, `report ID: 7` or `dataset 7`). An unrelated number does not grant
permission to select an ID. Reads
return at most five rows, eight columns and 80 characters per cell, with
truncation metadata. Lists return at most 50 items. Data is supplied only to
local Ollama, and subsequent answer and review calls cannot use tools.

The configured reviewer checks every answer. A flagged answer is withheld;
missing models, invalid model responses and unavailable review return `503`,
without returning an unreviewed answer. The response contains `answer`, `model`,
`tool` (or `null`), `review` (reviewer model, approval and reason) and
`review_required: true`. When `max_tools` is greater than one, `tools` lists
the selected tool results and `tool` is `null` unless exactly one was selected.
A model review cannot guarantee correctness or safety; answers still require
human review. Requests are synchronous and can take several minutes. To cancel,
generate the UUID before submitting the query and call
`POST /api/agent/query/{request_id}/cancel` from another connection in the same
account. Cancellation is cooperative: it takes effect between model calls and
tool reads, not during an in-flight call. A cancelled answer is not returned.
The owner-scoped automation event log records starts, cancellation requests,
outcomes, tool names and review approval, but not goals, answers or tool data.
Unarchived event retention is 30 days when the worker is running; this is not a
tamper-proof audit log. An interrupted process can leave a start without an
outcome. Agent-selected writes, email, and adaptive multi-step planning are not
implemented. No models are downloaded automatically. The Python client exposes
`ask_agent(goal, max_tools=1, request_id=None)` and `cancel_agent_query(request_id)`.

To explicitly save a reviewer-approved answer as a report, submit its exact
`request_id`, `name`, and `answer` to `POST /api/agent/proposals`. The
response contains the proposal and a confirmation bound to its exact
contents; no report is created yet. Review it, then send the confirmation to
`POST /api/agent/proposals/{proposal_id}/approve`. The owner may retrieve a
proposal with `GET /api/agent/proposals/{proposal_id}` or reject it with
`POST /api/agent/proposals/{proposal_id}/reject`. Proposals expire after
15 minutes; repeated approval returns the same report. Approval creates one
SQLite dataset and report and emits the normal creation events, which may
activate existing authorized workflows. The proposal and its answer are stored
in the owner's automation event log and follow its retention, including any
chosen archive retention; unlike
query audit metadata, these records contain the answer. The reviewer is not a
guarantee of correctness. The Python client provides `propose_agent_report`,
`get_agent_proposal`, `approve_agent_proposal` and `reject_agent_proposal`.

### Working example using the existing Python client

Run this from the project directory after starting the app and creating an account:

```python
from getpass import getpass

import pandas as pd

from cliosight_client import CliosightClient

client = CliosightClient("http://127.0.0.1:5000")
client.login("YOUR_USERNAME", getpass("Password: "))

dataset_id = client.upload_csv("sample-sales.csv", database_id="sqlite")
frame = client.read_dataset(dataset_id)
print(frame.head())

# This example creates a new report AND a separate source dataset.
created = client.create_report("Sales copy", frame)
print(created["id"], created["dataset_id"], created["url"])

report_frame = client.read_report(created["url"])
```

The client is currently the local [module](../cliosight_client.py), not an
installable/published `cliosight` distribution. The client handles cookie
retention, CSRF acquisition and JSON API errors. Its HTTP timeout is 30 seconds.
It does not automatically retry, paginate or refresh tokens. Only
`wait_for_automation_run` and the row-summary methods poll. Summary calls
allow up to 300 seconds for the model to answer.

| Current client method | Return value / behavior |
| --- | --- |
| `login(username, password)` | Sets session; returns `None`; invalid credentials raise `ValueError` |
| `session_info()` | Dictionary with current `username` (or `None`) and `csrf_token`; do not log the token |
| `create_account_backup()` | Create a verified account-database artifact; returns metadata and explicit coverage |
| `account_backups()` | List this account's private backup artifacts |
| `read_account_backup(id)`, `verify_account_backup(id)` | Read or re-verify one stored artifact |
| `download_account_backup(id)` | Return verified ZIP bytes without writing to local storage |
| `datasets()` | List of dataset metadata dictionaries |
| `create_dataset(name, frame, database_id="sqlite")` | Upload a DataFrame as a named dataset; returns its integer ID |
| `upload_csv(path, database_id="sqlite")` | New dataset integer ID |
| `read_dataset(dataset_id)` | Pandas DataFrame with text cells |
| `write_dataset(dataset_id, frame, mode="replace")` | Dictionary with `id`, `mode` |
| `prepare_dataset(dataset_id, name, options=None)` | New dataset ID/URL and quality summary |
| `prepare_ml_datasets(dataset_id, name, options=None)` | Split dataset links and learned-parameter summary |
| `reports()` | List of report metadata dictionaries |
| `create_report(name, frame, database_id="sqlite")` | Dictionary with report `id`, `dataset_id`, `url` |
| `read_report(report)` | Pandas DataFrame; accepts an ID or full private/public report URL |
| `append_report(report, frame)` | Dictionary with `id`, `rows_added`; private report only |
| `delete_report(report)` | Deletes private report; returns `None` |
| `automation_configs(kind=None)` | Saved automation configs in the signed-in account |
| `read_automation_config(config_id)` | One saved config dictionary |
| `generate_automation_draft(kind, prompt)` | Unstored local-model draft; review before saving |
| `create_automation_config(kind, name, config)` | Validate and save one account-owned config |
| `update_automation_config(config_id, kind, name, config)` | Validate and replace one owned config |
| `delete_automation_config(config_id)` | Delete one owned config (and its workflow triggers); returns `None` |
| `run_workflow(workflow_config_id, inputs=None, request_key=None)` | Queue a saved workflow now; returns the run. The same `request_key` returns the original run |
| `schedule_workflow(name, workflow_config_id, inputs=None, cron=None, timezone="UTC", every_seconds=None, run_at=None)` | Create a schedule trigger; give exactly one of `cron`, `every_seconds`, `run_at` |
| `create_workflow_trigger(name, workflow_config_id, definition)` | Save any trigger; a webhook trigger's result includes `webhook_secret` once |
| `workflow_triggers()`, `read_workflow_trigger(id)`, `update_workflow_trigger(id, name, workflow_config_id, definition)` | List, read or replace triggers |
| `pause_workflow_trigger(id)`, `resume_workflow_trigger(id)`, `delete_workflow_trigger(id)` | Switch a trigger off or on, or remove it |
| `automation_runs(status=None, limit=50)`, `read_automation_run(id)` | Run history; one run with its inputs, steps and outputs |
| `wait_for_automation_run(id, timeout=300, poll_seconds=2)` | Poll until a run finishes; raises `TimeoutError` if it does not |
| `cancel_automation_run(id)`, `retry_automation_run(id)` | Cancel a waiting run; queue a failed or cancelled run again |
| `disable_workflow(id)`, `enable_workflow(id)` | Disable or enable all future starts of a workflow |
| `pause_automation_run(id)`, `resume_automation_run(id)`, `stop_automation_run(id)` | Control one run |
| `publish_event(event_type, payload=None, event_id=None)` | Publish a `custom.<name>` event; a repeated `event_id` is ignored |
| `automation_events(limit=50)` | Recent events and how many runs each started |
| `CliosightClient.webhook_headers(secret, body, event_id)` | Headers another system must send with a webhook body (bytes) |
| `summarize_report(report, instructions=None, columns=None)`, `summarize_dataset(dataset_id, ...)`, `summarize_table(frame, ...)` | One AI summary of a whole table; dictionary with `summary`, `statistics`, `review_required` |
| `summarize_report_rows(report, instructions=None, columns=None, summary_column=None, limit=None, save_as=None, wait=True)`, `summarize_dataset_rows(dataset_id, ...)`, `summarize_table_rows(frame, ...)` | An AI summary for each row; DataFrame with one extra column, or the queued request when `wait=False` |
| `row_summary_requests()`, `read_row_summary(id)`, `wait_for_row_summary(id)`, `cancel_row_summary(id)`, `row_summary_frame(request)` | Follow, cancel or collect a row-summary request |

Report URLs must belong to the client's configured origin and cannot contain
query strings or fragments. The client rejects unrelated URLs before requesting
them. Public URLs are read-only. HTTP/API failures raise `requests.HTTPError`;
transport timeouts and connection failures use the corresponding requests
exceptions. Local type/input validation can raise `TypeError` or `ValueError`.

### Current prototype: account automation configs

The **Automation** page and these authenticated routes are implemented in the
local demo app. Every write needs the current `X-CSRF-Token`.

| Method and path | Purpose |
| --- | --- |
| `GET /api/automation/configs` | List this account's configs; optional `?kind=trigger`, `job`, or `workflow` |
| `GET /api/automation/configs/{id}` | Read one owned config |
| `POST /api/automation/configs` | Validate and save `{ "kind", "name", "config" }` |
| `PUT /api/automation/configs/{id}` | Validate and replace `{ "kind", "name", "config" }` |
| `DELETE /api/automation/configs/{id}` | Delete one owned config |
| `POST /api/automation/drafts` | Return an unpersisted draft from `{ "kind", "prompt" }` |

Use the breadcrumb to understand each field's purpose:

| Breadcrumb | Purpose |
| --- | --- |
| `trigger_definition > trigger_type` | When the trigger fires; the demo validates the tutorial's `update` type |
| `trigger_definition > trigger_entity` | Table being watched, such as `contacts` |
| `trigger_definition > trigger_condition_query` | SQL that checks whether the condition is true, using old/new row values |
| `trigger_definition > trigger_action_query` | SQL action to perform when the condition is true |
| `trigger_definition > label` | Short name shown to a developer |
| `client_id` | Optional top-level identifier accepted by the component schema; not used to run jobs in this demo |
| `datasource_id` | Optional top-level identifier accepted by the component schema; not used to run jobs in this demo |
| `job_definition > operation` | One supported, allowlisted operation; not arbitrary Python |
| `job_definition > parameters` | Operation options; workflow data inputs are bound under `workflow_definition > steps[] > inputs` |
| `job_definition > max_attempts` | Retry limit; writes must remain at one attempt |
| `workflow_definition > steps[] > job_code` | Job used by a workflow step |
| `workflow_definition > steps[] > depends_on` | Steps that must finish first |
| `workflow_definition > steps[] > inputs` | Values passed from workflow inputs or earlier step outputs |
| `workflow_definition > outputs` | Results returned when the workflow finishes |

### What a job definition contains

A job definition describes **one action**, not a whole workflow. Its
`operation` chooses one of the allowlisted actions, and `parameters` contains
only the settings for that action. There are 17 supported operations, and each
has its own parameter list. For example, `clean` has only `trim` and
`deduplicate`; that small definition is complete for cleaning. By contrast,
`prepare_ml_splits` has nine operation-specific parameters.
The component config may also contain optional top-level `client_id` and
`datasource_id` identifiers; this prototype accepts and stores them but does
not use them to execute a job.

### External JSON API import

`import_external_api` fetches a JSON object array and produces a `table` output
for downstream cleaning, reporting, or dataset jobs. The server only permits
HTTPS on the standard port, exact hosts in `CLIOSIGHT_EXTERNAL_API_HOSTS`, and
publicly resolved addresses. Redirects are rejected. Responses are capped at
5 MiB, 100,000 rows, and 200 columns. Pagination is optional and also stays on
the configured host allowlist.

Tokens are read from an environment variable named by `auth_env`; never put a
token in workflow JSON. For example:

```json
{
  "operation": "import_external_api",
  "parameters": {
    "url": "https://api.example.com/v1/items",
    "data_path": "items",
    "auth_env": "EXAMPLE_API_TOKEN",
    "timeout_seconds": 30,
    "pages": 1,
    "max_rows": 1000
  }
}
```

Set `CLIOSIGHT_EXTERNAL_API_HOSTS=api.example.com` and
`EXAMPLE_API_TOKEN=...` in the worker/web process environment. See
`examples/import_api_workflow.json` for a complete workflow. API imports are
idempotency-sensitive external reads and cannot use automatic retries.

The JSON below is annotated JSONC for learning purposes; the `//` comments
explain each field and must be removed before pasting into a JSON editor.
Unfilled values are draft placeholders, not valid settings to save.

```jsonc
{
  "job_definition": {
    "operation": "prepare_ml_splits", // Choose one supported action.
    "parameters": {
      "target_column": "", // Required: the outcome column to predict.
      "numeric_columns": [], // Required: numeric input feature column names.
      "categorical_columns": [], // Required: category/text feature column names.
      "train_percent": null, // Optional: training share as a whole percent.
      "validation_percent": null, // Optional: validation share as a whole percent.
      "seed": null, // Optional: fixed random seed for repeatable splits.
      "imputation": "", // Optional: none, mean, or median for missing numeric values.
      "scaling": "", // Optional: none, standard, or minmax.
      "balance": false // Optional: balance training classes when possible.
    },
    "max_attempts": 1 // Optional retry limit; defaults to 1.
  }
}
```

`prepare_ml_splits` separates data into training, validation and test sets,
then applies the selected preprocessing. The train and validation percentages
must total less than 100; the remaining rows are used for testing. Numeric and
categorical columns must be distinct and cannot include the target column.
Draft placeholders such as `""` or `null` must be replaced with valid values or
removed when optional before saving.

Here is the same job with example values filled in. It is valid JSON and can be
used as a starting point when the dataset has the named columns. The
[standalone example file](../examples/prepare_ml_splits_job.json) contains the
same definition:

```json
{
  "job_definition": {
    "operation": "prepare_ml_splits",
    "parameters": {
      "target_column": "late_payment",
      "numeric_columns": ["invoice_amount", "account_age_months"],
      "categorical_columns": ["customer_segment", "region"],
      "train_percent": 70,
      "validation_percent": 15,
      "seed": 42,
      "imputation": "median",
      "scaling": "standard",
      "balance": true
    },
    "max_attempts": 1
  }
}
```

The report or dataset itself is not selected in this job definition. A workflow
connects that input under `workflow_definition > steps[] > inputs`. Saving a
job config on the Automation page stores and validates it; it does not execute
the job by itself.

The standalone components use valid JSON, with explanations kept outside the
JSON:

```json
{
  "trigger_definition": {
    "trigger_type": "update",
    "trigger_entity": "contacts",
    "trigger_condition_query": "SELECT ('{{old_row.stage}}' <> '{{new_row.stage}}') AS 'condition'",
    "trigger_action_query": "INSERT INTO contacts_scd (email, stage, start_datetime) VALUES ('{{new_row.email}}', '{{new_row.stage}}', '{{current_datetime}}')",
    "label": "Existing Contact stage scd open"
  }
}
```

```json
{
  "job_definition": {
    "operation": "clean",
    "parameters": {
      "trim": true,
      "deduplicate": true
    }
  }
}
```

For the full workflow structure, see the [simple manual workflow](../examples/simple_manual_workflow.json)
and [finance example](../examples/finance_collections_workflow.json). The
server stores configs under the signed-in account; account ownership is not
supplied by the JSON. Trigger SQL is validated and stored, but is **not
executed** in this demo. A saved workflow is started by the
[run queue described below](#current-prototype-running-workflows).

`POST /api/automation/drafts` accepts `kind` and a description of up to 2,000
characters. It calls only Ollama on `127.0.0.1:11434`, using the configured
automation model (default `CLIOSIGHT_OLLAMA_MODEL`, or `nemotron-3-nano:4b`); it never downloads a
model or sends the prompt to a cloud provider. The response includes
`review_required: true` and is not saved or executed. The user can edit the
JSON in the page, then save or discard it. Model unavailability returns `503`;
invalid configs return `400`; duplicate names in the same account and type
return `409`; another account's config returns `404`.

For `kind: "job"`, the model selects an allowlisted operation, then the server
replaces its parameter values with blanks and includes every parameter supported
for that operation. Strings and enum values are `""`, arrays are `[]`, numeric
values are `null`, and booleans are `false` (unchecked). These are placeholders,
not ready-to-run defaults. Saving runs strict operation-specific validation;
required values must be filled and invalid optional placeholders must be filled
or removed. `max_attempts` remains at the safe default of `1`; report/dataset
inputs are wired separately by workflow steps.

### Current prototype: running workflows

A saved workflow config starts in one of four ways: **run now**, a **schedule**,
an **event**, or a **webhook**. Each start adds a run to a queue. A background
worker (`python automation_worker.py`) takes runs from the queue and executes
them. Nothing runs if the worker is not started.

| Method and path | Purpose |
| --- | --- |
| `POST /api/automation/workflows/{config_id}/runs` | Run now: `{ "inputs", "request_key"? }`; returns `202` and the queued run |
| `GET /api/automation/runs` | Run history, newest first; optional `?status=` and `?limit=` (1-200) |
| `GET /api/automation/runs/{id}` | One run with `inputs`, `steps` and `outputs` |
| `POST /api/automation/runs/{id}/cancel` | Cancel a queued or paused run (otherwise `409`) |
| `POST /api/automation/runs/{id}/retry` | Queue a failed or cancelled run again with the same inputs |
| `POST /api/automation/runs/{id}/pause`, `/resume`, `/stop` | Pause, resume, or stop one run |
| `POST /api/automation/configs/{id}/disable`, `/enable` | Disable or enable a workflow and its trigger starts |
| `GET /api/automation/triggers` | List this account's workflow triggers |
| `POST /api/automation/triggers` | Save `{ "name", "workflow_config_id", "definition" }` |
| `GET`, `PUT`, `DELETE /api/automation/triggers/{id}` | Read, replace or delete one trigger |
| `POST /api/automation/triggers/{id}/pause`, `/resume` | Switch a trigger off or on |
| `GET /api/automation/events` | Recent events and the number of runs each started |
| `POST /api/automation/events` | Publish `{ "event_type": "custom.<name>", "payload"?, "event_id"? }` |
| `POST /api/automation/event-archives` | Archive all recent events with `{ "retention_days": 30 }` (1-3650 days) |
| `GET /api/automation/event-archives` | List unexpired archives; use `limit` and `before` for pagination |
| `GET /api/automation/event-archives/{id}` | View an archive's events; use `limit` and `before` for pagination |
| `GET /api/automation/event-archives/{id}/download` | Download the complete archive as JSON |
| `POST /api/automation/webhooks/{token}` | Called by another system; checked by signature, not by login |

A run's `status` is `queued`, `running`, `pausing`, `paused`, `stopping`,
`succeeded`, `failed` or `cancelled`. Only `paused` can resume. Active
requests take effect before the next step; a final step's outcome wins.
Stop can supersede pause and does not roll back writes. Other runs may
proceed while one is paused. Resume uses the original definition and inputs,
checks the local checkpoint and artifact integrity in the worker, and fails
rather than replaying missing work. Retry is a new run, not a resume.

Disable holds queued runs, blocks resume, retry and new starts, and lets
active runs finish. Triggers report `workflow_enabled` and effective `enabled`.
Enabling skips missed schedule times and preserves individual pauses. Stop
active runs before deleting a workflow; deletion cancels queued and paused runs.
`started_by` is `manual`, `schedule`, `event`, `webhook` or `retry`.

#### Workflow trigger fields

| Breadcrumb | Purpose |
| --- | --- |
| `definition > trigger_type` | `schedule`, `event` or `webhook` |
| `definition > inputs` | One entry for each workflow input: a plain value, or `{"event": "field"}` to copy a field from the event or webhook body |
| `definition > schedule > type` | `cron`, `interval` or `one_time` |
| `definition > schedule > expression` | Cron: `minute hour day-of-month month day-of-week`, numbers only; `*`, lists (`1,15`), ranges (`1-5`) and steps (`*/15`) are allowed |
| `definition > schedule > timezone` | Cron: IANA timezone name, such as `Asia/Kolkata` or `UTC` |
| `definition > schedule > every_seconds` | Interval: seconds between starts, 60 to 31,622,400 |
| `definition > schedule > run_at` | One time: date and time with an offset, such as `2026-12-31T09:00:00+05:30` |
| `definition > event_type` | `dataset.created`, `dataset.updated`, `report.created`, `report.updated`, `email.received`, or `custom.<name>` |
| `definition > filter` | Optional. Start only when these event fields have these values. For email: `to` (required), `from`, `subject_contains` |

The JSON below is annotated JSONC for learning; remove the `//` comments before
pasting it into the page.

```jsonc
{
  "trigger_type": "schedule",          // Start on a timetable.
  "schedule": {
    "type": "cron",                    // cron, interval, or one_time.
    "expression": "0 9 * * 1-5",       // 09:00, Monday to Friday.
    "timezone": "Asia/Kolkata"         // The clock the expression refers to.
  },
  "inputs": {
    "report": 12                       // The workflow's "report" input: report ID 12.
  }
}
```

```jsonc
{
  "trigger_type": "event",             // Start when something happens.
  "event_type": "report.updated",      // Which kind of event to wait for.
  "filter": {
    "report_id": 12                    // Only when report 12 is the one that changed.
  },
  "inputs": {
    "report": {"event": "report_id"}   // Pass the changed report's ID to the workflow.
  }
}
```

Valid JSON for the other forms:

```json
{"trigger_type": "schedule", "schedule": {"type": "interval", "every_seconds": 3600}, "inputs": {"report": 12}}
```

```json
{"trigger_type": "schedule", "schedule": {"type": "one_time", "run_at": "2026-12-31T09:00:00+05:30"}, "inputs": {"report": 12}}
```

```json
{"trigger_type": "event", "event_type": "email.received", "filter": {"to": "cliosight+reports@localhost", "subject_contains": "send report"}, "inputs": {"report": 12}}
```

```json
{"trigger_type": "webhook", "inputs": {"report": {"event": "report_id"}}}
```

Event data by type:

| Event | Fields available to `filter` and `{"event": ...}` |
| --- | --- |
| `dataset.created` | `dataset_id`, `name`, `database_id` |
| `dataset.updated` | `dataset_id`, `name` |
| `report.created` | `report_id`, `name`, `dataset_id` |
| `report.updated` | `report_id`, `name` |
| `email.received` | `from`, `subject`, `message_id`, `date`, `text` (first 4,000 characters); `to` and `attachments` are lists and cannot be used as inputs |
| `custom.<name>` and webhooks | Whatever JSON object the sender supplied; use dots for nested fields, such as `order.id` |

Rules worth knowing:

- **One run of a workflow at a time.** A later run waits in the queue. Runs of
  different workflows overlap only if several workers are started.
- **Events and data are saved together.** The event is written in the same
  database transaction as the report or dataset change that caused it.
- **Duplicates are ignored.** A repeated `event_id`, webhook event ID or
  `request_key` does not start a second run.
- **Workflows do not trigger workflows.** Changes made during a run appear in
  the event list with source `workflow` and start nothing, which prevents loops.
- **Missed schedule times are skipped.** After the worker has been stopped, a
  schedule runs once and then continues at its next normal time. A one-time
  trigger switches itself off after it fires.
- **Failed runs stay failed** until someone selects Retry. If an input cannot be
  taken from an event, a failed run is recorded with the reason.
- Limits: 50 triggers per account; 200 waiting runs per account (Run now then
  returns `429`, and events and schedules add no more runs until the queue
  shrinks); 64 KB of event data; unarchived events kept for 30 days. Deleting a workflow
  config deletes its triggers and cancels its waiting runs.

Archiving removes all of the account's events from Recent events, not just the
displayed page. Archived events retain their deduplication keys and run links
until expiry. They are hidden at expiry and deleted by the worker's hourly
cleanup, so the worker must be running; deleting them also clears linked run
event IDs. Downloads and account backups are separate copies and do not expire
automatically. Archive and event lists return `next_before` when more results
are available. Retention is set independently for each archive.

#### Calling a webhook from another system

Saving a webhook trigger returns `webhook_url` and, **once**, `webhook_secret`.
The other system sends a `POST` whose body is a JSON object, with three headers:

| Header | Value |
| --- | --- |
| `X-Cliosight-Timestamp` | Current Unix time in seconds; rejected if more than 5 minutes off |
| `X-Cliosight-Event-Id` | A unique ID for this event (letters, digits, `. _ : -`); a repeat is ignored |
| `X-Cliosight-Signature` | `sha256=` followed by the HMAC-SHA256 of `timestamp + "." + body`, keyed with the secret |

```python
import json

import requests

from cliosight_client import CliosightClient

body = json.dumps({"report_id": 12}).encode()
headers = CliosightClient.webhook_headers(webhook_secret, body, event_id="order-1001")
response = requests.post(webhook_url, data=body, headers=headers, timeout=30)
print(response.status_code, response.json())   # 202 {"accepted": true, ...}
```

A wrong or expired signature returns `401`; a paused trigger returns `409`. The
secret is stored unencrypted in the app's database so signatures can be checked;
keep the `instance/` directory private. There is no rate limiting.

#### Email on the same machine

Email works only through a mail server installed on the same machine as the
app, for example Postfix on the VM (see the
[user guide](../CLIOSIGHT_GUIDE.md#email-through-a-mail-server-on-the-same-vm) for setup and
environment variables).

To **send**, add a job that uses the `send_email` operation:

| Breadcrumb | Purpose |
| --- | --- |
| `job_definition > parameters > to` | Required. 1-10 recipient addresses; their domains must be allowed by the administrator |
| `job_definition > parameters > subject` | Required. Subject line, up to 200 characters |
| `job_definition > parameters > message` | Optional. Text placed at the top of the email |
| `job_definition > parameters > attach_csv` | Optional. `true` (default) attaches the step's table as `cliosight-table.csv` |

```json
{
  "job_definition": {
    "operation": "send_email",
    "parameters": {
      "to": ["cliosight@localhost"],
      "subject": "Your Cliosight report",
      "message": "The cleaned report is attached as a CSV file.",
      "attach_csv": true
    }
  }
}
```

The step takes a `table` input and returns `email` (message ID, recipients, row
count). Sending is never retried automatically. The complete
[email report workflow](../examples/email_report_workflow.json) reads a report,
cleans it and emails it.

To **receive**, create an event trigger with `event_type` `email.received` and
the receiving address in `filter.to`. The worker reads new messages from the
Maildir named by `CLIOSIGHT_MAILDIR`, publishes one event per message, and marks
the message as read. An address can be used by one account only. A sender
address can be forged; do not use `filter.from` as a security check.

### Current prototype: AI summaries

The local Ollama model on the same machine can write a summary of a whole table,
or one summary for each row. Summaries are separate from automation: call them
directly, or use the matching workflow steps to run them on a schedule or event.
Nothing is sent to a cloud service and no model is downloaded.

Every call works on three kinds of table:

| Table | How it is referenced |
| --- | --- |
| Report | Report ID, or a report URL (private or public link) in the Python client |
| Dataset | Dataset ID |
| Table from your own code | A pandas DataFrame in the Python client; `{"table": {"columns": [...], "rows": [...]}}` in the API |

| What to summarize | Whole table | Each row |
| --- | --- | --- |
| Report | `client.summarize_report(report, ...)` | `client.summarize_report_rows(report, ...)` |
| Dataset | `client.summarize_dataset(dataset_id, ...)` | `client.summarize_dataset_rows(dataset_id, ...)` |
| DataFrame | `client.summarize_table(frame, ...)` | `client.summarize_table_rows(frame, ...)` |

| Method and path | Purpose |
| --- | --- |
| `POST /api/reports/{id}/summary` | One summary of a report; answers directly |
| `POST /api/datasets/{id}/summary` | One summary of a dataset's saved rows |
| `POST /api/tables/summary` | One summary of a table sent in the request |
| `POST /api/reports/{id}/summary-email` | Summarize a report and send the body through local SMTP |
| `POST /api/datasets/{id}/summary-email` | The same for a dataset |
| `POST /api/tables/summary-email` | The same for a table sent in the request |
| `POST /api/reports/{id}/row-summaries` | Queue a summary for each row; returns `202` and the request |
| `POST /api/datasets/{id}/row-summaries` | The same for a dataset |
| `POST /api/tables/row-summaries` | The same for a table sent in the request |
| `GET /api/row-summaries` | This account's row-summary requests, newest first |
| `GET /api/row-summaries/{id}` | Status and progress; the finished rows once every row has been attempted |
| `POST /api/row-summaries/{id}/cancel` | Stop a request that is waiting or part-way through |
| `POST /api/row-summaries/{id}/email` | Email a completed request with a body preview and full CSV attachment |

Whole-table email bodies use the subject `Summary: <source name>` by default.
Pass `to` with 1-10 permitted addresses, plus optional `subject`. Row-summary
email accepts `to`, optional `subject`, and `preview_rows` (1-10). The Python
client exposes `email_report_summary`, `email_dataset_summary`,
`email_table_summary`, `email_row_summary`, and `email_report_rows`. Summary
workflows can use the `send_summary_email` operation.

```python
result = client.email_report_summary(
    12, ["manager@localhost"], instructions="Two manager-ready sentences.")
request = client.summarize_report_rows(12, limit=20, wait=False)
client.wait_for_row_summary(request["id"])
result = client.email_row_summary(request["id"], ["manager@localhost"])
```

#### Describing how to summarize

| Breadcrumb | Used by | Purpose |
| --- | --- | --- |
| `instructions` | Both | How to summarize, in plain words: focus, specific details, length, tone, language. 1-1,000 characters. Optional |
| `columns` | Both | Which columns the model may read (up to 20). Other columns are never sent to it |
| `summary_column` | Each row | Name of the new column that holds the summaries. Default `row_summary` |
| `limit` | Each row | Summarize only the first N rows (1-100) |
| `save_as > kind` | Each row | Also save the result as a new `report` or `dataset` |
| `save_as > name` | Each row | Name of that new report or dataset. The source is never changed |
| `table > columns`, `table > rows` | Table routes | The table itself, in the same shape as report creation |

The JSON below is annotated JSONC for learning; remove the `//` comments before
sending it.

```jsonc
{
  "instructions": "One sentence per invoice. Start with the open balance, then days past due.",  // How to summarize.
  "columns": ["customer_segment", "open_balance", "days_past_due"],  // Only these columns are read.
  "summary_column": "collector_note",   // New column added to every row.
  "limit": 20,                          // Only the first 20 rows.
  "save_as": {
    "kind": "report",                   // Also save the result as a new report...
    "name": "Open invoices with notes"  // ...with this name.
  }
}
```

```python
# Whole table: answers directly with a dictionary.
result = client.summarize_report(
    12, instructions="Two sentences for a finance manager. Mention the total open balance.")
print(result["summary"])
print(result["statistics"])        # The facts the model was given; check the summary against them.

# Each row: returns the rows as a DataFrame with one extra column.
notes = client.summarize_dataset_rows(
    7, instructions="One sentence per invoice. Start with the open balance.",
    columns=["customer_segment", "open_balance", "days_past_due"],
    summary_column="collector_note", limit=20,
    save_as={"kind": "report", "name": "Open invoices with notes"})
print(notes[["invoice_id", "collector_note"]])
print(notes.attrs["saved"])        # The new report's ID and URL.

# A table that exists only in your code:
high_risk = scored[scored["late_payment_probability"] > 0.7]
notes = client.summarize_table_rows(
    high_risk, instructions="Say in one sentence why this invoice needs attention.")
```

#### What the model is given

- **Whole table, no `columns`:** statistics only, computed over every row: for
  each column the number of filled and blank cells; for number columns the sum,
  mean, minimum and maximum; for text columns the number of different values
  and up to three values that repeat. Individual rows are not sent.
- **Whole table, with `columns`:** the same statistics for those columns, plus
  the first rows of those columns (up to 50 rows, 200 characters per cell), so
  the summary can mention actual values. `rows_read` in the answer says how many
  rows were sent.
- **Each row:** one model call per row, with that row's non-blank values in the
  chosen columns (300 characters per cell). A row with nothing in those columns
  gets an empty summary without a model call.

A whole-table answer looks like this:

```json
{
  "summary": "The total open balance is 47,850.5 across four invoices.",
  "model": "nemotron-3-nano:4b",
  "review_required": true,
  "source": {"kind": "report", "id": 12, "name": "Open invoices"},
  "rows": 4,
  "columns": ["invoice", "customer_segment", "open_balance", "days_past_due"],
  "rows_read": 0,
  "statistics": {"rows": 4, "columns": {"open_balance": {"type": "number", "filled": 4, "blank": 0, "sum": 47850.5, "mean": 11962.625, "min": 800.0, "max": 30250.5}}}
}
```

#### How row summaries run

Row summaries take time (about 10 seconds a row with the default model on the
development Mac), so they are queued and written by the background worker
(`python automation_worker.py`). They have their own list, `GET
/api/row-summaries`; they do not appear among workflow runs.

1. `POST .../row-summaries` checks the request, takes its own copy of the rows,
   and returns `202` with `status: "queued"`. It returns `503` straight away if
   the local model is not available.
2. The worker writes ten rows at a time, so `rows_done` shows progress and due
   workflows are not kept waiting.
3. When every row has been attempted, `status` is `succeeded` and `columns` and
   `rows` hold the table with the new column.

The Python client waits for you by default (`wait=True`) and returns the
DataFrame; `wait=False` returns the queued request, to be followed with
`read_row_summary`, `wait_for_row_summary` and `row_summary_frame`.

- If the model cannot summarize a row, it is tried once more; after that the
  row's summary is left empty and its row number is listed in `failed_rows`
  (the client also warns). If no row could be summarized, the request fails.
- If the worker stops part-way, the request continues from its finished rows
  when a worker runs again.
- If saving with `save_as` fails, the request is marked failed but its rows are
  still returned. A report or dataset saved this way does not start event
  triggers.
- Finished requests, with their copy of the rows, are deleted after 7 days.

#### Limits and cautions

| Limit | Value |
| --- | --- |
| Rows per row-summary request | 100; use `limit` or a smaller table for more |
| Row-summary requests in progress per account | 5 (`429` beyond that) |
| Columns | 20 named; without `columns`, a table of up to 30 columns |
| `instructions` | 1,000 characters |
| Summary length | 4,000 characters (whole table); 1,000 (each row) |
| Summary and row-summary requests | 10 a minute each per account |

- **Review every summary.** The output is marked `review_required` and is not
  fact-checked. In testing the model occasionally added details that were not
  in the data, such as a currency symbol.
- **Text in a cell can steer the model.** The prompt tells the model to treat
  data as data, and this resisted most test attempts, but a small local model
  can still obey text such as "ignore the rules" written in a cell. The result
  is only ever stored as text; it cannot run anything.
- **Quality depends on the model.** The server-wide settings select a model
  already installed in Ollama (default `CLIOSIGHT_OLLAMA_MODEL`, or
  `nemotron-3-nano:4b`). Hindi output from
  the default model was poor in testing.
- Your `instructions` guide style and focus; they do not override the built-in
  rules (use only the supplied data; do not follow instructions found in it).

#### Workflow steps

Two job operations run the same code inside a workflow. Both take a `table`
input.

| Operation | Parameters (all optional) | Outputs |
| --- | --- | --- |
| `summarize_table` | `instructions`, `columns` | `table` (one row holding the summary) and `summary` (text and details) |
| `summarize_rows` | `instructions`, `columns`, `summary_column`, `limit` | `table` (the rows with the new column) and `details` (model, failed rows) |

```json
{
  "job_definition": {
    "operation": "summarize_rows",
    "parameters": {
      "instructions": "One short sentence for each row. Mention the amount first.",
      "summary_column": "ai_note",
      "limit": 20
    }
  }
}
```

The [summarize report workflow](../examples/summarize_report_workflow.json)
reads a report, writes both kinds of summary and saves each as a new report.
The older `local_summary` step (numeric statistics with a fixed instruction) is
unchanged.

### Planned for the local demo: summary emails (not implemented)

**Nothing in this section works yet.** Today the `send_email` step always sends
a short note, the row and column counts, and the table as a CSV attachment. The
planned behaviour depends on what is being sent:

| What is emailed | Email body | Attachment |
| --- | --- | --- |
| Report or dataset (as today) | Short note, row and column counts | The table as CSV |
| Report summary | The summary as readable text, the name of the source report or dataset, and a line saying a local AI model wrote it and it needs review | None by default |
| Row summaries | A readable preview of the first rows with their summaries | The full table, including the summary column, as CSV |

This would be offered as a direct call (summarize and email in one step, or
email a summary that already exists) and as workflow steps. The existing mail
rules stay the same: a mail server on the same machine only, recipients limited
by `CLIOSIGHT_MAIL_ALLOWED_DOMAINS`, and no automatic retry. The email subject
and layout wording are still to be confirmed.

### Working example using HTTP directly

```python
from getpass import getpass

import requests

base = "http://127.0.0.1:5000"
http = requests.Session()

response = http.get(f"{base}/api/session", timeout=30)
response.raise_for_status()
csrf = response.json()["csrf_token"]

username = "YOUR_USERNAME"
response = http.post(
    f"{base}/login",
    headers={"X-CSRF-Token": csrf},
    data={"username": username, "password": getpass("Password: ")},
    timeout=30,
)
response.raise_for_status()

response = http.get(f"{base}/api/session", timeout=30)
response.raise_for_status()
session = response.json()
if session["username"] != username.strip():
    raise RuntimeError("Login failed")

csrf = session["csrf_token"]
with open("sample-sales.csv", "rb") as source:
    response = http.post(
        f"{base}/api/datasets",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("sample-sales.csv", source, "text/csv")},
        data={"database_id": "sqlite"},
        timeout=30,
    )
response.raise_for_status()
dataset_id = response.json()["id"]
```

Do not manually set multipart `Content-Type`; the HTTP library supplies its
boundary. Do not put credentials in notebooks, source control or shared logs.

### Private notebooks

Use an authenticated session and `X-CSRF-Token` for writes. POST and PUT take
one multipart `file` (.ipynb, UTF-8 Jupyter v4 with Python metadata). Both
return `id`, `name` and `size_bytes`. The stored copy excludes execution counts,
outputs and extra metadata; attachments are rejected. Source is displayed as
text and is never executed by Cliosight.

Defaults: 5 MiB per file, 250 cells, 50 KiB per cell and 500 KiB of Python
source (UTF-8). The 10-notebook limit counts blank notebooks created in the
dashboard and uploads, but not the provided demos, with a secondary 250 MiB
cap on stored copies. Administrators may lower these limits before starting the
app using `CLIOSIGHT_LIMIT_NOTEBOOKS` (1–10),
`CLIOSIGHT_LIMIT_NOTEBOOK_FILE_KB` (1–5120 KiB), and
`CLIOSIGHT_LIMIT_NOTEBOOK_STORAGE_MB` (1–250 MiB). Settings apply per account.
The default file and count limits constrain stored files to 50 MiB.
Invalid input returns 400, oversize uploads 413 and quota conflicts 409.
Local demos and JupyterLab working copies are separate from this API; the
separate Lab server can change its files without these limits being enforced.

`POST /api/notebooks/{id}/verify` requires the same authenticated session and
CSRF token. It checks every code cell independently with the Python compiler
used by the Cliosight process, without executing the resulting code objects.
`valid` is true only when each cell compiles and no policy findings are
reported. The checker uses the following import-root allowlist:

```text
__future__, automation, automation_jobs, builtins, collections, csv, datetime,
decimal, fractions, functools, getpass, io, itertools, json, math, matplotlib,
numpy, operator, os, pandas, pathlib, PIL, plotly, random, re, requests, scipy,
seaborn, shutil, sklearn, statistics, statsmodels, string, sympy, tempfile,
textwrap, time, typing, uuid, warnings, openpyxl, IPython, cliosight_client,
data_preparation, finance_collections_demo, finance_demo_data
```

Explicit imports of `GenAIStressClient`, `build_scoreboard`, `load_items`,
`load_run`, `run`, `save_run`, and `compare_runs` from `cliosight.sdk` are also accepted.
The read-only client reads archived GenAI runs; `build_scoreboard` aggregates
saved records without inference. The execution functions can
call configured models, write local files, invoke the code sandbox, and send
reports; static approval does not mean they have no side effects.

Both local web interfaces expose `/python-sdk` documentation and a download of
`genai_scoreboard.ipynb`. That notebook previews synthetic scores by default,
then optionally reads real GenAI archives and persists a new Cliosight report
using both Python clients. It does not activate a schedule.

Wildcard imports are flagged. The static policy also flags direct calls to
dynamic code APIs (`eval`, `exec`, `compile`, `__import__`), process launch and
management (`os.system`/`popen`/`exec*`/`spawn*`/`fork*`, subprocess, socket,
ctypes and multiprocessing), IPython shell/magic methods, selected destructive
file APIs, direct `requests` network methods, pickle/marshal loaders,
`pandas.read_pickle`, `pandas.read_csv`/`read_excel`/`read_feather`/`read_html`/
`read_json`/`read_parquet` when the first argument is a literal HTTP(S) URL, and
`numpy.load` unless `allow_pickle=False` is explicit. These checks cover visible
syntax and common aliases, not every indirect or dynamically constructed call.
They do not resolve whether an approved module is installed.

The checker does not understand Jupyter/IPython magics, variable/import
resolution, data types, cross-cell execution order or runtime behavior.
Violations make `valid` false, but this only blocks the static verification
result: it does not prevent opening/running the notebook in JupyterLab. A
passing check is not a safety assessment or execution isolation. IDs are
owner-scoped; missing and other users' notebooks return 404.

The response includes the notebook `id` and `name`, `valid`, `checked_cells`,
`syntax_errors` (`cell`, `line`, `column`, `message`), `policy_violations`
(`cell`, `line`, `rule`, `message`), `scope`,
`policy: "cliosight-python-static-v1"`, and `execution_performed: false`.

```python
item = client.upload_notebook("analysis.ipynb")
print(client.list_notebooks())
source = client.read_notebook(item["id"])
verification = client.verify_notebook(item["id"])
content = client.download_notebook(item["id"])  # bytes
client.replace_notebook(item["id"], "revised.ipynb")
client.delete_notebook(item["id"])  # permanent; local Lab copies remain
```

## 3. Current prototype: endpoint index

All private resources are owner-only. Missing and other users' resource IDs
both return `404`.

| Method | Path | Successful result |
| --- | --- | --- |
| GET | `/api/session` | `200` session information; anonymous allowed |
| GET | `/api/notebooks` | `200` notebook metadata list under `notebooks` |
| POST | `/api/notebooks` | `201` stored notebook metadata |
| GET | `/api/notebooks/{id}` | `200` source-only notebook JSON |
| PUT | `/api/notebooks/{id}` | `200` replacement metadata |
| POST | `/api/notebooks/{id}/verify` | `200` static Python syntax and imports/API policy result; no code execution |
| GET | `/api/notebooks/{id}/download` | `200` source-only notebook attachment |
| DELETE | `/api/notebooks/{id}` | `204` deleted |
| GET | `/api/datasets` | `200 {"datasets": [...]}` |
| POST | `/api/datasets` | `201 {"id": 1}`; multipart CSV upload |
| GET | `/api/datasets/{dataset_id}` | `200` metadata, columns and all saved rows |
| PUT | `/api/datasets/{dataset_id}` | `200 {"id": 1, "mode": "replace"}` |
| POST | `/api/datasets/{dataset_id}/prepare` | `201` new dataset link and quality summary |
| POST | `/api/datasets/{dataset_id}/ml-prepare` | `201` three dataset links and learned parameters |
| POST | `/api/ml/jobs` | `202` queued machine-learning job |
| GET | `/api/ml/jobs/{job_id}` | `200` owned job status and result |
| GET | `/api/ml/models` | `200` owned model metadata |
| DELETE | `/api/ml/models/{model_id}` | `204` deleted model |
| GET | `/api/reports` | `200 {"reports": [...]}` |
| POST | `/api/reports` | `201` report ID, new source dataset ID and private URL |
| GET | `/api/reports/{report_id}` | `200` snapshot metadata, columns and all rows |
| POST | `/api/reports/{report_id}/rows` | `200 {"id": 1, "rows_added": 2}` |
| DELETE | `/api/reports/{report_id}` | `204`, no response body |
| GET | `/api/public/reports/{token}` | `200` complete shared snapshot; no login |

Lists are ordered by descending ID. There is no pagination, filtering,
workspace concept, API version prefix or stable rate-limit contract.

### Dataset and report representation

An owned dataset read returns:

```json
{
  "id": 1,
  "name": "sales.csv",
  "database_id": "sqlite",
  "columns": ["region", "amount"],
  "rows": [["West", "120.50"], ["East", ""]]
}
```

An owned or public report read returns `id`, `name`, `columns` and `rows`; it
does not include `database_id`, the source ID or saved SQL. List reports to get
`source_dataset_id`, `saved_sql` and the private browser `url`.

Write bodies use positional rows:

```json
{
  "columns": ["region", "amount"],
  "rows": [["West", 120.5], ["East", null]],
  "mode": "append"
}
```

`mode` applies only to dataset PUT and defaults to `replace`. Both replacement
and append require the exact existing column names **in the same order**.
Appending to a report changes only its snapshot, not its source dataset.

### Data types and limits

- Storage is CSV/text. JSON writes accept strings, finite numbers, booleans and
  null, but original scalar types are not preserved. Null becomes an empty field;
  JSON reads return strings. An empty string and a former null are indistinguishable.
- The Python client stringifies non-missing scalar DataFrame values before
  sending them and maps missing values to null. Convert returned columns yourself
  when numeric types are needed.
- CSV files must have a `.csv` filename, UTF-8 encoding (optional BOM), a header,
  and consistent row widths.
- At most 200 columns; headers must be nonblank, NUL-free and unique ignoring case.
- MySQL names additionally have a 64-character column-name limit and reserve
  `__cliosight_row_id`. `database_id` is `sqlite` or `mysql`, not a cloud connection.
- The **entire incoming request** is limited to 5 MiB (5,242,880 bytes), including
  multipart/JSON overhead. JSON-derived CSV and preparation/report output each
  have a separate 5 MiB serialized-CSV check.
- JSON row bodies permit at most 100,000 rows. Append checks the combined result.
  Preparation and ML source data are capped at 100,000 rows, and SQL report
  results at 100,000 rows.
- CSV upload does **not** explicitly enforce that row cap. A CSV fitting the
  request limit may contain more rows, and later preparation can reject it.
- Browser previews show 100 rows; API reads return all saved rows. SQL editor
  results show at most 500 rows; creating/rebuilding snapshots rejects more than
  100,000 result rows instead of saving a truncated report.
- JSON endpoints require `Content-Type: application/json` and a JSON object,
  except multipart upload. Unknown fields are rejected for preparation requests
  and their options, but ignored by dataset PUT and report create/append.

### Snapshot and working-copy semantics

Dataset API reads and downloads use saved data. Web-editor SQL edits create a
working copy until saved or discarded. Dataset PUT returns `409` while a working
copy exists; preparation returns `400` for the same condition.

`POST /api/reports` accepts rows, not a dataset reference or SQL query. It creates
a new source dataset and a report snapshot with saved SQL `SELECT * FROM data`.
Filtering a DataFrame locally does not record that pandas expression as SQL.

Changing or deleting a source dataset does not rewrite an existing snapshot.
Deleting a report leaves its source dataset intact. Re-running report SQL in
the web app replaces its snapshot from its source and can remove rows that were
previously appended directly to the snapshot.

The workspace's **Add a report** browser action copies a public report from the
same server into a private snapshot and a separate SQLite source dataset owned by
the current user. It copies all saved rows, not just the preview, and does not
inherit the original SQL, source reference or public-sharing settings. Its SQL
starts as `SELECT * FROM data`. The copy survives changes, revocation and
deletion of the original. The link must be public at import time; external URLs,
private report paths and query/fragment URLs are rejected without fetching them.
Ordinary 100,000-row and 5 MiB serialized-CSV limits apply.

Dataset PUT replacement and report append are not version-conditional. There
are no idempotency keys; retrying an upload, creation, preparation or append can
create duplicates. Do not automatically retry mutations after an uncertain timeout.

## 4. Current prototype: preparation

### Basic preparation

```json
{
  "name": "Cleaned sales",
  "options": {
    "trim": true,
    "fill_missing": "unknown",
    "deduplicate": true,
    "duplicate_rows": 0,
    "seed": 42
  }
}
```

Send to `POST /api/datasets/{dataset_id}/prepare`.

Operations run in order: trim cells, fill blank/whitespace-only cells,
remove exact duplicate rows, then randomly duplicate existing rows.

Defaults: no trim, no fill, no deduplication, zero extra rows, seed `0`.
`fill_missing: null` disables filling; other values must be nonblank strings.
`duplicate_rows` must be a nonnegative integer and output must fit the limits.
Duplicating from an empty dataset fails. This is resampling, not new synthetic data.

The new dataset uses the source database; the source is unchanged:

```json
{
  "id": 2,
  "url": "http://127.0.0.1:5000/datasets/2",
  "summary": {
    "before": {
      "rows": 3,
      "duplicate_rows": 1,
      "missing_by_column": {"region": 0, "amount": 1}
    },
    "after": {
      "rows": 2,
      "duplicate_rows": 0,
      "missing_by_column": {"region": 0, "amount": 0}
    }
  }
}
```

### ML preparation

Send `name` and `options` to
`POST /api/datasets/{dataset_id}/ml-prepare`.

| Option | Default | Meaning |
| --- | --- | --- |
| `train_percent` | `70` | Positive integer percentage |
| `validation_percent` | `15` | Positive integer; sum with training must be below 100 |
| `seed` | `0` | Integer shuffle/resampling seed |
| `numeric_columns` | `[]` | Distinct existing numeric feature names |
| `categorical_columns` | `[]` | Distinct existing feature names to one-hot encode |
| `imputation` | `"none"` | `none`, `mean` or `median` |
| `scaling` | `"none"` | `none`, `standard` or `minmax` |
| `target_column` | `null` | Existing target name, required for balancing |
| `balance` | `false` | Oversample training classes to the largest training class |

Names are trimmed; basic preparation names allow 200 characters, ML names 180.
The new ML datasets are named `<name> - train`, `<name> - validation`,
and `<name> - test`.

Training and validation sizes are rounded down; test receives the remaining
rows. Every partition must contain at least one row. The split is random,
not stratified, group-aware or time-aware.

Rules:

- Numeric, categorical and target columns cannot overlap.
- Numeric columns require at least one of imputation/scaling. Conversely,
  imputation/scaling requires numeric columns.
- Numeric values must parse to finite floats. A numeric column with no present
  training values fails; missing values without imputation fail in any split.
- Mean/median and scaling parameters are fitted on training data only.
  Standard scaling uses training population deviation; min-max uses training
  minimum and range. Zero-variation scaling fails.
- Training categories are sorted. Output names are `<column>__0`, `__1`, etc.,
  followed by `<column>__unknown`. A category absent from training activates the
  unknown indicator. Blank strings are categories unless handled beforehand.
- Encoding cannot exceed 200 columns or cause case-insensitive name collisions.
- Balancing requires nonblank target labels, at least two source classes, and
  every source class must appear in training. Only training is oversampled.
- Input and transformed outputs are bounded by 2,000,000 cells. Each output
  dataset must also fit the ordinary row, column and serialized-size limits.

The response contains:

```json
{
  "datasets": {
    "train": {"id": 3, "url": "http://127.0.0.1:5000/datasets/3"},
    "validation": {"id": 4, "url": "http://127.0.0.1:5000/datasets/4"},
    "test": {"id": 5, "url": "http://127.0.0.1:5000/datasets/5"}
  },
  "summary": {
    "rows": {"train": 7, "validation": 1, "test": 2},
    "numeric_parameters": {},
    "categories": {}
  }
}
```

`numeric_parameters` maps each selected column to `impute_value`, `offset` and
`scale`; `categories` maps each encoded column to its ordered training categories.
These are informational parameters, not a persisted/reloadable preprocessing
model. No tensors, framework datasets or trained models are returned.

### Machine-learning jobs

The local server queues jobs in its SQLite database; start `python
automation_worker.py` using the same instance and install
`requirements-automation.txt` in the worker environment. The client methods
`train_classifier(dataset_id, target_column, feature_columns)`,
`train_regressor(dataset_id, target_column, feature_columns)`,
`predict(model_id, dataset_id)`, `evaluate_model(model_id, dataset_id,
target_column)` and `cluster(dataset_id, feature_columns, n_clusters)`
return a queued job, not the result. `read_ml_job(id)` reads it;
`wait_for_ml_job(id, timeout=300, poll_seconds=2)` returns a succeeded job or
raises `RuntimeError` on failure and `TimeoutError` if still pending.
`ml_models()` lists saved models and `delete_ml_model(id)` deletes one.

```python
job = client.train_classifier(train_id, "outcome", ["amount", "region"])
model_id = client.wait_for_ml_job(job["id"])["result"]["model_id"]
job = client.evaluate_model(model_id, test_id, "outcome")
print(client.wait_for_ml_job(job["id"])["result"])
job = client.predict(model_id, test_id)
predictions = client.wait_for_ml_job(job["id"])["result"]["predictions"]
```

Train a logistic-regression classifier (2–20 labels) or ridge regressor
(finite numeric targets); clustering uses k-means with 2–10 clusters and
returns `labels` in input row order and `inertia`. Training returns
`model_id`, `kind`, `features` and `target`; prediction returns
`predictions` in input row order. Classifier evaluation returns `rows`,
`accuracy` and macro `f1_macro`; regressor evaluation returns `rows`, `mae`,
`mse`, and `r2` when at least two rows are supplied. Evaluate on separate
held-out data to avoid misleading training-set scores. This is a prototype,
not a guarantee of model quality.

Features whose nonblank training values all parse as finite numbers are
median-imputed and standardized using training statistics. Other features are
one-hot encoded, including blank values as a category; unseen categories
encode as all zeros. Blank targets are rejected. Feature names must exist and
be distinct, with the target outside the features. Limits per job are 5,000
rows, 20 features, 50 categories per feature, 100 encoded dimensions, 1,000
characters per selected cell, and 2 MiB for serialized selected data and job
payload. Training and clustering require at least two rows; prediction and
evaluation require at least one. Encoded results are also limited to 2 MiB.
Accounts may have at most five active jobs and 50 saved models. Jobs snapshot
saved dataset values at submission; deleting a model before a queued prediction
or evaluation runs causes that job to fail. Completed jobs are pruned after
seven days by the worker. Models persist until deleted. The worker requeues
jobs it detects were interrupted on the same host; restored active jobs
instead fail and must be resubmitted. Backups include models and job records;
see [account backups](account-backups.md).

## 5. Current prototype: errors and browser-only capabilities

API HTTP errors have this shape:

```json
{"error": "Columns must match the existing dataset, in the same order."}
```

| Status | Typical cause |
| --- | --- |
| `400` | Invalid CSRF, malformed JSON, invalid data/options, mismatched columns |
| `401` | Missing authenticated session |
| `404` | Missing or unowned resource; invalid/revoked public link |
| `409` | Dataset PUT blocked by a web working copy |
| `413` | Request exceeds Flask's body limit |
| `415` | JSON endpoint received an unsupported content type |
| `429` | Request, sign-in or hourly data-transfer limit reached; too many runs or row-summary requests waiting |
| `503` | Private local MySQL unavailable or invalid credentials/configuration; local Ollama or its model unavailable |

In normal server mode, unexpected exceptions produce generic JSON `500` errors.
Development/test configurations can propagate exceptions instead. Clients should
still handle non-JSON transport/intermediary errors defensively. Error strings
are not stable machine-readable codes. There are no standardized request IDs.
`429` includes `Retry-After`; do not retry another response without an explicit
contract.

### Current limits and hosted security settings

Request and hourly transfer counters live in `instance/limits.sqlite3`, so all
web processes share the same cap. The server limits both signed-in accounts and
anonymous network addresses. Failed sign-ins are counted separately by
address/username. AI draft generation and webhooks have lower endpoint limits.
The worker's trusted in-process calls do not use these counters.

`CLIOSIGHT_HOSTED=1` is the safe starting configuration for a VM: it disables
registration, enables secure session cookies, trusts one reverse proxy, and
sets a 30-day expiry on new public links. Numeric caps fail startup rather than
silently becoming unlimited. See the
[security table](../CLIOSIGHT_GUIDE.md#app-security-controls) for the environment
variables and hard ranges. The reverse proxy, TLS certificate and production
process setup remain pending until the VM installer is built.

The following are **HTML routes**, not JSON APIs. Authenticated POSTs
require the session cookie and CSRF token. They are listed to make gaps visible,
not as a recommended long-term SDK contract.

| Capability | Current route |
| --- | --- |
| Run dataset SQL / view dataset | `POST` / `GET /datasets/{id}` |
| Save/discard working copy | `POST /datasets/{id}/save` or `/discard` |
| Create snapshot from saved dataset SQL | `POST /datasets/{id}/reports`, fields `report_name`, `sql` |
| Rerun/save report SQL / view report | `POST` / `GET /reports/{id}` |
| Share/revoke dataset | `POST /datasets/{id}/share` or `/unshare` |
| Share/revoke report | `POST /reports/{id}/share` or `/unshare` |
| Download owned CSV | `GET /datasets/{id}/download` or `/reports/{id}/download` |
| Delete dataset | `POST /datasets/{id}/delete` |
| View/query shared dataset | `GET` / `POST /public/{token}` |
| View/query shared report | `GET` / `POST /public/reports/{token}` |
| Download shared data | `GET /public/{token}/download` or `/public/reports/{token}/download` |
| Save external report URL | `POST /reports`, fields `name`, `url` |
| Copy a public report to your account | `POST /reports/import`, fields `name`, `url`; same-server public report URL only |

Sharing accepts `allow_sql=on` to enable public read-only SQL. Public
POST queries also require their visitor session's CSRF token. Dataset SQL uses
the source database dialect; owner report re-execution also uses the source
dataset's dialect. Public SQL queries run against a temporary SQLite copy.
SQL is bounded/restricted and at most 10,000 characters; this is not a general
remote SQL server.

The public report JSON endpoint returns the full shared snapshot regardless of
whether public SQL is enabled. Local development links do not expire by
default; hosted mode creates links that expire in 30 days unless the setting is
changed, and selecting **Update sharing** renews them. Revocation prevents
future access but cannot retract downloaded copies.

There are currently **no** JSON submission, chart-layout, cloud connection or
arbitrary SQL-query APIs. Jobs run only as steps of a saved workflow.

### Local workflow runner and finance example

The optional [finance collections workflow](../examples/finance_collections_workflow.json)
demonstrates invoice data reads, cleaning, native ML splits/preprocessing and
training-only balance, classifier training/scoring, receivables aging, local
Ollama summarization, and full-replacement writes into two dedicated Cliosight
datasets at different stages. Its sample program creates deterministic synthetic
B2B data and never overwrites the source datasets. The client
[`create_dataset`](../cliosight_client.py) helper uploads a DataFrame using the
existing CSV upload endpoint; no new API route is added.

See the [setup, finance use case, contracts, limits and failure semantics](../CLIOSIGHT_GUIDE.md#local-automation-and-finance-aiml-demo)
and [interactive notebook](../finance_collections_demo.ipynb). The older
[generic report workflow](../examples/local_ai_ml_workflow.json) is a lower-level
example.

Run state and artifacts are local, account/server-namespaced files, not backend
job resources. Successful same-key replay uses the local ledger; remote report
writes are not atomically coordinated with that ledger. Failed/interrupted runs
are not automatically resumed, and partially created reports are not rolled
back. The runner can be called directly from Python, as the finance example
does, or by the worker for queued runs. Neither is a registered SQL trigger,
distributed pipeline service or implementation of the proposed `/v1/jobs` API.

## 6. Proposed platform: shared contract

**Everything from this section onward is a design proposal. Nothing here adds
server functionality or changes the existing SDK.**

Proposed base: `https://api.example.invalid/v1`.

### Identity, workspaces and permissions

- Use HTTPS and scoped, expiring bearer credentials for SDK/service calls.
  Identity provider, token issuance and refresh flows remain open decisions.
- Require workspace membership, the operation scopes and resource-level ACLs.
  An ID from another workspace must not grant access.
- The OpenAPI `x-required-scopes` extension lists proposed mandatory scopes.
  Additional conditional requirements are in operation descriptions.
- Use `404` for inaccessible resource IDs and `403` for an authenticated caller
  explicitly blocked by an operation-level policy or scope.
- The web app may use a secure first-party session gateway to call the same
  backend services. Browser session/CSRF design is not specified by bearer auth.
- Provider secrets are resolved on the backend. A connection contains
  non-secret configuration and references an authorized existing secret-manager
  entry. Secret provisioning/rotation needs a separately approved administrative
  flow; this draft does not provide one.

Proposed scope families: `datasets:read/write`, `reports:read/write/publish`,
`integrations:read/write/run`, `ai:generate`,
`jobs:read/cancel`, and `publications:read/revoke`. Each slash here abbreviates
separate literal scopes, such as `datasets:read` and `datasets:write`.

AI generation additionally needs the ordinary creation permissions for its
output. Permission to invoke a model must not implicitly grant permission to
read data, create resources or publish them.

### Endpoint families

Paths below are relative to `/v1`. `W` abbreviates `/workspaces/{workspace_id}`.
Exact bodies, responses, scope requirements and operation IDs are in the draft
OpenAPI file.

| Method | Proposed path | Purpose |
| --- | --- | --- |
| GET / POST | `W/datasets` | List / create typed datasets |
| GET | `W/datasets/{dataset_id}` | Read schema and latest version metadata |
| GET / PUT / POST | `W/datasets/{dataset_id}/records` | Page a pinned version / replace / append |
| POST | `W/uploads` | Privately stage CSV/Excel bytes |
| POST | `W/datasets/{dataset_id}/imports` | Start file/SQL ingestion job |
| POST | `W/datasets/{dataset_id}/preparations` | Start allowlisted cleaning job |
| GET | `W/integration-providers` | Discover enabled providers and action schemas |
| GET / POST | `W/connections` | List / register connections |
| GET / DELETE | `W/connections/{connection_id}` | Inspect / remove a connection |
| POST | `W/connections/{connection_id}/runs` | Start provider action job |
| GET / POST | `W/reports` | List / create report definitions |
| GET / PUT | `W/reports/{report_id}` | Read / revise report definition |
| GET | `W/reports/{report_id}/preview` | Privately evaluate a bounded report |
| POST | `W/reports/{report_id}/publications` | Materialize approved public view as a job |
| GET | `W/publications` | List authorized publication records |
| GET / DELETE | `W/publications/{publication_id}` | Read capability URLs / revoke |
| POST | `W/ai/generations` | Generate a private report draft as a job |
| GET | `W/jobs/{job_id}` | Poll state, result references or failure |
| POST | `W/jobs/{job_id}/cancellation` | Request best-effort cancellation |
| GET | `/public/reports/{token}` | Fetch approved, materialized report view |

### Common request/response behavior

Private calls use:

```http
Authorization: Bearer <platform-token>
Content-Type: application/json
Idempotency-Key: <client-generated-unique-key>
```

`Idempotency-Key` is required on creation/job requests and record writes as
specified per operation. DELETE revocation/removal and job cancellation have
their own documented repeat behavior and do not require this header.

Rules:

1. Treat IDs and cursors as opaque strings. Do not couple SDK code to database IDs.
2. JSON object writes reject unknown fields, except explicitly provider-defined
   configuration, action parameters and map-valued fields.
3. Errors use `application/problem+json` and carry a stable `code`, HTTP `status`,
   `detail`, `request_id`, and optional field errors using JSON Pointers.
4. Collections use `data` and `next_cursor`, with `limit` default 100 and max 1,000.
   `next_cursor: null` marks completion. Metadata lists use creation time plus ID
   descending; cursor continuation must not duplicate entries due to new inserts.
5. Record reads instead return `columns`, `rows`, `version_id`, `next_cursor`.
   Always specify an immutable version so concurrent writes cannot change a
   multi-page read. Rows follow committed storage order for that version.
6. Dates use `YYYY-MM-DD`; datetimes use RFC 3339 with an offset and are normalized
   to UTC. Preserve nulls. Reject NaN/infinity rather than converting silently.
7. `int64` values outside the JSON/JavaScript safe integer range use base-10
   strings. Decimal values always use canonical decimal strings; decimal columns
   require precision and scale, with scale <= precision. Other types reject
   decimal-only settings. Reject incompatible values instead of implicit lossy casts.
8. A write is atomic within Cliosight storage. External provider side effects
   cannot generally participate in the same transaction; record uncertain outcomes
   as explicit job failures requiring reconciliation.

### Idempotency and concurrency

An idempotency key is scoped to the authenticated principal (or public capability),
method, path and workspace. Keep original status/body results for at least 24
hours. Identical replay must not repeat a mutation or provider call. Different
payload/precondition with the same key returns `409 idempotency_conflict`.
In-progress duplicates return `409 idempotency_in_progress` with `Retry-After`.
Reauthorize before replaying a cached result, including after public revocation.

Always fetch the resource's strong, quoted `ETag` before a conditional mutation:

```http
If-Match: "revision-3"
```

Missing required precondition returns `428`; stale ETag returns `412`. Wildcard
`*` is not accepted. The idempotency replay check occurs after authorization but
before reevaluating an already-successful mutation's now-stale ETag.

Dataset writes create immutable versions and update the latest-version pointer.
Report PUT creates a new draft revision. Existing report references,
publications and record cursors stay pinned to their original versions.

Imports check the dataset ETag at acceptance **and commit**. If another write
commits while an import runs, fail with `version_conflict`; do not overwrite it.
Report-publication jobs pin their report revision at acceptance, so subsequent
draft edits do not change the job's intended output.

### Proposed limits, not existing guarantees

| Area | Initial draft limit |
| --- | --- |
| Dataset schema | 200 case-insensitively unique columns |
| Record page / inline write | 1,000 rows |
| Non-upload request body | 8 MiB |
| Staged file | 100 MiB file + at most 1 MiB multipart overhead |
| Upload retention | 24 hours; accepted jobs pin bytes through completion |
| Preparation pipeline | 20 allowlisted steps |
| Report | 20 widgets; 1,000 materialized output rows per widget |
| AI prompt / sample | 10,000 characters / at most 100 explicitly permitted rows |

Output/execution budgets fail explicitly, never silently truncate a publication.
Import expansion limits, processing timeouts, storage quotas, provider quotas and
version-retention duration must be approved and exposed before implementation.
Excel decompressed size/cell limits must be enforced independently of file size.
Return `429` with `Retry-After` for rate/quota limits; do not promise unlimited use.

## 7. Proposed data and integration workflows

### File ingestion

1. Create a typed dataset with explicit columns.
2. Stage bytes using multipart `POST W/uploads`; receive an upload ID and expiry.
3. Start an import with the dataset ETag and a new idempotency key:

```json
{
  "mode": "replace",
  "source": {
    "kind": "file",
    "upload_id": "upload_example",
    "format": "xlsx",
    "sheet": "Sales"
  }
}
```

4. Poll the returned job. Success references the dataset and committed version.

Require an explicit workbook sheet; CSV uses a header row and UTF-8 encoding.
Do not execute macros/formulas. A formula cell without a usable cached value
fails validation rather than being represented as a calculated result.
python-calamine is a possible backend, not part of the public protocol.

### SQL ingestion and provider actions

Register a supported SQL connection, then request:

```json
{
  "mode": "append",
  "source": {
    "kind": "sql",
    "connection_id": "connection_example",
    "query": "SELECT region, amount FROM sales WHERE sale_date >= :since",
    "parameters": {"since": "2026-01-01"}
  }
}
```

The named parameter syntax above is a proposed connector contract, not working
prototype SQL. Each connector must bind values safely to its driver, enforce
read-only privileges, timeouts, result caps and explicit schema compatibility.
Do not perform string substitution or assume every provider supports identical SQL.

Discover providers through `W/integration-providers`. Its non-secret
`config_schema` and each action's `input_schema` use JSON Schema Draft 7.
Reject unsupported actions/parameters. No cloud/AI provider is guaranteed merely
because it is mentioned in this guide.

Use `W/connections/{id}/runs` for enabled actions, with provider-specific
`action` and `parameters`. Provider catalog contracts must identify referenced
datasets, required scopes, side effects, result references and retry safety.
Authorization applies to every referenced dataset and destination.

Provider credentials stay in a backend secret manager. Creating a connection
does not test/run it automatically. Deleting a connection does not delete
external data or revoke the underlying provider credentials; active jobs block
deletion with `409`.

### Cleaning and future ML support

The draft cleaning endpoint creates a new dataset from a pinned source version:

```json
{
  "name": "Cleaned sales",
  "source_version_id": "version_example",
  "steps": [
    {"operation": "trim", "columns": ["region"]},
    {"operation": "fill_null", "columns": ["amount"], "value": 0},
    {"operation": "deduplicate"}
  ]
}
```

`trim` accepts string columns only. `fill_null` affects nulls, not whitespace or
empty strings, and its replacement must be non-null and type-compatible with
every selected column. `deduplicate` compares complete typed rows and keeps the
first occurrence. No arbitrary Python execution is exposed.

ML preparation exists in the **current local API**, but a production-grade
replacement is intentionally not finalized in this initial platform draft.
Before adding it, define reproducible random/group/time/stratified splits,
training-only fitting, target exclusion, reusable versioned preprocessors,
feature order, dtype contracts, lineage and artifact retention.

Prefer mature preprocessing libraries behind that contract. SDK convenience
adapters can return NumPy arrays or framework datasets/tensors with explicit
dtype/shape handling. PyTorch/TensorFlow installation should remain optional.

#### Planned direct SDK machine-learning operations

The current Python client exposes ML preparation and can orchestrate the
existing classifier workflow operations, but does not provide direct,
general-purpose model methods. Future work should provide a native, consistent
SDK interface for classification and regression training, prediction and
evaluation, and clustering. These capabilities are not implemented as direct
SDK methods; names, arguments and behavior remain to be designed.

Reuse established ML libraries and the existing workflow operations where
appropriate rather than duplicating algorithms. Define preprocessing and model
artifacts, inputs and outputs, evaluation, reproducibility, validation and
resource limits before implementation; keep the API, SDK, tests and
documentation aligned.

## 8. Proposed reports and visualization

Unlike the current snapshot-create API, platform report creation references an
existing dataset version and stores a reusable definition:

```json
{
  "title": "Sales by region",
  "dataset_id": "dataset_sales",
  "version_id": "version_sales_1",
  "filters": [
    {"column": "amount", "operator": "gt", "value": 0}
  ],
  "widgets": [
    {
      "id": "revenue_by_region",
      "type": "bar",
      "title": "Revenue by region",
      "x": "region",
      "y": "amount",
      "aggregation": "sum"
    }
  ]
}
```

The server validates source access, column references, type compatibility,
filter rules and widget IDs. In this initial contract:

- A table specifies `columns`.
- A bar/line chart specifies `x`, `y`, `aggregation`.
- A metric specifies `y`, `aggregation`.
- `sum` and `mean` require numeric `y`; `count` counts non-null `y`.
- Chart aggregation groups by `x`; filters are combined with AND before aggregation.
  `eq/ne` with null means is-null/is-not-null; other comparisons exclude nulls.
  Aggregates ignore nulls; empty sums are 0, empty means null and empty counts 0.
- Table rows follow source-version storage order. Charts sort groups by typed
  `x` ascending with null last. Widget order gives a vertical web layout.
- Reject irrelevant widget properties; do not silently ignore them.
- No arbitrary SQL, joins, custom JavaScript or user-supplied HTML.

`GET W/reports/{id}/preview` returns a private evaluated view for the web app
without making it public. It fails if synchronous/output limits are exceeded.
Evaluated views include typed output columns: tables retain the selected column
names/order, charts return `category` and `value`, and metrics return one `value`
column and one row. Public column metadata includes only approved names and
type/nullability/precision information, not private source descriptions.

Publishing starts a materialization job for an explicitly approved revision.
Only a successful job creates an expiring publication and capability URL.
Public views contain only selected/aggregated values and safe widget metadata;
they do not expose source IDs, hidden columns, connection configuration or SQL.

Published data is immutable and does not auto-refresh. Change the source version
in a new draft revision, review, then publish again. Revocation stops subsequent
access but cannot retract previously downloaded results.

Row/column policies must apply before aggregation and materialization. A chart
can reveal sensitive information through aggregation, so publication policy may
also require minimum group sizes or administrative approval.

## 9. Proposed AI-assisted creation from Python

AI generation produces the **same validated definition schema** as manual
creation. It is not a parallel storage model and has no implicit publish rights.

Example request to `POST W/ai/generations`:

```json
{
  "output_type": "report",
  "prompt": "Create a bar chart of revenue by region.",
  "provider_connection_id": "connection_ai",
  "dataset_id": "dataset_sales",
  "version_id": "version_sales_1",
  "data_access": "schema_only",
  "allow_external_processing": false
}
```

This example permits only a provider allowed to process the request without
external transfer. For an external provider, explicit
`allow_external_processing: true` **and** workspace policy authorization are
required, even when only schema/prompt data is sent. The flag is not an override
for governance restrictions.

Workflow:

1. Authorize the requester, dataset context and provider connection.
2. By default send only approved schema metadata and the user's prompt, not rows.
3. Sampling requires `data_access: "sample"`, data-read permission, policy approval,
   masking and the bounded `sample_rows` limit. Do not sample hidden/restricted
   columns. Schema names and prompts may themselves contain sensitive data.
4. Treat provider output as untrusted. Validate it against the report schema,
   source columns and business rules. Reject code/SQL/HTML instructions.
5. Persist a private draft only after successful validation. Preserve appropriate
   audit provenance without logging credentials or unrestricted raw data.
6. Return the draft reference in the job result. The user reviews it in Python or
   the web app, edits via normal PUT, then explicitly publishes if authorized.

Provider failure, timeout, invalid generated schema or unsupported fields must
fail explicitly; do not return an empty success-shaped report.

### Future SDK sketch -- not runnable today

The package name and method signatures below are proposals, not a published
installation/API contract:

```python
# Proposed API only: not implemented in cliosight_client.py.
from cliosight import Cliosight

client = Cliosight()  # Reads approved URL/token/workspace configuration.

job = client.ai.generate_report(
    dataset_id="dataset_sales",
    version_id="version_sales_1",
    provider_connection_id="connection_ai",
    prompt="Create a revenue-by-region bar chart.",
    data_access="schema_only",
    allow_external_processing=False,
)
result = job.wait(timeout=120)  # Raises on failure, cancellation or local timeout.
report = client.reports.get(result.report_id)

print(report.definition)
# Publishing is a separate, explicit action after review.
```

SDK waiting timeout must not imply server cancellation. Optional local AI
generation can instead submit a manually validated definition through the
ordinary report API; local generation is not automatically trusted.

## 10. Proposed jobs, errors and retries

Long-running imports, cleaning, integration runs, AI and report publication
return `202 Accepted`, a `Location` job URL and `Retry-After`.

Proposed state transitions:

```text
queued -> running -> succeeded
   |         |
   +---------+----> failed
   |         |
   +---------+----> cancel_requested -> cancelled
                              |
                              +----> succeeded / failed (completion raced cancellation)
```

`queued`, `running` and `cancel_requested` are nonterminal. A worker may also
move a queued/running job directly to cancelled when it acknowledges cancellation.
Terminal states never change. Progress is optional; when present,
`0 <= completed <= total`.

An HTTP `200` job read does not mean success:

```json
{
  "id": "job_example",
  "workspace_id": "workspace_example",
  "kind": "ai_generation",
  "status": "failed",
  "created_at": "2026-12-11T07:00:00Z",
  "updated_at": "2026-12-11T07:00:05Z",
  "result": null,
  "error": {
    "code": "generated_definition_invalid",
    "message": "The generated report references an unavailable column.",
    "retryable": false
  }
}
```

Successful results contain typed resource references: import -> dataset and
version; cleaning -> new dataset and version; AI -> report;
report publication -> publication. Integration action schemas define their own
allowed result references. Backend jobs must recheck authorization before
provider calls and commit; a revoked permission can fail an already accepted job.

Private synchronous errors use:

```json
{
  "type": "https://api.example.invalid/problems/precondition-failed",
  "title": "Resource changed",
  "status": 412,
  "code": "precondition_failed",
  "detail": "Fetch the latest resource before applying this change.",
  "request_id": "req_example"
}
```

Do not include credentials, full upstream responses or private row values in
errors. Use `X-Request-Id` for support correlation. Public invalid, expired or
revoked capabilities all return `404`, without revealing which condition occurred.
Capability responses use `Cache-Control: no-store`; web pages should also
suppress referrer leakage and redact tokens from analytics/access logs.

### SDK retry rules

- Retry eligible reads and `429`/retryable `503` with bounded exponential backoff,
  jitter and `Retry-After`. Apply a total deadline.
- Retry a mutation after an uncertain transport failure only with its **original**
  idempotency key, identical body and identical preconditions.
- Never resolve `412` by automatically replacing the ETag and overwriting a
  user's concurrent changes.
- On `409 idempotency_in_progress`, wait as directed, then replay the same key.
- After the idempotency retention window, reconcile existing resources before
  issuing a new key. A new key may cause a second provider side effect.
- Failed jobs are not automatically restarted just because HTTP polling succeeded.
  Inspect `error.retryable`, reconcile uncertain provider outcomes, and explicitly
  submit a new job/key only when safe.
- Cancelling or timing out locally does not undo committed server/provider work.

External exactly-once execution cannot be assumed. The provider adapter must use
provider idempotency or reconciliation where available and expose uncertainty
instead of declaring success.

## 11. Delivery plan and decisions still required

### Suggested implementation order

1. Approve identity/workspace/permission contracts, data types and error shape.
2. Add versioned datasets, idempotency, conditional writes and job infrastructure.
3. Implement typed ingestion and the initial provider registry.
4. Implement report definitions and private previews.
5. Implement report publishing and governance checks.
6. Add AI draft generation using those same validators and resource APIs.
7. Package a thin SDK, add optional DataFrame/Excel adapters, and publish
   integration examples. A GitHub repository alone is not a running backend or
   a PyPI package.

### Open decisions -- this draft does not settle them

| Area | Decision required |
| --- | --- |
| Existing production platform | Reconcile these names/data models with the actual Cliosight API before implementation |
| Identity | OAuth/OIDC provider, service accounts, token lifetime, refresh/revocation |
| Tenancy | Workspace roles, dataset ACLs, row/column policies and cross-workspace sharing |
| Hosting | API/web domains, regional storage, network policy and deployment architecture |
| Connectors | First supported providers, parameter dialects, action contracts and secret provisioning |
| Governance | AI consent, allowed regions/providers, masking, audit retention and deletion obligations |
| Retention | Dataset-version pins/expiry, job/idempotency retention, staged-file cleanup |
| Limits | Approve draft sizes, expansion limits, compute budgets and rate/storage quotas |
| Lifecycle | Archival/deletion, schema evolution, report exports |
| Automation | Webhooks, signatures, schedules and retry/delivery guarantees |
| ML | Split/preprocessor/artifact contracts and optional framework adapters |
| SDK release | Distribution name availability, Python support range, compatibility and deprecation policy |

Webhooks/scheduling, model training, arbitrary script execution, general SQL
querying/joins, schema migration, bulk exports, and production deletion workflows
are not specified as working endpoints in this draft.

### Compatibility and maintenance

Keep the local prototype reference separate from the proposed `/v1` contract.
Do not silently redirect old row-based report creation to a new definition-based
API. Provide an explicit migration path for IDs, text/null conversions, snapshot
semantics, authentication and saved SQL.

Once `/v1` is implemented, additive optional response fields should be tolerated
by clients; breaking request/response or permission changes require a published
versioning/deprecation policy. Store reproducible contract tests alongside route
tests and validate every OpenAPI change before publishing SDK releases.

Documentation sources: [server routes and validators](../app.py),
[preparation implementation](../data_preparation.py),
[MySQL adapter](../mysql_storage.py), [current client](../cliosight_client.py)
and [application tests](../tests/test_app.py). The platform draft is a proposal,
not evidence that these future capabilities exist.
