# Plan journal

Long details live here, never in the step headings. One section per step, same id.

## P01-10

- Created the numbered tracker (`docs/plan/`), the generator
  (`scripts/plan_status.py`) and the consistency test.
- Encoded the user directive "finish the core before the modules" in ADR-015 and in the
  part order: P01–P10 are the core, P20 is the module track.
- Statuses are read from headings, so the overview is generated and cannot drift.

## P02-01 … P02-06

- Delivered as M1a: 36 tests, ruff clean, `skyloft serve` / `skyloft modules`.
- Error style is part of the spec: `path: field: message` plus a `hint:` line.
- `hello` ships as an SDK smoke test; it is not counted as a feature module.

## P01-13

- The user's rule: any change to a running server can break the machine hosting it, so the
  public instance gets its own VM. The host keeps code, tests and the browser.
- `docs/planning/dev-sandbox.md` was replaced by `docs/planning/environments.md`: the VM is
  no longer a "level 2 you may use later", it is the server. The loopback runner survives
  as a throwaway smoke loop only.
- Transport is git, not a shared folder: VMware shares lose the executable bit, kill
  `inotify`, and SQLite WAL on a network filesystem risks corruption. `/srv/skyloft.git`
  is bare, a `post-receive` hook checks out into `/srv/skyloft`, so `git push vm main`
  deploys.
- Open risk recorded for P08-07: with VBS/Hyper-V active, VMware runs on the Windows
  Hypervisor Platform and nested virtualization (Docker in the VM) may be unavailable.
  Fallbacks documented; do not discover this mid-milestone.
- The sudoers rule grants only `systemctl {restart,stop,start,status} skyloft.service`, so
  the deploy works over a non-interactive SSH without a password.
- `tests/test_links.py` added after the rename: a broken relative link sends a memoryless
  session to an empty page.
- The guest is **Debian 13**, not Ubuntu. Two Debian traps handled: the installer only adds
  the user to `sudo` (and installs it) when the root password is left empty, so the
  bootstrap installs `sudo` and fixes the group; and Debian never copies an SSH key, so
  `ssh-copy-id` is an explicit setup step. Debian 13 ships Python 3.13, the project floor.

## P01-14

- Exception granted by the user: the model endpoint only. The VM calls the inference API on
  `192.0.2.1`, tests skip when it is absent, nothing else on the host opens.

## P03-01

- The shell ships as package data under `skyloft/web`; `mount_shell` registers `/`,
  `/assets/{path}` and a history fallback last, so it never shadows an API route.
- `GET /` is public and carries no CORS header. `index.html` is `no-cache`; an asset with a
  content hash in its name is `immutable`, anything else revalidates.
- Unknown `/api/*` paths and missing assets stay JSON 404 instead of returning the shell;
  asset paths are resolved and must stay inside `assets/`.
