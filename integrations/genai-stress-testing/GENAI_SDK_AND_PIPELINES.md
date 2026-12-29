# GenAI SDK and pipelines

[Back to the guide index](GUIDE.md).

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
for runs and reruns. This does not perform review.

The SDK also accepts a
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
translations or banking policy.

A local Ollama endpoint and downloaded models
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
convenience results file follows the process's file-creation permissions.

The optional checkpoint stores each verified response privately as it completes.
After an interruption, repeat
the same call with the same arguments and `resume=True`; unfinished calls are
retried, not counted as completed. Inputs, provider settings and evaluator
source must match the checkpoint. Model tags do not establish immutable
weights, so do not change the installed model between attempts. A force-killed
process may leave a `.lock` file: remove that specific lock only after
confirming the original process has stopped. Runs without `checkpoint_path`
still do not retain partial results.
