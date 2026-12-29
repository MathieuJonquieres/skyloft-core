# Skyloft

A self-hosted personal server hub. One web UI, deployed with one command, extended with
modules.

Skyloft is a **core** plus **modules**. The core owns identity, secrets, events, the
module loader, the CLI and the generated deployment. Everything else — chat, AI, GitHub,
devices, an IDE — is a module. Install the ones you need, uninstall the ones you don't.

The core is finished before the first feature module is written, so adding a module never
means editing the core ([ADR-015](docs/adr/ADR-015-core-first-and-sdk-freeze.md)).

```sh
git clone https://github.com/MathieuJonquieres/skyloft-core && cd skyloft-core
./install.sh          # Docker if missing, a few questions, then the instance is up
```

From the instance's directory (`~/skyloft`): `skyloft status`, `stop`, `start`, `logs`,
`module install`. See [deploying](docs/guides/deploy.md).

## Status

**Core track, almost at 1.0.** The runtime, web shell, data, secrets, events, jobs, settings,
audit, module lifecycle, CLI and SDK are built and tested. The
deployment is proved on a VM. What remains before the tag: the release decisions, listed in the
[plan status](docs/plan/STATUS.md). Feature modules start after 1.0. The gate is the
[core completeness checklist](docs/planning/core-completeness.md).

A separate private instance (v1) keeps running; this repository is the distributable line
and shares no git history with it. The public instance runs on a **dedicated Linux VM**;
the laptop keeps the source and the browser. See
[environments.md](docs/planning/environments.md).

On the host:

```sh
uv sync --extra dev
uv run python scripts/dev_instance.py     # throwaway smoke loop: 127.0.0.1:8765
uv run pytest
```

On the VM, after a change: `.\scripts\vm\deploy.ps1` pushes, syncs, restarts and checks
health, then the browser talks to the server at `http://192.0.2.x:8000`. The loopback
runner is loopback-only and refuses any state directory outside the checkout; it is not the
server.

## Design documents

| Document | What it fixes |
|---|---|
| [ADR-009](docs/adr/ADR-009-core-modules-and-sdk.md) | Core / module split, SDK, lifecycle |
| [ADR-010](docs/adr/ADR-010-device-data-contract.md) | Device identity, addresses, services, endpoints |
| [ADR-011](docs/adr/ADR-011-distribution-and-security.md) | CLI, artifacts, registry, trust model |
| [ADR-012](docs/adr/ADR-012-identity-and-authorization.md) | Identity seam now, accounts module later |
| [ADR-013](docs/adr/ADR-013-browser-only-client.md) | The browser is the client; no local install |
| [ADR-014](docs/adr/ADR-014-storage-and-cloud.md) | Local disk is authoritative; cloud is a module (drive, backup) |
| [ADR-015](docs/adr/ADR-015-core-first-and-sdk-freeze.md) | Finish the core first; freeze the interface at 1.0 |
| [Core completeness](docs/planning/core-completeness.md) | The normative checklist that defines core 1.0 |
| [Plan tracker](docs/plan/STATUS.md) | Numbered parts, dependencies, status — the resume point |
| [Environments](docs/planning/environments.md) | The VM is the server; host vs VM, deploy loop, model exception |
| [Cloud drive](docs/planning/drive.md) | Upload, browse, share, recover: the Google-Drive-like module |
| [Feature inventory](docs/planning/feature-inventory.md) | Every v1 feature mapped to a module and a contract |
| [Authoring guide](docs/guides/authoring.md) | From an empty folder to a signed module release |
| [Upgrade guide](docs/guides/upgrade.md) | Upgrade the core, roll it back from the pre-upgrade snapshot |
| [Compatibility policy](docs/guides/compatibility.md) | SDK ranges, API majors N and N-1, deprecation |
| [Secrets](docs/guides/secrets.md) | Scopes, expiry, rotating values and the master key |
| [Releasing](docs/guides/releasing.md) | Official key, tag, wheel, image, seed registry |
| [Threat model](docs/security/threat-model.md) | What the core defends, and the limits it accepts |
| [Contributing](CONTRIBUTING.md) | Setup, checks, rules |
| [Module format](docs/planning/module-format.md) | `module.toml`, layout, packaging |
| [Machine configuration](docs/planning/machines-config.md) | `machines.toml`, address resolution |
| [Accounts and permissions](docs/planning/accounts-and-permissions.md) | Roles, guests, shared dashboard (P11) |
| [Roadmap](docs/planning/roadmap.md) | Core M0–M5, then modules P1–P11, definition of done |

## Non-goals

- No client to install: the browser is the client
  ([ADR-013](docs/adr/ADR-013-browser-only-client.md)). No APK, no Electron, no desktop app.
- No cloud dependency, no telemetry, no account to create.
- Not a Kubernetes-scale orchestrator: one host, Docker Compose, SQLite.
- Never public: an instance answers on a home, company or VPN network only
  ([ADR-016](docs/adr/ADR-016-private-network-only.md)). No mandatory Tailscale, no
  mandatory domain.
- No package manager to reinvent: modules are signed release artifacts, not PyPI/npm.

## Baseline

Python **3.13** minimum, tested on 3.13 and 3.14. FastAPI, pydantic v2, SQLite, React.
Docker Compose for services, no Ansible in the product, no mandatory Tailscale.

## Roadmap

M0 specifications → M1 runtime and shell → M2 core services → M3 lifecycle and CLI →
M4 SDK and contract suite → M5 freeze 1.0 → then modules P1–P11, one release at a time.
Details in the [roadmap](docs/planning/roadmap.md), the gate in the
[completeness checklist](docs/planning/core-completeness.md), and the per-feature
placement in the [feature inventory](docs/planning/feature-inventory.md).
