# Cliosight API guide and platform proposal

[Back to the guide index](api-guide.md).

## 1. Read this first

This documentation deliberately separates **what works now** from **what we
propose to build**. It is not documentation for an existing production
Cliosight API.

| Document | Status | Purpose |
| --- | --- | --- |
| [Current OpenAPI reference](openapi-current.yaml) | Implemented local prototype | All current `/api` operations and supporting authentication POSTs |
| [Platform OpenAPI specification](openapi-platform-draft.yaml) | Proposed, not implemented | Workspace-based datasets, reports, integrations, AI and jobs |
| This guide | Reference + design discussion | Workflows, semantics, examples, limitations and decisions |

Both specifications use OpenAPI 3.0.3. They can be opened in an OpenAPI-compatible
editor or documentation viewer. Use a local viewer for private specifications;
do not upload private code, credentials or instance data to public tools.

The proposed `/v1` paths, token authentication and future SDK examples do not
work against the local app. All `example.invalid` addresses are placeholders.
Specification versions are documentation identifiers, not released package
versions.

The main Cliosight application's authentication, reports, SPA and app
contracts already exist and remain authoritative. The corresponding draft
sections here are illustrative local proposals, not replacements for those
contracts.

### Product boundary

Cliosight is the system of record and integration platform. Its Python SDK
should provide convenient access to the same backend capabilities used by the
web app:

```text
Python SDK ----+
               +--> authenticated API --> storage, processing, integrations, AI
Web app -------+
               +--> web rendering: tables, charts and visual editors
```

An API can create a report layout; the web application provides visualization
experiences. Python users should not need to automate browser clicks for
supported platform operations.

Pandas/Polars and Excel readers are optional client conveniences. Heavy
processing, cloud credentials and provider calls belong on the backend when a
user explicitly requests platform processing. Local DataFrame processing should
not upload data automatically.
