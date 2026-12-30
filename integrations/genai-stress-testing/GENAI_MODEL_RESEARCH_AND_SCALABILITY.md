# Model research and future provider scalability

This guide separates **implemented catalog discovery and limited routing**
from **manual model research** and **future provider integrations**.
OpenRouter, Hugging Face hosted inference and additional serving engines are
future scalability options, not integrations delivered by this prototype. 

## Current implementation

- Ollama provides local inference; GitHub Copilot provides cloud model access.
  
- The running Cliosight automation worker refreshes Copilot SDK metadata,
  installed Ollama models and a rolling public Ollama catalog page once per
  24 hours. The public page is not exhaustive.

- Copilot dropdowns read that snapshot, exclude account-disabled models and
  models selected in other roles, and refresh their cached choices every five
  minutes while idle. Discovery errors and stale data are displayed.

- Default-enabled adaptive routing is review-gated and limited to local
  Cliosight row summaries and the GenAI web-run answer verifier. It does not
  route Copilot roles, baseline creation or the target under test.

- Discovery does not run evaluations, download models, approve candidates or
  change roles. Broader web research, licensing review and retirement decisions
  remain manual. There is no autonomous web-research or license-certification
  service.

See [model discovery](GENAI_OVERVIEW.md#model-discovery) and
[routing scope](GENAI_OVERVIEW.md#routing-scope-and-switches).

## Web research and model eligibility

Use this manual process before adding a candidate to the evaluated suite.
Being selectable in the UI is not evidence of suitability or approval for
adaptive routing.

1. **Find candidates from primary sources.** Check the developer's release
   notes, official repository, model card and license, alongside
   [Hugging Face's model listings](https://huggingface.co/models) and
   [Ollama's catalog](https://ollama.com/search). For hosted candidates, also
   check the serving provider's catalog and documentation. Search beyond the
   daily rolling page. Community rankings and articles can suggest candidates,
   but verify claims against primary sources. Record URLs and the date checked.
   
2. **Verify licensing and access.** Read the terms for the exact model revision,
   weights, code and redistributed or quantized artifact. Distinguish
   open-source releases from open-weight releases with additional restrictions.
   Check commercial use, redistribution, attribution, acceptable use, gated
   access and the intended hackathon demonstration. Free inference or
   downloadable weights do not mean unrestricted use. Record unresolved
   questions rather than claiming certification. See
   [Hugging Face's model-card guidance](https://huggingface.co/docs/hub/model-cards).

   
3. **Assess the intended role.** Check text generation, instruction following,
   required answer formats, Python coding, context limits and any necessary
   tool-calling capability. Assess English, Hindi and the other languages
   actually selected; multilingual marketing claims are not measurements.
   Embedding-only, vision-only or language-normalization specialists should not
   be treated as general coding targets without evidence. Easy permits every
   installed Ollama model, but that eligibility is not a quality endorsement.

   
4. **Check deployment feasibility.** For local models, check RAM/VRAM, artifact
   size, quantization, runtime compatibility and latency. For hosted models,
   check account eligibility, region, quotas, rate limits, context limits and
   current pricing. Pin model revisions, artifact digests and serving providers
   where supported. Two tags, gateways or names need not identify independent
   systems.

   
5. **Review privacy and responsible use.** Local and hosted inference have
   different data flows. Check intermediary and serving-provider terms for
   retention, training use, logging, routing and residency; a gateway setting
   alone is not a zero-retention guarantee. Use synthetic, non-sensitive cases
   and obtain consent before remote requests. Assess fairness, accessibility,
   uncertainty, refusal handling, privacy and instruction integrity through
   explicit scenarios. Response tests do not certify application security.

   
6. **Evaluate comparably before approval.** Use the same reviewed rules, frozen
   cases and task settings for competing candidates. Record model ID/version,
   provider, quantization where applicable, prompts, settings, accuracy,
   language quality, failures, latency and measured cost or resource use.
   Develop on the development split; keep held-out results out of tuning.
   Complete required human reviews, deterministic arithmetic and code checks.
   A release date, parameter count or one successful answer is not sufficient.


7. **Record decisions and recheck changes.** Retain dated evidence and a manual
   decision: candidate, evaluated, approved for a specific use, or rejected with
   reasons. These are review records, not an implemented candidate-management
   UI. Reassess changed revisions, licenses, availability and regressions.
   Catalog additions do not automatically download, replace targets or become
   approved routing candidates. Preserve historical results when models become
   unavailable; retirement and replacement decisions remain manual.

## Alternatives to local Ollama access

Ollama is a local serving runtime. OpenRouter and Hugging Face hosted services
send requests to remote infrastructure. They are access alternatives, not
equivalent privacy or deployment choices. OpenRouter includes open-weight and
proprietary models; listing on a platform does not establish open-source status.

| Access option | Where inference runs | What to verify |
| --- | --- | --- |
| Ollama, supported today | Machine hosting the tool | Artifact/license, memory, quantization, availability and measured role suitability. |
| GitHub Copilot, supported today | Remote Copilot service | Account access, SDK policy, credits and remote-data consent. Copilot access does not imply open-source weights. |
| OpenRouter, future option | Remote providers through a gateway | Exact model/provider, licensing, API compatibility, pricing, rate limits and routing/retention settings. |
| Hugging Face Inference Providers, future option | Remote providers available through Hugging Face | Whether the exact model/task is served, token permissions, provider identity, pricing, quotas and privacy. A Hub repository does not guarantee hosted availability. |
| Hugging Face Inference Endpoints, future option | Managed deployment of a chosen model | Model/runtime support, hardware, region, access controls, lifecycle and hardware/idle costs; this differs from shared provider inference. |
| Self-hosted engines such as vLLM or llama.cpp, future option | User-operated infrastructure | Hardware/model formats, authentication, isolation, concurrency, reproducibility and a separate application adapter. |

Consult current official documentation for
[OpenRouter model access](https://openrouter.ai/docs/guides/overview/models),
[OpenRouter data handling](https://openrouter.ai/docs/guides/privacy/data-collection),
[Hugging Face Inference Providers](https://huggingface.co/docs/inference-providers/index)
and [Hugging Face Inference Endpoints](https://huggingface.co/docs/inference-endpoints/index).
Availability, pricing and terms can change. This is not a cost quotation or a
legal determination.

## Future scalability scope and adoption gates

Future expansion could broaden model and provider coverage while retaining
comparable evaluations, explicit provenance and human control. It does not
mean automatically adopting every newly discovered model.

Adding a provider requires an explicit adapter and configuration, server-side
secret management, request/response and structured-output compatibility,
bounded timeouts and error handling, provider/model provenance in reports,
and tests against existing review and verification gates. Hosted providers
also require informed consent, provider-specific data controls and explicit
spending limits; budget enforcement is not implemented today. Do not place
API keys in browser fields, source control or committed notebooks.

Keep research separate from paid inference: downloads, hosted deployments,
evaluation calls and adoption require explicit authorization. New integrations
must not silently change Easy from local-only execution, or Medium/Hard from
Copilot access. Tier expansion, automatic retirement/replacement and a broader
continuous improvement loop are future, deliberate behavior changes.

Reference : (https://docs.lib.purdue.edu/cgi/viewcontent.cgi?article=1098&context=cstech)[The Algorithm Selection Problem] by John Rice (Purdue University 1975-1976)    


Return to the [GenAI overview](GENAI_OVERVIEW.md) or [main project README](../../README.md).
