# P01 — Specifications

Goal: every decision that would force a core rewrite later is written, reviewed and
accepted. No runtime code in this part.

### P01-01 ✅ Core / module split, SDK and lifecycle (deps: —)
- **Do**: ADR-009 — contracts, no enable/disable, hybrid trust model.
- **Verify**: `docs/adr/ADR-009-core-modules-and-sdk.md` status Accepted.
- **Notes**: Presence = installed; uninstall replaces enable/disable.

### P01-02 ✅ Device data contract (deps: P01-01)
- **Do**: ADR-010 — identity, facts, endpoints, caller-aware resolution.
- **Verify**: address types and resolution rules listed in the ADR.
- **Notes**: Static IP is a first-class address; Tailscale is optional.

### P01-03 ✅ Distribution and trust (deps: P01-01)
- **Do**: ADR-011 — CLI, signed artifacts, lockfile, venv and DB per module.
- **Verify**: trust levels and uninstall transaction described.
- **Notes**: Ansible stays private infra, never in the product.

### P01-04 ✅ Identity seam and deferred accounts (deps: P01-01)
- **Do**: ADR-012 — core enforces authorization from M1, accounts module later (P11).
- **Verify**: role model, fact visibility and `trusted` mode documented.
- **Notes**: A module never decides access; it calls `authz.require`.

### P01-05 ✅ Browser-only client (deps: P01-03)
- **Do**: ADR-013 — SPA served by the core, PWA instead of an APK.
- **Verify**: exceptions and HTTPS requirements listed.
- **Notes**: No desktop sync folder; uploads stay in the browser.

### P01-06 ✅ Storage and cloud (deps: P01-03)
- **Do**: ADR-014 — local disk authoritative, drive and backup as modules.
- **Verify**: `files.storage`, `files.backend`, `backup.target` distinguished.
- **Notes**: A backup bucket is never the drive bucket.

### P01-07 ✅ Core first, interface frozen at 1.0 (deps: P01-01, P01-03)
- **Do**: ADR-015 — no feature module before core 1.0; additive-only SDK after.
- **Verify**: freeze table and compatibility policy accepted.
- **Notes**: The user directive that started this part.

### P01-08 ✅ Module format, machines, examples (deps: P01-01, P01-02)
- **Do**: `module-format.md`, `machines-config.md`, TOML examples.
- **Verify**: examples parse with `tomllib`.
- **Notes**: `module.toml` is the manifest; `README.md` is for humans.

### P01-09 ✅ Drive, accounts, feature inventory (deps: P01-06, P01-04)
- **Do**: `drive.md`, `accounts-and-permissions.md`, `feature-inventory.md`.
- **Verify**: every v1 feature has a module and a contract.
- **Notes**: Drive spec includes upload, shares, quotas, backend migration.

### P01-10 ✅ Completeness checklist and numbered tracker (deps: P01-07, P01-09)
- **Do**: `core-completeness.md` plus `docs/plan/` with numbered parts and dependencies.
- **Verify**: `uv run python scripts/plan_status.py --check` passes.
- **Notes**: This part. The checklist is the gate for P10.

### P01-11 ✅ No-deploy, no-device policy (deps: P01-07)
- **Do**: state that development deploys nothing and never touches the tailnet or a real
  machine until asked.
- **Verify**: `AGENTS.md` "Environment: the VM is the server" and the README status line
  agree.
- **Notes**: Applies to every session, including modules P20.

### P01-12 ✅ Development sandbox (deps: P01-11)
- **Do**: loopback-only runner, state inside the checkout, VM guidance, isolation checklist.
- **Verify**: `uv run pytest tests/test_dev_instance.py`; `dev_instance.py` refuses an
  outside home and a busy port.
- **Notes**: Smoke loop for the host only; superseded as "the server" by P01-13.

### P01-13 🔄 VM as the public server (deps: P01-12)
- **Do**: `docs/planning/environments.md` (topology, adapters, sizing, snapshots),
  `scripts/vm/bootstrap.sh` (bare repo, checkout, systemd unit, passwordless restart) and
  `scripts/vm/deploy.ps1` (push, `uv sync`, restart, health).
- **Verify**: on a provisioned VM, `deploy.ps1` ends on `ok` and
  `http://<vmnet1>:8000/api/health` answers; the laptop listens on neither 8000 nor 8765.
- **Notes**: `bootstrap.sh`, push and service proved on a VM of the owner's server; a run of
  `deploy.ps1` from the laptop remains.

### P01-14 ⬜ Model endpoint exception (deps: P01-13)
- **Do**: allow the VM to call the host's inference API only, on the host-only address,
  with fixtures that skip when it is absent.
- **Verify**: a test reaches the endpoint from the VM; the same test skips cleanly with the
  endpoint stopped; no other host port is reachable.
- **Notes**: The user's explicit exception; everything else on the host stays closed.
