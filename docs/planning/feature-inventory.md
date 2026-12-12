# Feature inventory: v1 → core or module

Every feature of the private v1 instance must exist in v2, and the question for each is
only: **core or module, and behind which contract?**

Goal: at core 1.0, the core contains no concrete feature — only plumbing and
contracts. The list below is the scope of that migration; anything not listed is either
plumbing or out of scope.

## Placement

| v1 feature | v2 placement | Provides / requires |
|---|---|---|
| Hub shell: groups, tabs, layouts | **core** | tabs declared by modules; layouts are shell state |
| Settings (app, machines editor, preferences) | **core** | forms generated from module `settings.schema` |
| Health (`/api/health`, doctor) | **core** | — |
| Notifications (ntfy, web push) | **core** | provides `notifications.transport` |
| Backup engine (snapshot, retention, verify) | **core** | provides `backup.engine` |
| Devices: status, SSH, WoL, power | module `devices` | provides `devices.inventory` |
| Chat: conversations, voice input, trash | module `chat` | requires `ai.inference`, `voice.transcription`, `files.storage` |
| AI routing: Ollama, assistant, Claude | module `ai` | provides `ai.inference`; requires `devices.inventory`, `services.registry` |
| Voice: STT, TTS, model selection | module `voice` | provides `voice.transcription`, `voice.synthesis` |
| Alerts: rules, history, phone call | module `alerts` | requires `notifications.transport` |
| Backup destinations (USB, restic remote) | module `backup-restic` | provides `backup.target` |
| GitHub: repos, kanban, Renovate | module `github` | requires `secrets` (user-scoped PAT) |
| Projects: clone, list, per-project state | module `projects` | requires `files.storage`, `github` |
| Agents: Orca, Claude Code, resume | module `agents` | requires `devices.inventory`, `files.storage` |
| IDE: code-server, minimal editor | module `ide` | requires `files.storage` |
| Cloud drive: upload, browse, preview, share | module `drive` | provides `files.storage`; optional `files.backend` |
| Remote file backends: S3, WebDAV, Drive | modules `storage-s3`, `storage-webdav`, `storage-gdrive` | provides `files.backend` |
| Sync: CRDT documents | module `sync` | requires `files.storage` |
| Play: Parsec launch, desktop switch | module `play` | requires `devices.inventory` |
| Accounts: login, roles, shared dashboard | module `accounts` (P11) | provides `auth.provider` |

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
| `devices.inventory` | `devices` | `ai`, `agents`, `play`, `alerts` |
| `services.registry` | core | `ai`, `chat`, `devices` |
| `files.storage` | `drive` | `ide`, `projects`, `agents`, `sync`, `chat` |
| `files.backend` | `storage-s3`, `storage-webdav`, `storage-gdrive` | `drive` |
| `ai.inference` | `ai` | `chat`, `agents` |
| `voice.transcription` / `voice.synthesis` | `voice` | `chat` |
| `notifications.transport` | core | `alerts`, `accounts`, `agents` |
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
| P8 | `agents`, `ide` | the heaviest processes, first container modules |
| P9 | `sync`, `play` | small and independent |
| P10 | `alerts` | last, because a notification bug during a migration is worst possible |
| P11 | `accounts` | multi-user, shared dashboard, passkeys |

## Out of scope

- Multi-instance federation or database replication.
- A public marketplace with ratings and reviews.
- Native clients (ADR-013).
- Email delivery (invitations use links and ntfy).
