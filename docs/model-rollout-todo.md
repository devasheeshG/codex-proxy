# Current model rollout

- [x] Check official provider model IDs, access requirements, and prices.
- [x] Update model catalogs, dashboard options, environment examples, and API-equivalent pricing.
- [x] Verify routing, model permissions, defaults, failover, and accounting.
- [x] Commit and push the tested changes.
- [x] Deploy with blue-green promotion and independent availability probes.
- [x] Verify live model options and deployed health.

Validation: full backend suite 325 passed. Frontend lint and production build passed; changed Python files pass Ruff checks and formatting. All three new model IDs completed minimal live inference requests against the subscription gateway.

Deployment: source commit `5162775` pushed to `origin/main`, then promoted blue with `scripts/blue-green.sh`. Public API health and frontend both returned 200 from blue; authenticated model options include all three new IDs; anonymous access remains 401. The independent probe recorded 327 requests with 6 failures (short DNS/connect/request timeouts); the final checks were healthy. The deployment script reported 313 probes with 10 failures, ending at 200. One shared Traefik instance remains running.
