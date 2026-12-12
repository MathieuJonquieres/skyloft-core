# ADR-009 — Core, modules and SDK

- **Status**: Accepted (2026-12-12)
- **Date**: 2026-12-12
- **Supersedes**: nothing (first ADR of the distributable line)

## Context

The v1 instance is a monolith: every tab is a file in the core, every tab-backing
service is imported by the core, and the deployment is a private Ansible setup. That is
fine for one operator and hostile to anyone else: adding a feature means editing the
core, and publishing means shipping a personal inventory.

The goal is a product: a core small enough to audit, deployable by someone who has never
seen this code, extended by modules that the community can write and publish without
touching the core.

Two properties matter more than features:

1. **The core must not know any concrete feature.** No `if chat`, no `if github` in core
   code paths.
2. **Installing a module must never require editing a core file**, rebuilding the web
   app, or merging a branch.

## Decision

### 1. Three layers, with strict ownership

| Layer | Owns | Ships as |
|---|---|---|
| **Core** | identity, users/auth, secrets (scoped), settings, events (SSE), jobs, core DB, audit, HTTP proxy surface, module loader, CLI, generated deployment | one repo, one process |
| **SDK** | typed DTOs, contracts, decorators, settings schemas, UI components and hooks | `skyloft-sdk` (Python) and `@skyloft/sdk` (TS), versioned |
| **Module** | one feature end to end: backend routes, UI tab, scripts, data, migrations, service schemas | release artifact |

The core exposes exactly two integration surfaces: the SDK (in-process) and
`/api/m/<module-id>/…` (everything, in-process or container). There is no third way.

### 2. Modules are units, not plugins-in-a-folder

A module is identified by `module.toml` (see
[module format](../planning/module-format.md)) and has:

- a manifest validated by the core at install and at boot;
- an isolated Python environment (`modules/<id>/.venv`) when in-process;
- its own SQLite database when it needs persistence;
- routes namespaced under `/api/m/<id>/`, UI mounted under `/m/<id>`;
- code in `modules/<id>/`, state in `SKYLOFT_STATE/modules/<id>/`.

Code and state are separate directories on purpose: `uninstall` removes code and cannot
structurally touch state.

### 3. Presence means installed — there is no enable/disable

A module is either installed (running) or absent. There is no `enabled` column, no
toggle, no "disabled but still loaded" state.

- `skyloft module install <id>` resolves providers, verifies the artifact, installs,
  migrates, starts, healthchecks, writes `skyloft.lock`.
- `skyloft module uninstall <id>` refuses if another installed module requires what it
  provides, stops it, removes routes and tab, removes code, **keeps state** unless
  `--purge`.

A module that fails its boot healthcheck enters a runtime `failed` state: routes are not
mounted, the tab is hidden, `skyloft doctor` explains why. `failed` is observed, not a
user switch — it cannot be used as a soft disable.

**Why**: enable/disable is a second lifecycle to specify, test, persist and reconcile at
boot, and it creates states nobody can reason about (installed+enabled+failed). Removing
it makes install/uninstall the only transaction, and non-destructive uninstall covers the
"turn it off for now" use case.

### 4. Modules depend on contracts, never on other modules

A module declares what it provides and what it requires by contract name
(`devices.inventory`, `services.registry`). The core resolves providers at install time
and injects them at runtime. Two modules never import each other.

Consequence: replacing the built-in provider with a community one requires no module
change, and uninstall can compute the exact reverse-dependency set.

### 5. Runtime: hybrid, tied to trust

| Module origin | Runtime | Why |
|---|---|---|
| first-party (`skyloft-modules`) | in-process allowed | reviewed code, needs direct access to core services |
| community | container by default | isolation is enforceable; in-process requires explicit `--trust` |

Python permissions for in-process modules are **advisory** (an audit report, not a
sandbox). Claiming otherwise would be dishonest. Isolation is real only in a container.

### 6. UI: runtime ESM, shared singletons

Each module publishes an ES module bundle. The core serves an import map pinning exact
versions of `react`, `react-dom` and `@skyloft/sdk`; module bundles mark those as
external. No Node.js on the server, no rebuild of the web app on install, no second React.

### 7. Ansible is not part of the product

Ansible belongs to the operator's private infrastructure. The product is the `skyloft`
binary plus a generated Compose file. A user must never need to learn Ansible.

## Consequences

- Enabling or disabling an **in-process** module requires a core restart. Container
  modules start and stop without one. This is accepted and surfaced in the CLI and UI.
- `uninstall` must be a real transaction with rollback, because there is no toggle to
  fall back on.
- The SDK becomes a public API with semver obligations from the first release. Breaking
  it breaks third-party modules.
- The core carries plumbing that used to be implicit: registry, proxy, lockfile,
  healthchecks, audit.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Keep the monolith, publish it as-is | Anyone adding a feature edits the core; no community path. |
| One repo per module from day one | N repos to version and maintain before the format is stable. |
| Everything as a container | Every module pays an API boundary; probes and small features become over-engineered. |
| Hot enable/disable of backend code | Requires unloading Python modules and HTTP routers safely; a restart is cheaper and more predictable. |
| Shared venv for all modules | Dependency conflicts become the default failure mode. |
| Modules share the core database | Migration conflicts and cross-module coupling; a file per module is simpler to back up and to purge. |

## Follow-ups

- Identity and authorization seam: [ADR-012](ADR-012-identity-and-authorization.md).
- Whether the core keeps a minimal placeholder tab for the `devices` contract when no
  provider is installed (current decision: empty state plus install prompt).

## Resolved

- **Python baseline**: 3.13 minimum (`>=3.13`), tested on 3.13 and 3.14. The core runs in
  a container, so the host interpreter only matters for the CLI, which `uv` manages.
