# P08 — Lifecycle, CLI and distribution

Goal: `skyloft start` on a clean host, `skyloft module install <name>` for anything else,
and a deployment that is reproducible from `skyloft.lock`.

### P08-01 ✅ Lockfile read, write and drift detection (deps: P02-02)
- **Do**: record id, version, artifact hash, SDK range, contracts, source.
- **Verify**: a modified lockfile is detected before install.
- **Notes**: The lockfile is committed; it is the source of truth. `core/lockfile.py`: checksum refuses
  hand edits; drift = missing/unlocked/version/modified; `skyloft lock [--check]`; boot warns.

### P08-02 ✅ Signed artifacts, trust levels, registry client (deps: P08-01)
- **Do**: sha256 + Ed25519, `official`/`community`/`--trust`, registry fetch with cache.
- **Verify**: a tampered artifact is rejected before any file lands in `modules/`.
- **Notes**: One official registry, community discovery via a GitHub topic. `core/artifacts.py`; tar.gz
  (stdlib) instead of zst; official key list empty until the first release (P10).

### P08-03 ✅ Install transaction (deps: P08-02, P04-03)
- **Do**: verify → unpack to temp → validate → venv → migrate → atomic move → register.
- **Verify**: a failure at each step leaves no partial module and no lockfile entry.
- **Notes**: One venv and one DB per module. `core/install.py` + `skyloft module install`; undo stack per
  step; `entry.dependencies` → `modules/<id>/.venv` (appended to `sys.path`).

### P08-04 ✅ Uninstall transaction and dependent refusal (deps: P08-03)
- **Do**: refuse if another module requires a provided contract; keep state; `--purge`.
- **Verify**: uninstall `devices` while a consumer exists prints the exact command to run.
- **Notes**: Code and state live in different roots by construction. `uninstall()` in `core/install.py`;
  refusal prints the full command chain; `--purge` drops state, settings rows and secrets.

### P08-05 ✅ Update and rollback (deps: P08-04)
- **Do**: range check, migration, rollback on failure, lockfile update, restart policy;
  the same path is reachable from the shell (admin only, health gate, no browser shell).
- **Verify**: update then rollback restores the previous version and state.
- **Notes**: In-process restart is automatic; containers restart hot. `Installer.update/rollback`, CLI and
  `POST /api/system/modules/{id}/update|rollback` (admin); `core/restart.py` self-restarts when supervised.

### P08-06 ✅ `init`, `start`, `doctor` (deps: P08-05, P07-06, P04-04)
- **Do**: idempotent make, `--dry-run`, generated Compose, health gate, doctor checks,
  exercised on the VM from a pristine snapshot.
- **Verify**: snapshot → `start` → healthy UI in under 10 minutes; doctor exit code meaningful.
- **Notes**: `sudo` only for missing Docker, with a plan shown first. Never on the laptop.
  Proved on a Debian 13 VM on 2026-12-29: healthy in 6 s once the image is there.

### P08-07 ✅ Container runtime (deps: P02-02, P04-03)
- **Do**: merge compose fragment, health gate, logs, stop/start, no host port collision.
- **Verify**: `container-fake` fixture starts, serves, stops, restarts.
- **Notes**: Proved on the VM (P08-11): non-root, read-only, no host port. Docker in a Linux
  VM needs no nested virtualization.

### P08-08 ✅ Backup CLI (deps: P04-04)
- **Do**: `backup now/list/verify`, `restore <snapshot>`.
- **Verify**: `verify` restores the latest snapshot and compares hashes.
- **Notes**: Restore is a product feature, not a runbook. `backup now [--keep] [--include-key]`, `list`,
  `verify [id]` (restore drill); `restore` refuses while the core answers on its port.

### P08-09 ✅ CLI completeness (deps: P08-05, P10-01)
- **Do**: `module info/audit`, `--json` on every read command, shell completion,
  documented exit codes, doctor checks that need no Docker (ports, permissions, clock,
  disk, backup age, failed modules with the fixing command), `--reload` dev only.
- **Verify**: each command has a test; exit codes table tested against the code.
- **Notes**: Done: `module info/audit`, `--json`, completion, `ExitCode` + docs/guides/cli.md,
  doctor host checks. Docker checks stay in P08-06.

### P08-10 ✅ Instance update from the shell (deps: P08-06)
- **Do**: admin-only update of the core from the browser: same transaction as the CLI,
  health gate and rollback, no shell access on the host.
- **Verify**: on the VM, update then forced rollback from the UI.
- **Notes**: Gate H. Request file + host path unit, `skyloft update`, system page. Proved on the
  VM; it now checks Docker before changing anything.

### P08-11 ✅ Deployment proof against a real Docker, in one command (deps: P08-05, P08-09)
- **Do**: one script for a disposable machine (the VM, or CI on demand): `init`, `start`,
  `doctor`, `container-fake` through the core, stop/start, update then forced rollback.
- **Verify**: it ends on `ok` in the VM; it refuses to run next to another deployment.
- **Notes**: Its run closes P08-06, P08-07 and P08-10. `scripts/prove_deployment.py` ends on
  `ok` on a Debian 13 VM (Docker 26.1, Compose 2.26) in 2 min 20 s.

### P08-12 ✅ Say when the deployment is out of date (deps: P08-05, P06-04)
- **Do**: compare `compose.yml` and `Caddyfile` with what this core would generate; show the
  difference and the command on the system page and in `doctor`.
- **Verify**: installing a container module without `start` is reported, then cleared by it.
- **Notes**: From the v1 delta. `deployment_state` in `deploy.py`; `start` now also recreates the
  core when the installed modules change.

### P08-13 ✅ `start`, `stop`, `status` (deps: P08-05)
- **Do**: `skyloft start` replaces `skyloft make`; `stop` keeps containers and data; `status`
  says what runs and what `start` would apply.
- **Verify**: exit code 0 only when the instance runs; `make` no longer exists.
- **Notes**: Asked by the owner: words a user expects. Nothing was released with `make`.

### P08-14 ✅ Install in one command (deps: P08-13, P07-09)
- **Do**: `install.sh` (Docker, uv, the command, the image, `init`, `start`); `skyloft init`
  asks who reaches the instance; `skyloft restart`, `logs`, `module list`; a Settings link.
- **Verify**: on a pristine Debian VM without Docker, one command ends on a healthy core.
- **Notes**: Asked by the owner. `skyloft modules` became `skyloft module list`.

### P08-15 ✅ Uninstall the instance (deps: P08-14)
- **Do**: `skyloft uninstall`: `compose down`, generated files, the update service.
  `--purge` also deletes data and settings, after typing the instance name.
- **Verify**: on the VM, uninstall then `start` finds the data again; `--purge` leaves only
  the backups.
