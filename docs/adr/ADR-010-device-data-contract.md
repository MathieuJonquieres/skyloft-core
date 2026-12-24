# ADR-010 — Device data contract: identity, facts, endpoints

- **Status**: Accepted (2026-12-12)
- **Date**: 2026-12-12
- **Depends on**: [ADR-009](ADR-009-core-modules-and-sdk.md)

## Context

Every interesting module needs the same data: which machines exist, how to reach them
(SSH, HTTP), on which address and port, and whether they are up. Multiple modules need
it at once (`devices`, `ai`, `chat`, `github`, `ide`, `power`).

Two naive designs both fail:

- **One provider inside the core.** The core must then know Ollama, Parsec, Proxmox,
  ADB and every future protocol. Community modules cannot add a data source.
- **One provider per module.** SSH parsing, address resolution and secret handling are
  duplicated N times, and N device tabs disagree.

There is a third constraint from the product requirements: **Tailscale must be optional,
and the operator must be able to type an IP by hand.** A machine may be reachable by
static LAN address only, and a second machine by Tailscale only.

Finally, the port of a service (Ollama on a GPU host, for instance) is not a property of
the machine. It is a property of the thing that talks to it.

## Decision

### 1. Split the data into three layers with different owners

| Layer | Nature | Owner | Example |
|---|---|---|---|
| **Identity** | declared, human intent | the operator, via the core | "a machine `gpu-host` exists, reachable at `192.168.1.20`, SSH as `operator`" |
| **Facts** | observed, transient | providers (`devices.inventory`) | reachable, latency, effective Tailscale IP, GPU model, VRAM |
| **Endpoints** | derived, per consumer | contracts (`services.registry`) | `http://192.168.1.20:11434` for the `ai` module on this server |

The core owns the *shape* of all three and a thin registry. It owns **no concrete
provider**. The first-party module `devices` is the reference provider; nothing in the
core depends on it.

### 2. Machines are a list of address candidates, not one IP

`machines.toml` (spec: [machine configuration](../planning/machines-config.md)) stores an
ordered list of typed addresses per machine:

```toml
[[machines.gpu-host.addresses]]
kind  = "static"     # static | hostname | magicdns | tailscale | mdns | public
value = "192.168.1.20"
```

A single `ip` field cannot satisfy this requirement: the server may reach a machine over
the LAN while a phone must use the tailnet. The same machine therefore exposes several
candidates, and **resolution filters them per caller**.

### 3. Ports belong to the module that needs them

A module declares **service schemas** (name, default port, scheme, path, health endpoint,
editable fields). The operator binds a schema to a machine; the binding stores the actual
port.

```toml
# written by the ai module, visible and editable in the Devices tab
[machines.gpu-host.services.ollama]
provider = "ai"
port     = 11434
scheme   = "http"
exposure = "any"     # local | lan | tailnet | public | any
```

The core renders the edit form from the schema. A module never hardcodes a host or a
port: it asks for a compatible machine, then for an endpoint.

### 4. Endpoint resolution

```
resolve(machine, service, caller) -> url | ResolutionError
```

1. collect the machine's addresses, filtered by `service.exposure`;
2. order by: reachable from `caller` → operator priority → measured latency;
3. return `scheme://host:port/path`.

`ResolutionError` carries every candidate tried and the reason, so the UI can show
`192.168.1.20:11434 timeout` instead of a bare connection error. The "Test" button in the
UI always probes **from the server**, never from the browser.

### 5. Services are namespaced by providing module

The identity of a service is `(provider, id)`, displayed as its label. Two modules cannot
claim `ollama` on the same machine; binding is rejected with an explicit conflict.

### 6. Orphan bindings survive uninstall

When `ai` is uninstalled, the binding is kept (state is preserved) and shown as
*orphan: reinstall `ai`*. It is never resolved while orphaned, and reinstalling the module
recovers the previous port immediately.

### 7. SSH is optional

`[machines.<id>.ssh]` may be absent. A machine can be monitor-only, HTTP-only, or
reachable only through an agent. SSH presence is what grants `ssh:*` capability, and the
core never assumes it.

## Consequences

- One Devices tab, N fact sources; a provider contributes namespaced fields and never
  overwrites another provider's fields silently.
- The core is small: it stores intent, merges facts, and derives endpoints.
- Probes have a cost: facts carry a TTL, and `probe(force)` exists for the UI.
- The core must know the caller context (local, LAN, tailnet) to filter candidates. This
  is a small but real piece of networking logic in the core.
- `machines.toml` is machine-managed once the UI is used: unknown keys are preserved,
  comments are not. Hand editing remains supported, and the UI is not the only path.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| One all-knowing provider inside the core | Core must learn every protocol; community extension becomes impossible. |
| One provider per module, no contract | Duplicated SSH/address logic, scattered secrets, diverging device tabs. |
| A single `ip` field per machine | Cannot serve LAN and tailnet consumers at the same time. |
| Storing service ports in machine identity | Every new service requires a core schema change; a machine would carry ports nobody uses. |
| Resolving endpoints in the browser | The browser's network is not the server's; tests would lie. |
| Hardcoding `localhost` for co-located services | Breaks the container case and hides which interface is actually used. |

## Resolved

- **Resolution order**: the operator's order. `skyloft init` seeds `static` first.
- **Default `exposure`**: `any`. `lan` would silently break every caller arriving on the
  tailnet; sensitive services are tightened per binding instead.
- **Multiple bindings of one service per machine**: refused in v1, one binding per machine
  per service.
