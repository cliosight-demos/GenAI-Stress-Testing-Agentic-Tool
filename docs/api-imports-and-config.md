# API imports and automation configuration

[Back to the guide index](api-guide.md).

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
[run queue described below](api-workflows.md#current-prototype-running-workflows).

`POST /api/automation/drafts` accepts `kind` and a description of up to 2,000
characters. It calls only Ollama on `127.0.0.1:11434`, using the configured
automation model (default `CLIOSIGHT_OLLAMA_MODEL`, or `nemotron-3-nano:4b`); it never downloads a
model or sends the prompt to a cloud provider.

The response includes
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
