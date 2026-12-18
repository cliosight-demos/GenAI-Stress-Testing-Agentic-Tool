# Proposed multi-agent architecture: GenAI Stress Testing and Cliosight

**Status:** Proposal, not an implemented integration.
**Recorded:** 14 December 2026
**Update policy:** Keep this document unchanged unless the project owner
explicitly asks for it to be updated to reflect an agreed architecture change.
Routine implementation, documentation updates and roadmap changes do not
authorize edits to this document.

## Purpose

The GenAI Stress Testing Agent runs tests. The Cliosight Agent turns the
results into a daily report, compares performance over time and delivers
the findings. The two projects remain independently deployable.

```text
GenAI Stress Testing Agent
  Plans tests, executes them and collects metrics
           |
           | Agent2Agent (A2A): reporting task and structured results
           | Return path: task status and report artifact
           v
Cliosight Agent
  Discovers available tools, plans analysis and reviews results
           |
           v
Existing Cliosight APIs, Python SDK and workflow engine
           |
           +-- Historical datasets and statistical comparisons
           +-- Local Ollama analysis and summaries
           +-- Dashboard reports and email delivery
```

## Agent communication

Use **Agent2Agent (A2A)** from the first integration. Cliosight advertises
its reporting skill through an Agent Card. The stress testing agent discovers
the skill, authenticates and submits a reporting task with structured results.
It can track progress and retrieve the resulting report as an artifact.
Existing REST APIs and signed webhooks remain available for conventional
integrations; they are not the primary agent-to-agent interface.

## Daily reporting flow

1. The stress testing agent completes its scheduled run and submits the
   results. A proposed payload includes a unique run ID, reporting period,
   workload and model identifiers, test counts, failures, success rate,
   mean and P95 latency, and token usage.
2. Cliosight validates the results and stores them in a historical dataset.
   A repeated submission for the same run should not duplicate data or email.
3. The workflow compares equivalent workloads against the previous day
   and the preceding seven days. It flags missing or incomparable data
   rather than treating it as zero.
4. Cliosight publishes a dashboard report and emails authorized recipients.
   The requesting agent receives the task outcome and report artifact.

## Execution and control

Start with deterministic workflows for ingestion, calculations, reporting
and delivery. Daily reporting need not wait for autonomous planning.
Later, the Cliosight Agent can select approved tools, investigate anomalies,
evaluate intermediate results and revise its plan. Keep calculated metrics
separate from AI interpretations.

Start autonomous analysis read-only. Scope memory and tool permissions to
the authorized account. Require approval for writes and email outside an
explicitly authorized workflow. Record decisions, tool calls and outcomes;
enforce resource limits and support cancellation at safe checkpoints.

## Deployment and open decisions

Target a single Linux VM initially, subject to benchmarking. Reuse Python,
local Ollama, SQLite or MySQL, and local mail delivery. No additional
containers, message broker or paid reporting AI service are planned.

Before implementation, agree on the A2A version and transport, authentication
and authorization, reporting skill and payload schema, schedule and time zone,
comparison rules, retry behavior, recipients and artifact retention.
