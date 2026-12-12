# Skyloft

A self-hosted personal server hub. One web UI, deployed with one command, extended with
modules.

Skyloft is a **core** plus **modules**. The core owns identity, secrets, events, the
module loader, the CLI and the generated deployment. Everything else — chat, AI, GitHub,
devices, an IDE — is a module. Install the ones you need, uninstall the ones you don't.

```sh
# target UX (lands with M3)
skyloft init          # name, domain, machines, paths
skyloft make          # generate compose, build, start, healthcheck
skyloft module install devices
```

## Status

**M1a done** — the backend runs: manifest validation, per-module package import, contract
registry, route mounting, identity seam, `skyloft serve` / `skyloft modules`, 36 tests.
The web shell is M1b. A separate private instance (v1) keeps running; this repository is
the distributable line and shares no git history with it.

Run it today:

```sh
uv sync --extra dev
uv run skyloft serve                      # http://127.0.0.1:8000/api/docs
uv run skyloft modules                    # discovered modules and their state
uv run pytest
```

The core reads `SKYLOFT_HOME` (default: the working directory), then `modules/` and
`state/` inside it.

## Design documents

| Document | What it fixes |
|---|---|
| [ADR-009](docs/adr/ADR-009-core-modules-and-sdk.md) | Core / module split, SDK, lifecycle |
| [ADR-010](docs/adr/ADR-010-device-data-contract.md) | Device identity, addresses, services, endpoints |
| [ADR-011](docs/adr/ADR-011-distribution-and-security.md) | CLI, artifacts, registry, trust model |
| [ADR-012](docs/adr/ADR-012-identity-and-authorization.md) | Identity seam now, accounts module later |
| [ADR-013](docs/adr/ADR-013-browser-only-client.md) | The browser is the client; no local install |
| [ADR-014](docs/adr/ADR-014-storage-and-cloud.md) | Local disk is authoritative; cloud is a module (drive, backup) |
| [Cloud drive](docs/planning/drive.md) | Upload, browse, share, recover: the Google-Drive-like module |
| [Feature inventory](docs/planning/feature-inventory.md) | Every v1 feature mapped to a module and a contract |
| [Module format](docs/planning/module-format.md) | `module.toml`, layout, packaging |
| [Machine configuration](docs/planning/machines-config.md) | `machines.toml`, address resolution |
| [Accounts and permissions](docs/planning/accounts-and-permissions.md) | Roles, guests, shared dashboard (M7) |
| [Roadmap](docs/planning/roadmap.md) | Milestones M0–M7, definition of done |

## Non-goals

- No client to install: the browser is the client
  ([ADR-013](docs/adr/ADR-013-browser-only-client.md)). No APK, no Electron, no desktop app.
- No cloud dependency, no telemetry, no account to create.
- Not a Kubernetes-scale orchestrator: one host, Docker Compose, SQLite.
- No mandatory Tailscale, no mandatory domain, no mandatory public exposure.
- No package manager to reinvent: modules are signed release artifacts, not PyPI/npm.

## Baseline

Python **3.13** minimum, tested on 3.13 and 3.14. FastAPI, pydantic v2, SQLite, React.
Docker Compose for services, no Ansible in the product, no mandatory Tailscale.

## Roadmap

M0 specifications → M1 loader and contracts → M2 `devices` pilot → M3 CLI and
distribution → M4 public SDK → M5 migrate features → M6 publish 1.0 → M7 accounts and
shared dashboards. Details and acceptance criteria in the
[roadmap](docs/planning/roadmap.md); the per-feature placement is in the
[feature inventory](docs/planning/feature-inventory.md).
