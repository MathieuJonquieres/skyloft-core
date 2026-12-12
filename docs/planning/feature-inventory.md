# Feature inventory: v1 → core or module

Every feature of the private v1 instance must exist in v2, and the question for each is
only: **core or module, and behind which contract?**

Goal: at the end of M5, the core contains no concrete feature — only plumbing and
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
| Accounts: login, roles, shared dashboard | module `accounts` (M7) | provides `auth.provider` |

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
| `auth.provider` | `accounts` (M7) | core auth |

A contract is the only way two modules interact. If module A needs something from module
B, the answer is a contract name, added to the SDK — never an import.

## Migration order (M5)

Ordered so each step is verifiable by `uninstall` → `install` without losing state:

1. `devices` — the pilot, proves addresses, endpoints, SSH secrets, WoL actions.
2. `drive` — the cloud interface: upload, browse, download, share, trash. Unblocks
   everything that touches files. Local backend first, `storage-s3` right after.
3. `ai` + `voice` — inference and speech, first real consumers of `devices` and services.
4. `chat` — the first feature that consumes three contracts at once.
5. `backup-restic` — proves the core engine against a real remote.
6. `github`, `projects` — external APIs and user-scoped secrets.
7. `agents`, `ide` — the heaviest processes, first container modules.
8. `sync`, `play` — small and independent.
9. `alerts` — last, because a notification bug during a migration is worst possible.

## Out of scope

- Multi-instance federation or database replication.
- A public marketplace with ratings and reviews.
- Native clients (ADR-013).
- Email delivery (invitations use links and ntfy).
