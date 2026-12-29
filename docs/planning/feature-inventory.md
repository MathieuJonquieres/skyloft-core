# Feature inventory: v1 → core or module

Every feature of the private v1 instance must exist in v2, and the question for each is
only: **core or module, and behind which contract?**

Goal: at core 1.0, the core contains no concrete feature — only plumbing and
contracts. The list below is the scope of that migration; anything not listed is either
plumbing or out of scope.

## Placement

| v1 feature | v2 placement | Provides / requires |
|---|---|---|
| Hub shell: groups, tabs, layouts, reload offer after an update | **core** | tabs declared by modules; layouts are shell state |
| Settings (app, machines editor, preferences) | **core** | forms generated from module `settings.schema` |
| Health (`/api/health`, doctor) | **core** | — |
| Notifications (ntfy, web push, quiet hours, deep link + reply) | **core** | provides `notifications.transport` |
| Backup engine (snapshot, retention, verify, restore-test reminder) | **core** | provides `backup.engine` |
| Secret rotation (expiry date, reminder) | **core** | part of the secret store |
| Update the instance from the hub (v1 "Deploy" button) | **core** | same transaction as the CLI update |
| Devices: status, SSH, WoL, shutdown and OS switch per system | module `devices` | provides `devices.inventory` |
| Chat: conversations, voice input, images, draft, bulk delete, trash | module `chat` | requires `ai.inference`, `voice.transcription`, `files.storage` |
| AI routing: Ollama, assistant (named in settings), Claude | module `ai` | provides `ai.inference`; requires `devices.inventory`, `services.registry` |
| Voice: STT, TTS, model selection, optional external STT | module `voice` | provides `voice.transcription`, `voice.synthesis` |
| Alerts: rules, history, phone call, reply to a waiting agent | module `alerts` | requires `notifications.transport` |
| Backup destinations (USB, restic remote) | module `backup-restic` | provides `backup.target` |
| GitHub: repos, kanban, issue/PR reader, PR create/merge/close, branch merge, Renovate | module `github` | provides `vcs.remote`; requires `secrets` (user-scoped PAT) |
| Projects: clone, list, new repository, status against the remote, pull | module `projects` | provides `projects.workspace`; requires `files.storage`, `vcs.remote` |
| Agents: project chat (Claude Code in the project folder), Orca, usage credits, resume, skills and rules | module `agents` | requires `projects.workspace`, `vcs.remote`, `notifications.transport`, `devices.inventory`; optional `voice.transcription` |
| IDE: code-server, minimal editor | module `ide` | requires `files.storage` |
| Cloud drive: upload, browse, preview, share | module `drive` | provides `files.storage`; optional `files.backend` |
| Remote file backends: S3, WebDAV, Drive | modules `storage-s3`, `storage-webdav`, `storage-gdrive` | provides `files.backend` |
| Sync: CRDT documents | module `sync` | requires `files.storage` |
| Play: Parsec launch, desktop switch | module `play` | requires `devices.inventory` |
| Docker: containers, images, logs | module `docker` | — (host Docker socket, container runtime) |
| Runner: local CI jobs, rerun jobs refused by the forge, on-demand builds and their history | module `runner` | requires `vcs.remote`, `projects.workspace` |
| Android: server emulator, install a project build | module `android` | requires `projects.workspace` |
| Gateway: public APIs of projects, per-project keys and rights, access log, app storage | module `gateway` | requires `projects.workspace`, `files.storage` |
| Network: machines and public funnels of the private network | module `network` | requires `devices.inventory` |
| Terminal: numbered shells kept open on a machine, one key per device | module `terminal` | requires `devices.inventory` |
| Stats: power, CPU, memory, temperature, network and disk history | module `stats` | optional `devices.inventory` |
| Info: searchable command reference with copy buttons | module `info` | — |
| Accounts: login, roles, shared dashboard | module `accounts` (P11) | provides `auth.provider` |

## v1 delta up to 2026-12-18

v1 kept moving after this inventory was written. What it changes here:

- **Project chat** (Claude Code run in the project folder on the server, permission and
  question cards, status bar with stop, per-conversation rights, branch choice, images,
  dictation, automatic resume after a restart or a usage limit) is the core of `agents`.
  It needs a one-shot `run_at` schedule (resume at the limit reset) and notifications with
  a deep link to the waiting conversation: both are now core items in the gate.
- `projects` and `agents` no longer name `github`: they use the new `vcs.remote` and
  `projects.workspace` contracts, so another forge can replace GitHub.
- Secret expiry, restore-test reminder, update from the hub and the reload offer after an
  update are core: they are listed in [core-completeness](core-completeness.md).
- Sleep was dropped from the devices actions; shutdown and OS switch replace it.
- Abandoned in v1, not carried over: semantic cache, in-app call screen.

## Decided: never public

An instance answers on a private network only
([ADR-016](../adr/ADR-016-private-network-only.md)). `gateway`, `network` and the share links
of `drive` are planned within that limit; v1's public funnels do not carry over.

## v1 delta up to 2026-12-24

- New hub tabs map to new modules: `docker`, `runner`, `android`, `gateway`, `network`
  (rows above). None needs a new core concern.
- Gateway keys (copy, rotate, never forwarded to the project) use the scoped secret store;
  its access log is a module table, not the core audit.
- Skills and repository tabs (Markdown reader) belong to `agents` and `projects`.
- Chat additions (Markdown, attachments of any type, context size, message time, compact
  phone layout, per-agent credit caps) belong to `chat` and `agents`.
- Project colour, pin and hide are per-user preferences of `projects` (core settings).
- Opening external links on a chosen PC is a `devices` action.
- Server memory per service and project is read through `services.registry` by
  `devices`; the core only reports its own process.
- Thin themed scrollbars: done in the shell stylesheet.
- No mention of an assistant in generated commits, PRs or releases: an `agents` setting.

## v1 delta up to 2026-12-27

New modules (rows above): `terminal`, `stats`, `info`. Extended ones: `runner` (Windows and
macOS builds, estimated duration, build history), `agents` (rules shared by every project,
state of each project), `projects` (last change first), `drive` (a view on the projects).

This time v1 also showed what a module could **not** do with the core. Each gap is a step
and a line of the [gate](core-completeness.md), closed before the freeze:

| v1 feature | What the core lacked | Step |
|---|---|---|
| Counters in the menu (running jobs, waiting chats) | a module could not put a badge on its tab | P03-08 |
| "Reply" on an alert opens the conversation | a link below a tab (`#/m/<id>/<tab>/<object>`) did not open | P03-08 |
| Copy button on scripts and commands | no shared primitive, so each module would write one | P03-08 |
| Files opened from the hub are isolated | an uploaded page served inline could run scripts in the shell's origin | P07-08 |
| Sampling every 10 s, runner watcher, long-lived agents | jobs only: no supervised long-running task | P05-08 |
| Builds on the slow disk, left out of backups | no place for data that can be rebuilt | P04-07 |
| Deploy dialog names only what is not installed yet | nothing told that `skyloft start` must run again | P08-12 |

No core change is needed for the rest:

- **Terminal keys.** The key pair lives in the browser and the machine that owns the shell
  checks the signature, so the hub alone can never open one. The core only relays a
  WebSocket, which it already does (gate E).
- **Recovery on another PC.** v1 is managed from a laptop and needs a kit to replace it. An
  instance here is managed from its own root: a snapshot plus the master key is the kit.
- **CI on the owner's runner** is for private repositories only. This repository's workflow
  uses it while private and moves to the forge's machines by itself once public.

## Decided: the Sky phone app stays outside

v1 now ships a native Android app ("Sky": offline wake word, window over the lock screen,
voice exchange with the hub, voice tasks for Claude Code). Decision (2026-12-19): it is a
companion outside the product, and [ADR-013](../adr/ADR-013-browser-only-client.md) stands.
Its server side (voice task endpoint, transcription) belongs to `agents` and `voice`.

## What stays in the core, and why

Seven concerns only, each because it is cross-cutting or because a module must not be able
to enforce it:

1. **Module loader and registry** — can't be a module.
2. **Secrets, scoped** — a module that can read every secret is a key giveaway.
3. **Identity seam and authorization** — enforcement must be unbypassable (ADR-012).
4. **Events (SSE) and jobs** — every module needs them; one scheduler, not twelve.
5. **Core DB, migrations, audit** — one authority, one backup root.
6. **HTTP proxy and route namespacing** — one origin, one auth middleware, one Caddy.
7. **CLI and generated deployment** — the product's entry point.

Everything else is a module. If a "feature" cannot be expressed as a module, that is a
sign the contract inventory is missing an entry, not that the core should absorb it.

## Contracts

| Contract | Provided by | Consumed by |
|---|---|---|
| `devices.inventory` | `devices` | `ai`, `agents`, `play`, `alerts`, `terminal`, `stats` |
| `services.registry` | core | `ai`, `chat`, `devices` |
| `files.storage` | `drive` | `ide`, `projects`, `sync`, `chat` |
| `projects.workspace` | `projects` | `agents`, `ide` |
| `vcs.remote` | `github` | `projects`, `agents` |
| `files.backend` | `storage-s3`, `storage-webdav`, `storage-gdrive` | `drive` |
| `ai.inference` | `ai` | `chat`, `agents` |
| `voice.transcription` / `voice.synthesis` | `voice` | `chat` |
| `notifications.transport` | core | `alerts`, `accounts`, `agents`, core reminders |
| `backup.target` | `backup-restic` | core backup engine |
| `auth.provider` | `accounts` (P11) | core auth |

A contract is the only way two modules interact. If module A needs something from module
B, the answer is a contract name, added to the SDK — never an import.

## Build order

The core is finished first ([ADR-015](../adr/ADR-015-core-first-and-sdk-freeze.md), and
the [completeness checklist](core-completeness.md) is the gate). Modules start at core
1.0 and are released independently, in this order:

| # | Module | Why now |
|---|---|---|
| P1 | `devices` | validates addresses, resolution and scoped secrets against reality |
| P2 | `drive` | the cloud interface; unblocks everything that touches files |
| P3 | `storage-s3` | the first remote `files.backend` |
| P4 | `ai` + `voice` | first real consumers of `devices` and `services.registry` |
| P5 | `chat` | first module consuming three contracts at once |
| P6 | `backup-restic` | proves the backup engine against a real remote |
| P7 | `github`, `projects` | external APIs and user-scoped secrets |
| P8 | `agents`, `ide`, `terminal` | the heaviest processes, first container modules |
| P9 | `sync`, `play`, `stats`, `info` | small and independent |
| P10 | `alerts` | last, because a notification bug during a migration is worst possible |
| P11 | `accounts` | multi-user, shared dashboard, passkeys |

## Out of scope

- Multi-instance federation or database replication.
- A public marketplace with ratings and reviews.
- Native clients (ADR-013).
- Email delivery (invitations use links and ntfy).
