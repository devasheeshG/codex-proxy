# Dashboard and widget parity

- [x] Share dashboard quota calculations with widgets, including weekly-exhausted capacity
- [x] Make older installed account-based scripts receive pool metrics
- [x] Right-align update age; shorten Limit resets label; remove dashboard prose
- [x] Validate dashboard/widget parity, scripts, and builds
- [ ] Commit, deploy both proxies, compare live values, show UI (ETA 8 minutes)

Validation: 19 widget/dashboard quota tests and 14 template execution checks pass per proxy. Dashboard and widget now share the same helper, account eligibility, weekly-exhaustion handling and reset selection. Older summary.account consumers receive the pooled values too.
