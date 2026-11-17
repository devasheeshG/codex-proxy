# Widget readability and freshness

- [x] Remove explanation paragraph
- [x] Enlarge labels, values, countdowns and footer; combine limit resets available label
- [x] Explicit consumed usage labels and relative fetch age
- [x] Request five-minute iPhone refresh eligibility and add tap-to-run URL
- [x] Test scripts, consumed-value regression, lint and builds
- [x] Commit and deploy both proxies with availability probes

iOS schedules automatic refreshes. Relative age is framework-rendered and does not imply new API data was fetched. Native device rendering remains unverified.

Validation: 14 execution checks pass per proxy, including 20% consumed remaining 20% and relative age rendering. Frontend lint and production builds pass. Provider mapping inspected: Codex used_percent and Claude utilization are consumed usage, normalized directly without inversion.

Production: both blue-green deployments completed; live averages, credentials, templates and five-minute/relative-age/manual-run template behavior checked. Claude had zero availability probe failures. Codex had one 801ms timeout against the 800ms threshold; subsequent probes and final checks were healthy. Regenerate and replace installed widget scripts to adopt these changes.
