# Model catalog

This note documents the model catalog behavior in the Codex Proxy. It is intentionally small so operators and contributors can find one decision without searching the entire README.

## Operational contract

- Keep the behavior observable in structured logs and the dashboard when it affects a live request.
- Preserve UTC storage, explicit error codes, and the existing authentication and redaction rules.
- Prefer the shared implementation and serializer so the overview, events, and API views cannot drift.

## Verification

Run the focused backend test for this area, then the full Codex backend suite and frontend checks before deployment. During a rollout, verify both the health endpoint and the promoted slot.

See the corresponding source module, tests, and deployment guide in this repository for the current implementation details.

## November 21, 2026 model update

The default catalog includes `gpt-6.2-astra`, `gpt-6.2-sol`, and `gpt-6.1-terra`.
All three completed a live minimal request against the subscription gateway. The gateway catalog still omitted them, so the existing catalog-propagation exception now covers these verified IDs. Unsupported-account responses still use normal failover.

GPT-6.2 requests with omitted reasoning effort default to `medium`, because these models reject `none`. Explicit effort and per-user restrictions remain enforced; existing models keep their previous defaults. Model selectors and validation consume the shared catalog. Existing custom `ALLOWED_MODELS` settings and user restrictions remain authoritative.

New price rows use Standard short-context rates and 30-minute cache writes, consistent with the existing API-equivalent estimate. These estimates do not include long-context or service-tier premiums.

Sources: [OpenAI model catalog](https://developers.openai.com/api/docs/models/all), [Astra](https://developers.openai.com/api/docs/models/gpt-6.2-astra), [Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol), [Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra), [pricing](https://developers.openai.com/api/docs/pricing).


## November 29, 2026 GPT family sync

The Codex catalog now declares one canonical current GPT family set for GPT-6.2 Astra, GPT-6.2 Sol, GPT-6.1 Terra, GPT-6.1 Sol, GPT-6 Luna, GPT-6 Astra, and GPT-6 Sol. The same set is used when an account’s cached upstream catalog is still catching up, so model validation and account selection remain aligned.

The Claude Code Proxy has a separate Anthropic model catalog and Messages upstream. GPT IDs are not added to that catalog because they cannot be executed by its provider endpoint.

Sources: [OpenAI model selection](https://developers.openai.com/api/docs/guides/model-selection), [OpenAI changelog](https://developers.openai.com/api/docs/changelog), [OpenAI model catalog](https://developers.openai.com/api/docs/models/all).

## November 29, 2026 provider catalog audit

The official OpenAI flagship catalog was rechecked. Codex Proxy already contains the current GPT family IDs `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-luna`, `gpt-6-astra`, and `gpt-6-sol`, with pricing and catalog propagation coverage.

GPT-6.2 and related models now apply OpenAI's long-context rate when a request exceeds 272,000 input tokens. The rate applies to the full request, including cached input and output tokens. After rollout, run `python -m app.scripts.reprice_fallback_usage` to preview a correction of fallback records still carrying the old estimate. Pass `--apply` to update those values. This updates proxy estimates and budget checks.
