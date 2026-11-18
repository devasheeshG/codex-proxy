# Reauthentication permission

- [x] Add accounts:reauth and account-specific login start
- [x] Gate account UI controls and expose team permission
- [x] Preserve disabled account state during reauthentication
- [x] Test successful reconnect and forbidden mutations
- [x] Commit, blue-green deploy, and verify both proxies

Grant accounts:read plus accounts:reauth for dashboard access with reconnect only. accounts:write alone no longer authorizes reauthentication; owners retain wildcard access.

Validation: 93 backend tests passed (team permissions and existing API suite); frontend TypeScript, lint and production build passed. No account or team permission grants are changed automatically.

Production verification: both live permission catalogs include accounts:reauth; scoped reauth start/complete routes, anonymous rejection, mutation mappings and dashboard bundles passed. Availability probes recorded zero failures.
