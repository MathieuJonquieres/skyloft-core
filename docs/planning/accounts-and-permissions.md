# Accounts, roles and shared dashboards (post-1.0, milestone P11)

Design notes for the multi-user feature. The architectural rule is fixed by
[ADR-012](../adr/ADR-012-identity-and-authorization.md); this document describes the
module and its user-visible behavior.

## Problem

One instance, several people. Today the instance serves one operator. The goal:

- a **shared dashboard** anyone in the household, team or family can open;
- **read-only guests** (a wall display, a phone in the kitchen, a friend checking whether
  the GPU host is up);
- **members** who can use chat and their own integrations;
- **admins** who manage people and modules;
- the **owner** who can never be locked out.

Explicit non-goal: multi-tenancy. There is one instance, one set of machines, one
database. People share it.

## Solo usage: nothing to set up

The default instance has no login page, no user record and no password. One synthetic
`owner` principal is attached to every request. Installing the `accounts` module is what
introduces users; that is the only path.

```sh
skyloft start                        # solo: trusted mode, no account
skyloft module install accounts     # multi-user: wizard + login
```

Data models must stay valid with **no user**: instance-scoped settings, instance-scoped
secrets, and dashboards that work without an owner row. This is a constraint on module
authors from core 1.0 onward, not a P11 detail.

## Switching modes

There is no enable/disable toggle (ADR-009). Mode follows installation:

| Action | Result |
|---|---|
| `module install accounts` | wizard creates the owner, mode becomes `accounts` |
| `module uninstall accounts` | confirmation + demotion to `trusted`, user rows kept |

The demotion refuses when the instance is reachable from an untrusted network, because
`trusted` mode assumes the network is the authentication.

## What is in the core and what is a module

```text
core (M1)                          accounts module (P11)
─────────────────────────────────  ─────────────────────────────────────
Principal, Role, sessions          login page, user CRUD
authz.check / require              invitations, passkey enrollment
route permission enforcement       OIDC / local / tailnet providers
fact visibility filtering          dashboard layouts (per user + shared)
secret scoping per principal       role and grant management UI
audit log with principal           password/passkey reset
```

Why the split: the core must enforce, the module must administer. A module that both
enforces and administers can be replaced by a malicious one.

## Roles

| Role | Can | Cannot |
|---|---|---|
| `owner` | everything, always | be removed or demoted by anyone else |
| `admin` | manage users, install/uninstall modules, view audit | read scoped secrets, exceed `owner` |
| `member` | use granted features, own dashboards, own user-scoped secrets | manage users, see machine addresses |
| `guest` | view tabs with `audience = guest`, view shared dashboard | any action, any address, any secret |

## Tabs are declared with an audience

```toml
[[ui.tabs]]
id       = "devices"
audience = "guest"     # visible to guest and above
```

```toml
[[ui.tabs]]
id       = "agents"
audience = "member"
```

The shell hides non-permitted tabs instead of rendering an empty page. The API enforces
the same rule — hiding a button is not a permission.

## Facts have a visibility floor

The shared dashboard is the main leak surface. A guest should see *"GPU host: up"* and
not *"192.168.1.20, user operator, port 22"*.

| Fact | Visibility |
|---|---|
| `reachable`, `latency_ms`, `up` | `guest` |
| `models`, `load`, `queue` | `member` |
| `net.addresses`, `ssh`, `paths`, `env` | `operator` |

The core strips fields above the caller's role. Modules cannot opt out by accident: the
visibility map is passed at contract registration and applied centrally.

## Dashboards

- A dashboard is `{ name, owner, layout, tabs[] }`, stored per user.
- Exactly one layout may be marked `shared`; it is rendered for guests.
- Reordering and visibility are editing operations; a guest sees the rendered result only.
- Default after installing `accounts`: a `shared` dashboard with `devices` and any tab
  whose audience is `guest`.

## Auth modes

| Mode | Login | Use case |
|---|---|---|
| `trusted` (default) | none, synthetic owner | one person, home network, Tailscale |
| `accounts` | required | several people, shared display, remote access |

Switching is explicit and reversible, by installing or uninstalling the module:

```sh
skyloft module install accounts     # wizard: create owner, choose providers
skyloft module uninstall accounts   # confirmation, returns to trusted mode
```

Neither mode is public: the core refuses the Internet
([ADR-016](../adr/ADR-016-private-network-only.md)).

## Authentication providers

A provider is a module implementing `auth.provider`:

```python
authenticate(request) -> Principal | None
challenge(...) -> Response      # redirect or form
callback(...) -> Principal      # after external auth
```

Planned providers:

| Provider | Notes |
|---|---|
| `tailnet` | trusts `Tailscale-User-Login`; zero friction, no password |
| `local` | passkey (WebAuthn) first, password as fallback |
| `oidc` | Authentik, Keycloak, Google, GitHub OAuth |

Any combination is allowed. `tailnet` + `local` is the recommended default: frictionless
inside the tailnet, usable from a phone that is not on it.

## Sessions

- Server-side store, opaque session id in an `HttpOnly`, `SameSite=Lax` cookie.
- CSRF token on every state-changing request.
- Absolute TTL plus idle timeout; revoked immediately on role change or removal.
- "Sign out everywhere" per user and per instance.

## Invitations

No email server required:

1. an admin creates an invitation with a role and an expiry;
2. the instance returns a link (and optionally an ntfy notification);
3. the recipient opens it and enrolls a passkey or sets a password.

Invitation tokens are single-use, hashed at rest, expired by default after 7 days.

## User-scoped secrets

A member's GitHub PAT is not an instance secret. Secrets are namespaced:

```
instance:ssh:gpu-host
user:<id>:github:pat
user:<id>:ai:token
```

The core refuses cross-user reads. When a user is removed, their scoped secrets are
deleted; a report shows what was removed.

## Audit

Every authenticated action logs `principal, permission, resource, result`. The
`accounts` module surfaces a read-only view for admins. Destructive actions
(uninstall, power off, secret read, role change) are always logged, even when successful.

## Migration path from v1

1. v1 stays `trusted`, unchanged.
2. v2 ships `trusted` by default.
3. Installing `accounts` runs a wizard: create the owner from the current operator
   identity, keep `tailnet` as a provider, then switch mode.
4. Uninstalling `accounts` requires typing the instance name, then returns to `trusted`
   with the synthetic owner.

## Out of scope for P11

- Per-tab grants per member (roles only at first).
- Teams, organizations, nested groups.
- SSO enforcement policies, SCIM provisioning.
- Email delivery and password reset by email.
- Per-user quotas on chat or AI usage.
