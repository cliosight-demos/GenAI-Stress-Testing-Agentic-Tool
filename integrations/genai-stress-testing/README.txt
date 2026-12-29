Historical Cliosight demo log
=============================

The detailed record is docs/findings/fresh_language_log.json; its
cases are docs/findings/fresh_language_cases.json. See README.md for current
setup, execution and result inspection; model assignments here are historical.

What actually ran
-----------------

Planned demo roles were Sarvam 30B adversary, Qwen3 8B critic, human reviewer,
Aya Expanse 8B target, Gemma3 4B verifier and Phi-4 dispute auditor. However,
only Aya was called in the recorded run: the cases were hand-written from
rules/late_fee_calculator.md, review was assumed approved, and code was tested
locally. Temperature and seed were both 0.

Results
-------

The ten tests checked fee brackets and payment, overdue and hardship cases:

Language    Passed
English     10/10
Hindi       10/10
Kannada      1/10
Hinglish     2/10

Limitations and current workflow
--------------------------------

See the JSON log for each input and expected and actual output. This is one
rule, one target and one test set, not a complete benchmark or evidence about
other models.

The current manual Easy/Medium/Hard pipeline is documented in README.md.
It generates fresh cases and uses explicit per-language review requirements;
these historical results do not demonstrate that newer pipeline.
