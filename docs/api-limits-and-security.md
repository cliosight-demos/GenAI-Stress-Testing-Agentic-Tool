# API limits and security

[Back to the guide index](api-guide.md).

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
and [interactive notebook](../notebooks/finance_collections_demo.ipynb). The older
[generic report workflow](../examples/local_ai_ml_workflow.json) is a lower-level
example.

Run state and artifacts are local, account/server-namespaced files, not backend
job resources. Successful same-key replay uses the local ledger; remote report
writes are not atomically coordinated with that ledger. Failed/interrupted runs
are not automatically resumed, and partially created reports are not rolled
back. The runner can be called directly from Python, as the finance example
does, or by the worker for queued runs. Neither is a registered SQL trigger,
distributed pipeline service or implementation of the proposed `/v1/jobs` API.
