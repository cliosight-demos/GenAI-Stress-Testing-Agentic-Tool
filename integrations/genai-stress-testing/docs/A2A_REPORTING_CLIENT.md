# Local A2A reporting sender

This project contains the **stress-testing side only** of the proposed
Cliosight reporting integration. It is an outbound client; it does not host
an API, report skill, Agent Card, or A2A server. The client targets the
**A2A 1.0.0 JSON-RPC binding**. It discovers a local Agent Card, requires the
`stress-test-reporting` skill and a declared HTTP Bearer security requirement,
then sends one `SendMessage` request. The client does not yet claim A2A
conformance or end-to-end deployment: the matching receiver is implemented
separately in the Cliosight repository root as `a2a_reporting.py` and is
registered by the host app using four explicit environment variables. It has
not been checked against the A2A TCK. See the
[receiver guide](../../../docs/A2A_REPORTING_RECEIVER.md) for registration,
historical comparison, and backup details.

The client rejects non-loopback, non-numeric, non-HTTP Agent Card and interface
URLs; requires the advertised endpoint to share the Agent Card's origin;
disables proxies and redirects; bounds request/response sizes and timeouts;
and sends the metrics document below, with detailed run records only when
explicitly configured or selected. Credentials and
authorization are supplied out of band. Set a dedicated Bearer token scoped
to the reporting receiver; it must not authorize general application access.

The client requires 32–256 URL-safe characters; it never starts or repeats a
stress test and never retries a submission.

## Metrics document (`schema_version: 1`)

The CLI accepts a UTF-8 JSON object with exactly these fields. Unknown keys,
duplicate JSON keys, path/control characters in identifiers, invalid dates,
non-finite numbers, negative values, booleans in numeric fields, and
inconsistent counts are rejected before any network request.

```json
{
  "schema_version": 1,
  "run_id": "daily-2026-12-14",
  "period_start": "2026-12-14",
  "period_end": "2026-12-14",
  "workload": "late-fee-en",
  "model": "ollama:aya-expanse:8b",
  "test_count": 12,
  "failure_count": 3,
  "mean_latency_ms": 125.5,
  "p95_latency_ms": 250,
  "token_usage": 987
}
```

| Field | Constraints |
|---|---|
| `schema_version` | Integer `1` |
| `run_id` | 1–100 ASCII characters matching `[A-Za-z0-9][A-Za-z0-9._:-]*`; unique per run |
| `period_start`, `period_end` | ISO `YYYY-MM-DD`; start must not be after end |
| `workload`, `model` | 1–100 ASCII characters matching `[A-Za-z0-9][A-Za-z0-9._:/-]*` |
| `test_count`, `failure_count` | Integers from 0 to 1,000,000,000; failures cannot exceed tests |
| `mean_latency_ms`, `p95_latency_ms` | Finite nonnegative JSON numbers no greater than 1,000,000,000 |
| `token_usage` | `null` when unavailable, otherwise an integer from 0 to 1,000,000,000; `null` is not zero |

This format intentionally carries aggregates only, not prompts, model
responses, generated code, individual test cases, or credentials. New completed
run records include timestamps and target-call latencies. Use `report-metrics`
to generate aggregate documents, as described in [metrics.md](metrics.md);
token usage remains unavailable. Sending is a separate explicit operation.
Older records without the required fields cannot be converted.

### Optional detailed reports (`schema_version: 2`)

Generate a document with `report-metrics --include-details --index 0`.
Schema v2 contains the v1 metrics plus `records` with the source rule,
checks, prompts, responses and verdicts. It requires new result records with
case snapshots; older records without snapshots cannot be sent as detailed
reports. The receiver returns those details as a JSON artifact and stores
them in its private reporting database. Treat the database and output files
as private; no credentials are included in the records.

When connected to the Cliosight host app, the receiver also imports records
into a normal owner-scoped dataset for the report's UTC end date. Each row
contains a result and JSON-encoded cases and verdict; aggregate-only reports
produce aggregate rows.

The maximum detailed request is 256 KiB. Sending is only to a
configured numeric loopback receiver. If a
later group fails, earlier groups remain stored and retrying an unchanged
group is idempotent.

### Complete-run reports (`schema_version: 3`)

Set `CLIOSIGHT_AUTO_REPORT=1`, `CLIOSIGHT_A2A_AGENT_CARD_URL` and the private
`CLIOSIGHT_A2A_REPORT_TOKEN` in the stress process environment to report each
completed run automatically. The UI displays whether automatic reporting is
enabled. Rules, checks, prompts, responses and verdicts are sent to the
configured local receiver and retained in its dataset and reporting database.

Dataset events may trigger configured workflows; review those before enabling.
Environment settings apply to the process that starts the UI. For example,
when the receiver is already configured and its private token is stored in
the local instance directory:

```sh
export CLIOSIGHT_AUTO_REPORT=1
export CLIOSIGHT_A2A_AGENT_CARD_URL='http://127.0.0.1:5000/.well-known/agent-card.json'
export CLIOSIGHT_A2A_REPORT_TOKEN="$(cat ../../instance/a2a-report-token)"
python -m cliosight.cli ui --host 127.0.0.1 --port 8765
```

Keep the token file private and out of version control. The receiver needs
its own matching configuration when restarted; see the receiver guide.

### Coordinating the local UI API

The UI API exposes `instance` and `revision` in `GET /api/job`. An API client
can include both `expected_instance` and `expected_revision` when changing the
rule, difficulty, model configuration, or starting a job. The server rejects a
stale pair with HTTP 409. Successful changes return the new pair in `state`;
an accepted job returns its own revision in the HTTP 202 response. Poll
`GET /api/job` and stop if either value changes before the job completes.

This is an optimistic concurrency check, not an automation workflow, lease,
authentication mechanism, or protection against edits outside the UI API.
The instance changes on server restart. Clients must treat timeouts and
interrupted jobs as uncertain and must not automatically repeat writes.

One v3 document covers the entire run, including multiple languages and
workloads. Its daily dataset uses the local date of the latest completed
record; one run snapshot report is also created. At most 100 records and
256 KiB per request are accepted; oversized runs fail instead of truncating.
Automatic reporting applies to normal, reference, fix and agent-loop runs.
It does not backfill previously completed runs.

Results are archived before submission. If delivery fails, the error shows
the archive path; after resolving the cause, retry that same run without
calling the target again:

```sh
python3 -m cliosight.cli --results runs/history/<run-id>.json report-run
```

The Report page's confirmation and **Send detailed report to Cliosight**
button explicitly sends the latest normal run as v3. Identical retries are
idempotent. Sandbox infrastructure failures are not valid target failures
and are not submitted. Full-run historical comparisons are not automatic:
review case fingerprints and use a separately frozen benchmark.

## Cliosight receiver contract

The standalone receiver implements the following local A2A 1.0 contract and
is registered by the host app. A2A TCK validation remains pending:

1. Publish `GET http://127.0.0.1:<port>/.well-known/agent-card.json` as an
   A2A 1.0 Agent Card.
2. Include a `supportedInterfaces` entry with `protocolBinding: "JSONRPC"`,
   `protocolVersion: "1.0"`, and a numeric loopback `url` for its JSON-RPC
   endpoint, on the same origin as the Agent Card.
3. Advertise skill id `stress-test-reporting`, accepting `application/json`.
   The skill validates the structured report, stores the request, and
   produces an A2A task/artifact; it must not trigger a
   stress-test execution or external delivery by default.
4. Declare an HTTP Bearer scheme in `securitySchemes`, and require it
   globally or for this skill in `securityRequirements`. The separately
   provisioned `CLIOSIGHT_A2A_REPORT_TOKEN` is authorized server-side for this
   reporting receiver only; the receiver accepts it for `SendMessage` and
   owner-scoped `GetTask`, not general app routes.
5. Accept the A2A 1.0 JSON-RPC request below at the advertised endpoint. The
   A2A wire names use ProtoJSON lowerCamelCase; the JSON-RPC method is
   `SendMessage` (not the 0.3 `message/send` method). The `cliosight.skill_id`
   message metadata entry is an application routing hint, not an A2A standard
   field with standard routing semantics.

```http
POST <supportedInterfaces[JSONRPC].url>
Content-Type: application/json
Accept: application/json
A2A-Version: 1.0
Authorization: Bearer <report-submit-only-token>
```

```json
{
  "jsonrpc": "2.0",
  "id": "<request-uuid>",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "<message-uuid>",
      "role": "ROLE_USER",
      "parts": [
        {
          "data": {
            "schema_version": 1,
            "run_id": "daily-2026-12-14",
            "period_start": "2026-12-14",
            "period_end": "2026-12-14",
            "workload": "late-fee-en",
            "model": "ollama:aya-expanse:8b",
            "test_count": 12,
            "failure_count": 3,
            "mean_latency_ms": 125.5,
            "p95_latency_ms": 250,
            "token_usage": 987
          },
          "mediaType": "application/json"
        }
      ],
      "metadata": {
        "cliosight.skill_id": "stress-test-reporting"
      }
    }
  }
}
```

The receiver returns HTTP 200 with `Content-Type: application/json` and a
JSON-RPC 2.0 response whose `id` matches the request. `result` must contain
exactly one of `task` or `message`. For a task, return an A2A 1.0 Task with a
server-assigned `id` and `status.state`; successful report creation returns a
completed task and deterministic report artifact. The client validates the
envelope and task shape but does not poll task state or retrieve artifacts.

The receiver enforces idempotency by fixed owner plus `run_id`: identical
metrics return the existing task, while changed metrics return a conflict.

The selected wire contract follows the official A2A 1.0.0 specification:
JSON-RPC HTTP uses `SendMessage` and `application/json`; HTTP JSON/REST uses
different paths/content type and is deliberately not mixed into this client.
The A2A TCK client reference names some model fields in snake_case, but the
wire payload here uses the official ProtoJSON lowerCamelCase field names
(`messageId`, `mediaType`) and the TCK's 1.0 method name `SendMessage`.
References: [A2A 1.0.0 specification](https://a2a-protocol.org/v1.0.0/specification/)
and [A2A TCK client protocol reference](https://github.com/a2aproject/a2a-tck/blob/main/.agents/skills/a2a-client/references/protocol-reference.md).

## Use

From this project directory, set the Agent Card URL and submit-only token,
then provide a completed metrics JSON file:

```sh
export CLIOSIGHT_A2A_AGENT_CARD_URL='http://127.0.0.1:8765/.well-known/agent-card.json'
export CLIOSIGHT_A2A_REPORT_TOKEN='<locally provisioned submit-only token>'
python3 -m cliosight.cli report-send --payload completed-metrics.json
```

The URL example is illustrative; use the actual Cliosight local port. An
HTTPS or non-loopback endpoint is intentionally refused. No redirect, proxy,
model invocation, report serving, VM deployment, or automatic task polling is
performed.
