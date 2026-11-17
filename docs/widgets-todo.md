# Dashboard and widget parity

- [x] Share dashboard quota calculations with widgets, including weekly-exhausted capacity
- [x] Make older installed account-based scripts receive pool metrics
- [x] Right-align update age; shorten Limit resets label; remove dashboard prose
- [x] Validate dashboard/widget parity, scripts, and builds
- [x] Commit, deploy both proxies, compare live values, show UI

Validation: 19 widget/dashboard quota tests and 14 template execution checks pass per proxy. Dashboard and widget now share the same helper, account eligibility, weekly-exhaustion handling and reset selection. Older summary.account consumers receive the pooled values too.

Live parity verified after rollout: Codex five-hour 64.75%, weekly 57.08%; Claude empty pool 0% for both. Both legacy account and top-level widget percentages match the dashboard. Countdown instants match (JSON timezone representations differ). Codex had one 802ms timeout at the 800ms probe threshold; subsequent checks healthy. Claude had zero probe failures.
