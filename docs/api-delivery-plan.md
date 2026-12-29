# Proposed platform delivery plan

[Back to the guide index](api-guide.md).

**Proposal only:** This delivery plan describes potential future work.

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
[MySQL adapter](../cliosight_app/data/mysql_storage.py), [current client](../cliosight_client.py)
and [application tests](../tests/test_app.py). The platform draft is a proposal,
not evidence that these future capabilities exist.
