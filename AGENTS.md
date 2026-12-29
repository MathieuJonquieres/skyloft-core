# Agent instructions — Skyloft

Read this first. It is the contract for any session working in this repository.

## What this is

The distributable line: a **core** plus installable **modules**. The private v1 instance
lives in a separate private checkout and **must never be modified** from here.

## Environment: the VM is the server

The core runs on a dedicated Linux VM (`skyloft-dev`), **not** on the machine that holds this
checkout and **not** on the private server. See
[environments.md](docs/planning/environments.md).

| Where | What is allowed |
|---|---|
| Host (this checkout) | editing, `pytest`, `ruff`, `git`, `ssh` to the VM, the browser |
| VM `skyloft-dev` | the only place the core actually runs: venv, SQLite, state, Docker |
| Private instance | untouched, unreachable from the VM |

Rules:

- The host repository is the source of truth. The VM receives code with `git push vm main`,
  never through a shared folder — SQLite in WAL mode over a network filesystem risks
  corruption, and a share loses the executable bit and `inotify`.
- Never mount the host checkout into the VM as a working directory.
- On the host, `scripts/dev_instance.py` is a throwaway smoke loop only; its state is never
  authoritative. Do not "just start the server on the host" and call it the server.
- Inside the VM everything is allowed: `apt`, `uv`, `systemctl`, Docker.
- Outside the VM these stay forbidden: any `tailscale` command, any route to the private
  instance or its machines, any bridged network adapter, `skyloft start`/`init`/`doctor`
  against a machine the user did not offer, any credential copied from the private instance.
- No real hostname, IP, tailnet name or inventory in the repo.
- If a task seems to need more than this: stop and ask.

## Deploying a change

```sh
uv run pytest && uv run ruff check .
git commit -am "exec(Pxx-yy): ..."
git push vm main                 # then `uv sync` and a restart in the VM: environments.md
```

One time only: provision the VM (`scripts/vm/bootstrap.sh` inside it), then
`git remote add vm skyloft-dev:/srv/skyloft.git`.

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

1. Read `docs/plan/STATUS.md` only. It is authoritative; this file never restates it.
2. Take the first actionable step, `grep -n "### Pxx-yy" docs/plan/`, read that section
   only (about 10 lines).
3. Read a dependency only if it is not ✅.
4. Do not re-read the roadmap, ADRs or whole part files unless the step cites them.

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
uv run skyloft module list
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
| Environments: host vs VM, deploy loop | `docs/planning/environments.md` |
| Provisioning and deploy scripts | `scripts/vm/` |

## Style

Actionable errors: `path: field: message` plus a `hint:` line. Never a bare traceback.
Tests prove behavior; a feature without a test is not done.
