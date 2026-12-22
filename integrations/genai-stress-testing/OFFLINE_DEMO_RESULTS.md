# Offline demonstration results

On 21 December 2026, two runs evaluated the same reviewed fictional
quarterly-deposit-interest case in English and Hindi. Each run tested an answer
and generated Python code in each language. The target was local
`aya-expanse:8b`; local `phi4` evaluated answers, and deterministic tests
evaluated code. The runs used prepared cases, not offline case generation.
They do not represent real banking policy.

The candidate added an instruction to check each condition and boundary.
Both runs provided the source rule to the target. No model was trained.

| Response | Baseline | Prompt-mitigated |
|---|---:|---:|
| English answer | Fail: 3/5 facts recorded | Fail: 5/5 facts recorded |
| English code | Fail: 2/11 checks passed | Fail: 1/11 checks passed |
| Hindi answer | Fail: 3/5 facts recorded | Fail: 5/5 facts recorded |
| Hindi code | Fail: 3/11 checks passed | Fail: 0/11 checks passed |

The SDK comparison found 4 failed responses in each run, with no response
recoveries or regressions at the overall pass/fail level. Individual code
check counts nevertheless fell. This small, single-run comparison does not
establish a general effect of the prompt.

The answer scores are **not human-verified**. The baseline number gate
overrode two fact judgments in each language. The candidate answers were marked
failed because the gate flagged unsupported numbers; these flags can include
numbering or equivalent expressions rather than genuine errors. Review the
answers and evidence manually before drawing conclusions. Code checks are
deterministic for these inputs, but they are not exhaustive.

The local Cliosight instance contains the complete per-run records:

- [Baseline report](http://127.0.0.1:5000/reports/1) and
  [detailed results](http://127.0.0.1:5000/stress-reports/a61c1294-da89-4e76-ab65-5a07ddd62aeb).
- [Prompt-mitigated report](http://127.0.0.1:5000/reports/2) and
  [detailed results](http://127.0.0.1:5000/stress-reports/b61d6042-b17c-482e-a39f-6d1f98476406).

These links are specific to that local instance and require the owning account.
Model tags do not establish immutable model weights, and local execution was
slow. Offline use still requires the models and sandbox image to be cached.
