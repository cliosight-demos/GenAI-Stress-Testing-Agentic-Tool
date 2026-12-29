# Fictional banking rules

The source rules, not this summary, define the expected behavior:

- [Late fee calculator](../../rules/late_fee_calculator.md): fee brackets and
  their inclusive boundaries.
- [Home loan eligibility](../../rules/home_loan_eligibility.md): eligibility
  criteria, boundaries and maturity-age requirements.
- [Deposit interest](../../rules/deposit_interest.md): daily rates, crediting,
  rounding and closure rules.

## Difficulty presets

The queued pipeline snapshots Easy's
[simple fee](../../rules/presets/easy_fee.md), Medium's
[fee preset](../../rules/presets/medium_fee.md), and Hard's deposit-interest rule.
These are illustrative difficulty labels, not measured complexity ratings.

## Verify and review

Before generating cases, document sources, boundaries and translation checks
in [VERIFICATION.md](VERIFICATION.md). Follow the
[current workflow](../../README.md#current-demo-workflow) to preflight the
rule, generate and review cases, execute the target, and inspect results.
Generation uses Copilot preflight, including when test roles use mock models.

## Keep evidence

`agent-run` analyzes results and may propose an unreviewed candidate; it does
not execute it. A reviewed `agent-loop` can compare baseline and candidate
results. Record evidence in the [findings](../findings/README.md) and
`../agent/HYPOTHESIS_LOG.md`; treat model output as unverified until reviewed.
