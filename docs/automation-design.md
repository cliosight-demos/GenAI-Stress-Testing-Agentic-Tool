# Automation design and status

This is the design for the local prototype, not a claim that every feature is
implemented. The automation UI marks planned capabilities explicitly.

## Building blocks

| Block | Responsibility | Current status |
|---|---|---|
| Workflow trigger | Start a saved workflow manually, on a schedule, event, email or signed webhook | Implemented separately from workflow configs |
| Workflow | Define ordered steps and connect inputs to previous outputs | Implemented as JSON; job definitions are embedded |
| Job | Perform one allowlisted action | Built-in operations, including the manual GenAI pipeline, older Easy scores and a non-destructive day summary; standalone saved jobs cannot be referenced |
| Run | Queue work and show status, step details and outputs | Implemented by the worker |
| SQL job and database trigger | Execute approved SQL or react to a database change | Planned; standalone trigger SQL is stored, not executed |
| Notebook function | Invoke a named, versioned Python function as a job | Planned; notebooks are not workflow jobs |

Natural-language generation creates a reviewable draft of currently supported
config types using a local model. It does not execute or schedule the draft.
Choose **GenAI pipeline** as the draft source and select **Generate draft** for
the tested Easy → Medium → Hard template.

## Implemented manual GenAI workflow

### Execution and isolation

Cliosight's worker executes three ordered `genai_pipeline` jobs: Easy, Medium
and Hard. Each job snapshots its rule, preflights and generates cases, enforces
per-language review, runs configured targets and reports each completed run.
All selected languages are generated, so the new pipeline does not depend on
the incomplete older Easy case files.

The adapter uses isolated GenAI subprocesses and owner-scoped artifact
directories rather than the mutable standalone GenAI web API. It does not
change that UI's cases, models or policies. Each target has a private harness
checkpoint; generation/review stage markers prevent silently repeating
uncertain work. The generic external API's SSRF rules remain unchanged.

The worker needs the GenAI dependencies, Python 3.11+, Copilot CLI login,
prepared Ollama models and the Docker image. Set `CLIOSIGHT_GENAI_PYTHON`
when its interpreter differs from the worker's. Each run requires
`{"allow_copilot": true}`; even Easy generation uses cloud preflight and review.
No schedules are created.

### Human and AI review

The workflow definition stores one `either`, `human` or `ai` policy for each
selected language at each difficulty. It is independent of the interactive
GenAI page's saved settings. The older Easy-only jobs retain their single
policy per target.

`ai` and `either` invoke independent Copilot review. `human` pauses the queued
run. Under **Runs → Details**, the signed-in owner sees the complete cases,
confirms review and approves their fingerprint; approval is CSRF-protected
and records the account and timestamp. The user then explicitly resumes.
Changed or stale cases cannot reuse that approval.

Approvals become current language-specific fingerprints before harness calls.
AI is never presented as human approval. These remain local prototype
records, not cryptographic attestations of reviewer expertise. The agent loop
and reference benchmark retain their separate review rules.

### Reporting, pauses and failures

Before each target invocation or delivery retry, the worker verifies that
the configured A2A receiver belongs to the workflow account and has the same
server origin. The worker's reporting token must match that receiver.

Completed runs are archived before A2A delivery. A delivery error pauses the
workflow; resuming sends the identical archived run ID, relying on existing
receiver deduplication rather than repeating model calls. Success includes
run/task IDs. Incomplete responses and code infrastructure failures are not
sent as completed model results.

Pause/stop is checked between targets and workflow steps, not within a model
call. A new process can resume a deliberate review/delivery pause from saved
state. An interrupted or timed-out model stage fails closed; inspect the
private `execution.log` before starting a new run. **Retry** creates a fresh
workflow and can repeat costs. Completed reports are not rolled back.

## Daily retention target

After day close in `Asia/Kolkata`, group completed results by model, difficulty
and language. Verify the aggregate before deleting the corresponding detailed
reports, daily dataset rows and A2A history. Preserve unrelated data, the
historical demo aggregate and GenAI run archives. Retrying, late arrivals,
concurrent imports and crashes must not lose results or double-count them.

The A2A task write and application import currently use separate transactions;
deleting a task alone allows its archived run to be imported again. A durable
deduplication and recovery strategy is required. Any schema change must also
support account backup, restore and integrity checks.

**Status:** the UI offers a non-destructive closed-day summary workflow for a
chosen dataset of complete-run schema v3 reports. It validates each report and
its rows, groups individual completion times in `Asia/Kolkata`, and saves a
separate report. It reads only the supplied dataset; rerun it after late
arrivals and check other datasets, including runs crossing dataset dates. It
does not establish that all reports have arrived and cannot authorize deletion.

Verified cleanup remains unimplemented. The all-level GenAI pipeline is
manual-start only; no daily schedules have been configured.

## Deferred general-purpose design

Reusable jobs should have owner-scoped IDs, explicit versions and input/output
contracts. A workflow may include inline jobs or references pinned to versions;
inputs can come from the trigger or prior outputs. SQL jobs need parameterized
values, explicit data-source permissions and transaction boundaries. A SQL
trigger executes inside its database transaction; a reliable outbox is needed
to dispatch a workflow without running slow network operations in the trigger.

A notebook-function job needs a selected function, reviewed source and setup,
pinned dependencies and a reproducible worker environment. Notebook state in
an interactive session is not an execution contract. Running user-provided
Python or SQL requires an explicit trust and isolation model; the current local
prototype is not a sandbox for untrusted code.
