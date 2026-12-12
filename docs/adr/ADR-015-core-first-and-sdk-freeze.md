# ADR-015 — Core first, interface frozen at 1.0

- **Status**: Accepted (2026-12-12)
- **Date**: 2026-12-12
- **Depends on**: [ADR-009](ADR-009-core-modules-and-sdk.md), [ADR-011](ADR-011-distribution-and-security.md), [ADR-012](ADR-012-identity-and-authorization.md)

## Context

The product promise is that a user adds modules over time and never edits the core. That
promise is only credible if the core is finished **before** the first feature module is
written. The previous roadmap did the opposite: it used the `devices` module as the pilot
of the loader, which means every gap discovered in `devices` became a core change. That
works once; it does not produce a stable base for a third-party ecosystem.

There is a real tension:

- finishing the core without any real module risks inventing seams that do not fit;
- starting with real modules guarantees the core keeps changing.

This ADR resolves it with fixtures, not features.

## Decision

### 1. No feature module before core 1.0

The only modules that exist before 1.0 are:

- `hello`, the SDK smoke test shipped with the core;
- **fixtures** under `tests/fixtures/`: a fake `devices` provider, a fake `ai` provider, a
  fake `chat` consumer, a fake container module, a fake failing module.

Fixtures are not products. They are not in `modules/`, they are not in the registry, they
exist to exercise every seam with a realistic shape: pagination, timeouts, errors, partial
failure, large payloads, permission denial.

The core track is the whole roadmap until M5 (`docs/planning/roadmap.md`). The feature
modules start at P1.

### 2. "Complete" is a checklist, not a feeling

[docs/planning/core-completeness.md](../planning/core-completeness.md) is normative. Each
line is a capability plus the test that proves it. The core is 1.0 when every line is
checked. Adding a feature to a module must never require checking a new line.

The rule for the authors of the core: **if a module needs something that is not in the
checklist, the checklist was wrong, not the module.** Fix the core, add the line, add the
test — and do it before 1.0, while it is free.

### 3. What is frozen at 1.0

Frozen means *the interface*, not the implementation:

| Frozen | Still allowed after 1.0 |
|---|---|
| SDK exports and their signatures | bug fixes that keep the signature |
| Contract names, DTO fields, error codes | new optional fields, new contracts |
| URL layout (`/api/m/<id>`, `/api/system/*`, `/m/<id>`) | new routes inside a module namespace |
| `module.toml` keys and semantics | new optional keys, new manifest `api` version |
| State layout (`modules/`, `state/modules/<id>/`) | migration scripts, never silent moves |
| Permission and role semantics | new permissions, new roles above `guest` |
| Lifecycle (`install`, `uninstall`, `update`) | new commands, new flags |

After 1.0, a semantic change to any row in the left column requires a **major** version and
a migration path. The core supports the current major and the previous one for one
release cycle, so a module pinned to `^1.0` keeps working across a `2.0`.

### 4. A module need becomes a contract

If module A needs something from module B, the answer is a new contract in the SDK — never
an import, never a core patch. If module A needs something from the core, the answer is an
SDK call: secrets, events, jobs, settings, storage, identity. The core has no `if <module>`
branch and never will; a branch on a module id is the signal that a contract is missing.

New contracts are **minor** releases. They do not break existing modules, because modules
only depend on the contract they declare.

### 5. Compatibility is tested, not promised

Two tests gate every release:

1. **Upgrade**: an instance with a set of modules on version N boots on N+1, with state
   intact, and `doctor` is clean.
2. **Downgrade**: the same instance returns to N with the documented procedure, because an
   upgrade that cannot be undone is a one-way door.

A release that fails either test is not a release.

### 6. Feature work is not a reason to touch the core

Once 1.0 ships, a core change must cite one of: a security issue, a correctness bug, a
performance regression, a new contract, or a deprecation. "A module would be easier if…"
is not on the list. The workaround belongs in the module, and if it is impossible, the
missing capability is a contract.

## Consequences

- **The first visible feature arrives later.** The user waits for `devices` while the
  secret store, jobs, audit and lifecycle are built. That is the price of not rewriting the
  core with every module.
- **The core is bigger than a minimal loader.** It owns data, secrets, events, jobs,
  settings, audit, lifecycle, distribution and the shell. Each is small, none is optional.
- **Fixtures carry the design risk.** They must be written as carefully as real modules, or
  the seams will be wrong. A fake provider that returns a fixed list proves nothing; it
  must page, fail, time out and return partial data.
- **Freezing early has a cost.** If a real module later reveals a bad abstraction, the fix
  is a major version, not a quiet patch. The compatibility policy is what makes that
  survivable.
- **The registry starts empty of features.** At 1.0 it contains `hello` only. Modules
  arrive one release at a time, which is exactly the promise: add as you go.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Build `devices` first, then generalise | every discovery becomes a core edit; the second module repeats the cycle |
| Freeze by convention, no checklist | "feels complete" is not testable and hides missing seams |
| Version the SDK but allow semantic changes | a module pinned to `^1.0` would break on a patch, which is worse than a major |
| Ship a plugin API and let modules fill gaps | the gaps become permanent core edits disguised as modules |
| Wait for real users before freezing | no ecosystem can form on a moving target; 1.0 is a commitment, not a guess |
