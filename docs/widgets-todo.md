# Approved compact widget rollout

- [x] Implement three-column wide layout with uppercase branding and no progress bars
- [x] Average consumed usage, earliest resets, and reset credit totals across enabled authenticated accounts
- [x] Preserve copy controls and independent platform instructions
- [x] Validate backend metrics, platform scripts, formatting, and builds
- [ ] Commit and deploy both proxies with availability monitoring (ETA 10 minutes)

Reference mockup: iPhone 16 medium size, 338 × 158 pt. Actual native device rendering still requires device verification.

Validation: 22 backend tests and 12 generated-script execution checks passed in each proxy. Frontend lint and production builds passed. Scripts retain read-only credentials, with no embedded account IDs. Physical device rendering remains a device-side check.
