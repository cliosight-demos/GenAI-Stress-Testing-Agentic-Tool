# GenAI workflows and review

[Back to the guide index](GUIDE.md).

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
resume. The UI provides an equivalent cloud opt-in.

The cycle tests one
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
