# Proposed platform contract and data workflows

[Back to the guide index](api-guide.md).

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
