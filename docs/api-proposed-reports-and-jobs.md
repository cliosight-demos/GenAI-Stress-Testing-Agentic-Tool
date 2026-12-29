# Proposed reports, AI and jobs

[Back to the guide index](api-guide.md).

**Proposal only:** These endpoints and SDK operations are not implemented.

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
