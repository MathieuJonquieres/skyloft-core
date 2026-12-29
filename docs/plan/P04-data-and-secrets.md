# P04 — Data and secrets

Goal: one core database, one database per module, and a secret store that a module cannot
escape. This is the part that makes modules able to persist anything safely.

### P04-01 ✅ Core database and migration runner (deps: P02-06)
- **Do**: SQLite with WAL, foreign keys, busy timeout, ordered migrations recorded by version.
- **Verify**: `uv run pytest tests/test_db.py` — apply twice, one row per version.
- **Notes**: A shipped migration is never edited; fix forward (checksum enforced). Done in
  `skyloft/core/db.py`; the core migrates `state/core.db` before loading modules.

### P04-02 ✅ Encrypted secret store, scoped by module (deps: P04-01)
- **Do**: AES-GCM, key from env or `state/secrets.key` (0600), scope bound to ciphertext;
  optional `expires_at` per secret, listed with the metadata and warned before expiry.
- **Verify**: tests for round-trip, scope isolation, tamper detection, no plaintext on disk.
- **Notes**: `ctx.secret(name)` hardcodes the module scope; `instance` is core-only. Expiry
  warns in the log only; UI/notification/`doctor` and audit come with P06-03, P08-06.

### P04-03 ✅ Per-module database and migration hook (deps: P04-01, P02-02)
- **Do**: create `state/modules/<id>/data.db` on install, run the module's migrations.
- **Verify**: install/uninstall/install keeps the file and its rows.
- **Notes**: A module never opens the core database. Migrated at load until the install
  transaction (P08-03) takes over; a failing migration marks only the module `failed`.

### P04-04 ✅ Backup engine: snapshot, restore, verify (deps: P04-01, P04-03)
- **Do**: consistent copy of core DB, module DBs and state dirs, manifest of schema versions;
  last successful restore test recorded, a reminder when it is older than a set period.
- **Verify**: restore into scratch and compare hashes; refuse a future schema.
- **Notes**: The engine is core; destinations arrive in P20-06 (`backup.target`). Key excluded
  by default; CLI in P08-08. Done in `skyloft/core/backup.py`.

### P04-05 ✅ Quota accounting and garbage collection (deps: P04-01)
- **Do**: bytes per space/module, orphan blobs, expired jobs; CLI to run GC.
- **Verify**: a deleted node releases its blob only when refcount reaches zero.
- **Notes**: Hooks only; the drive consumes them in P20-02. `ctx.storage` (quota, ref/unref,
  `on_release`), `skyloft gc [--dry-run]`.

### P04-06 ✅ Services registry in the core (deps: P04-01, P09-02)
- **Do**: `machines.toml` loader, service bindings, `services.registry` provided by the
  core: per-caller candidates, ordered probing, structured `ResolutionError` with `tried`.
- **Verify**: LAN vs tailnet caller get different endpoints; orphan binding is shown and
  never resolved; every failure names each candidate tried.
- **Notes**: Gate B and I (orphans). Spec: [machines-config](../planning/machines-config.md).
  `core/services.py`, `test_services_registry.py`; `/api/system/services`, doctor check.

### P04-07 ✅ Rebuildable data: `ctx.cache_dir` (deps: P04-04, P04-06)
- **Do**: one directory per module, outside backups, emptied by `skyloft gc --cache` and on
  uninstall; `[server] cache` puts it on another disk.
- **Verify**: a snapshot never contains it; a restore works without it.
- **Notes**: From the v1 delta. `core/cache.py`. Also: host commands now use the backup disk of
  `skyloft.toml`, and container fragments can no longer mount the host nor run as root.

### P04-08 ✅ Daily backups and settings that act (deps: P04-04, P03-08)
- **Do**: a snapshot a day with retention, failures and reminders in the inbox.
- **Verify**: `tests/test_upkeep.py`; snapshots made by hand are never pruned.
- **Notes**: Four instance settings had no effect and `init --remote` did nothing: see JOURNAL.
