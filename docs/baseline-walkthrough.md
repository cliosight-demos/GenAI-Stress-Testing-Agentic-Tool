# Cliosight and GenAI UI walkthrough

[Start both apps](../README.md#quick-start-run-and-use-the-apps) and sign in
to Cliosight first. These screenshots show synthetic examples; controls can be
disabled while another job is running.

## Test a selected rule

1. In **GenAI stress testing**, choose the rule difficulty, supporting models
   and one **Target under test**. Save the model choices.

   ![Target model selector](images/baseline/general-target.png)

2. Select languages and review requirements. Under **Generate**, choose a
   rule or, where available, all rules. This example uses a fictional fee rule.
   Generate cases only after accepting the Copilot preflight and its potential
   charges. Generation replaces the current draft; confirmed preflight
   corrections can update the source rule.

   ![Example rule selector and rule text](images/baseline/general-rule.png)

3. Use **Review** to inspect the generated source, translations, facts and
   tests and apply the required approvals. Then choose **Run** and examine the
   results under **Report**. A local report is not an A2A submission; see the
   [reporting guide](../integrations/genai-stress-testing/docs/A2A_REPORTING_CLIENT.md).

## Separate baseline example

The **Create baseline** workflow uses one fictional loyalty-points rule, not
the selected fee rule above. It evaluates a frozen case set using separate
development and held-out splits. It is not a general rule selector.

1. Confirm the Copilot disclosure and generate a case set, or select an
   existing set. Review the rule and cases and freeze an approved set.
   AI case approval is not human approval.

   ![Frozen case-set selection and job progress](images/baseline/select-cases.png)

2. Choose a downloaded local target and split, then run it once. Development
   supports iteration; reserve held-out cases for an independent comparison.
   The run button in this screenshot is disabled because another job was active.
   Each split makes 60 target calls and 30 Copilot language-review calls.

   ![Target and held-out split selection](images/baseline/select-target.png)

3. Select a completed result, inspect each answer's language and faithfulness,
   and record human reviews before reporting. Gemini 4 Hydrogen is the single
   AI answer-language reviewer; uncertainty or other issues are flagged.
   The screenshot shows one example **before human review**, not a finalized
   result or a general model-quality claim.

   ![Example results awaiting human review](images/baseline/review-results.png)

See the [baseline guide](../integrations/genai-stress-testing/README.md#baseline-creation)
for case-review options, reporting requirements and limitations.

## Review results in Cliosight

After you explicitly send a completed, reviewed run, open **Reports** in
Cliosight. Select **View** beside a saved report.

![Cliosight reports showing baseline snapshots](images/baseline/cliosight-reports.png)

The screenshot shows example reports for synthetic cases. The saved SQL is
masked in the image.

Open **Stress scoreboard** to explore received runs and historical demo groups.
Use the filters to narrow the results.

![Cliosight stress scoreboard and filters](images/baseline/cliosight-scoreboard.png)

The scoreboard is descriptive. Different cases or settings do not establish
which model is better.
