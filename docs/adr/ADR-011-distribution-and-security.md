# ADR-011 — Distribution, installation and trust

- **Status**: Accepted (2026-12-12)
- **Date**: 2026-12-12
- **Depends on**: [ADR-009](ADR-009-core-modules-and-sdk.md)

## Context

The core must be deployable on a clean host by one command, and modules must be
installable by someone who has never seen the code. Installing a module means running
third-party code with access to SSH keys and the host network, so distribution and trust
cannot be designed separately.

Failure modes this ADR must avoid:

- installing from a git subdirectory (slow, needs git on the server, unreproducible);
- a home-grown dependency resolver (a second packaging ecosystem to maintain);
- a shared virtualenv that turns one module's pin into everyone's outage;
- "install the dependencies of this module for me" with no verification.

## Decision

### 1. Three distribution layers

| Layer | Mechanism | Artifact |
|---|---|---|
| Binary | `skyloft` Python CLI, installed with `uv tool install` (or a single-file zipapp) | one executable |
| Module | signed release tarball per version | `machines-0.1.0.tar.zst`, `*.sha256`, `*.sig` |
| Discovery | `skyloft-registry` repository | `registry.json` |

Discovery also accepts external sources: `skyloft module install gh:owner/repo@v1.2.0`.
The GitHub topic `skyloft-module` is used to *find* modules, never to install them.

### 2. Install is a transaction over artifacts, never a clone

```
resolve → verify → download to staging → verify checksum + signature
→ validate manifest (api, sdk, provides/requires)
→ install missing providers (recursive)
→ create module venv, install pinned deps
→ run module migrations (its own DB)
→ generate compose fragment / systemd unit
→ healthcheck → commit lockfile
```

Every step is idempotent, and failure rolls back to the previous lockfile. `--dry-run`
prints the plan.

### 3. `skyloft.lock` is the single source of truth for installed state

```toml
[modules.devices]
version = "0.1.0"
source  = "registry:skyloft-modules/devices"
sha256  = "…"
provides = ["devices.inventory"]
```

No `enabled` field exists (see ADR-009). The lock records version, provenance and
integrity. `skyloft doctor` reconciles the lock against `modules/`.

### 4. Isolation: one venv and one database per module

- `modules/<id>/.venv` — the module's own dependencies. Disk is cheap; version conflicts
  are not.
- `SKYLOFT_STATE/modules/<id>/db.sqlite` — its own database. No shared schema, no Alembic
  conflicts with the core, and `--purge` is a single directory removal.

Backup covers `SKYLOFT_STATE` entirely, so module data is backed up without the core
knowing the module's schema.

### 5. Trust model

| Origin | Signature | Runtime | Permissions |
|---|---|---|---|
| `official` | Ed25519, published by the project | in-process allowed | enforced by review |
| `community` | optional but recommended | container by default | declared, shown, not enforced |
| `--trust` / dev mode | skipped | in-process allowed | fully trusted |

- The manifest declares `permissions` (`secrets`, `net`, `fs`, `exec`, `root`).
- `skyloft module info` and `audit` show them before and after install.
- Secrets are **never** files readable by a module. A module calls
  `secret("ssh:gpu-host")`, and the core returns only values inside the declared scope.
  This is the difference between a plugin system and a key giveaway.
- Community modules run in a container with no host mounts except their state dir and no
  host ports unless declared.

Honesty note: for in-process modules, permissions are **advisory**. CPython cannot sandbox
an imported module. The real boundary is the container, which is why community modules
default to it.

### 6. HTTP and UI namespacing

- Backend: `/api/m/<id>/…`, single auth middleware, single Caddy in front.
- Frontend: `/m/<id>`, module bundle loaded through an import map with pinned
  `react`, `react-dom` and `@skyloft/sdk`.
- No module may register a top-level route, own a socket, or serve its own HTML shell.

### 7. Uninstall is a transaction

```
1. reverse dependencies?           → REFUSE, name the modules to remove first
2. stop (shutdown hook / compose stop), flush
3. unmount routes and tab, regenerate deployment, remove unit
4. delete modules/<id>/ (code + venv)
5. keep SKYLOFT_STATE/modules/<id>/ and scoped secrets ( --purge removes both )
6. commit lockfile, print what was kept and its size
7. restart the core only if the module was in-process
```

`--force` is limited to orphans; it never silently breaks a consumer.

### 8. The product does not require Ansible, Tailscale or a domain

`skyloft start` performs a preflight, asks for sudo only to install missing system
packages (Docker), generates Compose, builds the UI, starts, and healthchecks. Remote
access is the operator's choice: Tailscale, WireGuard, a Cloudflare tunnel, or a plain
reverse proxy with a DNS-01 certificate.

## Consequences

- The lockfile makes deployments reproducible and rollback trivial.
- Disk usage grows with the number of modules (one venv each). Accepted.
- Signature verification is mandatory for `official`; the project must manage a signing
  key and document its rotation.
- A module cannot be "paused": uninstall/reinstall is the mechanism, so uninstall defaults
  must be non-destructive.
- Restart-free operations are limited to container modules.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| `git clone --filter` / sparse checkout per module | Needs git on the server, non-reproducible, no integrity, no version pinning. |
| PyPI / npm as the distribution channel | Implies a resolver, name squatting, and dependency drift; modules are not libraries. |
| Shared virtualenv | One bad pin breaks the host. |
| Custom dependency solver | A second packaging system to maintain, with worse error messages. |
| Enable/disable flags in the lockfile | A second lifecycle guaranteed to desync from reality. |
| Unsigned installs enabled by default | Installing a random module equals handing over every SSH key. |

## Resolved

- **Signing**: plain Ed25519 for 1.0; `sigstore`/`cosign` keyless is a possible option
  later, not a dependency.
- **`skyloft.lock` is committed** by users: a deployment is reproducible from a repo.

## Deferred

- Offline install from a local directory, for air-gapped hosts.
