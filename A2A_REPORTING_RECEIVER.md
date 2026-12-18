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
- `SendMessage` validates and stores one structured metrics Data Part.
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
[`integrations/genai-stress-testing/docs/A2A_REPORTING_CLIENT.md`](integrations/genai-stress-testing/docs/A2A_REPORTING_CLIENT.md).
`token_usage: null` means unavailable and is rendered as “unavailable”, never
as zero.

## Historical comparison

For a daily submission (`period_start == period_end`), the report compares
only prior daily rows with the same configured owner, exact `workload` value
(the schema's available workload fingerprint), and exact `model` value.
There is no generated-test content in this payload, so the receiver does not
infer aliases or compare underlying PRD/test content. Date-only periods are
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
tests, or executes submitted code. Input is capped at 16 KiB; the report
schema has bounded identifiers and metric values. SQLite writes use
transactions and a uniqueness constraint.

The receiver and sender have a focused local integration test, but the A2A
TCK has not been run. Therefore this is **not a claim of A2A conformance**.
Reports live in a separate SQLite database and are not included in backups of
the main application database. Operators must back up and restore this
reporting database separately and coordinate it with application backups.
Losing or restoring it to an older point loses report artifacts/history;
historical comparisons remain unavailable where the required daily rows are
missing. The stress project's `report-metrics` command can generate aggregate
documents from new completed-run records; sending them remains explicit.
