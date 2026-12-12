# ADR-012 — Identity seam and authorization

- **Status**: Accepted (seam in M1); accounts module deferred to P11
- **Date**: 2026-12-12
- **Depends on**: [ADR-009](ADR-009-core-modules-and-sdk.md)

## Context

v1 assumes a single operator on a trusted network: identity arrives as a Tailscale
header, and every endpoint is open to that operator. That is correct for one person and
wrong for the stated goal of a *shared* dashboard that other people can look at.

Multi-user support will ship as an installed module (P11), not in 1.0. But the **seam**
must exist from the first module: if modules reach for "the current user" ad hoc, or
assume every caller is the owner, adding accounts later means rewriting every handler of
every module — including third-party ones, which then break.

The seam costs almost nothing now and is expensive later. That asymmetry decides this
ADR.

## Decision

### 1. Core primitives, module implementation

| Concern | Owner | When |
|---|---|---|
| `Principal`, `Role`, session plumbing, `authz.check` | **core** | M1 |
| login page, user CRUD, invitations, passkeys, OIDC | **module** (`accounts`) | P11 |
| tab audience, per-user dashboard layouts, grants UI | **module** (`accounts`) | P11 |

A module *never* decides "who is allowed". It asks the core, which is the only place a
policy can be enforced consistently, and the only place that cannot be bypassed by
installing another module.

### 2. Principal

```python
Principal(
    id: str,             # stable, opaque
    name: str,
    role: Role,          # owner | admin | member | guest
    auth: str,           # "trusted" | "session" | "tailnet" | "oidc"
    groups: tuple[str, ...] = (),
)
```

Every request carries exactly one principal. In single-user mode it is a synthetic
`owner` with `auth="trusted"`. Modules read it from `ctx.principal(request)` — never from
a header, a cookie or a query parameter they parse themselves.

### 3. Roles and permissions

| Role | Intent |
|---|---|
| `owner` | the operator; implicit allow on everything, cannot be locked out |
| `admin` | manages users and installed modules, no secret access by default |
| `member` | full use of the features granted to them |
| `guest` | read-only dashboards and status, no actions, no addresses |

Permission strings are `resource:action[:scope]`, declared by modules and checked by the
core:

```python
ctx.authz.require(principal, "chat:write", conversation_id)
```

Default deny. A route without a declared permission is operator-only, which makes the
unsafe default the *safe* one.

### 4. Fact visibility (what a guest can see)

A shared dashboard leaks by default: an IP address, an SSH user or a path is often more
sensitive than the feature itself. Every fact namespace therefore declares a visibility
floor, and the **core strips** anything above the caller's role before serialization:

```python
ctx.contracts.provide(
    "devices.inventory",
    impl,
    visibility={"reachable": "member", "net.addresses": "operator", "ssh": "operator"},
)
```

Field-level filtering lives in the core because a module must not be trusted to hide
what it knows.

### 5. Secrets are scoped by principal or instance

- instance scope: `secret("ssh:gpu-host")` — module credentials;
- user scope: `secret("user:<id>:github:pat")` — a member's own token.

A member can never read another member's user-scoped secret. The accounts module
provides the identity; the core enforces the scope.

### 6. Auth modes

| Mode | Behavior |
|---|---|
| `trusted` (default, 1.0) | single synthetic owner, no login page, no user record; requires a trusted network or reverse proxy; `doctor` warns |
| `accounts` | login required, sessions, roles, invitations |

Switching is a consequence of installing the module, not a toggle: installing `accounts`
runs a wizard and moves the instance to `accounts`; uninstalling it moves the instance
back to `trusted` after an explicit confirmation. There is no "installed but inactive"
state, for the same reason there is no `enabled` column anywhere (ADR-009).

### 6b. Solo usage is the default and costs nothing

A single operator never sees a login form, never creates a user, never stores a password.
The core runs with one synthetic `owner` principal resolved by
:func:`trusted_resolver`, exactly as v1 does today.

Nothing in the core or in a module may *require* an account to exist. Concretely:

- `/api/system/*` and every module route work with the synthetic principal;
- settings, secrets and dashboards have an instance-level default (no "user 0" row);
- `skyloft module install accounts` is the only thing that introduces users.

This has one consequence for module authors, stated in the SDK: persistent data must be
valid with **no user**, and user-scoped data must be optional. A module that assumes a
user id exists will fail in the default configuration.

### 6c. Lockout is impossible by construction

Removing `accounts` while it is the active mode would leave the instance with no way to
authenticate. The uninstall path therefore:

1. refuses if the instance is reachable from an untrusted network (no trusted-network
   guarantee);
2. requires typing the instance name;
3. demotes to `trusted` and keeps all user rows, so reinstalling restores them.

The owner role can never be removed or demoted, and `trusted` mode is always available as
the last resort.

### 7. Sessions

Server-side sessions, `HttpOnly` + `SameSite=Lax` cookie, CSRF token, server-side
revocation, TTL. No JWT in `localStorage`: a shared dashboard runs on phones and shared
browsers, where token storage is the usual failure.

### 8. Shared dashboard

A dashboard is a list of tab references plus a layout, owned by a user. One layout is
marked `shared`; it is rendered for guests, and any tab whose `audience` exceeds the
caller's role is hidden rather than shown empty. Tabs declare their audience in the
manifest:

```toml
[[ui.tabs]]
id       = "devices"
audience = "guest"   # guest | member | admin | owner
```

## Consequences

- M1 must ship `ctx.principal`, `ctx.authz.require`, route permissions and fact
  visibility — even while every caller is the owner. Four small pieces, no UI.
- Third-party modules written against 1.0 keep working unchanged when accounts arrive,
  because they already ask the core.
- The core owns a policy check on every request; the cost is a dict lookup, not a query.
- `trusted` mode remains a documented, supported configuration (one person, home network).
- A module cannot escalate privileges, but a *core* bug can; the policy engine stays small
  and gets its own test suite.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Add identity with the accounts module in P11 | Every module handler must be touched, including third-party ones. |
| Let modules decide access themselves | One buggy module becomes a privilege escalation for the whole instance. |
| JWT in `localStorage` | Unusable on shared phones; revocation impossible without a server store anyway. |
| Per-user isolated tenants | Different product; single instance, several people. |
| Field-level ACLs per request | Unbounded policy surface; namespace visibility covers the real cases. |

## Open questions

- Passkeys only, or passwords too, in the `accounts` module? (Recommendation: passkeys
  first, password as a fallback for guests.)
- Does `admin` get deinstallation rights, or only installation? (Recommendation: both,
  but every action is audited and `owner` can revoke.)
- Fine-grained per-tab grants per member, or role sets only? (Recommendation: roles only
  in P11; grants table in a later module if someone asks.)
