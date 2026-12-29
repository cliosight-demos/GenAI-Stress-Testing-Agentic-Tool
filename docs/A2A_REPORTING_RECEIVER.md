# Cliosight A2A reporting receiver

`a2a_reporting.py` is a standalone Flask Blueprint registration helper. The
host Flask app now registers it explicitly; the helper itself does not import
or edit `app.py`. The registration uses these four required environment
variables:

```python
import os
from a2a_reporting import register_a2a_reporting

register_a2a_reporting(
    app,
    database_path=os.environ["CLIOSIGHT_A2A_REPORTING_DATABASE"],
    submit_token=os.environ["CLIOSIGHT_A2A_REPORT_TOKEN"],
    owner_id=int(os.environ["CLIOSIGHT_A2A_REPORT_OWNER_ID"]),
    public_base_url=os.environ["CLIOSIGHT_A2A_PUBLIC_BASE_URL"],
)
```

There are deliberately no environment or security defaults. Registration
fails unless the caller provides an absolute dedicated SQLite path, a
32–256-character URL-safe token, a positive fixed integer owner ID, and a
numeric loopback HTTP origin. The database parent must already exist and the
database file must have private `0600` permissions; new files are created
with those permissions. Use a separate database file for this receiver.

The host integration rejects the main application SQLite database, verifies
that the configured owner exists, and exempts only the authenticated `/a2a`
RPC route from CSRF protection; the Agent Card and unrelated app routes are
not CSRF-exempt. The helper validates a positive fixed owner ID but does not
query the host application's user table itself.

The host process must bind to loopback (for example `127.0.0.1`) and must not
place this receiver behind a network-facing reverse proxy. The Blueprint
checks the actual WSGI `REMOTE_ADDR`, rejects proxy-forwarding headers, and
does not trust `Host`, `Forwarded`, or `X-Forwarded-For` to establish locality.
The advertised Agent Card interface must share the configured loopback origin.

## Implemented wire contract

This receiver targets **A2A 1.0.0 JSON-RPC**, not the 0.3 method names or the
1.0 HTTP+JSON/REST binding:

- `GET /.well-known/agent-card.json` publishes a card advertising
  `protocolBinding: "JSONRPC"`, `protocolVersion: "1.0"`, and the
  `stress-test-reporting` skill.
- `POST /a2a` accepts `Content-Type: application/json`,
  `A2A-Version: 1.0`, and `Authorization: Bearer <report token>`.
- `SendMessage` validates and stores one structured reporting Data Part.
- `GetTask` retrieves the completed A2A task and its Markdown artifact for
  the configured owner only. The same dedicated token is accepted for these
  two reporting-scope operations; it grants no access to other app routes or
  other owners.

The completed Task includes `id`, `contextId`, `status`, and `artifacts`;
for this single-report task, `contextId` is the same UUID as the task ID.

The message must have `role: "ROLE_USER"`, one Part with
`mediaType: "application/json"`, and metadata
`{"cliosight.skill_id":"stress-test-reporting"}`. The Data Part must match the
exact schema documented in
[`integrations/genai-stress-testing/docs/A2A_REPORTING_CLIENT.md`](../integrations/genai-stress-testing/docs/A2A_REPORTING_CLIENT.md).
`token_usage: null` means unavailable and is rendered as “unavailable”, never
as zero.

Schema v1 contains aggregates only. Schema v2 explicitly includes the
completed run records, including source rules, applicable test cases or facts,
prompts, model responses and verdicts. The receiver checks the case
fingerprints and that the records match the reported metrics, then stores them
in the dedicated private database. The completed task exposes a JSON details
artifact through authenticated `GetTask` as well as the Markdown summary.

Schema v3 contains all records from one completed run and validates their
run ID, aggregate metrics and completion day. Sending details requires
explicit configuration or confirmation; existing v1/v2 clients remain supported.

When registered by the host app, every accepted submission is also converted
into an owner-scoped SQLite dataset on the Reports page, named
`GenAI stress test results - YYYY-MM-DD.csv`. For v3 this is the local
calendar date of the latest completed record. Older v1/v2 groups use the UTC
`period_end` date; a multi-day aggregate is placed on its end date. A detailed
submission contributes one row per target result, with queryable run, rule,
language, type, model, pass/fail and latency columns. Source rules, prompts,
responses, JSON test cases and verdicts, and the complete original record
are retained in each row. A v1 submission contributes one aggregate row
without invented test details. Baseline answers also have separate
`human_reviewed` and `reviewer_flagged_for_human_review` columns; other rows
leave these columns blank. Human review is bound to the recorded response.

Each v3 run also creates one owner-scoped snapshot report linked to that day's
dataset, named with the latest completion timestamp (including its time-zone
offset), target model, and recorded rule difficulty, in that order. Runs without recorded
difficulty are labeled Unspecified; mixed levels are labeled Mixed. The run ID
remains in the report data, and distinct runs can have the same displayed name. Existing report names are not
changed automatically. Repeated identical submissions do not duplicate rows or reports;
if a report was deleted, a retry recreates it. A modified report or a report
linked to a different dataset causes the retry to fail rather than overwrite it.

A daily dataset with the previous column layout is upgraded on import; existing
snapshot content is not changed automatically.
A name conflict, incompatible
dataset schema, partial previously imported group, unsaved dataset working
copy, or dataset above 5 MB fails explicitly. If importing fails, the original
submission remains in the private A2A store; correct the issue and retry the
same submission. The standalone Blueprint only creates datasets when its
host supplies the import callback. Dataset creation and updates publish the
normal application events and can trigger configured workflows.

Existing A2A history can be backfilled by calling
`backfill_stress_test_reports(owner_id)` inside the configured host app's
application context. Backfill is idempotent and preserves the original
history; it can append missing submissions to an existing daily dataset.
The separate A2A report-list view remains available for artifact inspection.

## Historical comparison

For a v1/v2 daily submission (`period_start == period_end`), the report compares
only prior daily rows with the same configured owner, exact `workload` value
(the schema's available workload fingerprint), and exact `model` value.
The workload identifier is used for comparisons; the receiver does not
infer aliases. Date-only periods are
interpreted as UTC calendar days. For duplicate matching reports on one day,
the latest stored row wins, with `task_id` as a deterministic tie-breaker.

The previous-day comparison uses the matching report from exactly the prior
UTC date. The seven-day baseline covers the seven calendar days immediately
before the submitted day and is available only when all seven matching daily
reports exist. Otherwise its coverage is reported and the baseline is marked
unavailable; missing days are never treated as zero.

The seven-day baseline reports average daily test/failure counts, a failure
rate weighted by test counts, and test-weighted mean latency. Token usage is
compared to an average only when all seven historical values and the current
value are known. Daily P95 values are not averaged: P95 is compared directly
to the previous day when available, while a seven-day P95 is marked
unavailable because this schema has no underlying latency samples or
histograms. A
zero-test report displays latency as unavailable, and a zero-test baseline
makes rate/latency comparisons unavailable rather than inventing a value.

Non-daily submissions receive unavailable comparisons. A comparison is also
unavailable when its required dates fall outside Python's supported calendar.

Comparisons are computed once when a new task is inserted and stored with
that task's artifact. Idempotent retries return the original task and
artifact even if newer historical rows have since arrived; existing rows and
artifacts are not rewritten.
V3 full-run comparisons are unavailable because different runs can contain
different case sets; compare only reviewed, matching benchmark cases.

Database uniqueness on `(owner_id, run_id)` makes identical submissions
idempotent and returns the original task/artifact. A different payload for an
existing owner/run pair returns JSON-RPC `-32602`. Task lookups are filtered
by the configured owner; unknown and cross-owner task IDs both return
`TaskNotFoundError` (`-32001`).

Storage is capped at 1,000 task rows per configured owner. When full, a new
unique submission fails closed with JSON-RPC `-32000`; the receiver does not
delete or evict existing reports. Identical retries still return the stored
task and artifact at capacity.

## Safety and limitations

The receiver performs bounded validation, deterministic formatting, and
parameterized SQLite persistence only. It never emails, calls a model, runs
tests, or executes submitted code. Aggregate-only input is capped at 16 KiB;
detailed input is capped at 256 KiB and 100 records. The report schema has
bounded identifiers and metric values. SQLite writes use
transactions and a uniqueness constraint.

The receiver and sender have a focused local integration test, but the A2A
TCK has not been run. Therefore this is **not a claim of A2A conformance**.
The datasets are stored in the main application's SQLite database and are
included in its supported dataset backups. A2A task history and artifacts
remain in a separate SQLite database and are not included in backups of the
main application database. Operators must back up and restore the reporting
database separately and coordinate it with application backups.

Losing or restoring it to an older point loses report artifacts/history;
historical comparisons remain unavailable where the required daily rows are
missing. The stress project's `report-metrics` command can generate aggregate
or explicitly requested v2 detailed documents. V3 delivery can be enabled
automatically or triggered explicitly; see the sender guide. The receiver must be configured and restarted
before the host application exposes its Agent Card; test-only integration
does not enable the receiver in an already running process.
