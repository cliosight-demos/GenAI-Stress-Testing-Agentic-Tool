# GenAI reporting and reference

[Back to the guide index](GUIDE.md).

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

The critic, Qwen3 8B, checks the draft against the source rule. It may correct
a wrong threshold, an inclusive/exclusive mistake or a translation that changed
the meaning. It may not invent numbers absent from the rule.

If the critique fails that check, the draft is kept and the rejection is
recorded for review. Human review still freezes the set before anything is sent
to the target.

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
against both the original and candidate. See the [resumable agent cycle](GENAI_WORKFLOW.md#resumable-agent-cycle)
instructions above. A completed cycle is experimental evidence, not proof of
reliability.

## Documentation

- **[docs/findings/TEST_RESULTS.md](docs/findings/TEST_RESULTS.md)** — Test run results, findings, hypothesis log
- **[docs/rules/](docs/rules/)** — Banking PRDs with business rules, acceptance criteria, test scenarios
- **[README.md](README.md)** — Short introduction and quick start
- **[GUIDE.md](GUIDE.md)** — This detailed guide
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

- **Team**: Cliosight (GHCI 2027 Hackathon)
- **Goal**: Build tools to test AI, not just build with AI
- **Status**: Active development
