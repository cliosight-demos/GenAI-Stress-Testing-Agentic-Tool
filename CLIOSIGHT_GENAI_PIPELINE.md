# Cliosight GenAI pipeline

[Back to the guide index](CLIOSIGHT_GUIDE.md).

### Manual GenAI pipeline

In **Automation**, choose **GenAI pipeline** as the draft source and select
**Generate draft** to load an editable Easy → Medium →
Hard workflow. Save it to your account. Saving does **not** run or schedule it.

```mermaid
flowchart LR
    START["Run manually"] --> EASY["Easy"]
    EASY --> MED["Medium"]
    MED --> HARD["Hard"]
    subgraph LEVEL["Each level"]
        G["Preflight and generate"] --> R["Two AI reviews and human approval"]
        R --> T["Run configured targets"]
        T --> A["Archive and A2A report"]
    end
```

#### Configure models and review requirements

Each level's job contains `languages`, `review_policies`, `roles`, `targets`
and `dual_copilot_review`.
The example uses these editable defaults:

| Level | Targets | Review requirements |
|---|---|---|
| Easy | Local Ollama `qwen3:8b` | Two Copilot reviewers and human approval for English, Hindi and Hinglish |
| Medium | Copilot Claude Sonnet 5.5 | Two Copilot reviewers and human approval for English, Hindi and Hinglish |
| Hard | Copilot Gemini 4 Carbon | Two Copilot reviewers and human approval for English, Hindi and Hinglish |

In the new draft, Claude Opus 5.5 and GPT-6.3 Astra must both approve the cases.
Gemini 4 Hydrogen and GPT-6.3 Astra independently review each answer.
Disagreements pause before reporting and require your pass/fail decision.
These cloud calls use credits even for Easy. Human approval is separate.
Existing saved workflows retain their settings; create and save a new draft
to enable dual review. Review the target and language selections before running;
cloud usage increases with each target and language.

These are saved workflow settings, separate from the GenAI page's interactive
language dropdowns. The pipeline generates a fresh shared case set for each
level; Kannada and Kannlish are also selectable. It does not depend on the older
Easy case files.

#### Prepare the worker

Configure the [A2A receiver](docs/A2A_REPORTING_RECEIVER.md) for the same account
that owns the workflow. The worker needs the matching reporting token and
base URL in its environment.

Install the GenAI integration's dependencies in a Python 3.11+ environment.
If the worker uses a different interpreter, set this before starting it:

```sh
export CLIOSIGHT_GENAI_PYTHON=/absolute/path/to/genai-venv/bin/python
python automation_worker.py
```

Ollama models, the code-check Docker image, Copilot CLI login and model access
must already be available. The standalone GenAI web server need not be running:
the worker launches isolated subprocesses without changing that UI's cases,
models or review settings.

#### Run and approve

1. Select the saved pipeline under **Run and schedule workflows**.
2. Leave **How should it start?** on **Run now**.
3. Use `{"allow_copilot": true}` only after accepting cloud data transfer and
   credit usage. Even Easy generation requires Copilot preflight and AI review.
4. Select **Run now**, then inspect **Runs → Details**.
5. When paused for human review, read the rule, facts, tests and required
   translations. Confirm and select **Approve required languages**, then
   **Resume**. Approval is tied to those exact cases.
6. If answer reviewers disagree, decide each disputed answer in **Runs →
   Details**, save the reviews, then **Resume**. No disputed answer is reported
   as a pass or failure before your decision.

#### Check results and recover

Completed targets appear in **Reports** and **Stress scoreboard**. Run outputs
include their `run_id` and A2A `task_id`.

An A2A delivery error pauses the pipeline. Fix the connection and **Resume**
to resend the same archived run, without repeating its model calls. The
receiver's existing run-ID deduplication handles uncertain delivery.

Generation, rejected review, infrastructure errors and interrupted model calls
fail explicitly. Inspect the private pipeline log named in run details before
using **Retry**, which starts a new run and may spend credits again.

Pause/stop is cooperative at target boundaries, not during an in-flight call.
Completed reports are not rolled back. **No daily schedule or cleanup is
created by this setup.**

See the [tutorial-shaped trigger](examples/tutorial_update_trigger.json),
[simple clean job](examples/clean_report_job.json),
[detailed machine-learning job](examples/prepare_ml_splits_job.json), and
[manual workflow](examples/simple_manual_workflow.json). The clean job example
is intentionally small because that operation has only two settings; the
[API guide](docs/api-guide.md#what-a-job-definition-contains) explains the
operation-specific job structure with a complete machine-learning example.
These demo contracts remain separate from the production Cliosight app's final
JSON formats.
