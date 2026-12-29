# API workflow execution

[Back to the guide index](api-guide.md).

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
| `GET /api/automation/genai-reporting` | Verify reporting account/origin; returns the configured local `agent_card_url` |
| `POST /api/automation/runs/{id}/genai-approve` | Approve paused GenAI cases: `{ "step", "fingerprint", "confirmed": true }`; does not resume |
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

#### Manual GenAI orchestration

The `genai_pipeline` operation generates, reviews, executes and A2A-reports one
difficulty. The provided workflow orders Easy, Medium and Hard. It requires
`max_attempts: 1` and an `allow_copilot` input explicitly set to `true`.

Parameters are `difficulty`, `languages`, `review_policies`, `roles` and
`targets`. Each selected language needs exactly one policy. `human` pauses
for approval; `ai` and `either` use independent AI review. Easy model roles
must use Ollama; Medium and Hard use Copilot. The dispute role may be off.

Run details expose pending cases under `steps[].output.genai`. Post the
displayed step and fingerprint to `genai-approve` after reviewing the cases.
The signed-in owner and timestamp are recorded. Stale approvals return `409`;
other accounts cannot approve the run. Call `/resume` separately.

The Python client provides
`approve_genai_cases(run_id, step, fingerprint, confirmed=True)` after actual
human review, followed by `resume_automation_run(run_id)`.

The worker checks the reporting account and origin before each target.
Delivery failures pause; resuming retries the archived run ID without new
model calls. Pause/stop also applies at target boundaries. Interrupted model
stages fail closed instead of silently replaying.

See the [manual pipeline instructions](../CLIOSIGHT_GUIDE.md#manual-genai-pipeline)
for prerequisites, model defaults and result checks. No schedule or cleanup
is created by the example.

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
