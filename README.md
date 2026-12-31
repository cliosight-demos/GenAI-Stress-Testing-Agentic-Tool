# Cliosight and GenAI stress testing 

Team - **Cliosight**     
Team member - **Jigisha Aryya**  
Project status - **Active development with GitHub Copilot for IDE**

<hr/>

This Cliosight app is a **smaller implementation of Template #6,
[Data Engineering](https://cliosight.co.in/migration.html), from
[cliosight.co.in](https://cliosight.co.in/)**. It combines reporting, GenAI
testing and automation to support better model choices as performance changes.
An automated improvement loop is a future goal. This hackathon project is a
local prototype, not the production Cliosight platform.

**One of Cliosight’s goals:** Make capabilities and limitations measurable and
trustworthy through continuous, evidence-based evaluation.

**How this project aligns:** This project demonstrates that Cliosight can be
an **instrument for achieving that goal**: it brings together multilingual
stress testing, model evaluation and reporting to support better-informed
model choices.


## Solution overview and key features (tentative)

- **Cliosight integration:** reporting and automation bring results together;
  connecting them into an improvement loop is future work.
- **Agent-to-agent reporting:** an optional A2A sender and validated receiver
  transfer completed runs to Cliosight.
- **Adaptive routing with SDK model discovery:** default-enabled,
  review-gated routing covers local Cliosight row summaries and the GenAI
  web-run answer verifier; the target stays fixed. Daily Copilot SDK discovery
  refreshes available model choices, but catalog additions do not automatically
  become approved routing candidates.
- **Local and cloud models:** Ollama and GitHub Copilot models are available;
  cloud hosting is a future deployment.
- **Human-centered design:** review, consent, user control, privacy,
  accessibility, security and fairness are considerations, not guarantees.
- **GenAI assistance:** configuration and test-case generation, proposed
  modifications and report summarization; AI-generated SQL is future work.
- **Python and SDKs:** notebooks, Python functions, a Cliosight client and a
  GenAI SDK; both SDKs are local, unpublished and still in development.
- **Edge cases and traceability:** reviewed cases, boundaries, model identities,
  results and decisions support investigation. Wider invalid-input, malformed
  response, timeout and language-ambiguity coverage remains to be specified
  and reviewed.


## Quick start: run and use the apps

**Prerequisites:** Python 3.11+, Ollama with the selected models, Docker with
the pinned Python image, and an authenticated GitHub Copilot CLI. Model
downloads can be large. Follow the [GenAI setup](integrations/genai-stress-testing/README.md#setup-python-311-stdlib-for-local-providers)
and [Copilot setup](integrations/genai-stress-testing/README.md#github-copilot-setup)
for details. Copilot preflight sends rule content to the cloud and may use
credits, even with local models.

From the repository root, install both apps and start Cliosight:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cd integrations/genai-stress-testing
python -m pip install -r requirements.txt
cd ../..
export CLIOSIGHT_GENAI_UI_OWNER_ID=1
python app.py
```

In a **new, empty** Cliosight installation, register the first account at
http://127.0.0.1:5000 and sign in; its ID is 1. For an existing installation,
use the intended owner's actual ID instead; see
[owner setup](integrations/genai-stress-testing/README.md#local-ui).
Keep Cliosight running. In another terminal, from the repository root:

```bash
source .venv/bin/activate
cd integrations/genai-stress-testing
python -m cliosight.cli ui
```

Open **GenAI stress testing** from Cliosight, or visit
http://127.0.0.1:8765 after signing in. Use `127.0.0.1` for both apps.
Choose the rule, languages, supporting models and target; generate and review
cases, run the target, then inspect the report. The
[screenshot walkthrough](docs/baseline-walkthrough.md) shows both apps,
including the separate fictional-rule baseline workflow.

### Run a rule from the command line

From `integrations/genai-stress-testing`, with the virtual environment active
and the prerequisites above running, this example uses the default local
models: Sarvam 30B, Qwen3 8B, Gemma3 4B and Aya Expanse 8B. Install them
first or [configure other roles](integrations/genai-stress-testing/README.md#setup-python-311-stdlib-for-local-providers).

```bash
python -m cliosight.cli --items data/quickstart-items.json generate --rule late_fee_calculator.md --languages en hi
python -m cliosight.cli --items data/quickstart-items.json review --languages en hi
```

Review the source, translations, facts and tests. Only after human review:

```bash
python -m cliosight.cli --items data/quickstart-items.json review --languages en hi --approve
python -m cliosight.cli --items data/quickstart-items.json --results runs/quickstart-results.json run --languages en hi
python -m cliosight.cli --results runs/quickstart-results.json --fixed runs/quickstart-fixed.json report --report runs/quickstart-report.md
```

Use fresh filenames: these commands can overwrite their outputs, and the report
includes the specified fixed-results file if it exists. Preflight can apply
confirmed corrections to the source rule; use a copy when necessary. The
Markdown report is local; sending results to Cliosight is separate and requires
[A2A configuration](integrations/genai-stress-testing/docs/A2A_REPORTING_CLIENT.md).


## Technology stack and system architecture

```mermaid
flowchart LR
    U["Browser, CLI, notebooks and Python SDKs"] --> C["Cliosight app"]
    U --> G["GenAI testing app"]
    G -->|"Optional A2A results"| C
    C --> DB[("Datasets, reports and history")]
    C --> W["Automation worker"]
    C --> O["Ollama"]
    G --> O
    G --> CP["GitHub Copilot SDK and CLI"]
    G --> D["Docker code checks"]
```

Python, Flask, HTML/CSS/JavaScript, SQLite, optional MySQL and pandas underpin
the apps. The A2A receiver validates reports with fixed rules; it is not an AI
planner. See the [architecture and setup guide](CLIOSIGHT_GUIDE.md).

## GenAI models and components used

Configurable models draft, critique, answer and verify. The Easy baseline uses
Gemini 4 Hydrogen as its single AI answer-language reviewer; case-set review is
separate, and every answer needs human review before reporting. Automatic
routing currently applies only to local Cliosight row summaries and the GenAI
web-run answer verifier. The tool supports English, Hindi, Kannada, Hinglish
and Kannlish; the baseline pilot uses English, Hindi and Hinglish.

## Data sources and processing approach

Inputs include CSV uploads, SQLite/MySQL datasets, allowlisted HTTPS JSON and
GenAI results. Examples use synthetic data. Development cases support iteration;
held-out cases provide a separate check when excluded from tuning.

## Security, privacy, and responsible AI considerations

Owner-scoped access, consent and Docker code checks are safeguards, not proof of
security or fairness. Cloud calls share prompts with the provider. Notebook
policy checks are best-effort, not a sandbox; model reviews are not human approval.

## Scalability and potential real-world application

Potential uses include operational reporting and tracking model quality.
Public or multi-user deployment requires stronger isolation, access controls
and operational security; the prototype is not ready for internet exposure.
Broader model research and OpenRouter/Hugging Face provider access are
**future scalability scope**, not current integrations. See the
[model research and provider roadmap](integrations/genai-stress-testing/GENAI_MODEL_RESEARCH_AND_SCALABILITY.md).

## More documentation

[Cliosight guide](CLIOSIGHT_GUIDE.md) ·
[GenAI guide](integrations/genai-stress-testing/README.md) ·
[API guide](docs/api-guide.md) ·
[Private VM deployment: local Ollama + Copilot SDK](deploy/README.md#genai-enabled-vm)
