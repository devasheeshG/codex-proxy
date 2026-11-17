# Widgets improvements

- [x] Research independent platform support and show layout comparison
- [x] Wide format only, with usage bars and one-line available/authenticated/total counts
- [x] Compact, formatted scripts without embedded account IDs
- [x] Copy script buttons and independent iPhone/Mac/Windows/Android instructions
- [x] Validate API and generated scripts, lint, and production builds
- [ ] Commit, deploy both proxies, and verify live routes (ETA 15 minutes)

Mac uses native ScriptWidget rather than iPhone Continuity. Windows uses a Rainmeter desktop skin, not the Windows Widgets board. Android ScriptWidget currently requires Android 15+ and the official APK. Physical-device rendering requires device verification.

Validation: 20 backend tests pass; 12 generated-template execution checks pass; frontend lint and production builds pass. Generated code formatting checked with Prettier.
