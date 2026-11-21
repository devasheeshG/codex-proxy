# Current model rollout

- [x] Check official provider model IDs, access requirements, and prices.
- [x] Update model catalogs, dashboard options, environment examples, and API-equivalent pricing.
- [x] Verify routing, model permissions, defaults, failover, and accounting.
- [ ] Commit and push the tested changes (ETA 10 minutes).
- [ ] Deploy with blue-green promotion and independent availability probes (ETA 10 minutes).
- [ ] Verify live model options and deployed health (ETA 10 minutes).

Validation: full backend suite 325 passed. Frontend lint and production build passed; changed Python files pass Ruff checks and formatting. All three new model IDs completed minimal live inference requests against the subscription gateway.
