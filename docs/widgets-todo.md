# Widgets improvements

- [x] Research independent platform support and show layout comparison
- [x] Wide format only, with usage bars and one-line available/authenticated/total counts
- [x] Compact, formatted scripts without embedded account IDs
- [x] Copy script buttons and independent iPhone/Mac/Windows/Android instructions
- [x] Validate API and generated scripts, lint, and production builds
- [x] Commit, deploy both proxies, and verify live routes

Mac uses native ScriptWidget rather than iPhone Continuity. Windows uses a Rainmeter desktop skin, not the Windows Widgets board. Android ScriptWidget currently requires Android 15+ and the official APK. Physical-device rendering requires device verification.

Validation: 20 backend tests pass; 12 generated-template execution checks pass; frontend lint and production builds pass. Generated code formatting checked with Prettier.

Both blue-green rollouts completed. Live summary/counts, Rainmeter response format, template delivery and authentication checks passed; independent probes recorded zero failures. Further UI changes are awaiting discussion of pool averages versus remaining capacity.
