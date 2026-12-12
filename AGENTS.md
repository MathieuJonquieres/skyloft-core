# Agent instructions — Skyloft

Read this first. It is the contract for any session working in this repository.

## What this is

The distributable line: a **core** plus installable **modules**. The private v1 instance
lives at `C:\<user>\workspace\Skyloft` and **must never be modified** from here.

## No deployment, no devices

Until the user explicitly asks to deploy, this repository is **local code and documents
only**.

- Never run `skyloft make`, `skyloft init` or `doctor` against a real host; never start
  Docker, Compose, systemd units or any service.
- Never run a `tailscale` command (`up`, `down`, `serve`, `funnel`, `set`, ACL changes).
  The tailnet, its ACLs, DNS names and certificates are out of bounds.
- Never SSH, run Ansible, send WoL, probe or port-scan a real machine. No LAN or tailnet
  traffic from this work.
- Tests use localhost and fixtures only; no request reaches the user's devices.
- Never write a real hostname, IP, tailnet name or machine inventory into the repo.
- Work happens in this folder and throwaway temp directories.
- If a task seems to require any of the above: stop and ask. Do not "try it quickly".

## Running locally

```sh
uv run python scripts/dev_instance.py     # http://127.0.0.1:8765, state in .dev/
```

The script is the only supported way to run an instance during development: loopback only,
state inside the checkout, no Docker, no tailnet. Never bind `0.0.0.0`, never point
`SKYLOFT_HOME` outside the repository, never reuse the private instance's secrets or
backups. See [dev-sandbox.md](docs/planning/dev-sandbox.md).

## Non-negotiables

1. **Core first.** No feature module before core 1.0 (P10-05). See
   [ADR-015](docs/adr/ADR-015-core-first-and-sdk-freeze.md). `hello` and test fixtures are
   not feature modules.
2. **Never edit v1.** All work stays in this repository.
3. **English** for every file, path and commit message.
4. **No personal data** in the repo: no real IPs, tailnet name, inventory, secrets, paths
   from the private instance.
5. **No enable/disable.** Presence = installed. Uninstall instead; state is kept unless
   `--purge`.
6. **Modules never import other modules.** They use contracts only.
7. **A module failure never takes the core down.** Mark it `failed`, keep serving.

## Resume protocol (do this, then stop reading)

1. Read `docs/plan/STATUS.md` only.
2. Take the first actionable step, `grep -n "### Pxx-yy" docs/plan/`, read that section
   only (about 10 lines).
3. Read a dependency only if it is not ✅.
4. Do not re-read the roadmap, ADRs or whole part files unless the step cites them.

Current state: P01 and P02 ✅. Next is `P03-01` (serve the web shell from the core).
The gate for 1.0 is `docs/planning/core-completeness.md`.

## After any change

- Update the status in the step heading (`⬜` → `🔄` → `✅`), notes ≤ 2 lines.
- Long details go to `docs/plan/JOURNAL.md` under `## Pxx-yy`.
- Run `uv run python scripts/plan_status.py` (or `--check`).
- Run `uv run pytest` and `uv run ruff check .`.
- Commit as `exec(Pxx-yy): …`, or `docs: …` / `feat(core): …` when no step applies.

## Commands

```sh
uv sync --extra dev
uv run skyloft serve        # http://127.0.0.1:8000/api/docs
uv run skyloft modules
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run python scripts/plan_status.py --check
```

## Map

| Need | File |
|---|---|
| Current work and dependencies | `docs/plan/STATUS.md` |
| What "core complete" means | `docs/planning/core-completeness.md` |
| Why the architecture is this way | `docs/adr/ADR-009` … `ADR-015` |
| Module manifest and lifecycle | `docs/planning/module-format.md` |
| Feature → module mapping | `docs/planning/feature-inventory.md` |
| Drive specification | `docs/planning/drive.md` |
| Running without touching the private setup | `docs/planning/dev-sandbox.md` |

## Style

Actionable errors: `path: field: message` plus a `hint:` line. Never a bare traceback.
Tests prove behavior; a feature without a test is not done.
