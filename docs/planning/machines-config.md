# Machine configuration and endpoint resolution

Normative reference for `machines.toml`. Decision record:
[ADR-010](../adr/ADR-010-device-data-contract.md).

## Principles

1. A machine has an **ordered list of address candidates**, not one IP.
2. Tailscale is **one option among others**, never required.
3. SSH is optional: a machine can be HTTP-only or monitor-only.
4. **Ports belong to modules**, not to machine identity.
5. Nothing in the codebase contains an address literal: consumers ask for an endpoint.

## File

`machines.toml` lives at the deployment root, next to `skyloft.toml` and `skyloft.lock`.
It is created by `skyloft init` and edited by the operator, through the UI or by hand.

Once the UI is used, the file is machine-managed: unknown keys and values are preserved,
comments are not. Hand editing stays supported.

```toml
[machines.gpu-host]
label        = "GPU workstation"
capabilities = ["ssh", "wol", "power"]

# Ordered: first reachable wins. Any mix, any count.
[[machines.gpu-host.addresses]]
kind  = "static"
value = "192.168.1.20"

[[machines.gpu-host.addresses]]
kind  = "magicdns"
value = "gpu-host"          # only used if Tailscale is present

[machines.gpu-host.ssh]     # optional
user = "operator"
port = 22
key  = "gpu-host"           # secret reference, never a path

[machines.home-server]
label = "Home server"
[[machines.home-server.addresses]]
kind  = "static"
value = "192.168.1.10"
# no ssh block: monitor-only
```

### Address kinds

| Kind | Value | Notes |
|---|---|---|
| `static` | IPv4 / IPv6 literal | typed by the operator, no resolution |
| `hostname` | DNS name or `/etc/hosts` entry | resolved at probe time |
| `magicdns` | Tailscale DNS name | ignored when Tailscale is absent |
| `tailscale` | `100.x` address | used as-is, no lookup |
| `mdns` | `.local` name | requires mDNS resolution on the host |
| `public` | FQDN behind a proxy | last resort, usually for remote-only machines |

Duplicate `(kind, value)` pairs are rejected. A machine with no address is valid but
always resolved as unreachable, with an explicit reason.

### Defaults

| Field | Default |
|---|---|
| `label` | the machine id |
| `capabilities` | `["ssh"]` if an `ssh` block exists, else `[]` |
| `ssh.port` | `22` |
| `ssh.key` | machine id |

## Services

Declared by modules, bound to machines by the operator.

```toml
[machines.gpu-host.services.ollama]
provider = "ai"        # module that declared the schema
port     = 11434       # default comes from the schema, editable here
scheme   = "http"
path     = ""
exposure = "any"       # local | lan | tailnet | public | any
```

Rules:

- key `ollama` is the service id from the module's `[[services]]` block;
- `(provider, id)` must be unique per machine; a second binding is rejected as a
  conflict;
- if the provider module is not installed, the binding is **orphaned**: kept, shown,
  never resolved;
- `exposure` filters address candidates before resolution.

## Resolution

```
resolve(machine_id, provider, service_id, caller) -> Endpoint | ResolutionError
```

1. Load the machine; if unknown → `unknown_machine`.
2. Load the binding; if orphaned → `service_unavailable` (reinstall hint).
3. Candidates = addresses allowed by `exposure`:
   - `local` → loopback only (co-located services);
   - `lan` → `static`, `hostname`, `mdns` that are not tailnet addresses;
   - `tailnet` → `magicdns`, `tailscale`;
   - `public` → `public`;
   - `any` → all.
4. Order: reachable-from-`caller` first, then operator order, then measured latency.
5. Return `scheme://host:port/path`.

### Caller context

`caller` is derived by the core, not by the browser:

| Caller | Typical case |
|---|---|
| `local` | the core itself talking to a co-located service |
| `lan` | the core reaching a machine on the same subnet |
| `tailnet` | a device on the tailnet requesting through the core (mobile) |
| `public` | anything arriving through the public proxy |

Same machine, different callers, different URLs — this is the whole point of the
candidate list.

### Errors

`ResolutionError` is structured, never a bare exception:

```json
{
  "code": "unreachable",
  "machine": "gpu-host",
  "service": "ai/ollama",
  "tried": [
    { "address": "192.168.1.20", "port": 11434, "reason": "timeout after 2s" },
    { "address": "gpu-host", "reason": "name not resolved (no Tailscale)" }
  ]
}
```

The UI renders this list verbatim. A failure must always answer "which address, why".
Codes: `unknown_machine`, `service_unavailable` (no binding, orphaned, or undeclared
service), `unreachable` (with `tried`). Implemented by `skyloft/core/services.py`; the
operator sees every binding and its state at `/api/system/services` and in `doctor`.

## Facts (read-only)

Providers contribute namespaced facts. The core merges; it never overwrites silently.

```json
{
  "id": "gpu-host",
  "sources": {
    "devices": { "reachable": true, "latency_ms": 12, "ssh_ok": true },
    "ai":      { "models": ["llama3:8b"] },
    "hardware": { "gpu": "RX 9060 XT", "vram_gb": 16 }
  },
  "ttl_s": 15,
  "observed_at": "2026-12-12T19:40:00Z"
}
```

A losing field on conflict is preserved as `"field@source"`, so nothing disappears.

## UI contract (Devices tab)

- **Addresses**: rows of `kind / value / test / up / down`, with latency and ✓/✗ per row.
- **SSH**: collapsible block, off by default when absent.
- **Services**: one row per installed service on that machine, port editable, test button.
- **Facts**: read-only block, with the source of each field.
- **Test** probes from the server and shows the same structured error as the API.

## Compatibility

Changing this file format is a breaking change for operators and requires a migration
command (`skyloft migrate-config`), documented in the changelog.
