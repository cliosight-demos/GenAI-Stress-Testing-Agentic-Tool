# API authentication and models

[Back to the guide index](api-guide.md).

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

The administrator can inspect background catalog discovery with
`GET /api/ai/model-discovery` or `get_model_discovery()`. The response reports
`not_run`, `in_progress`, `ok`, `partial`, or `error`, including the last
successful snapshot and per-source errors. The worker checks Copilot's catalog,
installed Ollama models and a rolling page of Ollama's public catalog daily;
interrupted checks are retried. Set `CLIOSIGHT_GENAI_PYTHON` to the GenAI
environment with the Copilot SDK. Discovery calls no model and downloads nothing.

The public catalog
page is not a complete list, and catalog additions or removals do not necessarily
mean model releases or retirements. Metadata is not evidence of suitability.

Discovery does not itself select models. Budget enforcement is not implemented.

### Supporting-role evidence review

The Cliosight home page and `/api/ai/role-evidence` provide separate
`cliosight` and `genai` evidence queues. Only the first registered account
can access the Cliosight queue; only the configured GenAI workspace owner can
access the GenAI queue. `GET /api/ai/role-evidence?scope=cliosight` lists up
to 50 recent reviews. `POST` to the same path requires a CSRF token and:

```json
{
  "scope": "cliosight",
  "confirm_synthetic": true,
  "confirm_copilot": true,
  "evidence": {
    "purpose": "supporting_role_evaluation",
    "context": {"role": "verifier", "domain": "fictional",
      "business_rule": "synthetic-rule", "language": "en", "evaluation": "fixture-v1"},
    "required_dimensions": ["accuracy"],
    "cases": [{"id": "case-1", "dimension": "accuracy", "split": "development",
      "reviewed_by": "pending", "outcomes": [
        {"provider": "ollama", "model": "example", "version": "digest", "passed": true}]}],
    "artifacts": [{"id": "case-1", "dimension": "accuracy",
      "scenario": "A fictional scenario", "expected": "42", "outputs": [
        {"provider": "ollama", "model": "example", "version": "digest", "response": "42"}]}]
  }
}
```

Only owner-confirmed, non-sensitive synthetic data may be submitted. Its
scenarios, expected results and model outputs will be sent to Copilot after
24 hours if the owner has not approved or rejected them. The background worker
uses the `CLIOSIGHT_GENAI_PYTHON` environment and requires Copilot access.
Three reviewers must unanimously approve; a rejection stops further calls.
This can incur charges, and the application does **not** enforce a $10 or
other spending limit. The example is a format illustration, not sufficient
evidence for model selection.

`GET /api/ai/role-evidence/{id}` returns the full evidence and decision.
After inspecting it, the owner can `POST` to `/{id}/review` with
`{"approved": true, "fingerprint": "<evidence_fingerprint>", "confirmed": true}`
or use `false` to reject. The owner can override a committee decision.

`DELETE /api/ai/role-evidence/{id}` removes evidence and history. Human review
or deletion stops subsequent committee calls but cannot recall a request
already sent. Failed or interrupted committee work is marked `error`, with
any completed votes retained; it is not retried automatically. An interrupted
claim can take up to two hours to be marked as an error.

Evidence and results are stored separately in `role-reviews.sqlite3` beside
the application database; account backups do not include this file. Reviews are
bound to the owner's ID, username and password hash. Changing the username or
password makes existing reviews inaccessible, and pending reviews will not run;
review or delete them before changing credentials. Records created before this
binding was introduced also remain inaccessible and are not processed. They
remain in the separate database until an administrator securely removes them.

AI approval is
not human approval and does not prove safety or fairness. Submitted model
outputs are not independently authenticated, so manually submitted reviews do
**not** authorize automatic routing. The committee is not used for baseline creation.

#### Captured evaluations and limited routing

The owner may submit a local evaluation from the home-page evidence section or
`POST /api/ai/role-captures`. The request has `scope`, `evaluation` and
`confirm_copilot: true`. The evaluation must contain `task`, `models`, `cases`
and `confirm_synthetic: true`. Supported tasks are:

- Cliosight `row_summary`: task fields `columns` and `instructions`; each case
  has `id`, `input` (one string per column) and `expected` (exact normalized
  summary text).
- GenAI `verifier`: task fields `rule` and `language`; each case has `id`,
  `input` (`answer` and distinct `facts`) and a boolean `expected` verdict.

Provide 30-50 distinct development inputs and 2-4 installed local Ollama models
with distinct, available digests. The worker runs the actual supported role
implementation, captures its outputs, and checks model versions around calls.
It does not download models. The owner must use only non-sensitive synthetic
inputs. Completion creates pending evidence in the existing review queue; its
24-hour owner/committee review and Copilot consent rules apply. Poll `GET
/api/ai/role-captures?scope=cliosight`, or GET/DELETE
`/api/ai/role-captures/{id}` to inspect or cancel a queued or running capture.
Failed captures are not retried automatically.

Only approved app-captured evidence can route: for now, Cliosight row-summary
jobs and GenAI web `run`/`fix` answer verifiers. Separate owner-only switches
default on and are available at `GET` and `PUT /api/ai/role-routing` with
`scope` and a boolean `enabled`. A decision is fixed when new work starts;
disabling a switch does not change running work. A routed local model's digest
is checked around use. Models are retained when exact context, reviewed paired
evidence or a unique superior candidate is missing. The GenAI target is never
routed, and a routed verifier cannot be the target or another supporting role.

Other Cliosight use cases and other GenAI roles and use cases, including the
adversary, critic and dispute auditor, are not routed. Copilot models, baseline
creation and workflow pipelines are also excluded. Row-summary exact-text
scoring is conservative and may reject valid paraphrases. These evaluations do
not guarantee accuracy, safety, fairness, privacy or representativeness.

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
exists.

App SQLite rows, MySQL reads, and filesystem writes are not coordinated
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
15 minutes; repeated approval returns the same report.

Approval creates one
SQLite dataset and report and emits the normal creation events, which may
activate existing authorized workflows. The proposal and its answer are stored
in the owner's automation event log and follow its retention, including any
chosen archive retention; unlike
query audit metadata, these records contain the answer. The reviewer is not a
guarantee of correctness. The Python client provides `propose_agent_report`,
`get_agent_proposal`, `approve_agent_proposal` and `reject_agent_proposal`.
