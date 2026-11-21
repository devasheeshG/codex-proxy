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
