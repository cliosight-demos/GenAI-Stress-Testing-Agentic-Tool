# Cliosight API guide and platform proposal

Choose a topic below. The detailed sections are in smaller linked guides.

[Overview](api-overview.md)

**Current prototype** sections describe the local API.
**Proposed platform** sections are plans, not implemented endpoints.

## [1. Read this first](api-overview.md#1-read-this-first)

### [Product boundary](api-overview.md#product-boundary)

## [2. Current prototype: authentication](api-auth-and-models.md#2-current-prototype-authentication)

### [Server-wide AI model settings](api-auth-and-models.md#server-wide-ai-model-settings)

### [Supporting-role evidence review](api-auth-and-models.md#supporting-role-evidence-review)

#### [Captured evaluations and limited routing](api-auth-and-models.md#captured-evaluations-and-limited-routing)

### [Account integrity checks](api-auth-and-models.md#account-integrity-checks)

### [Account database backups](api-auth-and-models.md#account-database-backups)

### [Read-only agent](api-auth-and-models.md#read-only-agent)

### [Working example using the existing Python client](api-imports-and-config.md#working-example-using-the-existing-python-client)

### [Current prototype: account automation configs](api-imports-and-config.md#current-prototype-account-automation-configs)

### [What a job definition contains](api-imports-and-config.md#what-a-job-definition-contains)

### [External JSON API import](api-imports-and-config.md#external-json-api-import)

### [Current prototype: running workflows](api-workflows.md#current-prototype-running-workflows)

#### [Manual GenAI orchestration](api-workflows.md#manual-genai-orchestration)

#### [Workflow trigger fields](api-workflows.md#workflow-trigger-fields)

#### [Calling a webhook from another system](api-workflows.md#calling-a-webhook-from-another-system)

#### [Email on the same machine](api-workflows.md#email-on-the-same-machine)

### [Current prototype: AI summaries](api-ai-summaries.md#current-prototype-ai-summaries)

#### [Describing how to summarize](api-ai-summaries.md#describing-how-to-summarize)

#### [What the model is given](api-ai-summaries.md#what-the-model-is-given)

#### [How row summaries run](api-ai-summaries.md#how-row-summaries-run)

#### [Limits and cautions](api-ai-summaries.md#limits-and-cautions)

#### [Workflow steps](api-ai-summaries.md#workflow-steps)

### [Planned for the local demo: summary emails (not implemented)](api-ai-summaries.md#planned-for-the-local-demo-summary-emails-not-implemented)

### [Working example using HTTP directly](api-ai-summaries.md#working-example-using-http-directly)

### [Private notebooks](api-notebooks-and-index.md#private-notebooks)

## [3. Current prototype: endpoint index](api-notebooks-and-index.md#3-current-prototype-endpoint-index)

### [Dataset and report representation](api-notebooks-and-index.md#dataset-and-report-representation)

### [Data types and limits](api-notebooks-and-index.md#data-types-and-limits)

### [Snapshot and working-copy semantics](api-notebooks-and-index.md#snapshot-and-working-copy-semantics)

## [4. Current prototype: preparation](api-preparation-and-ml.md#4-current-prototype-preparation)

### [Basic preparation](api-preparation-and-ml.md#basic-preparation)

### [ML preparation](api-preparation-and-ml.md#ml-preparation)

### [Machine-learning jobs](api-preparation-and-ml.md#machine-learning-jobs)

## [5. Current prototype: errors and browser-only capabilities](api-limits-and-security.md#5-current-prototype-errors-and-browser-only-capabilities)

### [Current limits and hosted security settings](api-limits-and-security.md#current-limits-and-hosted-security-settings)

### [Local workflow runner and finance example](api-limits-and-security.md#local-workflow-runner-and-finance-example)

## [6. Proposed platform: shared contract](api-platform-proposal.md#6-proposed-platform-shared-contract)

### [Identity, workspaces and permissions](api-platform-proposal.md#identity-workspaces-and-permissions)

### [Endpoint families](api-platform-proposal.md#endpoint-families)

### [Common request/response behavior](api-platform-proposal.md#common-requestresponse-behavior)

### [Idempotency and concurrency](api-platform-proposal.md#idempotency-and-concurrency)

### [Proposed limits, not existing guarantees](api-platform-proposal.md#proposed-limits-not-existing-guarantees)

## [7. Proposed data and integration workflows](api-platform-proposal.md#7-proposed-data-and-integration-workflows)

### [File ingestion](api-platform-proposal.md#file-ingestion)

### [SQL ingestion and provider actions](api-platform-proposal.md#sql-ingestion-and-provider-actions)

### [Cleaning and future ML support](api-platform-proposal.md#cleaning-and-future-ml-support)

#### [Planned direct SDK machine-learning operations](api-platform-proposal.md#planned-direct-sdk-machine-learning-operations)

## [8. Proposed reports and visualization](api-proposed-reports-and-jobs.md#8-proposed-reports-and-visualization)

## [9. Proposed AI-assisted creation from Python](api-proposed-reports-and-jobs.md#9-proposed-ai-assisted-creation-from-python)

### [Future SDK sketch -- not runnable today](api-proposed-reports-and-jobs.md#future-sdk-sketch----not-runnable-today)

## [10. Proposed jobs, errors and retries](api-proposed-reports-and-jobs.md#10-proposed-jobs-errors-and-retries)

### [SDK retry rules](api-proposed-reports-and-jobs.md#sdk-retry-rules)

## [11. Delivery plan and decisions still required](api-delivery-plan.md#11-delivery-plan-and-decisions-still-required)

### [Suggested implementation order](api-delivery-plan.md#suggested-implementation-order)

### [Open decisions -- this draft does not settle them](api-delivery-plan.md#open-decisions----this-draft-does-not-settle-them)

### [Compatibility and maintenance](api-delivery-plan.md#compatibility-and-maintenance)
