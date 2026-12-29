# Online Copilot demonstration results

On 21 December 2026, two runs evaluated a fixed, AI-reviewed fictional
quarterly-deposit-interest benchmark in English and Hindi. Aya Expanse 8B ran
locally as the target; GitHub Copilot Auto verified answers online, and Docker
ran the deterministic code checks. Both runs supplied the source rule; the
second added an instruction to check conditions and boundaries.

| Response | Baseline | Prompt-mitigated |
|---|---:|---:|
| English answer | Fail: 4/5 facts recorded | Fail: 4/5 facts recorded |
| English code | Fail: 2/11 checks passed | Fail: 1/11 checks passed |
| Hindi answer | Fail: 1/5 facts recorded | Fail: 3/5 facts recorded |
| Hindi code | Fail: 2/11 checks passed | Fail: generated code had a syntax error |

The SDK compared four responses and recorded four failures in each run, with
zero recoveries and zero regressions at the response pass/fail level. The
English code check count fell, and the candidate Hindi code did not execute.
One comparison cannot establish the prompt's general effect.

The answer scores are **not human-verified**. The Copilot verifier reported
missing facts and unsupported claims, and the numeric gate can also flag
unsupported numbers. Both can misjudge equivalent expressions or numbering;
inspect the evidence before interpreting an answer failure. Code checks apply
only to the specified test inputs. Copilot Auto identifies a routing choice,
not an immutable underlying model; identical configuration does not prove that
the same model handled every response.

Separately, Copilot preflight reviewed the fictional rule, Copilot Auto drafted
and critiqued new English/Hindi prompts, and an AI reviewer approved those
exploratory prompts against the deterministic reference. That approval is not
human approval. The two benchmark runs above used the existing fixed cases,
not the newly generated exploratory prompts. No target training occurred.

The local Cliosight instance contains the complete per-run records:

- [Baseline report](http://127.0.0.1:5000/reports/3) and
  [detailed results](http://127.0.0.1:5000/stress-reports/f4df88cf-bbd6-4dbf-9d0c-93a79cdb1c72).
- [Prompt-mitigated report](http://127.0.0.1:5000/reports/4) and
  [detailed results](http://127.0.0.1:5000/stress-reports/c3d69b7e-8751-4253-8e3a-f931b421c867).

Both runs are in local daily dataset `1`, with run IDs
`f9dfdb597d55460b93a42f44767dc774` and
`78ec346c4a864b3f833c72c233e6b9f6`, respectively. These links and IDs are
specific to that local instance and require the owning account. The
[SDK bridge notebook](../../notebooks/genai_sdk_bridge.ipynb) can read the two runs and
compare them without resubmitting reports.
