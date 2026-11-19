# Widget refresh and authentication counts

- [x] Count authenticated accounts only when enabled, not reauth-required, and OAuth expiry is in the future
- [x] Request one-minute iPhone and Windows refresh intervals
- [x] Test expired-account count and platform templates
- [x] Commit and deploy both proxies

OS widget schedulers may delay one-minute requests.

Deployment completed. Eight widget API tests and fourteen script checks passed per proxy, with lint and production builds passing. Live template intervals verified. Independent probes saw network/DNS timeouts during rollout; final services healthy.
