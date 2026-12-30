# Roadmap

Two tracks, in this order: **finish the core, then build modules**. A module is only
started once the core it runs on is frozen at 1.0, so adding a module never requires
editing the core ([ADR-015](../adr/ADR-015-core-first-and-sdk-freeze.md)).

Rules:

- One branch, `main` stays green.
- No code from v1 is merged; v2 never imports from the v1 path.
- A milestone is done only when its *Definition of done* is executed, not reviewed.
- The operational tracker is [docs/plan/STATUS.md](../plan/STATUS.md): numbered parts,
  dependencies and status. This roadmap holds the rationale, the tracker holds the work.

## Core track

The core is complete when a module author can build everything in the
[feature inventory](feature-inventory.md) without touching core code, and the
[completeness checklist](core-completeness.md) is fully checked.

| Milestone | Subject | State |
|---|---|---|
| M0 | Specifications | ✅ |
| M1 | Runtime: loader, guard, contracts, shell | ✅ |
| M2 | Core services: data, secrets, events, jobs, settings, audit | ✅ |
| M3 | Lifecycle, CLI, distribution | ✅ |
| M4 | SDK surface, contract suite, template, authoring docs | ✅ |
| M5 | Freeze 1.0: upgrade proof, security pass, publish the core | 🟡 release decisions and tag left (P10-04, P10-05) |

### M0 — Specifications ✅

ADR-009 → ADR-015, module format, machine configuration, drive spec, accounts spec,
feature inventory, this roadmap.

**Done when** every architectural question that would force a core rewrite later has a
written answer. Reached on 2026-12-12.

### M1 — Runtime

#### M1a — Backend loader ✅

`module.toml` validated with pydantic, actionable errors, dynamic import under a
per-module package, `/api/m/<id>` mounting, per-module guard, contract registry, identity
seam ([ADR-012](../adr/ADR-012-identity-and-authorization.md)), `skyloft serve` and
`skyloft module list`, 36 tests.

**Verified**

- `hello` serves two endpoints with two permission floors;
- an invalid manifest, a missing contract, a failing healthcheck, a directory/id mismatch
  and a provider conflict each produce a specific message and mark only that module
  `failed`;
- the core boots with zero modules;
- a guest is refused `hello:write`; a route without a declared permission is
  operator-only; `/api/system/*` is operator-only.

#### M1b — Web shell ✅

Runtime tab registry, import map with pinned `react`/`react-dom`/`@skyloft/sdk`, module
bundle loading, tab rendering from `/api/system/modules`, error boundary per tab. Served
by the core on the same origin, code-split per tab, PWA manifest
([ADR-013](../adr/ADR-013-browser-only-client.md)).

**Done when** the `hello` tab appears in the browser after adding the module folder, with
no rebuild of the shell, a single React instance, a broken bundle isolated to its tab, and
no client install of any kind.

### M2 — Core services

Everything a module is allowed to rely on, implemented once and tested:

- core SQLite database with a transactional migration runner;
- scoped secret store, encrypted at rest, per-module namespace;
- event bus (SSE) and background jobs with retries and cancellation;
- settings registry (instance defaults, module schemas) with generated form metadata;
- audit log (who did what, module, timestamp, outcome);
- container module runtime (Compose fragment merge, health, logs);
- public route declaration for modules that must answer without a session (share links);
- HTTP plumbing: streaming and `Range` proxy, per-module error mapping, request ids.

**Done when** every item has a test and a fake module proves it from the outside; a
restart preserves jobs, secrets and settings; no module needs a core import outside
`skyloft.sdk`.

### M3 — Lifecycle, CLI and distribution

- `skyloft init / make / doctor`;
- `module install / uninstall / update / list / info / audit`, `--dry-run`, rollback;
- `skyloft.lock` as the committed source of truth;
- signed artifacts (sha256 + Ed25519), trust levels, registry client;
- one virtualenv and one database per module, code/state separation;
- generated Compose, restart semantics, healthchecks;
- `backup` / `restore` / `verify` commands for the core engine.

**Done when**

- `install hello` → `uninstall hello` → state intact → `install hello` → state recovered;
- uninstalling a consumed provider is refused with the exact command to run first;
- a tampered artifact is rejected before any file lands in `modules/`;
- `start` on a clean host reaches a healthy UI in under 10 minutes;
- `backup verify` restores a snapshot and compares hashes.

### M4 — SDK surface and contract suite

- Final public SDK (`skyloft.sdk`, `@skyloft/sdk`), versioned, documented;
- every contract from the inventory: protocol, DTOs, error model, version;
- conformance kit: each contract ships a fake provider and a fake consumer, including
  timeouts, errors and pagination;
- `skyloft module new`, template repository, `module lint`, settings-form generation;
- authoring guide: a module from zero to signed release in one document.

**Done when**

- the fake modules exercise every contract and every lifecycle transition in CI;
- an outside author builds a working module from the docs alone;
- `lint` rejects a module that bundles its own React, declares an unknown contract or
  targets an unsatisfiable SDK range.

### M5 — Freeze 1.0

- upgrade test: an instance with modules on core 1.0.0 upgrades to 1.1.0 without a manual
  step, and the reverse (rollback) is documented;
- security pass: threat model, dependency audit, secret handling, path traversal, upload
  limits, rate limiting on public routes;
- compatibility policy in force: additive-only SDK, N and N-1 supported, deprecation
  window;
- clean repository, README, LICENSE, CONTRIBUTING, container images, `v1.0.0` tag,
  `skyloft-registry` seeded.

**Done when** a third party deploys the core, installs `hello`, writes a trivial module
from the docs, and `doctor` is clean — all without cloning anything but the release.

## Module track

Starts **after** core 1.0. Each module is an independent release with its own version; the
core is not edited to add one. Order is dependency order, not importance.

| # | Module | Why now |
|---|---|---|
| P1 | `devices` | validates the address/resolution/secret contracts against reality |
| P2 | `drive` | the cloud interface; unblocks everything that touches files |
| P3 | `storage-s3` | the first remote `files.backend` |
| P4 | `ai` + `voice` | first real consumers of `devices` and `services.registry` |
| P5 | `chat` | first module consuming three contracts at once |
| P6 | `backup-restic` | proves the backup engine against a real remote |
| P7 | `github` + `projects` | external APIs and user-scoped secrets |
| P8 | `agents` + `ide` | heaviest processes, first container modules |
| P9 | `sync` + `play` | small and independent |
| P10 | `alerts` | last, because a notification bug during a migration is worst possible |
| P11 | `accounts` | multi-user, shared dashboard, passkeys ([spec](accounts-and-permissions.md)) |

P1–P10 migrate the v1 features listed in the [feature inventory](feature-inventory.md).
P11 is new work, deliberately last.

**Definition of done for a module** (applies to each): installs and uninstalls without
losing state; its tab works on a phone with no client install; its permissions are
enforced; it passes the contract conformance suite; it runs against a frozen core without
a core patch.

## Cutover

v1 is frozen for features and keeps running. v2 becomes the reference when core 1.0 is
published and the P1 pilot is in daily use. Fixes needed by both are copied file by file,
never merged. Delete v1 only after two weeks of clean operation on v2.

## Decided defaults

| Decision | Value |
|---|---|
| Python baseline | **3.13 minimum**, tested on 3.13 and 3.14 (`ruff target-version = py313`) |
| License | **MIT** |
| Core before modules | **yes** — no feature module before core 1.0 ([ADR-015](../adr/ADR-015-core-first-and-sdk-freeze.md)) |
| SDK stability after 1.0 | **additive only**; breaking change = major, N and N-1 supported |
| Uninstall default | **keep** state and scoped secrets; `--purge` removes both |
| Restart after in-process uninstall | **automatic** via the service manager; manual only in dev mode |
| Default address order | operator order; `init` seeds `static` first |
| Default service exposure | **`any`** (sensitive services are tightened per binding) |
| Two bindings of one service per machine | **refused** in v1 |
| Identity mode at 1.0 | **`trusted`** (synthetic owner); accounts module is P11 |
| `skyloft.lock` | committed, for reproducible deployments |

## Not building

- A version solver (installing brings what a module needs, always at its newest release), or a
  marketplace with ratings and payments.
- Hot reload of in-process modules in production.
- Multi-host orchestration, clustering, RBAC beyond owner/admin/member/guest.
- A generic form engine beyond four field types.
- A second packaging ecosystem for Python or JavaScript dependencies.

## Risks

| Risk | Mitigation |
|---|---|
| The core is designed against imagined modules | Contract suite with realistic fake providers and consumers, written before any real module (M4) |
| "Frozen" becomes an excuse to stagnate | Additive-only minor releases; new capability = new contract, never a semantic change |
| In-process permissions cannot be enforced | Community modules default to containers; `audit` is explicit about limits |
| Signing key loss blocks updates | Documented key rotation; `--trust` as an emergency escape hatch |
| Restart required after in-process changes | Only in-process modules; containers are restart-free |
| Module abandonment leaves orphan bindings | Bindings are kept and marked orphaned, never silently deleted |
| Format churn breaks third-party modules | `api` major version checked at load; `migrate-config` command |
