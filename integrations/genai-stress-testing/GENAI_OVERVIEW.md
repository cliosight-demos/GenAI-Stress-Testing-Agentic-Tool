# GenAI stress testing: detailed guide

[Back to the guide index](GUIDE.md).

For a shorter introduction and quick start, see the [README](README.md).

A multilingual stress-testing tool that checks whether a GenAI model follows a
source rule, in explanations and in generated code. It is a GHCI 2027
Hackathon project and lives in the
[Cliosight repository](../../README.md) as an integration. It can send its
completed runs to Cliosight; this guide covers the testing tool only.

### Find what you need

- [Set up the tool](GENAI_SETUP_AND_UI.md#setup-python-311-stdlib-for-local-providers)
- [Use the local web UI](GENAI_SETUP_AND_UI.md#local-ui)
- [Screenshot walkthrough](../../docs/baseline-walkthrough.md)
- [Run a rule from the command line](../../README.md#run-a-rule-from-the-command-line)
- [Create a baseline](GENAI_SETUP_AND_UI.md#baseline-creation)
- [Automate Easy → Medium → Hard](GENAI_SDK_AND_PIPELINES.md#manual-easy--medium--hard-pipeline)
- [Use Python and notebooks](GENAI_SDK_AND_PIPELINES.md#python-sdk-jupyter-and-local-runs)
- [Inspect the current demo](GENAI_WORKFLOW.md#current-demo-workflow)

For details, jump to [model discovery](#model-discovery),
[supporting-model routing](#supporting-model-routing),
[baseline cases and splits](GENAI_SETUP_AND_UI.md#baseline-cases-and-splits), or
[baseline results and reporting](GENAI_SETUP_AND_UI.md#baseline-results-and-reporting).

## Solution overview and key features

The tool probes a model in English and Hindi against a source rule and records
the outcomes, so that candidate models and reviewed changes can be compared.

- Generate rule-grounded test cases with a drafter and critic, then review
  cases before using them.
- Run one target model at a time against the same reviewed cases, with answer
  verification and executable code checks.
- Compare a baseline with a prompt-only candidate and record recoveries as
  well as regressions; the workflow does not train or modify the target model.
- Keep detailed local run records and, when explicitly configured, send them to
  a reporting app over A2A.

```mermaid
flowchart LR
    G["GenAI stress-testing tool"] -->|"A2A: completed results"| C["Cliosight: datasets and reports"]
    C -->|"Task status and report artifact"| G
```

The testing tool evaluates models. Cliosight validates, stores and displays
results; its reporting receiver does not use a model.

## Technology stack and system architecture

A Python CLI, a local web UI on port 8765 and a Python SDK share one test
harness. Models run locally through Ollama or through GitHub Copilot, using the
GitHub Copilot SDK with the authenticated Copilot CLI. Generated code is checked
in Docker. An A2A 1.0.0 JSON-RPC client sends reports.

```mermaid
flowchart LR
    UI["Web UI, CLI or Python SDK"] --> H["Test harness"]
    W["Cliosight workflow worker"] --> P["Isolated GenAI pipeline"]
    P --> H
    H --> OL["Local Ollama"]
    H --> CP["GitHub Copilot SDK"]
    H --> DK["Docker code checks"]
    H --> AR[("Run archives")]
    AR --> A2A["A2A client"]
    A2A --> RX["Cliosight receiver"]
```

Completed runs are archived before optional A2A reporting; delivery errors
identify the archive. See the [A2A sender guide](docs/A2A_REPORTING_CLIENT.md).

**Python SDK:** `cliosight.sdk` installs from this folder. It is a local
package, not a published one, and its reference is a work in progress. It has a
read-only `GenAIStressClient` and execution functions; see
[Python SDK, Jupyter and local runs](GENAI_SDK_AND_PIPELINES.md#python-sdk-jupyter-and-local-runs).

## GenAI models and components used

The workflow separates model roles so their responsibilities and settings can
be reviewed independently:

- **Preflight reviewers:** Claude Opus 5.5 and GPT-6.3 Astra via Copilot
  review source-rule ambiguity before generation or a new agent cycle.
- **Adversary and critic:** configurable local Ollama or Copilot models draft
  multilingual cases and check them against the rule.
- **Target:** one selected model at a time, such as local Aya Expanse 8B or
  Qwen3 8B, or an available Copilot model.
- **Verifier:** checks required answer facts, with a deterministic number
  gate; generated code is separately tested against expected values.
- **Optional dispute auditor:** can flag disagreement but cannot convert a
  failed result into a pass.

The lineup is configurable and availability changes by environment and
account. A model name or a passing run is not proof of general reliability;
compare models on the same reviewed cases and retain the recorded settings.

### Cloud provider choice

The hackathon prototype keeps GitHub Copilot for cloud models: the SDK is
already integrated, and one Copilot account can access models from multiple
providers. Eligible usage draws on the account's included AI credits, shared
with its other Copilot activity. Copilot models are remote; Ollama models run
on the machine hosting the tool.

[OpenRouter](https://openrouter.ai/docs/guides/overview/models) and
[Hugging Face Inference Providers](https://huggingface.co/docs/inference-providers/index)
are possible future hosted alternatives for accessing additional models.
Neither is currently integrated; the tool does not support arbitrary
OpenAI-compatible API targets today. A compatible API alone does not make a
provider available in this application.

Ollama is a local serving runtime, whereas OpenRouter and Hugging Face's
hosted inference services send requests to remote infrastructure. They are
alternatives for accessing a model, not equivalent privacy or deployment
choices. OpenRouter offers both open-weight and proprietary models. A model
being listed on either platform does not establish that it is open source.

More available models do not guarantee better results: compare candidates on
the same reviewed tasks, including language, accuracy, latency and cost.

#### Model discovery

The Cliosight automation worker checks the Copilot catalog, installed Ollama
models and a rolling page of Ollama's public catalog daily in the background;
interrupted checks are retried. It records observed catalog changes, but the
public catalog page is not exhaustive and unknown Copilot model versions cannot
establish whether a model changed.

The GenAI UI reads the worker's SDK snapshot for Copilot dropdowns, excludes
account-disabled models and models selected in other roles, and rereads the
cache every five minutes while idle. Missing, stale and failed discovery are
shown explicitly. The worker refreshes once per 24 hours while running.

This discovery does not call models, download models, run evaluations or
change roles. Separately, the automation worker checks GitHub's published
retirement table weekly for the web tier presets, saved roles, baseline reviewer
panels, and fixed preflight and review models. The GenAI page shows the latest
check, affected roles and failures. The worker must be running; an offline
worker cannot check on schedule. GitHub may announce changes before updating
its table, and Auto selections do not identify a fixed model.

The retirement watch makes no model calls: the configured evaluation limit is
zero, so it only alerts and does not evaluate candidates or replace models.
Changing this requires an explicit evaluation budget and implementation of
the evaluation workflow. The first
registered Cliosight account can read discovery status at
`GET /api/ai/model-discovery`.

#### Web research and model eligibility

Catalog discovery is implemented; broader web research and licensing,
deployment, privacy and suitability checks remain manual. UI eligibility is
not approval for adaptive routing. See the detailed
[model research process](GENAI_MODEL_RESEARCH_AND_SCALABILITY.md#web-research-and-model-eligibility).

#### Alternatives to local Ollama access

OpenRouter, Hugging Face hosted inference and additional self-hosted engines
are **future scalability options**, not current integrations. See the
[access comparison and adoption gates](GENAI_MODEL_RESEARCH_AND_SCALABILITY.md#alternatives-to-local-ollama-access).

#### Supporting-role scores

The Python SDK provides `build_role_scores(context, cases)` for descriptive
supporting-role evaluation scores. Supply a context identifying the role,
domain, business rule, language and evaluation configuration. Each development
case must have an ID, a dimension, a human reviewer's identifier, and boolean
outcomes for the same provider/model/version candidates.

This function checks the supplied shape and returns per-dimension pass rates
and Wilson intervals; it cannot establish that the reviews are authentic or
independent. The intervals assume independent, representative cases and do not
compare paired models.
They do not certify fairness, security or suitability for automatic routing.
Held-out cases and target-model results are rejected.

```python
from cliosight.sdk import build_role_scores

context = {
    "role": "verifier", "domain": "banking", "business_rule": "fee-rule-v1",
    "language": "hi", "evaluation": "human-review-v1",
}
cases = [{
    "id": "case-1", "dimension": "mathematics", "split": "development",
    "reviewed_by": "reviewer-id",
    "outcomes": [
        {"provider": "ollama", "model": "model-a", "version": "digest-a", "passed": True},
        {"provider": "ollama", "model": "model-b", "version": "digest-b", "passed": False},
    ],
}]
scores = build_role_scores(context, cases)["scores"]
```

The example shows the input shape only; one case is not enough to determine
which model is better.

#### Supporting-model routing

`select_role_model(context, cases, current, available, required_dimensions)`
is an offline decision function for the same input. It considers only models
from the configured provider and requires a matching available model version
and at least 30 paired development cases per required dimension.

A candidate must beat the configured model in every required dimension using a one-sided
exact paired sign test, with a Bonferroni adjustment for candidates and
dimensions; if there is no unique accuracy leader it retains the configured
model. These conservative checks do not prove safety or model suitability.

The caller must authenticate reviews, match context to the actual task and
verify that availability and versions are current. If the configured model
is unavailable, the caller must report the error rather than use it.
This selector is connected only to Cliosight row-summary jobs and the GenAI
web-run answer verifier, using app-captured and approved local evidence.

#### Evidence review and retention

The Cliosight home page offers owner-only supporting-model evidence reviews,
separately for Cliosight and GenAI. If the owner has not decided after
24 hours, the background worker can send owner-confirmed non-sensitive,
synthetic evidence to a Copilot committee: Claude Opus 5.6, GPT-6.3 Astra and
Gemini 4 Neon. All three must approve. Submission requires explicit Copilot
cost consent and includes scenarios, expected results and model outputs.

The owner may approve, reject or delete the evidence, including after an AI
decision. A request already sent to a model cannot be recalled.
Evidence and review history are stored in a separate `role-reviews.sqlite3`
file beside the Cliosight application database; account backups do not include it.

Changing an owner's username or password makes their existing reviews inaccessible
and prevents pending reviews from running, so review or delete them first. Older
records without an owner binding are likewise inaccessible and are not processed.
These records remain in the database until an administrator securely removes them.

The worker and web app must run the updated code; set `CLIOSIGHT_GENAI_PYTHON`
to the GenAI environment with the Copilot SDK. A failed or interrupted review
is shown as an error and is not automatically retried.

The application does not enforce a spending budget; model availability and
pricing depend on the Copilot account. AI review is not human approval or proof
of safety or fairness.
Manually submitted outputs are not independently authenticated and cannot
authorize automatic routing. This committee is not used for baseline creation.

#### Routing scope and switches

The owner can queue local paired evaluations from Cliosight home using synthetic
cases and installed, versioned models. Captured evidence must be owner-approved
or approved by the committee before it is eligible for routing. Separate
switches govern new Cliosight row-summary jobs and GenAI web `run`/`fix` answer
verification. Exact task context and at least 30 reviewed paired development
cases are required; insufficient evidence retains the configured model.

**Scope limitation:** GenAI adaptive routing covers only the local answer
verifier in web `run` and `fix` jobs. The adversary, critic, dispute auditor,
target and other GenAI use cases are not routed. Cliosight adaptive routing
covers only local row-summary jobs, not its other use cases. Copilot models,
baseline creation and workflow pipelines are not routed in either app. See the
[API guide](../../docs/api-guide.md#captured-evaluations-and-limited-routing)
for the evaluation formats, limits and caveats.

#### Illustrative provider pricing

Pricing changes. For illustration, on December 28, 2026, the listed standard
rates for Claude Opus 5.5 were $4 per million input tokens and $20 per million
output tokens on both [Copilot](https://docs.github.com/en/copilot/reference/copilot-billing/models-and-pricing)
and [OpenRouter](https://openrouter.ai/anthropic/claude-opus-5.5). At those
rates, one million input and 100,000 output tokens cost $6 of Copilot usage
or approximately $6.33 with OpenRouter's Standard 5.5% credit-purchase fee.

This excludes taxes, caching and other charges; actual usage and provider
rates vary. Copilot usage first draws on available plan credits, which reset
monthly; check the current [plan allowance and billing](https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing)
and set an appropriate spending budget before running.

A subscription does not automatically authorize sharing access in a public
multi-user service; verify applicable terms and safeguards before deployment.

```mermaid
flowchart LR
    PF["Source-rule preflight"] --> AD["Adversary"]
    AD --> CR["Critic"]
    CR --> RV["Human or labeled AI review"]
    RV --> TG["Target model"]
    TG --> VF["Answer verifier and number gate"]
    TG --> CV["Executable code checks"]
    VF -.->|"optional"| DS["Dispute auditor"]
```

## Data sources and processing approach

Inputs are source rules and fictional banking and retail examples included
with the tool, plus test cases generated from those rules and reviewed before
execution. Examples cover fees, deposits, loyalty points, shipping, returns
and coupons. The English/Hindi cases are a focus, not a claim that every
possible translation or policy interpretation is covered.

For each run, the harness records case details, prompts, target responses,
verification results, and available model/run settings. Code outputs are
executed against expected values; answer checks combine model-assisted fact
verification with a numeric gate. Incomplete infrastructure failures are not
counted as model failures, and comparisons are meaningful only when the cases
and relevant settings are comparable.

Optional A2A reports are limited to 100 records and 1 MiB per request.

```mermaid
flowchart LR
    R["Fictional rules"] --> G["Generated multilingual cases"]
    G --> RV{"Required approvals?"}
    RV -->|"Missing"| HOLD["Pause"]
    RV -->|"Present"| RUN["Target responses and verdicts"]
    RUN --> AR[("Private archive")]
    AR --> REP["Failure report or scoreboard"]
    AR --> A2A["A2A run report"]
```

## Security, privacy, and responsible AI considerations

The tool is local-first, but Copilot preflight and any configured Copilot
roles send source rules, prompts, or responses to GitHub and may use account
credits. Use only material approved for that service; keep run archives,
drafts, checkpoints, and reports private because they can contain source
rules and model responses.

Generated code runs in a disposable Docker container configured without
network access or host bind mounts and with resource limits. Container
isolation is not a proof of safety. Human review remains important: AI review,
model agreement, numeric checks, and passing tests can all be wrong or
incomplete. The workflow evaluates model behavior; it does not train the
target model or certify business policy.

```mermaid
flowchart LR
    T["Testing tool"] -->|"Preflight, AI review and Copilot roles"| CP["Cloud: GitHub Copilot"]
    T --> DK["Local: Docker, no network or host mounts"]
    T --> AR["Local: private archives"]
    T -->|"Report-only token"| RX["Local: loopback A2A receiver"]
```

## Scalability and potential real-world application

Future model/provider expansion, web research and controlled adoption are
described in the [scalability roadmap](GENAI_MODEL_RESEARCH_AND_SCALABILITY.md#future-scalability-scope-and-adoption-gates).

The approach can be extended with additional reviewed rules, languages and
targets. Potential applications include testing high-impact rule-driven
workflows in banking, insurance, and other regulated services. A real
deployment would need representative approved cases, privacy and access
controls, model/version tracking, independent validation, and operational
review.

Results help teams choose among candidate models and measure whether a
specific change improves results on a fixed test set. The tool runs one target
at a time, and results from different cases, difficulty levels, verifiers, or
changing model versions do not establish a universal ranking.
