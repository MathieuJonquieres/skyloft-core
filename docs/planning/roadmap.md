# Roadmap

Milestones for the distributable line. Each milestone leaves the private v1 instance
untouched and ends with a verifiable result, not a list of files.

Rules:

- One branch, `main` stays green.
- No code from v1 is merged; v2 never imports from the v1 path.
- A milestone is done only when its *Definition of done* is executed, not reviewed.

## M0 — Specifications

Deliverables: ADR-009, ADR-010, ADR-011, module format, machine configuration,
examples, this roadmap.

**Done when** the three ADRs are accepted and the two open defaults (uninstall policy,
exposure default) are decided.

## M1 — Loader, contracts, `hello` module

Split in two because the backend and the web shell have different failure modes.

### M1a — Backend loader (done)

`module.toml` validated with pydantic, actionable errors, dynamic import under a
per-module package, `/api/m/<id>` mounting, per-module guard, contract registry, identity
seam ([ADR-012](../adr/ADR-012-identity-and-authorization.md)), `skyloft serve` and
`skyloft modules`, 36 tests.

**Verified**

- `hello` serves two endpoints with two permission floors;
- an invalid manifest, a missing contract, a failing healthcheck, a directory/id mismatch
  and a provider conflict each produce a specific message and mark only that module
  `failed`;
- the core boots with zero modules;
- a guest is refused `hello:write`; a route without a declared permission is
  operator-only; `/api/system/*` is operator-only.

### M1b — Web shell (next)

Runtime tab registry, import map with pinned `react`/`react-dom`/`@skyloft/sdk`, module
bundle loading, tab rendering from `/api/system/modules`. The shell is served by the core
on the same origin, code-split per tab, with a PWA manifest
([ADR-013](../adr/ADR-013-browser-only-client.md)).

**Done when** the `hello` tab appears in the browser after adding the module folder, with
no rebuild of the shell, a single React instance, and no client install of any kind.

## M2 — `devices` module (pilot)

Scope: extract address editing, SSH, power/WoL, reachability and facts from the core into
`skyloft-modules/devices`. Caller-aware resolution implemented and tested. Scoped secret
for SSH keys. Orphan bindings rendered.

**Done when**

- the Devices tab is served by the module and no core file imports the old device code;
- two machines (one `static` only, one `magicdns`) produce correct endpoints;
- the same service resolves to a LAN URL for `caller=lan` and a tailnet URL for
  `caller=tailnet`;
- a probe failure returns the structured error with every candidate tried.

## M3 — CLI and distribution

Scope: `skyloft init/make/doctor`, `module install/uninstall/update/list/info/audit`,
lockfile, per-module venv, code/state separation, generated Compose, artifact verification
(sha256 + Ed25519), `--dry-run`, rollback.

**Done when**

- `install devices` → `uninstall devices` → state intact → `install devices` → state and
  port recovered;
- `uninstall` of a consumed provider is refused with the exact command to run first;
- `skyloft make` on a clean host reaches a healthy UI in under 10 minutes;
- a tampered artifact is rejected before any file lands in `modules/`.

## M4 — Public SDK, template, CI

Scope: `skyloft module new`, template repository, contract tests, `module lint`
(manifest, api, sdk range, external React, permissions), settings-form generation for the
four supported field types, signing documentation.

**Done when**

- someone outside the project writes a working module from the docs alone;
- `lint` rejects a module that bundles its own React;
- the template CI builds, lints, packs and verifies a signature on a tag.

## M5 — Migrate the remaining modules

Every v1 feature has a placement and a contract in the
[feature inventory](feature-inventory.md). Order, chosen so each step is verifiable by an
`uninstall` → `install` cycle: `drive` → `ai` + `voice` → `chat` → `backup-restic` →
`github` + `projects` → `agents` + `ide` → `sync` + `play` → `alerts`.

**Done when**

- the core contains no concrete tab or feature router;
- each migration is validated by an `uninstall` → `install` cycle;
- `ai` binds Ollama through `services.registry` on a machine chosen from hardware facts;
- `drive` passes its acceptance criteria (phone upload resumed, trash restore, revocable
  share link, backend switch with verified checksums) —
  [spec](drive.md);
- `backup-restic` passes `skyloft backup verify` against a remote target
  ([ADR-014](../adr/ADR-014-storage-and-cloud.md)).

## M6 — Publish

Scope: clean repository (no personal addresses, no inventory, no secrets in history),
README, LICENSE, CONTRIBUTING, module authoring guide, container images, `v0.1.0` tag,
`skyloft-registry` with one official module.

**Done when** a third party deploys the core and installs an official and a community
module, and `skyloft doctor` is clean.

## M7 (post-1.0) — Accounts and shared dashboard

Scope: `accounts` module — login, users, roles, invitations, passkeys, per-user
dashboards and one shared dashboard for guests. See
[accounts and permissions](accounts-and-permissions.md) and
[ADR-012](../adr/ADR-012-identity-and-authorization.md).

The **seam is already in M1** (`principal`, `authz.require`, route permissions, fact
visibility). M7 only implements the module and the UI.

**Done when**

- a guest opens the shared dashboard on a phone and sees status only — no address, no
  SSH user, no action button;
- a member uses chat and their own GitHub token without seeing another member's;
- removing a user revokes their sessions and deletes their scoped secrets;
- switching back to `trusted` mode is possible and documented.

## Cutover

v1 is frozen for features and keeps running. v2 becomes the reference when M3 is done and
the M2 pilot is in daily use. Fixes needed by both are copied file by file, never merged.
Delete v1 only after two weeks of clean operation on v2.

## Decided defaults

| Decision | Value |
|---|---|
| Python baseline | **3.13 minimum**, tested on 3.13 and 3.14 (`ruff target-version = py313`) |
| License | **MIT** |
| Uninstall default | **keep** state and scoped secrets; `--purge` removes both |
| Restart after in-process uninstall | **automatic** via the service manager; manual only in dev mode |
| Default address order | operator order; `init` seeds `static` first |
| Default service exposure | **`any`** (sensitive services are tightened per binding) |
| Two bindings of one service per machine | **refused** in v1 |
| Identity mode at 1.0 | **`trusted`** (synthetic owner); accounts module in M7 |
| `skyloft.lock` | committed, for reproducible deployments |

## Not building

- A dependency resolver, a marketplace UI, or a plugin rating system.
- Hot reload of in-process modules in production.
- Multi-host orchestration, clustering, RBAC beyond operator vs device.
- A generic form engine beyond four field types.
- A second packaging ecosystem for Python or JavaScript dependencies.

## Risks

| Risk | Mitigation |
|---|---|
| In-process permissions cannot be enforced | Community modules default to containers; `audit` is explicit about limits |
| Signing key loss blocks updates | Documented key rotation; `--trust` as an emergency escape hatch |
| Restart required after in-process changes | Only in-process modules; containers are restart-free |
| Module abandonment leaves orphan bindings | Bindings are kept and marked orphaned, never silently deleted |
| Format churn breaks third-party modules | `api` major version checked at load; `migrate-config` command |
