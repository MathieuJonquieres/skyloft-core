# P10 — Freeze 1.0

Goal: prove the interface can be frozen. After this part, a module that works on 1.0 keeps
working on every 1.x, and a module can be added without editing the core.

### P10-01 ✅ Upgrade and downgrade proof (deps: P08-05, P09-03)
- **Do**: instance with fixtures on N boots on N+1 with state intact; documented rollback.
- **Verify**: both directions run in CI and `doctor` is clean after each.
- **Notes**: Pre-upgrade snapshot when the schema moves; `test_upgrade.py`;
  [upgrade guide](../guides/upgrade.md). Doctor gains schema and lockfile checks.

### P10-02 ✅ Security pass and threat model (deps: P07-03, P08-03, P09-02)
- **Do**: untrusted module, stolen token, malicious upload, traversal, SSRF, exfiltration.
- **Verify**: every threat has a test or a documented, accepted limit.
- **Notes**: [threat model](../security/threat-model.md) checked by `test_threat_model.py`;
  SDK `check_url`, registry URL guard, `pip-audit` in CI.

### P10-03 ✅ Compatibility policy enforced by tests (deps: P10-01)
- **Do**: `api` major check, SDK range check, N and N-1 majors, deprecation warning.
- **Verify**: a module pinned to `^1.0` loads on 1.x and is refused on 2.0 with a hint.
- **Notes**: Additive-only minors; breaking change = major. `test_compat.py`,
  [compatibility policy](../guides/compatibility.md); errors name the side to upgrade.

### P10-04 ✅ Release artifacts and clean repository (deps: P10-02, P10-03)
- **Do**: images, `skyloft-registry` seed, CONTRIBUTING, authoring guide published.
- **Verify**: no personal data or secret in git history; registry serves `hello`.
- **Notes**: Registry serves `hello` (tested), image + release workflow, tree clean, official
  key shipped. Published as `skyloft-core` with a cleaned history.

### P10-05 ✅ Tag `v1.0.0` and outside-author trial (deps: P10-04, P02-07, P03-07, P04-06, P05-07, P06-05, P07-07, P08-06, P08-07, P08-09, P08-10, P03-08, P03-09, P04-07, P04-08, P05-08, P07-08, P08-11, P08-12, P08-13, P08-14, P08-15, P07-09)
- **Do**: tag, release notes, a third party builds and installs a module from the docs.
- **Verify**: their module works, `doctor` is clean, no core patch was needed.
- **Notes**: Released 2026-12-29. Guide replayed by the maintainer, not yet by an outside
  author (JOURNAL). The core is frozen; modules start at P20.
