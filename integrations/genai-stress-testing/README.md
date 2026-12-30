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
- Review every answer before sending its report to Cliosight.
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
