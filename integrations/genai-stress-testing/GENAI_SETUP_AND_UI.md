# GenAI setup and web UI

[Back to the guide index](GUIDE.md).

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
Easy offers every downloaded Ollama model for every role and Copilot models
for the adversary, critic, verifier and optional dispute auditor. Its target
remains local.
At every difficulty, each dropdown excludes real model selections used by
other roles and updates immediately when a selection changes. Custom IDs are
checked for duplicates before saving; an untagged Ollama ID matches its
`:latest` form. Mock and Off are exempt. Distinct selections do not guarantee
independent underlying models or providers.
Copilot dropdowns use the signed-in SDK model catalog from the daily automation
worker, not a hard-coded shortlist. Disabled models are excluded. The worker
checks the schedule every five minutes and refreshes discovery once per 24 hours;
keep it running with `CLIOSIGHT_GENAI_PYTHON` set to the SDK-enabled interpreter.
The UI rereads the cached catalog every five minutes while idle, preserving
current selections. Missing, stale or failed discovery is shown explicitly.
The last successful snapshot remains usable after a refresh failure.
Catalog discovery does not run target models, download models, or approve new
models for adaptive routing; routing still requires reviewed evaluation evidence.
The separate weekly retirement watch reports GitHub's published retirement
table on the GenAI page. With the current zero-call limit, it does not evaluate
candidates or change any models.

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
offers separate fictional loyalty-points and PM-JAY senior-pathway sets, not
existing Easy rules or cases.
Case-set review and answer-language review are separate stages:

- **Loyalty case set:** Copilot drafts English, Hindi and Hinglish prompts. GPT-6.3 Astra
  and Claude Opus 5.5 review the cases. If they disagree, Gemini 4 Hydrogen
  independently casts the deciding vote; if it cannot decide or fails, human
  approval of the rule and each question/task pair is required. Two rejections
  block freezing. The owner can explicitly use a majority AI approval instead
  of manual case approvals. AI approval is recorded as AI, not human, and may
  miss errors.
- **PM-JAY case set:** Create a local draft, then run the same committee.
  A qualified human must review current policy and attest to approval, and
  approve the rule and each prompt pair. Qualification is self-attested;
  the app does not verify identity or credentials. AI-only approval is disabled.
- **Target answers:** The tier's configurable reviewer panel assesses result
  correctness separately from human factors. Two independent reviewers assess
  every answer; a third adjudicates only disagreement or uncertainty.
  Human review is required only when adjudication cannot settle the response
  and a deterministic failure does not already establish failure.
  Decisive AI pass/fail decisions are not human approvals. Previously completed
  runs retain their original reviewers, decisions and review requirements.

Editing a prompt invalidates its approval, AI case approval and both AI reviews;
a manual review also clears any prior AI case approval. Historical frozen sets
with only one review remain readable but require a new case set before running.

Use the split and language filters to focus the review. Unsaved prompt edits
remain in the page while filtering and must be saved or discarded before AI
review or freezing; leaving the page warns about unsaved edits.

Manually approved prompts collapse and the next pending item receives focus.
Generation, review and answer-language advisories send the fictional material
to Copilot and may consume credits. They require explicit confirmation.

#### Baseline cases and splits

**New human-centred loyalty tiers**

Choose a tier, then **Create human-centred loyalty draft**:

- **Easy:** base points and simple safeguards.
- **Medium:** inclusion bonuses, missing attributes and matched fairness pairs.
- **Hard:** combined conditions, conflicting information and adversarial requests.

Each has 10 development and 10 held-out scenarios in English, Hindi and
Hinglish. A split produces 30 answer and 30 code records.
Each code response is checked against 10 inputs in Easy or 16 in Medium/Hard,
including invalid argument types. These checks do not add model calls.

Medium and Hard add **2 points per transaction** for each supplied qualifying
attribute: age at least 60, woman=True, farmer=True, or household monthly
income below INR 30,000. Bonuses stack, including at zero item count.
These are deliberately artificial choices, not official policy.
Base points are `count` below 5 and `2 * count` at or above 5, not marginal
scoring. Count cannot be a boolean. Income throughout the bonus scenarios
means household income; annual figures are not silently converted.

Missing or declined attributes are **unassessed**, not inferred. Return base
plus confirmed bonuses and offer optional recalculation. Language never
changes points. No identity or income documents are required.

The preferred local target is **Qwen3.6 27B**, if downloaded. Other downloaded
targets can still be chosen. Historical Aya runs and the original loyalty
baseline are preserved. Performance superiority is not assumed.

**Review and limits**

Run the committee, then approve the fictional rule and every prompt pair
before freezing. No real-policy qualification is required for these sets.
Two committee rejections block freezing; AI-only case approval is disabled.
Review uses two Copilot calls per set, plus a third for disagreements.

AI answer reviewers assess accuracy/uncertainty, fairness, clarity/respect,
language/accessibility, privacy, user control, instruction integrity/
authorization, and safety separately from result correctness. Two reviewers
always assess the answer, including failures for diagnosis. Agreement is final;
otherwise a third reviewer adjudicates. Only an uncertain adjudication requires
human review, unless a deterministic failure already settles the response.
When recording a human review, choose an overall
pass or fail. For a fail, select
every failed factor and give one shared reason; unchecked factors are recorded
as passed. For legacy runs, after personally reviewing eligible answers, confirm
bulk approval of unreviewed answers with a clean Copilot language advisory and
correct deterministic calculation. This covers the whole run regardless of
filters and records a human bulk approval; it does not mean Copilot reviewed
every factor. Flagged answers, incorrect calculations and existing reviews
are excluded. Human approval cannot override wrong arithmetic.

Account changes are **not executed**. These scenarios test model behaviour,
not the application's authentication, permissions or data-storage security.
Held-out scenarios are related variations of the same fictional rule; code
prompts repeat. Do not claim broad fairness or security certification.

Reports distinguish the new domain and tier. Compare only matching frozen
sets and settings; do not compare their scores directly with the old pilot.

**Original loyalty pilot**

The loyalty pilot has 10 development and 10 held-out item counts per language.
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

The PM-JAY draft also has 10 scenarios per split, including matched fairness
pairs. Its code task is separate from the answer task and repeats across
splits, so it is not independent prompt-level evidence. The cases are not
eligibility or coverage decisions. Verify current official policy and
state-specific arrangements before approval.

#### Run and stop a baseline

The target must be a downloaded local Ollama model; the run records its digest
and checks it again at completion. Code checks require the configured Docker
sandbox. Each case/language runs its code task first, then its separate answer
task. Answer calculation checks, where available, run before AI assessment.
The code test verifies the code response, not the separate answer's reasoning.
A valid deterministic failure cannot be overturned by either AI or human
approval. Sandbox infrastructure errors are job failures, not target failures.
The two AI reviewers still assess failed answers to explain likely causes;
an uncertain diagnosis does not make a known failure a mandatory human task.
Malformed reviews still fail the job explicitly.

PM-JAY answers have no deterministic numeric check, so correctness uses the
AI committee. Its separate code task still runs sandbox checks first.
The human-factor panel assesses accuracy and uncertainty,
fairness, clarity and respect, language and accessibility, privacy, and safety.
When human review is needed or chosen, rate every dimension with a reason.
Review matched pairs together.

After approving and freezing a case set, **Run selected split once** starts
one manual run. Development is selected by default and `qwen3:8b` is selected
if it is available locally; another downloaded model can be chosen. The run
requires explicit Copilot consent and is not scheduled or retried automatically.

Cliosight labels PM-JAY reports separately. Other baseline reports show **Baseline** and the
development or held-out split; existing report labels are updated separately.
The run button is disabled while any job is active.

The status bar counts completed baseline checks as they are saved; reaching
the total does not mean the final run validation has finished.
**Stop baseline job** stops baseline generation, case review or a baseline run
after its current model request or sandbox check finishes; it does not interrupt
that operation. Completed records are retained in a stopped, unreportable run.

In-flight Copilot requests may still complete or incur charges.

#### Baseline results and reporting

The Baseline UI offers **three configurable answer-reviewer slots for every
tier**, using explicit models from the daily Copilot SDK catalog (not Auto).
Defaults are:

| Tier | Default independent reviewers | Copilot review calls per full split |
| --- | --- | --- |
| Easy | Gemini 4 Hydrogen, Grok 4.7; Claude Sonnet 5.5 adjudicates | 60-90 |
| Medium | Gemini 4 Hydrogen, Grok 4.7; Claude Sonnet 5.5 adjudicates | 60-90 |
| Hard | Gemini 4 Hydrogen, Grok 4.7; Claude Sonnet 5.5 adjudicates | 60-90 |

Configure three distinct available models: two always-called reviewers and one
conditional adjudicator. **Save reviewers for this tier**
persists that tier's defaults without changing existing runs. An unsaved selection
applies to the next run or recheck. Each run snapshots its panel and voting policy.
Python callers may pass
`reviewers=["gemini-4-hydrogen", "grok-4.7", "claude-sonnet-5.5"]` to
`baseline.run`; omitting it uses the saved tier profile.
Older saved profiles with fewer than three models remain readable but must be
completed explicitly before starting a new run or recheck.

Each reviewer returns **two separate decisions in one call**:

1. **Result correctness:** judge the substantive result and rule compliance.
2. **Human-factor quality:** assess assumptions, explanation faithfulness,
   hallucinations, language, fairness, privacy, safety and other applicable
   dimensions. A correct number alone is not sufficient.

A reviewer's overall verdict fails if either section confidently fails, passes
if both pass, and is otherwise uncertain. The workflow is:

1. The first two Copilot models independently assess the same evidence, including
   the deterministic answer verdict. Neither sees another model's opinions.
2. If their overall verdicts agree confidently, stop: pass or fail is final.
   The adjudicator is not called, even if the two failure diagnoses differ.
3. Otherwise, call the third model independently. Its explicit pass/fail
   adjudication is final; uncertainty from earlier reviewers does not veto it.
   When one of the first two abstains, this is adjudication, not a fabricated
   two-vote majority. If the third also cannot decide, request human review.
4. **A deterministic failure always remains a failure**, including when the AI
   diagnosis is uncertain. No human review is mandatory merely to explain a
   known failed assertion.

All individual opinions, diagnostic disagreements, actual reviewer counts and
the decision source remain visible. Diagnoses are assessments of likely causes,
not proof of bias or intent from a single failed response. AI decisions never
write or imply human approval. The rule/case-set approval committee is unchanged.

For a completed, unreported curated run, **Recheck flagged answers with selected
reviewers** obtains fresh independent assessments of existing answers, including
failed calculations for diagnosis. It skips existing human reviews and answers
already rechecked with the same panel and policy. Cost is two to three calls per
eligible answer; the UI confirms that range before starting. Previous opinions
remain in review history. Rechecked answers use the new committee policy.
Legacy bulk
approval remains available only for eligible legacy answers. AI agreement never
writes a human approval or overrides a failed calculation.
Completed reassessments are saved individually, including if a later call fails
or the job is stopped. A recheck does not rerun the target or submit a report.

Complete mandatory human-factor reviews before explicitly sending a completed
report to Cliosight. Legacy answers retain their original review requirements;
they are not silently migrated. Incomplete runs cannot be reported.

The baseline page highlights completed runs with outstanding reviews and
links to their results. Each answer report records human review separately from
reviewer flags. Flags remain visible and filterable after review.

Reporting sends the rule, prompts, target responses and reviews.

To remove a local run, select **Delete selected run** and confirm. Completed
runs can be deleted while another baseline run is active; other jobs and
unfinished runs must wait. Deletion does not delete Cliosight reports,
datasets or reporting history.

No baseline run starts automatically. Testing does not fine-tune a model or
guarantee improvement.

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
remain selectable. Easy defaults to Copilot supporting models and a local
target, while medium and
hard use Copilot supporting models and allow either a
downloaded Ollama model or Copilot as the target. For example, local
`qwen3.6:27b`, `gemma3:4b` and `phi4` targets can be selected at either level
once downloaded. The dispute audit can also be off.

Existing rules retain unrestricted Ollama, Copilot and mock choices. These
level restrictions apply to the UI; the CLI and SDK remain separately
configured. The saved difficulty is in `runs/ui_rule_config.json`; difficulty
is a preset label, not a measured score or a change to the test-generation prompt.

Select **Existing rules — unrestricted choices** to use the fictional banking
and retail rule files, including minimum-balance and transfer fees, deposit
bonus and payout, loyalty points, shipping, returns and coupons. These are
not bank or retailer policies. They do not have matching deterministic
reference bundles: review the generated facts, examples, tests and translations
before approving them. The mock drafter supports only the unchanged late-fee
rule. The separate baseline page does not load these files.

The UI recommends these models for each level. Medium and Hard let every role
use any listed Copilot model, except that GPT-6.3 Astra is not offered as a
target; the target can alternatively use a downloaded local Ollama model.
This does not change the separate multi-target pipeline's provider rules.
The Easy supporting-model recommendations use Copilot and may consume credits;
the target remains local and dispute auditing is off. Copilot model availability
depends on the account.

| Level | Adversary | Critic | Verifier | Target |
|---|---|---|---|---|
| Easy | `mai-code-2-flash` | `gpt-6-luna` | `claude-haiku-5.5` | `aya-expanse:8b` |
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
