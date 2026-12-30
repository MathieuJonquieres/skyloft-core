# Module format

Normative reference for `module.toml` and the module directory. An ADR explains *why*
([ADR-009](../adr/ADR-009-core-modules-and-sdk.md)); this document explains *what*.

The machine-readable schema is generated from the pydantic model in M1
(`skyloft module lint --dump-schema`). Until then, this table is the source of truth.

## Directory layout

```text
modules/<id>/
├─ module.toml            # manifest (required)
├─ README.md              # human documentation (required)
├─ LICENSE                # required for third-party modules
├─ backend/               # in-process Python package (optional)
│  ├─ main.py             # entry point exporting register(ctx)
│  └─ migrations/         # 0001_name.sql, … for the module's own DB (fix forward)
├─ ui/                    # React sources (optional)
│  ├─ src/
│  └─ dist/               # ESM bundle, built and shipped in the release
├─ scripts/               # shell/CLI helpers invoked by the module
├─ data/                  # static data only: fixtures, templates, seeds
├─ compose.yml            # compose fragment (container modules only)
└─ tests/
```

State lives outside the code, in `state/modules/<id>/`: `data.db` (created on install,
migrated from `backend/migrations/`, opened with `ctx.db()`) plus any file the module
writes there. Uninstall keeps it; `--purge` removes it. A module never opens the core
database. Data it can rebuild goes to `ctx.cache_dir` (`state/cache/modules/<id>/`, or the
disk named by `[server] cache`): never in a backup, emptied by `skyloft gc --cache`, removed
on uninstall. A container module finds the two at `/state` and `/cache`.

`data/` holds **data**, never libraries. Dependencies live in the manifest and are
installed into the module venv.

## Manifest

```toml
[module]
id          = "devices"
name        = "Devices"
version     = "0.1.0"
description = "Machine inventory: addresses, SSH, power, reachability."
license     = "MIT"
api         = "1"          # module API major version
sdk         = "^1.0"       # required SDK range
homepage    = "https://example.org/devices"

[entry]
runtime   = "python"                     # python | container
backend   = "backend.main:register"      # python only: the callable register(ctx)
dependencies = ["asyncssh>=2.14"]        # PEP 508, installed into modules/<id>/.venv
health    = "backend.main:health"        # optional: called before mounting
provider  = "backend.main:provider"      # required when provides.contracts is not empty
compose   = "compose.yml"                # container only

[provides]
contracts = ["devices.inventory@1.0"]    # implemented contracts (version optional)

[requires]
contracts = ["services.registry"]        # consumed contracts
skyloft   = "^1.0"

[permissions]
secrets = ["ssh:*"]                      # scoped secret reads
net     = ["tcp:22", "udp:9", "tcp:11434"]
fs      = ["state"]                      # only its own state dir
exec    = ["ssh", "tailscale", "systemctl"]
root    = false

[ui]
entry  = "ui/dist/index.js"
shared = ["react", "react-dom", "@skyloft/sdk"]
tabs   = [
  { id = "devices", label = "Devices", group = "main", icon = "server", order = 10 },
]

[settings]
schema = "settings.json"                 # generated form in the UI

[access]                                 # role floor per permission, enforced by the core
"devices:read"  = "guest"
"devices:power" = "admin"

[[services]]                             # services this module consumes
id     = "ollama"
label  = "Ollama"
scheme = "http"
port   = 11434
health = "/api/tags"
```

### Field reference

| Key | Required | Meaning |
|---|---|---|
| `module.id` | yes | lowercase kebab-case, unique, matches the directory name |
| `module.version` | yes | semver |
| `ui.tabs[].icon` | no | a name from the list below; another one shows a puzzle piece |
| `ui.tabs[].group` | no | heading in the menu; `main` comes first, the others in alphabetical order. `instance` puts the tab above the Inbox, for tools about the whole instance (a core before 1.2 shows it as a heading like any other) |
| `module.api` | yes | module API major; the core refuses an unknown major |
| `module.sdk` | yes | SDK version range. Caret ranges (`^1.0`) are accepted and translated to PEP 440 |
| `entry.runtime` | yes | `python` (in-process) or `container` |
| `entry.backend` | if python | reference to the callable `register(ctx)`, e.g. `backend.main:register` |
| `entry.dependencies` | no | PEP 508 requirements installed into the module's own venv at install time |
| `entry.health` | no | python: a no-argument callable, raising marks the module `failed`; container: an HTTP path probed every 30 s, failing shows `degraded` |
| `entry.provider` | if `provides` | reference to the object implementing the contracts |
| `entry.compose` | if container | compose fragment, merged into the generated file |
| `entry.upstream` | if container | `<service>:<port>` in the fragment; the core proxies `/api/m/<id>/…` to it |
| `provides.contracts` | no | contracts implemented |
| `requires.contracts` | no | contracts consumed, `name` or `name@^1.0` (accepted range; default `^<current major>.0`); providers are installed first |
| `requires.skyloft` | no | range of core versions, e.g. `^1.2`; another core refuses the module and says which side to upgrade |
| `permissions.*` | yes | declared capabilities; shown by `info`/`audit` |
| `access` | no | role floor per permission; undeclared routes are operator-only |
| `ui.entry` | if UI | ESM bundle, `react`/`react-dom` marked external |
| `ui.shared` | if UI | must include `react`, `react-dom`, `@skyloft/sdk` |
| `ui.tabs[]` | if UI | tab descriptors; `id` is prefixed by the module id at runtime |
| `settings.schema` | no | JSON schema for the generated settings form (4 field types max) |
| `services[]` | no | service schemas the module can bind to a machine |
| `jobs[]` | no | background job kinds: `id` (kebab-case), `timeout` (s, default 300), `attempts` (default 3); handler registered with `@ctx.job(id)`, queued with `ctx.enqueue(id, payload)`; progress with `job.progress(pct, message)`, streamed as `core.job.*` events to principals holding `<id>:jobs` |
| `public.paths` | no | route patterns of the module (e.g. `/share/{token}`) mounted without the guard; the module validates its token, the core throttles per token (first path parameter) or client address |
| `schedules[]` | no | `id`, `job` (from `jobs[]`), exactly one of `cron` (5 fields) or `every` (s), optional `tz` (IANA, default UTC) and `payload`; one-shot and dynamic schedules come from code (`ctx.schedule_once/every/cron`) |

### Icons

Tabs and the SDK's `<Icon name="…" />` share these [Lucide](https://lucide.dev/icons) names
(`scripts/vendor_icons.py`):

`activity`, `archive`, `arrow-left`, `arrow-right`, `bell`, `book-marked`, `bot`, `bug`,
`calendar`, `camera`, `chart-line`, `check`, `chevron-right`, `circle-alert`, `circle-play`,
`clipboard-list`, `clock`, `cloud`, `code`, `container`, `cpu`, `credit-card`, `database`,
`download`, `external-link`, `file`, `file-text`, `film`, `folder`, `folder-git-2`,
`gamepad-2`, `gauge`, `git-branch`, `globe`, `hard-drive`, `heart`, `history`, `home`, `image`,
`inbox`, `info`, `key-round`, `layout-dashboard`, `lightbulb`, `link`, `list`, `list-checks`,
`lock`, `mail`, `map-pin`, `menu`, `message-square`, `messages-square`, `mic`, `monitor`,
`monitor-cog`, `moon`, `music`, `network`, `package`, `panel-left`, `pencil`, `phone`, `plug`,
`plus`, `power`, `printer`, `puzzle`, `qr-code`, `radio`, `refresh-cw`, `rocket`, `router`,
`rss`, `save`, `scroll-text`, `search`, `send`, `server`, `settings`, `share-2`, `shield`,
`shopping-cart`, `smartphone`, `sparkles`, `square-terminal`, `star`, `sun`, `tag`, `terminal`,
`thermometer`, `ticket`, `timer`, `trash-2`, `trending-up`, `truck`, `tv`, `upload`, `user`,
`users`, `utensils`, `video`, `wallet`, `waypoints`, `wifi`, `wrench`, `zap`.

## Contracts

| Contract | Direction | Operations |
|---|---|---|
| `devices.inventory` | provided by a data provider | `list`, `get`, `probe`, `subscribe`, `action` |
| `services.registry` | provided by the core | `declare`, `bind`, `resolve`, `health` |

A module depends on a contract name, never on a module id. The core injects an
implementation when the module is registered.

## Lifecycle

```
install   verify → validate → venv → migrate → deploy → healthcheck → lock
boot      validate manifest → check lock → register → mount → healthcheck
failed    routes unmounted, tab hidden, doctor explains
uninstall reverse deps checked → stop → unmount → delete code → keep state
```

There is no `enable`/`disable`. "Turning a module off" is `uninstall`, which keeps state
and scoped secrets by default (`--purge` removes them).

## Packaging

A release contains only what runs:

```text
devices-0.1.0.tar.zst
  module.toml
  README.md  LICENSE
  backend/          (sources, no venv)
  ui/dist/          (built bundle only)
  scripts/  data/
  checksums.txt  signature.ed25519
```

`skyloft module pack` builds it; `skyloft registry publish` updates `registry.json`.
Left out by `pack`: caches and venvs anywhere, the author's top-level `dist/`, `tests/`,
`.github/`, `.gitignore`, `pyproject.toml`, `uv.lock`, and every `*.key` / `*.pem` file.

`skyloft module lint [dir] [--strict]` checks the manifest, the SDK range (must admit
this core, must have an upper bound), contracts and their versions, the UI (no bundled
React, imports only from the import map or relative), backend imports (`skyloft.sdk` and
`skyloft.contracts` only, never `modules.*`, never above the module root) and sizes
(10 MB per file, 25 MB total). Install and update run it again; an error blocks.

A new repository comes from `skyloft module new <id> [--template minimal|tab-job]`: the
manifest, backend, UI (tab-job), tests on `skyloft.testing.module_client`, CI and README.

## Reload semantics

- **In-process modules are mounted at boot.** A module added, edited, updated or removed
  while the core runs changes nothing until the core restarts; every boot imports the
  module code afresh. Lifecycle commands then restart the core themselves under a
  supervisor (systemd, a container with a restart policy), or set `restart_required`
  (shown by `/api/system/info`) when nothing would bring it back.
- **Container modules** start and stop on their own, without restarting the core:
  `skyloft module start|stop|logs <id>`. While stopped, their API answers 502
  `module_unavailable` and the rest keeps serving.

## Container modules

The core proxies `/api/m/<id>/…` to `entry.upstream` after its guard: a request needs
`<id>:access` (role floor in `[access]`, operator-only otherwise). The container gets the
caller in `X-Skyloft-Principal` (JSON `id`, `name`, `role`), `X-Request-ID` and
`X-Forwarded-Prefix`; client-sent `X-Skyloft-*` headers are dropped. Bodies stream both
ways. A container module cannot provide contracts in 1.0. `skyloft start` merges the
fragment and hardens it (see docs/guides/deploy.md).
- **Development:** `skyloft serve --reload`, run from the instance directory, restarts the
  process when a file under it changes, modules included. Never in production.

Budget: 50 in-process modules boot in under 2 s (`tests/test_startup.py`).

## Naming rules

- Module ids: `kebab-case`, no plurals-inconsistency (`devices`, not `device`/`devices`).
- Services: `(provider, id)` internally, `label` in the UI.
- Tables: modules use their own database; no table prefix needed.
- Files and folders in this repository are English, always.
