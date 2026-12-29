# Typed API fallbacks

Requested by Devasheesh (relayed by the "Track approved credit grants" thread). Applies to codex-proxy and claude-code-proxy.

## Intent
An API fallback has a type, and the form asks only for what that type needs, so a first-party key, a compatible
third party, an Azure resource or a Bedrock account can all serve requests when subscriptions are exhausted.

## Types
| Type | Form asks for | Base URL (derived) | Model list |
|---|---|---|---|
| OpenAI / Anthropic | key | api.openai.com/v1, api.anthropic.com | discovered, optional mapping |
| Compatible | base URL, key | as entered | discovered, optional mapping |
| Azure | resource name or endpoint, key, deployments | `{r}.openai.azure.com/openai/v1`, `{r}.services.ai.azure.com/anthropic` | required mapping |
| Bedrock | region, Bedrock API key, models | `bedrock-runtime.{region}.amazonaws.com/openai/v1` or `/anthropic` | required mapping |

## Approaches
1. Native protocol adapters on the existing pipeline (picked): Azure and Bedrock speak Responses / Messages natively,
   so one small module adapts model name, headers and unsupported fields. Streaming, tools and usage stay untouched.
2. Translate to each cloud's own API (InvokeModel, Converse, SigV4): far more code, event-stream decoding, no gain.
3. Put a gateway (LiteLLM) in front: another service to run, and spend caps and model rules would split in two.

## Behaviour
- `model_map` = client model -> upstream model or deployment. Non-empty means the provider serves only those.
- Azure and Bedrock (Responses): `instructions` moves to a leading developer message, or nothing is cached.
- Health check: mapped providers send a small generation per mapped model; they never call `/models`.
- Usage is priced under the client model name, so spend caps work with `global.*` IDs and deployment names.
- Azure and Bedrock requests never carry `service_tier` or `speed`.
- Rejected encrypted reasoning (Responses) or thinking signatures (Messages): strip and retry once.
- Bedrock Claude: drop beta flags it rejects, drop `cache_control.scope`, skip the provider for `count_tokens`.
- A 401 that is an IAM deny means "not permitted", not "bad key".
- Egress relay: besides its allowlist, it accepts a per-host HMAC grant from the backend, for public IPs only.
- Migration: `provider_type` and `model_map_json` columns; existing rows are classified by host.

## Non-goals
IAM access-key (SigV4) auth, Entra ID auth, live Claude calls on Azure (would be billed to a card).

## Checklist
- [x] codex-proxy backend
- [x] codex-proxy frontend
- [x] claude-code-proxy port
- [x] end-to-end with real codex and claude CLIs
- [ ] push and blue-green deploy, relay restart in a quiet window (ETA 15 min)
