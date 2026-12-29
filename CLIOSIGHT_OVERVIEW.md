# Cliosight detailed user guide

[Back to the guide index](CLIOSIGHT_GUIDE.md).

For the architectural overview, see the [main README](README.md).

Cliosight here is a **simpler customized implementation of Template #6,
[Data Engineering](https://cliosight.co.in/migration.html), of
[cliosight.co.in](https://cliosight.co.in/)**, extended with reporting for
GenAI stress-test runs. One of Cliosight's goals is to make capabilities and
limitations measurable and trustworthy through continuous, evidence-based
evaluation. This project demonstrates that Cliosight can be an instrument for
achieving that goal, bringing together multilingual stress testing, model
evaluation and reporting to support better-informed model choices. By keeping
each run's results, teams can see how models' performance changes over time.

It is a GHCI 2027 Hackathon project: a local prototype,
**not the production Cliosight platform**, and not ready for deployment on the
public internet.

**The GenAI testing project:**
[GenAI stress testing](integrations/genai-stress-testing/README.md) is the
companion tool that tests models and sends its results to Cliosight. It has its
own README. This guide covers the Cliosight sample project only.

### Find what you need

- [Run Cliosight locally](CLIOSIGHT_DATA_AND_SETUP.md#local-setup)
- [Start the manual GenAI pipeline](CLIOSIGHT_GENAI_PIPELINE.md#manual-genai-pipeline)
- [Use Python and notebooks](#python-sdk)
- [Run tests](CLIOSIGHT_WORKFLOWS.md#tests)

## Solution overview and key features

This Cliosight template turns data into queryable, shareable reports and automates the steps
in between. GenAI test results arrive as ordinary datasets and reports, so the
same tools work on them.

- Upload CSV files into SQLite or MySQL datasets and query them with SQL.
- Save report snapshots and share them with revocable public links.
- Clean data and build training, validation and test splits.
- Define jobs and workflows as JSON and run them on demand, on a schedule or
  from events, webhooks and email.
- Use a Python client, a CLI and Jupyter notebooks.
- Use local AI models for a read-only agent, workflow drafts and summaries.
- Back up an account's database, export data and check its integrity.
- Receive GenAI stress-test results over A2A, one report per completed run.
- Open **Stress scoreboard** for a table and chart of received complete runs
  and marked demo aggregates. Both refresh every 15 seconds and link to their
  reports. Filtered counts distinguish received runs from historical demo
  groups; model colors and demo difficulty badges identify individual results,
  not matched-case comparisons. The table and chart share pages of up to 15
  results. Demo dates are relabeled; they are not the
  actual run dates. Scores are descriptive, coverage is unknown without the
  original test plan, and older aggregate-only A2A reports are excluded.
  Filter by model or source; difficulty and language filters apply only to the
  labeled demo groups and exclude received runs because those breakdowns are
  not available here.

### The two apps, connected by A2A

```mermaid
flowchart LR
    G["GenAI stress-testing tool"] -->|"A2A: completed results"| C["Cliosight: datasets and reports"]
    C -->|"Task status and report artifact"| G
```

The testing tool evaluates models. Cliosight stores and presents their results.
The reporting receiver uses fixed validation rules, not an AI planner.

The GenAI web workspace is shared, so only its configured Cliosight owner can
open it after signing in. Use the header buttons to move between GenAI stress
testing and Cliosight home. The links use `127.0.0.1`; other signed-in
accounts cannot access the GenAI UI or its HTTP API.

### Template #6 coverage

The website lists Data Engineering as a planned, advanced template: moving,
transforming and sharing data across databases and processing pipelines, using
Automation, SQL and Python. This is how far the prototype goes.

| Template #6 item | In this project | Not included |
|---|---|---|
| Storage integration | SQLite and MySQL datasets, CSV upload, allowlisted HTTPS JSON import | Cloud storage, PostgreSQL, MariaDB |
| Cliosight API in Python | `cliosight_client.py`, CLI and example notebooks against the local API | The production Cliosight API, a published package |
| Database backup | Verified account-database archive, CSV export, integrity checks | Full-instance or MySQL-native backup, production restore |
| TensorFlow and PyTorch | Not implemented; tabular ML uses scikit-learn | TensorFlow, PyTorch |
| Data pipeline setup | JSON jobs and workflows, a worker queue, triggers, results written back to datasets | Parallel steps within one workflow, SQL trigger dispatch |
| Project portability | CSV export, JSON workflow definitions, notebook download, single-VM install scripts | Whole-project export and import |
| Sharing with role-based access | Separate accounts, owner-scoped data, public read-only links | Role-based access control |

The GenAI result reporting is an addition to the template.

## Technology stack and system architecture

| Layer | Technology |
|---|---|
| Web app and API | Python, Flask, HTML, CSS and JavaScript |
| Storage | SQLite; optional local MySQL |
| Data and ML | pandas, sqlglot, scikit-learn |
| Automation | Background worker with a SQLite queue, JSON schema validation |
| Notebooks | Optional managed JupyterLab |
| AI models | Local Ollama |
| Agent integration | A2A 1.0.0 JSON-RPC receiver |

```mermaid
flowchart LR
    UI["Browser or Python SDK"] --> APP["Flask app"]
    GEN["GenAI testing tool"] -->|"A2A"| RX["Reporting receiver"]
    RX --> APP
    RX --> HIST[("Private A2A history")]
    APP --> DB[("SQLite or optional MySQL")]
    APP --> OL["Local Ollama"]
    Q["Workflow queue"] --> WK["Worker"]
    WK --> APP
    WK -->|"Isolated GenAI pipeline"| GEN
```

The testing tool sends results over A2A to the local receiver, which stores
the task and imports it as an owner-scoped dataset and report. See the
[receiver guide](docs/A2A_REPORTING_RECEIVER.md) for protocol and recovery details.

## GenAI models and components used

| Component | Default model | Safeguard |
|---|---|---|
| Read-only agent | `qwen3.6:27b` | `phi4` reviews every answer; flagged answers are withheld |
| Workflow drafts and AI summaries | `nemotron-3-nano:4b` | The user reviews before saving or relying on them |
| Tabular ML (not generative AI) | Logistic, ridge and k-means models | Separate test data for evaluation |
| A2A reporting receiver | No model | Fixed validation rules |

The server administrator can change the models. All of them run locally.
The separate GenAI pipeline also uses Copilot cloud models after explicit opt-in.

For the hackathon, the testing tool retains Copilot because it is already
integrated and provides access to multiple model providers through one account.
Its usage shares the account's Copilot credits with other Copilot activity.
OpenRouter is a possible future alternative with a broader catalog, not a
current integration. See the [provider and cost comparison](integrations/genai-stress-testing/README.md#cloud-provider-choice).

The automation worker also checks model catalogs in the background daily;
interrupted checks are retried. The server administrator can inspect the status with
`GET /api/ai/model-discovery`; see the [API guide](docs/api-guide.md#server-wide-ai-model-settings).
Discovery does not run, download or select models.

**Adaptive-routing scope:** Cliosight routes only local row-summary jobs; its
other use cases are not routed. GenAI routes only the local answer verifier for
web `run` and `fix` jobs; its other roles and use cases are not routed. GenAI
targets, Copilot models, baseline creation and workflow pipelines are excluded.
The apps have separate switches, and changes apply only to new work. See the
[API guide](docs/api-guide.md#supporting-role-evidence-review) for evidence,
review and switch limitations. No spending budget is enforced.

**Easy baseline review:** The separate baseline-creation pilot uses Gemini 4
Hydrogen as its sole AI answer-language reviewer. Uncertainty, identified
issues and inconsistent reviews are flagged for human attention, and every
answer requires human review before reporting. This does not change the
separate AI review of the generated case set or rewrite past runs. See the
[baseline workflow](integrations/genai-stress-testing/README.md#baseline-creation).

```mermaid
flowchart LR
    U["User"] --> AG["Read-only agent"]
    AG --> T["Read datasets and reports"]
    T --> RV["Reviewer checks answer"]
    U --> D["Workflow drafts and summaries"]
    D --> HR["User reviews"]
    RX["A2A receiver: no model"] --> RP["Datasets and reports"]
```

## Data sources and processing approach

Data comes from CSV uploads, saved public reports from the same server,
allowlisted HTTPS JSON APIs used in workflows, and GenAI test results sent over
A2A. The demos use synthetic sample data.

Datasets and reports are limited to 100,000 rows and 5 MB. Limits are reported
as errors rather than truncating data.

```mermaid
flowchart LR
    CSV["CSV uploads"] --> DS["Datasets"]
    API["Allowlisted JSON API"] --> WF["Workflow"]
    WF --> DS
    G["GenAI results"] --> V["A2A validation"]
    V --> DS
    DS --> SQL["SQL and data preparation"]
    SQL --> RP["Report snapshots"]
    RP --> SH["Download or share"]
```

## Security, privacy, and responsible AI considerations

- Passwords are hashed; write requests need a CSRF token.
- Requests, sign-ins and data transfer are rate limited.
- Data is scoped to its owner. Public links are read-only and revocable.
- The A2A receiver accepts loopback requests with a report-only token and keeps
  its history in a separate private database.
- Cliosight's own AI models run locally. The separate GenAI pipeline requires
  explicit consent for Copilot cloud calls. AI output still needs review.
- The notebook code checks are best-effort, **not a sandbox**.

## Scalability and potential real-world application

The same pattern of datasets, SQL, workflows and reports fits finance
operations such as invoice collections (included as a synthetic demo),
operational reporting and tracking AI model quality. Today it runs on one
machine. Production use would need the items below.

Production would require stronger isolation and access controls, distributed
workers, additional connectors and independent model evaluation.

```mermaid
flowchart LR
    NOW["Local prototype"] -.-> W["Distributed workers"]
    NOW -.-> C["More connectors"]
    NOW -.-> A["Stronger isolation and access controls"]
    NOW -.-> E["Independent model evaluation"]
```

## Python SDK

`CliosightClient` in [cliosight_client.py](cliosight_client.py) covers datasets,
reports, data preparation, ML jobs, automation, summaries, the agent,
notebooks, integrity checks and backups. It is a local module, not a published
package, and its reference is a work in progress.

- In the app, **Python SDK Docs** (`/python-sdk`) describes it.
- [cliosight_methods_demo.ipynb](notebooks/cliosight_methods_demo.ipynb): datasets,
  reports and data preparation.
- [automation_demo.ipynb](notebooks/automation_demo.ipynb): automation and AI/ML.
- [finance_collections_demo.ipynb](notebooks/finance_collections_demo.ipynb): an
  end-to-end finance workflow on synthetic data.
- [genai_automation_explorer.ipynb](notebooks/genai_automation_explorer.ipynb): account
  and automation inventory, with account access off by default.

See [CLI and Python client](CLIOSIGHT_PYTHON.md#cli-and-python-client) for examples.

## Repository layout

| Path | Contents |
|---|---|
| Repository root | Cliosight entry points, the Python client, and public notebook helpers |
| `cliosight_app/` | Internal modules grouped by accounts, AI, automation, data, GenAI and notebooks |
| `notebooks/` | Demo and SDK notebooks |
| `templates/`, `static/` | Web interface |
| `examples/`, `docs/` | Workflow examples, API guide and OpenAPI files |
| `deploy/` | Single-VM installation |
| `tests/` | Cliosight tests |
| `integrations/genai-stress-testing/` | The GenAI testing project, with its own README |

Use **Switch to dark mode** in the header to change themes. The choice is saved
in the current browser; light mode is the default.

## API documentation

See the [API guide](docs/api-guide.md) for authentication, endpoint references,
examples and limitations. The [current OpenAPI specification](docs/openapi-current.yaml)
documents the implemented local API. A separate
[platform OpenAPI draft](docs/openapi-platform-draft.yaml) proposes future SDK,
reports, AI, cloud integrations and jobs; those endpoints are not implemented.
The main application's existing authentication, report, SPA and app JSON
contracts remain authoritative; the draft is not a replacement for them.
