# Per-request input limit

Each preset and user policy has `max_input_tokens` (**Max input tokens per request** in the dashboard). Empty or `0` means no limit. It follows preset inheritance like other policy fields.

## Enforcement

The proxy estimates the input tokens of every `/responses`, `/responses/compact` and `/chat/completions` request before choosing an account or API fallback, and refuses larger ones with HTTP 400:

Code `context_length_exceeded`, which Codex CLI treats as a full context window and compacts.

The estimate is a local `o200k_base` tokenizer count plus an allowance for images and PDFs. Replayed reasoning blobs are left out. Measured against billed usage it is usually within 5%, so leave that much headroom when a limit matters.

While a limit is set, `previous_response_id`, `conversation` and `prompt` are refused: they add server-side context that cannot be measured.

## Codex model catalog

`/models` advertises the limit (at most 1,000,000) as the context window, with automatic compaction at 90%, so Codex CLI compacts before it reaches the limit.

## Migration

The former **Allow 1M context window** checkbox became 1,000,000 where it was on and 272,000 where it was off. That checkbox only changed the catalog and was never enforced.

A rejected request appears on the Events page as `request.rejected` with the estimate and the limit.
