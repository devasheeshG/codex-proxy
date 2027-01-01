# Per-request input limit

Each preset and user policy has `max_input_tokens` (**Max input tokens per request** in the dashboard). Empty or `0` means no limit. It follows preset inheritance like other policy fields, and the user card shows a badge only when a user overrides it.

## Enforcement

The proxy does not count tokens itself. It forwards the request unchanged and reads the input tokens the provider reports, cached tokens included. If that number is over the limit, the request is failed. The provider has already run it, so it is still recorded as usage, and the Events page shows `request.rejected`.

Codex upstreams report usage only when a response ends:

- Non-streaming requests get HTTP 400 with code `context_length_exceeded` and no output.
- Streaming requests have already received the output. The final event is replaced with a `context_length_exceeded` failure. Tool calls in that output may already have run on the client.

Compaction requests (`/responses/compact`, or `request_kind: compaction` in the Codex turn metadata) are never failed. Codex CLI retries an over-long compaction after dropping one history item, so failing them would bill a long series of retries. The label comes from the client, so a user could set it to avoid the limit.

## Codex model catalog

`/models` advertises the limit (at most 1,000,000) as the context window, with automatic compaction at 90%.
