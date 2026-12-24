# P06 — Settings and audit

Goal: a module declares its settings and the core renders the form; every sensitive action
is attributable.

### P06-01 ✅ Settings registry and schemas (deps: P04-01)
- **Do**: instance defaults, module settings, JSON schema validation, secret references.
- **Verify**: changing a setting persists and survives restart; invalid value refused.
- **Notes**: Instance-scoped values must be valid with no user (ADR-012). Done in
  `skyloft/core/settings.py`; `ctx.settings`, `GET/PUT /api/system/settings/{scope}`.

### P06-02 ✅ Form metadata for the four field types (deps: P06-01)
- **Do**: string, number, boolean, enum — label, help, default, required.
- **Verify**: `hello` generates a form with no front-end code.
- **Notes**: No generic form engine beyond these four. Shell renders `#/settings` from
  `describe()`; asset names = content hash (`scripts/hash_assets.py`, checked by a test).

### P06-03 ✅ Audit log with query and export (deps: P04-01, P02-03)
- **Do**: principal, module, action, target, outcome, timestamp; JSON export.
- **Verify**: a mutating route and a secret read both produce a row.
- **Notes**: Values are never logged, only names and metadata. Done in `skyloft/core/audit.py`;
  `GET /api/system/audit` (filters) and `/audit/export` (JSON).

### P06-04 ✅ Structured logs and request ids (deps: P06-03)
- **Do**: request id in response, logs and audit; module id and duration on every line.
- **Verify**: one request produces one correlatable id across the three.
- **Notes**: The UI shows the id in the error toast (P07-05 envelope). Done in
  `skyloft/core/logs.py`; `SKYLOFT_LOG_FORMAT=json` for collectors.

### P06-05 ✅ Principal in handlers, per-user secrets, secret expiry (deps: P06-04, P04-02)
- **Do**: `ctx.principal` during a request; user-scoped secrets with instance fallback in
  `trusted` mode; `authz.require` from jobs and sockets; expiry in doctor; rotation guide.
- **Verify**: tests for each, including a job checking a permission.
- **Notes**: Gate C and D. `test_principal_secrets.py`, [secrets guide](../guides/secrets.md);
  a job remembers its principal; `skyloft secret rotate-key`.
