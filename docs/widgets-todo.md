# Widgets rollout

- [x] Widgets API and restricted credentials
- [x] Widgets page, Scriptable script, iPhone and Mac instructions
- [x] Remove Telegram commands and screenshot panels
- [x] Validate backend tests, TypeScript, lint, and generated script
- [x] Blue-green deployment and health verification

Validation: 18 backend tests pass in each proxy; generated scripts exercised with normal, empty, unauthorized and unknown usage responses. Physical device rendering and Mac Continuity require user device verification.

Production verification: Widgets page, token issuance, live snapshot, unauthorized access rejection, and widget credential isolation passed. Independent one-second rollout probes recorded zero failures.
