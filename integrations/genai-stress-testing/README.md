# GenAI stress testing

A multilingual stress-testing tool that checks whether a GenAI model follows a
source rule, in explanations and in generated code. It is a GHCI 2027
Hackathon project and lives in the
[Cliosight repository](../../README.md) as an integration. It can send its
completed runs to Cliosight; this README covers the testing tool only.

### Find what you need

- [Set up the tool](#setup-python-311-stdlib-for-local-providers)
- [Use the local web UI](#local-ui)
- [Screenshot walkthrough](../../docs/baseline-walkthrough.md)
- [Run a rule from the command line](../../README.md#run-a-rule-from-the-command-line)
- [Create a baseline](#baseline-creation)
- [Automate Easy → Medium → Hard](#manual-easy-medium-hard-pipeline)
- [Use Python and notebooks](#python-sdk-jupyter-and-local-runs)
- [Inspect the current demo](#current-demo-workflow)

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
[Python SDK, Jupyter and local runs](#python-sdk-jupyter-and-local-runs).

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

[OpenRouter](https://openrouter.ai/pricing) is a possible future alternative
with a broader model catalog and pay-as-you-go access. It is not currently
integrated; the tool does not support OpenAI-compatible API targets today.
More available models do not guarantee better results: compare candidates on
the same reviewed tasks, including language, accuracy, latency and cost.
The Cliosight automation worker checks the Copilot catalog, installed Ollama
models and a rolling page of Ollama's public catalog daily in the background;
interrupted checks are retried. It records observed catalog changes, but the public catalog page is not
exhaustive and unknown Copilot model versions cannot establish whether a model
changed. This discovery does not call models, download models, run evaluations
or change roles. Automatic retirement handling is not implemented. The first registered Cliosight account can read discovery status
at `GET /api/ai/model-discovery`.

The Python SDK provides `build_role_scores(context, cases)` for descriptive
supporting-role evaluation scores. Supply a context identifying the role,
domain, business rule, language and evaluation configuration. Each development
case must have an ID, a dimension, a human reviewer's identifier, and boolean
outcomes for the same provider/model/version candidates. This function checks
the supplied shape and returns per-dimension pass rates and Wilson intervals;
it cannot establish that the reviews are authentic or independent. The intervals
assume independent, representative cases and do not compare paired models.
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

`select_role_model(context, cases, current, available, required_dimensions)`
is an offline decision function for the same input. It considers only models
from the configured provider and requires a matching available model version
and at least 30 paired development cases per required dimension. A candidate
must beat the configured model in every required dimension using a one-sided
exact paired sign test, with a Bonferroni adjustment for candidates and
dimensions; if there is no unique accuracy leader it retains the configured
model. These conservative checks do not prove safety or model suitability.
The caller must authenticate reviews, match context to the actual task and
verify that availability and versions are current. If the configured model
is unavailable, the caller must report the error rather than use it.
This selector is connected only to Cliosight row-summary jobs and the GenAI
web-run answer verifier, using app-captured and approved local evidence.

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
is shown as an error and is not automatically retried. The application does
not enforce a spending budget; model availability and pricing depend on the
Copilot account. AI review is not human approval or proof of safety or fairness.
Manually submitted outputs are not independently authenticated and cannot
authorize automatic routing. This committee is not used for baseline creation.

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

Pricing changes. For illustration, on December 28, 2026, the listed standard
rates for Claude Opus 5.5 were $4 per million input tokens and $20 per million
output tokens on both [Copilot](https://docs.github.com/en/copilot/reference/copilot-billing/models-and-pricing)
and [OpenRouter](https://openrouter.ai/anthropic/claude-opus-5.5). At those
rates, one million input and 100,000 output tokens cost $6 of Copilot usage
or approximately $6.33 with OpenRouter's Standard 5.5% credit-purchase fee.
This excludes taxes, caching and other charges; actual usage and provider
rates vary. Copilot usage first draws on available plan credits, which reset
monthly; check the current [plan allowance and billing](https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing)
and set an appropriate spending budget before running. A subscription does
not automatically authorize sharing access in a public multi-user service;
verify applicable terms and safeguards before deployment.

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

Inputs are source rules and fictional banking product requirements included
with the tool, plus test cases generated from those rules and reviewed before
execution. Current examples cover late fees, home-loan eligibility, and
deposit calculations. The English/Hindi cases are a focus, not a claim that
every possible translation or policy interpretation is covered.

For each run, the harness records case details, prompts, target responses,
verification results, and available model/run settings. Code outputs are
executed against expected values; answer checks combine model-assisted fact
verification with a numeric gate. Incomplete infrastructure failures are not
counted as model failures, and comparisons are meaningful only when the cases
and relevant settings are comparable.

Optional A2A reports are limited to 100 records and 256 KiB.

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

## Python SDK, Jupyter and local runs

The local `cliosight.sdk` package is the same harness used by the local web UI.
These notebooks, in the repository root, run synthetic examples by default and
require explicit opt-in for model calls and account writes:

- [genai_run_analysis.ipynb](../../notebooks/genai_run_analysis.ipynb): an SDK baseline,
  prompt-only retest, comparison and optional reporting. It does not train the
  target model.
- [genai_sdk_bridge.ipynb](../../notebooks/genai_sdk_bridge.ipynb): run a reviewed
  benchmark, report it, then read and compare the saved results. It finds the
  project root from an account working copy, or accepts an explicit
  `PROJECT_ROOT`, and changes the kernel working directory there when its
  opt-in operations are enabled.
- [genai_scoreboard.ipynb](../../notebooks/genai_scoreboard.ipynb): a response-level
  scoreboard from archived runs.
- [genai_client_workflow.ipynb](../../notebooks/genai_client_workflow.ipynb): working
  with synthetic stress results in a Cliosight account.

Use Python 3.11 or newer. From this integration directory, in the environment
used by Jupyter and the web UI:

```bash
python -m pip install -r requirements.txt
```

This installs the local SDK, Copilot Python SDK, local client dependencies and
notebook kernel dependencies.
Copilot CLI and its login, Ollama and its model files, Docker and a Jupyter
server must be installed separately. For an independent Jupyter server,
register and select this Python 3.11+ environment as a kernel:

```bash
python -m ipykernel install --user --name cliosight-genai --display-name "Cliosight GenAI"
```

To use this environment in Cliosight's managed JupyterLab, see the
[Cliosight guide](../../CLIOSIGHT_GUIDE.md#jupyter-notebook).
Copilot roles use the Copilot SDK and authenticated Copilot CLI, not a
VS Code-specific API; other IDEs can run the Python code when those
prerequisites and the relevant model access are available.
The Docker image named by `cliosight.verify_code.IMAGE` must also already be
present locally: sandbox creation uses `--pull=never` and `--network=none`.
To install only the SDK for an offline run, use
`python -m pip install --no-index --no-build-isolation --no-deps .` after
installing the build dependencies in that environment. Prepare dependencies,
local model files and reviewed cases before disconnecting. Merely having a
local target does not make configured cloud verifier or reviewer roles offline.

### Read-only client and final scoreboard

The web UI's **Python SDK Docs** button (`/python-sdk`) documents the
client and downloads [genai_scoreboard.ipynb](../../notebooks/genai_scoreboard.ipynb).
The notebook defaults to synthetic saved runs: no model calls, login, account
writes or scheduling. Opt in to reading selected archives and saving a
scoreboard snapshot.

```python
from cliosight.sdk import GenAIStressClient
from cliosight_client import CliosightClient
from getpass import getpass

owner = CliosightClient("http://127.0.0.1:5000")
owner.login(input("Cliosight owner username: "), getpass("Password: "))
genai = GenAIStressClient("http://127.0.0.1:8765", cookie_jar=owner.session.cookies)
catalog = genai.runs()  # choose run IDs explicitly
records = genai.read_run(run_id)
rows = genai.scoreboard([records])
```

The client is read-only and loopback-only, with proxies and redirects
disabled. `metadata()`, `runs()` and `read_run()` read the configured server;
`scoreboard()` is deterministic local processing. The existing execution SDK is
unchanged. An empty archive list is not a zero score.

Scores count each answer/code response once, not each fact or code check.
Infrastructure errors are incomplete, not model failures; no completed
responses means no score. Optional `expected_cases` maps each selected run ID to
its original `(rule_id, language, kind)` triples. It detects planned missing
responses; without plans, coverage is unknown. Missing entire runs cannot be
inferred. The report retains verification settings, case fingerprints and raw
records. Different cases, difficulty or verifiers do not support fair rankings.
AI verdicts need human review, and historical records do not certify case
approval.

### Manual Easy → Medium → Hard pipeline

In Cliosight, select **Automation → Configure GenAI pipeline**. Review the
JSON and save it. No schedule is created.

Each level has editable `languages`, per-language `review_policies`, model
`roles` and `targets`. Defaults are:

| Level | Target lineup | Required case review |
|---|---|---|
| Easy | Local Ollama `qwen3:8b` | Two Copilot reviewers and human approval for English, Hindi and Hinglish |
| Medium | Copilot Claude Sonnet 5.5 | Two Copilot reviewers and human approval for English, Hindi and Hinglish |
| Hard | Copilot Gemini 4 Carbon | Two Copilot reviewers and human approval for English, Hindi and Hinglish |

#### Generation and approvals

The pipeline snapshots the selected source rule, performs mandatory Copilot
preflight and generates fresh cases for every selected language, including
Kannlish. Known matching rules use the existing deterministic reference.

The new draft sets `dual_copilot_review` and uses Claude Opus 5.5 and
GPT-6.3 Astra to review every selected language; both must approve.
Human-required languages pause the workflow; AI review is not human approval.
The generated draft requires human approval for all three selected languages. Older
saved workflows retain their settings; save a new draft to enable dual review.
Two named Copilot answer reviewers, Gemini 4 Hydrogen and GPT-6.3 Astra
by default, are configured even for Easy. Review the targets and languages
before running: these cloud calls use credits.

Open **Runs → Details**, inspect the rule, facts, tests and translations,
confirm **Approve required languages**, then select **Resume**. A stale
approval cannot authorize changed cases.

#### Start and inspect

Configure A2A for the workflow's account and start the Cliosight worker.
It needs a Python 3.11+ GenAI environment; set `CLIOSIGHT_GENAI_PYTHON` if
the worker's Python is different.

Start the saved workflow manually with `{"allow_copilot": true}` only after
accepting cloud data transfer and credit usage. The default input is false.
Ollama models, Copilot login/model access and the Docker image must already
be prepared.

Each completed target is archived and sent as a schema-v3 A2A report. Check
Cliosight's **Reports**, **Stress scoreboard**, and the workflow's run/task IDs.
If the answer reviewers disagree, the run pauses before reporting. In **Runs →
Details**, choose a pass/fail decision for each disputed answer, save, and
resume; the report records the human decision and original opinions.
The [Cliosight guide](../../CLIOSIGHT_GUIDE.md#manual-genai-pipeline) has the complete steps.

#### Isolation and recovery

Each level uses its own private pipeline state, source snapshot and target
checkpoints under the owning workflow's artifact directory. It does not
change the standalone GenAI UI's saved choices or cases; that web server
does not need to be running.

Delivery errors pause for attention. **Resume** retries the same archived
run ID without repeating completed model calls. Changed configurations,
rejected review, incomplete code infrastructure or interrupted execution
fail explicitly; inspect the named `execution.log` before starting a new run.

Pause/stop applies at target boundaries, not within a target call. A new
**Retry** starts a fresh workflow and may repeat cloud costs. The pipeline
does not aggregate days, delete records or create daily schedules.

### Older Easy-only score workflow

`stress_daily.workflow()` in [stress_daily.py](../../cliosight_app/genai/stress_daily.py) supplies a
Cliosight workflow that runs the saved Easy cases through this SDK and saves a
score snapshot. It is not scheduled automatically. Its saved Kannlish case
file is not currently present; it fails closed if a required case is missing
or unreviewed. Use the new pipeline above to generate fresh cases rather
than depending on these older files.

#### Review policy settings

Each target job can set `review_policy` to `either` (default), `human`, or
`ai`. Human and AI require current language-specific approvals; old unscoped
approvals work only with `either`. In the GenAI UI, select a policy beside each
language; choices are saved per difficulty on the local GenAI server and checked
for runs and reruns. This does not perform review. The SDK also accepts a
per-language `review_policies` mapping; the CLI `run` and `fix` commands offer
one `--review-policy` for all languages. The agent loop and reference benchmark
use their own review rules. Review records are local metadata, not authenticated
identities. The queued pipeline has its own saved configuration; changing
the interactive dropdowns does not change saved workflow definitions.

#### Results and runtime

The workflow uses only locally downloaded Ollama targets and a local verifier,
with no Copilot calls. Phi-4 verifies answers except when it is the target, in
which case Qwen3.5 verifies them; code runs in the isolated Docker sandbox.
Snapshots show passed/completed responses, incomplete counts, model, language,
kind, case fingerprints and review provenance. A partial snapshot is marked
incomplete and the workflow fails rather than reporting missing responses as
failures. AI review and verdicts are not human approval; the case sets differ
by language, and the older Hinglish/Kannada code cases do not enforce an integer
return type. Do not treat the scores as definitive model rankings.

All eight configured targets across five languages require 80 responses plus
answer verification and can take many hours. The worker, Ollama, Docker and
the machine must remain available. A step runs one target; pause and stop
apply only between steps. One worker cannot process other jobs during that
step, and subsequent runs of the same workflow queue rather than overlap.
Use additional workers if other workflows need to run concurrently.

### Online example: Copilot testing roles, local Aya target

Start Jupyter with the desired roles in its environment, for example:

```bash
export TARGET_PROVIDER=ollama TARGET_MODEL=aya-expanse:8b
export ADVERSARY_PROVIDER=copilot ADVERSARY_MODEL=auto
export CRITIC_PROVIDER=copilot CRITIC_MODEL=auto
export VERIFIER_PROVIDER=copilot VERIFIER_MODEL=auto
export DISPUTE_PROVIDER=off
export OLLAMA_BASE_URL=http://127.0.0.1:11434
```

In the SDK bridge notebook, enable `RUN_ONLINE` to test previously reviewed
cases and `SEND_REPORTS` to send completed runs to the configured local
receiver. This prepared-case run uses Copilot for answer verification; it does
not invoke generation or preflight again. Generating new cases through the
documented workflow invokes the configured Copilot drafter and critic and the
mandatory preflight. Copilot calls use cloud services and may consume credits;
send only content approved for that purpose. Code is checked in Docker.
See [online demonstration results](ONLINE_DEMO_RESULTS.md) for a recorded
comparison and its limitations.

The target selector also offers local Qwen3 8B (`qwen3:8b`) and, through
GitHub Copilot, Gemini 4 Hydrogen, Gemini 4 Neon, Gemini 4 Carbon, and Claude Sonnet 5.5. Qwen's
model files must be present in Ollama; Copilot model availability and usage
costs depend on the account and plan. Choosing a target does not change the
verifier. New automatically created Cliosight run reports include the selected
target model in their names.

### Running prepared cases locally

For a prepared offline run, set the providers explicitly in the notebook's
process before starting Jupyter, for example:

```bash
export TARGET_PROVIDER=ollama TARGET_MODEL=aya-expanse:8b
export VERIFIER_PROVIDER=ollama VERIFIER_MODEL=phi4
export DISPUTE_PROVIDER=off
export OLLAMA_BASE_URL=http://127.0.0.1:11434
```

Then enable the notebook's `RUN_REVIEWED` cell after setting the item and
output paths. It loads existing reviewed cases; it does not generate or approve
them. Human and AI approval are distinct, and AI approval does not certify
translations or banking policy. A local Ollama endpoint and downloaded models
are required; a custom endpoint may be remote. Generated code is executed
in Docker. Answer verification remains model-assisted; the numeric gate can
misclassify Hindi or English number words and equivalent derived quantities,
so review those results rather than treating a gate failure as conclusive.
Generating new cases and starting a new agent cycle still require the Copilot
preflight and connectivity; prepare cases beforehand for the offline fallback.
See [offline demonstration results](OFFLINE_DEMO_RESULTS.md) for a recorded
baseline and prompt-mitigated comparison, including verification limitations.

For an explicitly local AI review of an existing item, Python callers can use
`ai_review.review(item, languages, local_model="qwen3.5:9b")`. The reviewer
must be downloaded in Ollama, and its identity is recorded with each approval.
Rejections must be resolved; local AI review is not human approval.

The SDK can also be used from a script:

```python
from cliosight.sdk import load_items, run, save_run, compare_runs

items = load_items("data/items.json")  # already reviewed for both languages
baseline = run(items, langs=("en", "hi"), ground_answers=True,
               checkpoint_path="runs/baseline-checkpoint.json")
save_run(baseline, "runs/baseline.json")
candidate = run(items, langs=("en", "hi"), ground_answers=True,
                prompt_addition="Check each condition and boundary against the rule.",
                checkpoint_path="runs/candidate-checkpoint.json")
save_run(candidate, "runs/candidate.json")
comparison = compare_runs(baseline, candidate)
print(comparison["summary"], comparison["by_language"])
```

The comparison requires the same case content, target tag, and recorded
sampling options, allowing the system prompt to change. It reports both
recoveries and regressions. It also checks recorded verification configuration
when available; older runs flag it as unknown. Model tags do not establish an
immutable model version, and older Ollama runs flag missing target options.
Counts represent target responses: each code response
may contain many separately checked inputs. Difficulty and total end-to-end
duration are not currently recorded reliably.

Set `CLIOSIGHT_AUTO_REPORT=1` and configure the local A2A receiver and token
only when report creation is desired. Each completed run is sent once by the
harness; do not send it again separately. The receiver stores detailed records
and dataset events can trigger configured workflows. Without this opt-in,
`save_run` creates local files only; use a private directory because the
convenience results file follows the process's file-creation permissions. The
optional checkpoint stores each verified response privately as it completes. After an interruption, repeat
the same call with the same arguments and `resume=True`; unfinished calls are
retried, not counted as completed. Inputs, provider settings and evaluator
source must match the checkpoint. Model tags do not establish immutable
weights, so do not change the installed model between attempts. A force-killed
process may leave a `.lock` file: remove that specific lock only after
confirming the original process has stopped. Runs without `checkpoint_path`
still do not retain partial results.

## Current demo workflow

1. **Preflight:** Copilot reviews the complete fictional source rule and blocks
   unresolved ambiguity or disagreement. It can update the source only when
   the reviewers agree on an objective correction.
2. **Generate and review:** a drafter and critic create multilingual prompts;
   deterministic reference cases supply the expected calculations where
   available. Review can be human or explicitly labeled AI review.
3. **Run:** Aya answers with the source rule supplied by default and generates
   code that is checked in Docker. `run --blind-answers` omits the rule from
   answer baselines for a separate experiment.
4. **Correct and retest:** the resumable loop analyzes failures, reviews a
   candidate, proposes a prompt-only mitigation, and compares original and
   candidate results before and after it. Optional `--auto-review` uses AI
   review and requires `--allow-copilot`. It does not train or modify Aya.
5. **Report:** completed regular runs are archived privately under
   `runs/history/` with the source rule, prompts, checks, response and verdict.
   The separate local A2A receiver can also store details when explicitly sent.

Preflight and configured Copilot roles use cloud calls and credits, even with
mock pipeline models. AI review and one successful retest do not establish
correctness or replace independent language review.

## Mandatory source-rule preflight

Before generating drafts or starting a new `agent-run` or `agent-loop`, the
app sends the complete rule to Claude Opus 5.5 and GPT-6.3 Astra through
GitHub Copilot for review. This is required even with mock pipeline models;
generation and new agent cycles are therefore **not offline**. It uses Copilot
AI credits and requires the SDK environment and signed-in Copilot CLI described
below. Run these commands with that Python environment.

Opus proposes corrections only for objectively identifiable errors; GPT
independently checks the proposal, then Opus rechecks the corrected text.
Confirmed corrections update the original source file. Ambiguity, disagreement,
invalid responses or unavailable models stop the workflow; no business-policy
decision is made automatically. A private audit under `preflight/` next to the
items file (or agent-loop checkpoint) contains the original, proposed rule and
model responses. Keep it private. When an already-generated item needs a rule
correction, regenerate and review it rather than changing the approved item.
Human approval remains available; the demo can instead use explicitly labeled
AI review as described below. Model agreement is not proof that a rule or its
arithmetic is correct.

The demo write-up of the Aya late-fee run and the finalized model roles is in [README.txt](README.txt). The raw log is [docs/findings/fresh_language_log.json](docs/findings/fresh_language_log.json).

## Demo lineup

One demo lineup uses Copilot `gemini-4-neon` for drafting,
`gpt-6.3-astra` for critique and `gemini-4-hydrogen` for answer verification.
AI review uses Copilot `claude-opus-5.5`; the target is local
`aya-expanse:8b`. Dispute auditing is off; Copilot `claude-sonnet-5.5` is an
optional auditor. Copilot calls transmit prompts to GitHub and use AI credits.
The UI's saved selections may differ. The CLI still uses its environment
variables, not the UI's saved selections.

### Choosing models for each role

These are candidates, not a ranking or a guarantee of English, Hindi, or
rule-following accuracy. Compare them on the same reviewed cases and languages.
Local models must already be downloaded; larger models generally need more
memory and can be slower, depending on quantization and hardware. Copilot model
availability and credit usage depend on the account and selected model.

| Role | Choices | Why choose one |
|---|---|---|
| Adversary | Local Sarvam 30B, Qwen3.5 9B, Nemotron 3 Nano 4B | Drafts facts, multilingual prompts and code tests. Sarvam is a larger local candidate; Qwen and Nemotron offer smaller alternatives when resources are limited. Check every draft against the rule. |
| Adversary | Copilot Gemini 4 Neon or Auto | Cloud drafting alternatives. Select Neon to request a named model; Auto lets Copilot choose, which may change between runs. |
| Critic | Local Qwen3 8B, Qwen3.5 9B, Qwen3.6 27B | Checks and may correct the draft against the rule. The larger option may need more resources; compare its corrections with the smaller options rather than assuming it is better. |
| Critic | Copilot GPT-6.3 Astra or Auto | Cloud critique alternatives. Astra requests a specific model; its credit cost can be a concern, so check the account's current rates. Auto may select a different model over time. |
| Verifier | Local Gemma 3 4B or Phi-4 | Evaluates required facts in an answer without a cloud model call. Compare their judgments with human-reviewed answers, especially across languages. |
| Verifier | Copilot Gemini 4 Hydrogen or Auto | Cloud alternatives for answer verification. Hydrogen requests a named model; Auto delegates the choice to Copilot. Neither replaces human review. |
| Dispute audit | Off, local Phi-4, Copilot Claude Sonnet 5.5 or Auto | Off avoids the extra call. Another model can flag disagreements with the primary verifier, but cannot turn a failure into a pass. A different model is not necessarily independent. |
| Target | Local Aya Expanse 8B or Qwen3 8B | Tests a downloaded model on this machine. Choose the model whose answers and code you want to measure; results for one target do not establish another's reliability. |
| Target | Copilot Gemini 4 Hydrogen, Gemini 4 Neon, Gemini 4 Carbon, Claude Sonnet 5.5 or Auto | Tests a cloud target. Named choices request a particular model; Auto allows routing to vary. Check availability and credits before running. |

Every role also offers **mock**, an offline stand-in for exercising the
pipeline, not evidence about real-model quality. **Custom model id** allows a
downloaded Ollama model or an available Copilot model; its suitability must
be evaluated separately. For more comparable runs, record the provider, model,
cases and settings; even named models can change over time.

Review is a separate choice: a human can review cases in the languages they
understand, or explicitly use Copilot Claude Opus 5.5 for AI review. AI review
is not human approval. Generation also has mandatory Copilot preflight using
Claude Opus 5.5 and GPT-6.3 Astra, even when all selectable roles are local or
mock; it sends rule text to GitHub and can use credits. Answer verification
includes a deterministic number gate, while code verification executes tests
separately. Neither model agreement nor passing tests proves correctness.

New UI-generated cases retain their chosen rule level, which appears in the
Cliosight run report name. Earlier cases and separately prepared SDK/CLI cases
without recorded levels are labeled Unspecified; switching the UI level does
not change previously generated cases.

### Historical lineup and results

One target at a time. These local models are the original logged lineup. The mandatory
Copilot preflight above still uses the cloud, including with this lineup.

| Step | Role | Model |
|---|---|---|
| 1 | Adversary | `frob/sarvam:30b` |
| 2 | Critic | `qwen3:8b` |
| 3 | Review | human |
| 4 | Target | `aya-expanse:8b` |
| 5 | Verifier | `gemma3:4b`, after the number gate |
| 6 | Dispute | Off by default; optional `phi4` flag only |

The logged run called only Aya, using hand-written late-fee cases and assumed
approval. It did not exercise the drafter, critic or model verifier.
Temperature and seed were zero; code was executed locally.

Selected results for the current English/Hindi focus:

| Language | Result |
|---|---|
| English | 10/10 pass |
| Hindi | 10/10 pass |

Aya kept the inclusive bounds in English and Hindi. This is one rule, not a full bench run. The linked historical log retains the complete results.

## 🎯 For Judges: Quick Start

**Start here**: [docs/findings/QUICK_LINKS.md](docs/findings/QUICK_LINKS.md) ← **1-minute navigation guide**

Then choose your path (the mandatory Copilot preflight now also applies):
- **Mock pipeline**: Follow [JUDGE_INSTRUCTIONS.md](JUDGE_INSTRUCTIONS.md#current-reproduction); cloud preflight still applies.
- **10 min**: See sample output — [SAMPLE_RESULTS.md](docs/findings/SAMPLE_RESULTS.md)
- **15 min**: Understand evaluation criteria — [JUDGES_CHECKLIST.md](docs/findings/JUDGES_CHECKLIST.md)

**TL;DR** (local models, Ollama already running):
```bash
export ADVERSARY_PROVIDER=ollama ADVERSARY_MODEL=frob/sarvam:30b
export CRITIC_PROVIDER=ollama CRITIC_MODEL=qwen3:8b
export VERIFIER_PROVIDER=ollama VERIFIER_MODEL=gemma3:4b
export DISPUTE_PROVIDER=off
export TARGET_PROVIDER=ollama TARGET_MODEL=aya-expanse:8b
export OLLAMA_BASE_URL=http://127.0.0.1:11434
python3 -m cliosight.cli generate --languages en hi
python3 -m cliosight.cli review --languages en hi
```

Inspect the printed source, translations, facts and tests. Only after an
actual human review, approve and execute:

```bash
python3 -m cliosight.cli review --languages en hi --approve
python3 -m cliosight.cli run --languages en hi
python3 -m cliosight.cli report
```

Full documentation in `docs/findings/`: [INDEX.md](docs/findings/INDEX.md) for navigation

---

## Included Banking PRDs

Three realistic banking application PRDs are included as test material:

1. **Late Fee Calculator** (`late_fee_calculator.md`)
   - Non-linear fee brackets based on outstanding balance
   - Boundary conditions: 100, 500, 5000, 10000 (all inclusive upper bounds)
   - Risk: Off-by-one boundary confusion in non-English

2. **Home Loan Eligibility** (`home_loan_eligibility.md`)
   - 7 binary criteria, ALL must be met (AND logic, not OR)
   - Boundary conditions: age 25-65, employment ≥2 years, loan tenure ≤70 at maturity
   - Risk: Eligibility logic (AND vs OR), age/tenure boundaries, self-employed conditionals

3. **Deposit Interest Calculator** (`deposit_interest.md`)
   - Tiered rates: 2.5% (≤10k), 3.0% (10k-50k), 3.5% (>50k)
   - Daily calculation, quarterly credit, minimum Rs 1
   - Risk: Tier boundaries, rounding (floor not banker's), rate change mid-month, closure logic

Each PRD includes:
- Detailed business rules with exact thresholds
- Technical specification (input/output, pseudocode)
- Acceptance criteria and test scenarios
- Multilingual considerations and regulatory notes
- Known risks and common failure modes

### Late-fee reference cases

[`examples/late_fee_reference.json`](examples/late_fee_reference.json) contains
29 deterministic cases for the illustrative fee matrix and on-time-payment
rule. They cover negative credit, each threshold, the adjacent paise and the
next whole rupee, representative
balances and on-time payment in every bracket. The source-file SHA-256 is
checked by the unit tests; changes to the source require reviewing the cases
and updating the fingerprint.

The cases use `calculate_late_fee(outstanding_balance_at_statement_date,
payment_missed)` and the code verifier's `args`/`expected` format. They are
reference data, not independently reviewed policy or a held-out evaluation set.
They do not decide exemptions, posting dates, payment timing, invalid input
types or regulatory compliance; those
need explicit policy decisions before testing them.

For the unchanged illustrative rule, `generate --rule late_fee_calculator.md
--reference --languages en hi` keeps the deterministic reference facts, signature and cases
separate from model-generated language prompts. The generated item remains
unreviewed; automated checks do not establish translation equivalence. Human
or explicit AI review is required for every language selected for use.
The answer facts describe missed payments; on-time
behavior is checked in the code cases.

The fictional deposit exercise also has a deterministic reference. Use
`generate --rule deposit_interest.md --reference --languages en hi`, or select the matching
rule and reference checkbox in the UI. Its eleven cases include boundaries,
opening and closing dates, ignored malformed unused balance keys, and expected
`ValueError` exceptions. The function
returns paise; it floors each day's interest, uses a 365-day denominator,
and validates required daily balances before applying the closure rule.
These cases are illustrative, not independently certified banking policy.
Changing the source requires rechecking the reference and its fingerprint.

### Optional AI review

To review selected languages without claiming human approval:

```bash
python3 -m cliosight.cli --items data/items.json generate --rule late_fee_calculator.md --languages en hi
python3 -m cliosight.cli --items data/items.json review --ai --languages en hi
python3 -m cliosight.cli --items data/items.json run --languages en hi
```

The UI initially selects English and Hindi for generation, human or AI review,
and runs. Other languages remain available; selecting them is not evidence
of language quality.

#### Scope of an approval

Generation and each agent-loop candidate require only the selected translations.
The CLI generates all languages unless `--languages` is supplied. Human approval
covers selected languages and shared cases, and must follow an actual review.

For an English/Hindi agent loop, pass `--languages en hi`; its CLI default
includes an additional language.

The AI reviewer sees the rule, facts, cases and selected prompts. Rejections,
malformed responses and modified deterministic contracts block approval.
Approvals store the reviewer and per-language fingerprints; changes to the
shared rule or cases, or that language's prompts, invalidate them. AI review
can miss arithmetic and translation errors and is not native-speaker review.
Human `review --approve` remains separate.

#### Limits of automatic verdicts

The answer verifier rejects malformed or incomplete fact judgments instead of
scoring them as target results. Its deterministic number gate recognizes
numeric digits, including Devanagari digits, but not numbers written as words
or equivalent derived quantities. Those answers may be marked incorrectly;
review the original response and do not treat an automatic verdict as proof.

#### Baseline and mitigation

The normal CLI and UI baseline supplies the source rule for answer questions.
Code tasks retain their reviewed specification. `run --blind-answers` omits
the rule from answer baselines; blind failures must not be presented as a
fair test of knowledge of a fictional rule. The optional `fix` rerun supplies
the rule to both kinds.

#### Separate late-fee reference run

To run reference cases separately against a target's generated **code**, first review a
generated late-fee item and confirm that each selected task asks for
`calculate_late_fee(balance, payment_missed)` in that order, using the
statement-date balance and a boolean missed-payment flag. The item must use
the unchanged source rule, have `rule_id` `late_fee_calculator`, use that
function name, and be marked reviewed. Then, for example:

```bash
python3 -m cliosight.cli --items data/items.json run-late-fee-reference \
  --languages en --confirm-task-contract --output runs/late_fee_reference_results.json
```

This calls the configured target and executes its generated code in the same
isolated verifier as an ordinary run and requires integer return values; it does
not call an answer verifier. Existing historical results are not updated when
reference cases or validation change.
Use it only after authorizing the target and its data handling. Results go to
a new file without changing the generated item or its tests; an existing
output file is never overwritten. Select and review the languages before use.

#### Non-approving review assistance

The optional `review-assist` feature targets deferred languages, not this
English/Hindi workflow. It uses local models, including one licensed CC BY-NC
4.0 for non-commercial evaluation, and can write private source text to its
output. Its suggestions are not human approval.

### Resumable agent cycle

The pipeline roles in this experimental cycle default to local Ollama or mock
models only; the mandatory preflight uses Copilot in the cloud. Explicit
`--allow-copilot` enables Copilot pipeline roles and must be repeated on
resume. The UI provides an equivalent cloud opt-in. It tests one
reviewed item, analyzes failures, drafts a focused candidate and pauses for
human or explicit AI review. With `--auto-review --allow-copilot`, it performs
the AI candidate review and continues without pausing. After approval it tests the candidate, proposes a prompt-only
mitigation, retests both the original and candidate, and records recovery and
regressions. It does not modify application code or train the target model.

First review the source, facts, test inputs and expected results, and the
selected prompts. Only approve languages you understand and have actually
reviewed:

```bash
python3 -m cliosight.cli --items data/items.json review --languages en hi
python3 -m cliosight.cli --items data/items.json review --languages en hi --approve
python3 -m cliosight.cli --items data/items.json agent-loop --checkpoint runs/agent-cycle.json --languages en hi
```

The checkpoint must be a new file in an existing directory. If a candidate is
created, its path is printed. Review its source, facts, tests and selected
prompts, correct errors as necessary, then approve and resume:

```bash
python3 -m cliosight.cli --items PATH_TO_CANDIDATE review --languages en hi
python3 -m cliosight.cli --items PATH_TO_CANDIDATE review --languages en hi --approve
python3 -m cliosight.cli agent-loop --checkpoint runs/agent-cycle.json --resume
```

The checkpoint retains the selected languages on resume. Scoped approvals fingerprint the
shared rule, facts, function and tests together with each selected question and
task: changing them requires renewed approval. Legacy all-language approvals
continue to work as before. AI-review a candidate with `review --ai` instead
of `review --approve` if desired. UI candidate review and resume refer to
the loop started during that server session; the saved checkpoint can also
be resumed through the CLI after restarting the server.

The private checkpoint contains source text, model responses, the proposed
mitigation and complete results. It is updated at each completed stage and can
be resumed after an error; restoring the same model configuration is required.
It reports recovery and regressions per language and response kind (answer or
code), not per individual code-test input. Results from one run and an
AI-generated mitigation are experimental, not proof of reliability. This
implements one cycle, not an unattended multi-iteration search.

The UI's Run tab also offers the separate reference benchmark. Choose
languages (English alone is selected initially), review the tasks, and confirm
the function contract before starting. The latest successful reference result
is shown separately during that server session. Each run is saved under a new
file in `runs/reference/` and is not included in the normal report or sent to
Cliosight automatically; saved files remain available after a server restart.

## Setup (Python 3.11+; stdlib for local providers)

Install Ollama and make the required local models available before running.
The optional Phi-4 dispute audit is off by default. No API key is required for
the default local lineup, but generation still requires the authenticated
Copilot CLI and its cloud preflight. Sarvam 30B may be slow or
memory-intensive on a 32 GB laptop; Nemotron is an alternative drafter, not a
proven equivalent.

Code verification also requires a running local Docker engine and the pinned image below.
The verifier never downloads an image automatically and fails closed if Docker or the
image is unavailable:

```bash
docker pull python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
```

Generated code runs in a disposable, unprivileged container without external network access or
host bind mounts, with a read-only root filesystem and resource, time and output limits.
The host compares the results with expected values, which are not sent to the container.
Unexpected output, including printed text, fails verification. Docker and its host must
be trusted; container isolation is not perfect, and arbitrary code may still manipulate
its own reported outputs or game known tests. A passing result is not proof of safety.

```bash
ollama serve
ollama pull frob/sarvam:30b
ollama pull qwen3:8b
ollama pull gemma3:4b
ollama pull aya-expanse:8b
ollama pull nemotron-3-nano:4b
export ADVERSARY_PROVIDER=ollama ADVERSARY_MODEL=frob/sarvam:30b
export CRITIC_PROVIDER=ollama CRITIC_MODEL=qwen3:8b
export VERIFIER_PROVIDER=ollama VERIFIER_MODEL=gemma3:4b
export DISPUTE_PROVIDER=off
export TARGET_PROVIDER=ollama TARGET_MODEL=aya-expanse:8b
export OLLAMA_BASE_URL=http://127.0.0.1:11434
```

## Local UI

The local page lets you choose each model role, including the single target, and generate from one rule or all rules.

```bash
python3 -m cliosight.cli ui
# optional: python3 -m cliosight.cli ui --open
```

Sign in to Cliosight at `http://127.0.0.1:5000`, then select **GenAI stress
testing** in its header. Use **Cliosight home** in the GenAI header to return.
The shared UI and every HTTP API request require the configured owner account;
unauthenticated access redirects to sign-in. Start
Cliosight and set `CLIOSIGHT_GENAI_UI_OWNER_ID` to that account's numeric ID,
or use the configured `CLIOSIGHT_A2A_REPORT_OWNER_ID` as the default. Access
fails closed if the owner or Cliosight service is unavailable. Use `127.0.0.1`
for both apps; `localhost` has a different browser cookie scope.

For an existing installation, look up the intended account's ID from the
repository root, using the same `CLIOSIGHT_INSTANCE` value as the Cliosight
process if it is customized:

```bash
python - <<'PY'
import os
import sqlite3
from pathlib import Path

db = Path(os.environ.get("CLIOSIGHT_INSTANCE", "instance")) / "app.sqlite3"
with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as con:
    row = con.execute("SELECT id FROM users WHERE username = ?", (input("Username: "),)).fetchone()
    if row is None:
        raise SystemExit("Account not found.")
    print("Owner ID:", row[0])
PY
```

Set `CLIOSIGHT_GENAI_UI_OWNER_ID` to that ID **before starting Cliosight**.
On a new, empty database, the first registered account has ID 1.

The UI binds only to `127.0.0.1`. This local access check does not isolate
files or CLI/SDK execution from other users of the same machine and is not
intended for exposure to the internet. The local lineup is the default;
environment variables may override it. The optional dispute audit defaults to off.
The workflow navigation shows the selected step and the activity panel shows
the current job state. Optional dispute, sampling, reference-benchmark and
agent-loop controls are in expandable sections.

### Baseline creation

Select **Create baseline** in the GenAI header. This separate, manual workflow
uses a new fictional loyalty-points rule, not existing Easy rules or cases.
Case-set review and answer-language review are separate stages:

- **Case set:** Copilot drafts English, Hindi and Hinglish prompts. GPT-6.3 Astra
  and Claude Opus 5.5 review the cases. If they disagree, Gemini 4 Hydrogen
  independently casts the deciding vote; if it cannot decide or fails, human
  approval of the rule and each question/task pair is required. Two rejections
  block freezing. The owner can explicitly use a majority AI approval instead
  of manual case approvals. AI approval is recorded as AI, not human, and may
  miss errors.
- **Target answers:** Gemini 4 Hydrogen is the only AI language reviewer for
new baseline runs; GPT-6.3 Astra is not a second answer reviewer. An issue,
uncertainty or internally inconsistent review flags the answer for human
attention. Every answer still requires human review before reporting. Previously
completed runs retain their original reviewers and decisions.

Editing a prompt invalidates its approval, AI case approval and both AI reviews;
a manual review also clears any prior AI case approval. Historical frozen sets
with only one review remain readable but require a new case set before running.
Use the split and language filters to focus the review. Unsaved prompt edits
remain in the page while filtering and must be saved or discarded before AI
review or freezing; leaving the page warns about unsaved edits.
Manually approved prompts collapse and the next pending item receives focus.
Generation, review and answer-language advisories send the fictional material
to Copilot and may consume credits. They require explicit confirmation.

The frozen pilot has 10 development and 10 held-out item counts per language.
Each split produces 30 answer and 30 code records. Code prompts all exercise
the same rule; the pilot does not establish broad domain or language ability.
Use development results for iteration and reserve held-out results for final
comparison. Run each model or candidate on the same frozen cases and settings.
Both splits use the same rule and languages but different item counts. Viewing
or using held-out results to guide changes weakens their independence; a fresh
unseen set provides stronger final evidence.
Current counts include zero and the 4-to-5 rule boundary. Broader edge-case
coverage, including invalid and very large inputs and language ambiguities,
remains future work: define expected behavior and review new cases separately
without changing the frozen baseline.
The target must be a downloaded local Ollama model; the run records its digest
and checks it again at completion. Code checks require the configured Docker
sandbox. Answer checks assess the numeric result; if the language reviewer
finds an issue, is unsure, or returns an internally inconsistent decision,
the answer is flagged for human review and the human decision also determines
whether it passes. Other malformed reviews still fail the run explicitly.
After approving and freezing a case set, **Run selected split once** starts
one manual run. Development is selected by default and `qwen3:8b` is selected
if it is available locally; another downloaded model can be chosen. The run
requires explicit Copilot consent and is not scheduled or retried automatically.
The run button is disabled while any job is active.
The status bar counts completed baseline checks as they are saved; reaching
the total does not mean the final run validation has finished.
**Stop baseline job** stops baseline generation, case review or a baseline run
after its current model request or sandbox check finishes; it does not interrupt
that operation. Completed records are retained in a stopped, unreportable run.
In-flight Copilot requests may still complete or incur charges.
Each answer has one Copilot language assessment, by Gemini 4 Hydrogen
(30 calls per split); review its language and
faithfulness to the rule yourself before explicitly sending its completed report
to Cliosight. The baseline page highlights completed runs with outstanding
reviews for the selected case set and links directly to their results. Reporting
sends the rule, prompts, target responses and reviews. Incomplete runs cannot
be reported. Each answer report separately records whether a human reviewed it
and whether the reviewers flagged it for human attention; every answer still
requires human review before reporting. In Results and language review, reviewer
flags remain visible after review and can be filtered. To remove a local run,
including one already reported, select it and choose **Delete selected run**.
Deletion requires confirmation. Completed runs can be deleted while another
baseline run is active; other jobs and unfinished runs must wait. Deletion does
not delete Cliosight reports, datasets or reporting history. No baseline run is scheduled or started automatically, and
testing does not fine-tune or guarantee improvement of a model.

### Saved model and review choices

The page saves model choices in `runs/ui_config.json`. Older files without
a target keep the environment/default target. Unsupported saved providers
fail explicitly at startup; correct the indicated file before restarting.

Review dropdowns appear beside selected languages. Their requirements are
saved separately per difficulty; selecting one does not perform review.
Dropdowns share consistent text sizing, spaced arrows and right-aligned
language-review controls.

### Interactive runs and sampling

The interactive UI runs one target at a time; it is not the multi-target
automation queue. Choices cannot change while a job runs.

**Planned:** Extend the stop control to other GenAI jobs and support immediate
interruption. Safely interrupting work requires isolated execution,
preserving partial results and cleaning up sandbox resources. In-flight remote
requests may still complete or incur charges. This control is not yet available.

Temperature controls variation and seed helps repeatability for Ollama.
Neither guarantees identical output. Copilot ignores both in this implementation.

**Use mock pipeline models** also selects a mock target. Mandatory preflight
still uses Copilot.

At the top of the UI, **Rule difficulty** selects an editable example: easy (a
single fee threshold), medium (two fee thresholds), or hard (quarterly deposit
interest). Changing levels loads and saves recommended models; alternatives
remain selectable. Easy uses the downloaded local Ollama catalog for all model
roles, while medium and hard use Copilot. The dispute audit can also be off.
Existing rules retain unrestricted Ollama, Copilot and mock choices. These
level restrictions apply to the UI; the CLI and SDK remain separately
configured. The saved difficulty is in `runs/ui_rule_config.json`; difficulty
is a preset label, not a measured score or a change to the test-generation prompt.

The UI recommends these models for each level. Medium and Hard let every role
use any listed Copilot model, except that GPT-6.3 Astra is not offered as a
target.

| Level | Adversary | Critic | Verifier | Target |
|---|---|---|---|---|
| Easy | `qwen3.5:9b` | `qwen3:8b` | `phi4:latest` | `aya-expanse:8b` |
| Medium | `gemini-4-neon` | `gpt-6.3-astra` | `gemini-4-hydrogen` | `claude-sonnet-5.5` |
| Hard | `claude-sonnet-5.5` | `gpt-6.3-astra` | `gemini-4-hydrogen` | `gemini-4-carbon` |

Dispute auditing is off in all three.

Select one rule to edit and save its source text. Existing generated cases and
approvals retain their original snapshots; regenerate and review cases to use
an edit. An edit may also invalidate a matching deterministic reference.
Generating still invokes the documented Copilot preflight at every level and
can use credits. AI review also uses Copilot. A previously saved selection
that does not match the current level must be changed before running.

All model roles support downloaded Ollama models or GitHub Copilot; mock is an
offline test stand-in and the optional dispute audit can be off. Direct model
API providers and OpenAI-compatible targets are not supported, including via
the CLI or SDK. Ollama must use a loopback HTTP endpoint and a downloaded model;
remote Ollama models are rejected. Selecting a model does not download it.
Copilot sends prompts to GitHub and may consume subscription credits.

### GitHub Copilot setup

Copilot inference uses GitHub's cloud service, so prompts and rule text are sent
to GitHub. It requires Python 3.11+ and an eligible Copilot subscription with
organization policy permitting the selected models. No API key is needed or
should be pasted into the UI; the SDK uses the account signed in to the local
Copilot CLI. Model availability depends on the account; the `Auto` choice lets
Copilot route to an available model.

Create the optional environment, install the pinned SDK, and sign in once:

```bash
"$HOME/.local/bin/python3.12" -m venv "$HOME/.local/share/venvs/cliosight-copilot"
"$HOME/.local/share/venvs/cliosight-copilot/bin/python" -m pip install -r requirements-copilot.txt
"$HOME/.local/bin/copilot" --no-auto-update login
```

Run the app with that same environment so the optional SDK is available:

```bash
"$HOME/.local/share/venvs/cliosight-copilot/bin/python" -m cliosight.cli ui
```

In the UI, select **GitHub Copilot Auto** for any role. `COPILOT_TIMEOUT`
controls the request wait limit in seconds (default: 1800). The provider
exposes no filesystem, shell, or MCP tools to the model. Copilot controls
sampling itself; the app's temperature and seed settings are not applied. The
SDK uses `~/.local/bin/copilot` by default; set `COPILOT_CLI_PATH` if the CLI
is installed elsewhere. Auto-update is disabled for this SDK connection so an
incompatible CLI release does not replace the working Intel Mac build.

## Local reporting sender

The stress-testing project has a validated, loopback-only client for submitting
completed metrics to a Cliosight A2A 1.0 JSON-RPC reporting skill. It does not
host the Agent Card or reporting server. The matching receiver helper exists
in the Cliosight repository root and is registered by the host app using four
explicit environment variables. A2A TCK validation remains pending; see
[docs/A2A_REPORTING_CLIENT.md](docs/A2A_REPORTING_CLIENT.md) for the payload
schema and exact request contract, and
[A2A_REPORTING_RECEIVER.md](../../docs/A2A_REPORTING_RECEIVER.md) for host
registration, comparison, and backup details.

To report every completed run automatically, set these in the environment that
starts the UI, from this directory. Without them, reporting is off:

```sh
export CLIOSIGHT_AUTO_REPORT=1
export CLIOSIGHT_A2A_AGENT_CARD_URL='http://127.0.0.1:5000/.well-known/agent-card.json'
export CLIOSIGHT_A2A_REPORT_TOKEN="$(cat ../../instance/a2a-report-token)"
python -m cliosight.cli ui
```

## Run

```bash
# Generate tests from PRDs
python3 -m cliosight.cli generate --languages en hi

# Inspect the source, translations, facts and tests
python3 -m cliosight.cli review --languages en hi

# Only after human review, approve the selected languages
python3 -m cliosight.cli review --languages en hi --approve

# Baseline: test against target model
python3 -m cliosight.cli run --languages en hi

# Fix: re-run failures with source rule grounded in system message
python3 -m cliosight.cli fix

# Report: break rates, inconsistencies, failure details
python3 -m cliosight.cli report

```

`agent-run` currently requires approval for all supported languages; use the
language-scoped `agent-loop` above for the English/Hindi focus.

## How It Works

### 1. Adversary, then critic
The drafter, Sarvam 30B, reads each PRD and generates:
- 3-6 required facts (atomic, verifiable)
- Python function name and test cases (8-12, covering all boundaries)
- Questions in the selected languages asking the model to explain the rule
- Tasks in the selected languages asking the model to implement the rule

The critic, Qwen3 8B, then checks that draft against the source rule. It may correct a wrong threshold, an inclusive/exclusive mistake, or a translation that changed the meaning. It may not invent numbers that are not in the rule. If the critique fails that check, the draft is kept and the rejection is recorded for review. Human review still freezes the set before anything is sent to the target.

For CLI and UI generation, each draft is saved as a separate unreviewed JSON
file in a `drafts` directory beside the items file before the critic starts.
If critique fails, the existing items file is not replaced; the saved draft can
be inspected and reviewed separately. Drafts contain the source rule and generated
cases, so keep them private and remove them when no longer needed. Ollama
responses stream without printing their content; the log shows received character
counts, elapsed time and completion token counts when available. A stalled stream
times out after 15 minutes without data. The experimental agent also saves its
generated candidate and stops for review. The separate `agent-loop` CLI
implements the resumable, single-cycle workflow described above.

Generated translations require review before use. The harness checks selected
languages for completeness before calling the target.

### 2. Test Harness
Sends each question or task to one local target. This demo uses Aya Expanse 8B. The harness logs:
- Exact prompt, model version, temperature, seed
- Full response from the model
- Verifier verdicts (pass/fail)

### 3. Verifiers
- **Code verifier**: Runs the generated function in a restricted local Docker container and compares its untrusted output against expected values on the host. A model does not judge code.
- **Answer verifier**: Gemma 3 4B checks whether each required fact is present. A deterministic number gate overrides the model when a fact's numbers are missing from the answer, or when the answer introduces numbers that are not in the source rule. The logged Aya run did not use Gemma. It executed the generated function.
- **Dispute audit**: Phi-4 can only flag a disagreement. Disagreement is not counted as a pass, and Phi-4 cannot upgrade a failure. A flag is not proof. Set `DISPUTE_PROVIDER=off` to skip it.

### 4. Report
Breaks down by language:
- Break rate (% of tests that failed) per language and rule
- Cross-language inconsistencies between the selected languages.
- Detailed failure logs with input, expected, actual, source

### 5. Agent workflows

`agent-run` is an experimental baseline analyzer, not an unattended fix/retest
loop. It runs answer and code baselines for every reviewed item and language.
For a failing item, it asks the configured verifier model to analyze failures
and focus a candidate. If the analysis considers the failures fixable, it saves
one unreviewed candidate for review. The report records the baseline and
candidate status; it does not execute the candidate, apply a mitigation, or
measure recovery.

Use the separate `agent-loop` command for a resumable, review-gated cycle on one
item in selected languages. After the candidate is reviewed and
approved, it tests the candidate and measures one prompt-only mitigation
against both the original and candidate. See the [resumable agent cycle](#resumable-agent-cycle)
instructions above. A completed cycle is experimental evidence, not proof of
reliability.

## Documentation

- **[docs/findings/TEST_RESULTS.md](docs/findings/TEST_RESULTS.md)** — Test run results, findings, hypothesis log
- **[docs/rules/](docs/rules/)** — Banking PRDs with business rules, acceptance criteria, test scenarios
- **[README.md](README.md)** — This file
- **[README.txt](README.txt)** — Demo roles and the full Aya late-fee result
- **[docs/findings/fresh_language_log.json](docs/findings/fresh_language_log.json)** — Prompts, responses, and failed tests from that run

## Mock Pipeline Demo

```bash
export TARGET_PROVIDER=mock VERIFIER_PROVIDER=mock ADVERSARY_PROVIDER=mock CRITIC_PROVIDER=mock DISPUTE_PROVIDER=mock
python3 -m cliosight.cli generate --rule late_fee_calculator.md --languages en hi
python3 -m cliosight.cli review --languages en hi --approve
python3 -m cliosight.cli run --languages en hi
```

Generation still requires the mandatory cloud Copilot preflight and credits;
this is not an offline workflow. The mock drafter supports only the unchanged illustrative late-fee
rule. In the UI, select `late_fee_calculator.md` before generating with the
mock; other or changed rules are rejected rather than given unrelated canned
cases. Mock drafts and translations still need review and are not evidence of
model performance. The linked Aya log preserves the historical run.

## Tests

```bash
python3 -m unittest discover tests
```

Unit tests cover code verification, fact extraction, boundary detection, and report generation.

## Next improvements

The write-up is ahead of the code. These are the gaps to close, in order:

1. Local lineup defaults are implemented; check any saved UI selections or environment overrides before a run.
2. Target selection now persists in the UI config; the target remains one model at a time.
3. Run one full pass, not only the hand-written case. The logged run never called Sarvam, Qwen, Gemma, or Phi-4. Generate the late-fee tests with Sarvam, let Qwen critique them, approve them, then run Aya.
4. Show the executed function, not Phi-4's opinion. A dispute flag is not proof. Keep Phi-4 off for the live demo, or label it as unused.
5. Add the home-loan and deposit rules only after the late-fee pass is clean. One finished rule is stronger than three unfinished ones.
6. The offline mock drafter is limited to the illustrative late-fee source; it is not a substitute for real model evaluation.

## Why This Matters

Trust in AI is now infrastructure. The tools that test it are far scarcer than the tools that build it. This tool:
- **Exposes where GenAI breaks** on real, high-stakes rules (finance, lending, insurance)
- **Verifies independently** using executable tests and fact-checking, not just prompts
- **Works multilingually**: Same rule across languages, starting with English and Hindi
- **Measures a mitigation**: `agent-loop` can compare one review-gated prompt-only change before and after
- **Is reproducible**: Every test logged with model, seed, and prompt; judges can replay

---

**Team**: Cliosight (GHCI 2027 Hackathon)  
**Goal**: Build tools to test AI, not just build with AI  
**Status**: Active development
