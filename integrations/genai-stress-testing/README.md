# GenAI stress testing

Test how a model follows a rule in **answers and Python code**. Review the
results by language, compare models, and optionally send reports to Cliosight.

This is a local hackathon prototype. Testing does **not** retrain a model or
prove that it is safe, fair or reliable.

## Setup (Python 3.11+; stdlib for local providers)

You need:

- Python 3.11+, Ollama and downloaded local models.
- Docker and the pinned image for code checks.
- An authenticated GitHub Copilot CLI and an eligible account.
- Cliosight running locally for web UI access and optional reporting.

Follow the [two-app quick start](../../README.md#quick-start-run-and-use-the-apps)
and [detailed setup](GUIDE.md#setup-python-311-stdlib-for-local-providers).
Copilot preflight sends the rule to GitHub and may use credits, even when the
target model is local.

## Local UI

Sign in to Cliosight first. From this integration folder, with the project
environment active, start the GenAI UI:

```bash
python -m cliosight.cli ui
```

Open [127.0.0.1:8765](http://127.0.0.1:8765), or select **GenAI stress
testing** in Cliosight. Only the configured Cliosight owner can use the UI.
See [owner setup](GUIDE.md#local-ui) and the
[screenshot walkthrough](../../docs/baseline-walkthrough.md).

### Current demo workflow

1. Select a rule, languages, supporting models and one target model.
2. Generate cases and review the rule, translations, facts and tests.
3. Approve the reviewed cases. AI review is not human approval.
4. Run the target and inspect the results.
5. Optionally compare a prompt-only change or send a report to Cliosight.

See the [detailed workflow](GUIDE.md#current-demo-workflow). Preflight and
configured Copilot roles require cloud access and may consume credits.

## Run a rule from the command line

From this integration folder, with the prerequisites running:

```bash
python -m cliosight.cli --items data/quickstart-items.json generate --rule late_fee_calculator.md --languages en hi
python -m cliosight.cli --items data/quickstart-items.json review --languages en hi
```

Review the source, translations, facts and tests. **Only after human review:**

```bash
python -m cliosight.cli --items data/quickstart-items.json review --languages en hi --approve
python -m cliosight.cli --items data/quickstart-items.json --results runs/quickstart-results.json run --languages en hi
python -m cliosight.cli --results runs/quickstart-results.json --fixed runs/quickstart-fixed.json report --report runs/quickstart-report.md
```

Use fresh filenames: these commands can overwrite outputs. Preflight can update
the source rule after confirmed corrections; use a copy when needed. The
report is local; [sending it to Cliosight](docs/A2A_REPORTING_CLIENT.md)
requires separate configuration.

## Baseline creation

The **Create baseline** page offers basic loyalty, human-centred loyalty tiers
and PM-JAY senior-pathway sets. It is not a general rule selector.

- Freeze reviewed development and held-out cases before running a local target.
- Resolve required human reviews before sending a completed report to Cliosight;
  decisive AI outcomes do not require individual human approval under the
  current answer-review policy.
- Use development cases for iteration. Keep held-out results out of tuning.
- PM-JAY needs committee review, individual human approvals and qualified
  human policy approval. Qualifications are self-attested, not verified.
- New human-centred loyalty sets cover **Easy, Medium and Hard**. Privacy,
  control and instruction integrity are tested at every tier.
- They use **Qwen3.6 27B** as the preferred downloaded local target. This is a
  candidate replacement, not a proven improvement over Aya.
- Existing frozen cases and results remain unchanged.

See the [baseline guide](GUIDE.md#baseline-creation) for approvals, costs,
limits and reporting. PM-JAY cases are evaluation material, not eligibility
or coverage decisions.

### Baseline answer-review committee

Every tier configures three distinct Copilot models in the Baseline UI.
The defaults are **Gemini and Grok as independent reviewers**, with **Claude
as the conditional adjudicator**. These are application-controlled calls:
reviewers do not invoke one another or see one another's opinions.

For each case/language, the generated Python response is sandbox-tested first.
The separate natural-language answer then receives a deterministic calculation
check, where available, **before AI review**. Passing the Python response does
not establish that the separate answer is correct. PM-JAY answers have no
deterministic numeric check.

Each AI reviewer assesses result correctness and human factors separately,
including unsupported assumptions, hallucinations, explanation faithfulness,
language, fairness, privacy and safety. Its overall verdict passes only when
both assessments pass, fails when either decisively fails, and is otherwise
uncertain.

**The current implementation always calls at least two AI reviewers**, even
when the deterministic answer check has already failed:

| Deterministic answer check | AI 1 | AI 2 | Next step / final outcome |
| --- | --- | --- | --- |
| Pass | Pass | Pass | Pass; skip AI 3 |
| Pass | Fail | Fail | Fail; skip AI 3 |
| Pass | Pass | Fail | AI 3 adjudicates |
| Pass | Fail | Pass | AI 3 adjudicates |
| Fail | Any | Any | Final outcome stays fail; two reviews still run, with AI 3 only for disagreement or uncertainty |

When the first two overall verdicts agree decisively, their decision is final.
Otherwise, AI 3's decisive pass/fail verdict settles the AI assessment. If AI 3
is uncertain, human review is required **unless a deterministic failure already
settles the response**. Without a deterministic answer check, the same
two-reviewer agreement and conditional adjudication apply.

A deterministic failure can never be overridden by AI or human approval.
An AI reviewer can mistakenly say pass after that failure, but the final outcome
still fails. AI diagnoses explain likely causes; they are not proof of bias or
intent. Sandbox infrastructure errors fail the job rather than count as target
failures.

**No single-reviewer shortcut is implemented for deterministic fail -> AI 1
fail.** That path still uses at least two reviewers. A full split therefore uses
60-90 Copilot answer-review calls for 30 answers, in addition to 60 target calls
for the separate answer and code responses.

Reviewer profiles and order are configurable; each run snapshots its committee
and policy. Rechecking flagged answers explicitly applies the current policy,
preserves earlier assessments and human decisions, and does not rerun the target
or submit a report. Existing runs retain their original review requirements
unless explicitly rechecked. AI decisions never imply human approval.

## Manual Easy, Medium, Hard pipeline

Cliosight can run a manually started, review-gated pipeline across difficulty
levels. It does not create a schedule.

See the [pipeline guide](GUIDE.md#manual-easy--medium--hard-pipeline) for
setup, approvals and recovery.

## GitHub Copilot setup

Copilot requires the SDK, a signed-in Copilot CLI and access to the selected
models. Cloud requests send their content to GitHub and may use credits.

See [Copilot setup](GUIDE.md#github-copilot-setup).

## Cloud provider choice

The prototype uses GitHub Copilot for its cloud models and Ollama for local
models. OpenRouter and Hugging Face hosted inference are possible future
options; neither is integrated.

See [provider details and costs](GUIDE.md#cloud-provider-choice).
See [web research and model eligibility](GENAI_MODEL_RESEARCH_AND_SCALABILITY.md#web-research-and-model-eligibility)
for licensing, deployment, privacy and evaluation checks before including
additional models, and [access alternatives](GENAI_MODEL_RESEARCH_AND_SCALABILITY.md#alternatives-to-local-ollama-access)
for the differences between local runtimes and hosted services.

## Python SDK, Jupyter and local runs

The local Python SDK and notebooks support reviewed runs and comparisons.
The SDK is not published as a package.

See the [SDK and notebook guide](GUIDE.md#python-sdk-jupyter-and-local-runs).

## How it works

```mermaid
flowchart LR
    R["Source rule"] --> G["Generate and review cases"]
    G --> T["Target model"]
    T --> V["Answer and code checks"]
    V --> L["Local results"]
    L -->|"Optional A2A"| C["Cliosight reports"]
```

**Stack:** Python, a local web UI, Ollama, GitHub Copilot SDK and CLI, Docker,
and optional A2A reporting.

## More documentation

- [Detailed GenAI guide](GUIDE.md)
- [UI walkthrough with screenshots](../../docs/baseline-walkthrough.md)
- [A2A reporting](docs/A2A_REPORTING_CLIENT.md)
- [Cliosight project](../../README.md)
