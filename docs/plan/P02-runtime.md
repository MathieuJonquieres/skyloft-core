# P02 — Runtime

Goal: a core that discovers, validates, imports and mounts modules without ever going down
because of one. Delivered as M1a.

### P02-01 ✅ Manifest validation with actionable errors (deps: P01-08)
- **Do**: pydantic model, strict keys, `path: field: message` + hint, caret SDK ranges.
- **Verify**: `uv run pytest tests/test_manifest.py`.
- **Notes**: TOML syntax errors name the file and line.

### P02-02 ✅ Dynamic import and route mounting (deps: P02-01)
- **Do**: per-module package (`skyloft_mod_<id>`), `/api/m/<id>`, contract load order.
- **Verify**: two modules with a `backend/` package coexist in tests.
- **Notes**: A broken module is `failed`; the core keeps serving.

### P02-03 ✅ Per-module guard and identity seam (deps: P02-02, P01-04)
- **Do**: resolve principal, `@permission`, `[access]` floors, fail closed.
- **Verify**: `uv run pytest tests/test_api.py`.
- **Notes**: Undeclared route = operator only.

### P02-04 ✅ Contract registry and `hello` reference module (deps: P02-02)
- **Do**: providers register before consumers, conflicts refused, `hello` shipped.
- **Verify**: `uv run skyloft module list` shows `ok hello`.
- **Notes**: `hello` is an SDK smoke test, not a product feature.

### P02-05 ✅ CLI `serve` and `modules` (deps: P02-02)
- **Do**: typer entry point, `--json` on `modules`.
- **Verify**: `uv run skyloft serve` and `uv run skyloft module list`.
- **Notes**: Install/uninstall arrive in P08.

### P02-06 ✅ Test suite for the runtime (deps: P02-01, P02-02, P02-03, P02-04)
- **Do**: 36 tests covering manifest, loader and permission seam.
- **Verify**: `uv run pytest` and `uv run ruff check .`.
- **Notes**: This is the baseline every later part must keep green.

### P02-07 ✅ Startup budget and reload semantics (deps: P02-06)
- **Do**: 50 in-process modules discovered and mounted under 2 s; document and test that
  an in-process change needs a restart (`restart_required`), a container one does not.
- **Verify**: a timed test with 50 generated modules; restart flag test.
- **Notes**: Gate A. `test_startup.py`; each boot now re-imports module code. The
  container half is checked again in P08-07.
