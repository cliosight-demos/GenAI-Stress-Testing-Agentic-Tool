# GenAI stress testing: detailed guide

Choose a topic below. The detailed sections are in smaller linked guides.

[Overview](GENAI_OVERVIEW.md)

### [Find what you need](GENAI_OVERVIEW.md#find-what-you-need)

## [Solution overview and key features](GENAI_OVERVIEW.md#solution-overview-and-key-features)

## [Technology stack and system architecture](GENAI_OVERVIEW.md#technology-stack-and-system-architecture)

## [GenAI models and components used](GENAI_OVERVIEW.md#genai-models-and-components-used)

### [Cloud provider choice](GENAI_OVERVIEW.md#cloud-provider-choice)

#### [Model discovery](GENAI_OVERVIEW.md#model-discovery)

#### [Supporting-role scores](GENAI_OVERVIEW.md#supporting-role-scores)

#### [Supporting-model routing](GENAI_OVERVIEW.md#supporting-model-routing)

#### [Evidence review and retention](GENAI_OVERVIEW.md#evidence-review-and-retention)

#### [Routing scope and switches](GENAI_OVERVIEW.md#routing-scope-and-switches)

#### [Illustrative provider pricing](GENAI_OVERVIEW.md#illustrative-provider-pricing)

## [Data sources and processing approach](GENAI_OVERVIEW.md#data-sources-and-processing-approach)

## [Security, privacy, and responsible AI considerations](GENAI_OVERVIEW.md#security-privacy-and-responsible-ai-considerations)

## [Scalability and potential real-world application](GENAI_OVERVIEW.md#scalability-and-potential-real-world-application)

## [Python SDK, Jupyter and local runs](GENAI_SDK_AND_PIPELINES.md#python-sdk-jupyter-and-local-runs)

### [Read-only client and final scoreboard](GENAI_SDK_AND_PIPELINES.md#read-only-client-and-final-scoreboard)

### [Manual Easy → Medium → Hard pipeline](GENAI_SDK_AND_PIPELINES.md#manual-easy--medium--hard-pipeline)

#### [Generation and approvals](GENAI_SDK_AND_PIPELINES.md#generation-and-approvals)

#### [Start and inspect](GENAI_SDK_AND_PIPELINES.md#start-and-inspect)

#### [Isolation and recovery](GENAI_SDK_AND_PIPELINES.md#isolation-and-recovery)

### [Older Easy-only score workflow](GENAI_SDK_AND_PIPELINES.md#older-easy-only-score-workflow)

#### [Review policy settings](GENAI_SDK_AND_PIPELINES.md#review-policy-settings)

#### [Results and runtime](GENAI_SDK_AND_PIPELINES.md#results-and-runtime)

### [Online example: Copilot testing roles, local Aya target](GENAI_SDK_AND_PIPELINES.md#online-example-copilot-testing-roles-local-aya-target)

### [Running prepared cases locally](GENAI_SDK_AND_PIPELINES.md#running-prepared-cases-locally)

## [Current demo workflow](GENAI_WORKFLOW.md#current-demo-workflow)

## [Mandatory source-rule preflight](GENAI_WORKFLOW.md#mandatory-source-rule-preflight)

## [Demo lineup](GENAI_WORKFLOW.md#demo-lineup)

### [Choosing models for each role](GENAI_WORKFLOW.md#choosing-models-for-each-role)

### [Historical lineup and results](GENAI_WORKFLOW.md#historical-lineup-and-results)

## [🎯 For Judges: Quick Start](GENAI_WORKFLOW.md#-for-judges-quick-start)

## [Included Banking PRDs](GENAI_WORKFLOW.md#included-banking-prds)

### [Late-fee reference cases](GENAI_WORKFLOW.md#late-fee-reference-cases)

### [Optional AI review](GENAI_WORKFLOW.md#optional-ai-review)

#### [Scope of an approval](GENAI_WORKFLOW.md#scope-of-an-approval)

#### [Limits of automatic verdicts](GENAI_WORKFLOW.md#limits-of-automatic-verdicts)

#### [Baseline and mitigation](GENAI_WORKFLOW.md#baseline-and-mitigation)

#### [Separate late-fee reference run](GENAI_WORKFLOW.md#separate-late-fee-reference-run)

#### [Non-approving review assistance](GENAI_WORKFLOW.md#non-approving-review-assistance)

### [Resumable agent cycle](GENAI_WORKFLOW.md#resumable-agent-cycle)

## [Setup (Python 3.11+; stdlib for local providers)](GENAI_SETUP_AND_UI.md#setup-python-311-stdlib-for-local-providers)

## [Local UI](GENAI_SETUP_AND_UI.md#local-ui)

### [Baseline creation](GENAI_SETUP_AND_UI.md#baseline-creation)

#### [Baseline cases and splits](GENAI_SETUP_AND_UI.md#baseline-cases-and-splits)

#### [Run and stop a baseline](GENAI_SETUP_AND_UI.md#run-and-stop-a-baseline)

#### [Baseline results and reporting](GENAI_SETUP_AND_UI.md#baseline-results-and-reporting)

### [Saved model and review choices](GENAI_SETUP_AND_UI.md#saved-model-and-review-choices)

### [Interactive runs and sampling](GENAI_SETUP_AND_UI.md#interactive-runs-and-sampling)

### [GitHub Copilot setup](GENAI_SETUP_AND_UI.md#github-copilot-setup)

## [Local reporting sender](GENAI_REFERENCE.md#local-reporting-sender)

## [Run](GENAI_REFERENCE.md#run)

## [How It Works](GENAI_REFERENCE.md#how-it-works)

### [1. Adversary, then critic](GENAI_REFERENCE.md#1-adversary-then-critic)

### [2. Test Harness](GENAI_REFERENCE.md#2-test-harness)

### [3. Verifiers](GENAI_REFERENCE.md#3-verifiers)

### [4. Report](GENAI_REFERENCE.md#4-report)

### [5. Agent workflows](GENAI_REFERENCE.md#5-agent-workflows)

## [Documentation](GENAI_REFERENCE.md#documentation)

## [Mock Pipeline Demo](GENAI_REFERENCE.md#mock-pipeline-demo)

## [Tests](GENAI_REFERENCE.md#tests)

## [Next improvements](GENAI_REFERENCE.md#next-improvements)

## [Why This Matters](GENAI_REFERENCE.md#why-this-matters)
