# P20 — Module track

Goal: migrate every v1 feature, one independent release at a time, without touching the
core. All steps are blocked until P10-05. Each step is expanded into its own numbered
part when it starts.

### P20-01 ⬜ `devices` — pilot (deps: P10-05)
- **Do**: addresses, caller-aware resolution, SSH scoped secret, WoL, facts.
- **Verify**: LAN vs tailnet endpoints for the same service; structured resolution error.
- **Notes**: First real module; proves the contracts against reality.

### P20-02 ⬜ `drive` — cloud interface (deps: P10-05)
- **Do**: tree, resumable upload, ranged download, trash, versions, share links, local backend.
- **Verify**: the seven acceptance criteria in [drive.md](../planning/drive.md).
- **Notes**: Unblocks chat, projects, agents, IDE.

### P20-03 ⬜ `storage-s3` — first remote backend (deps: P20-02)
- **Do**: `files.backend` on S3-compatible, proxied, no presigned URL to the browser.
- **Verify**: backend switch verifies every checksum and keeps the tree.
- **Notes**: R2, B2, MinIO, Scaleway.

### P20-04 ⬜ `ai` + `voice` (deps: P20-01)
- **Do**: `ai.inference` (Ollama, Claude), `voice.transcription`/`synthesis`.
- **Verify**: model on a machine chosen from hardware facts; streaming response.
- **Notes**: First consumers of `devices.inventory` and `services.registry`.

### P20-05 ⬜ `chat` (deps: P20-02, P20-04)
- **Do**: conversations, streaming, attachments, voice input, trash.
- **Verify**: one message streams end to end; attachment lands in the drive.
- **Notes**: First module consuming three contracts at once.

### P20-06 ⬜ `backup-restic` (deps: P10-05)
- **Do**: `backup.target` via restic, encrypted, retention, schedule.
- **Verify**: `skyloft backup verify` against a real remote.
- **Notes**: Never the same bucket as the drive.

### P20-07 ⬜ `github` + `projects` (deps: P20-02)
- **Do**: repos, kanban, webhooks, per-user PAT, clone into the drive.
- **Verify**: two users never see each other's token (with accounts installed).
- **Notes**: Webhook signature from P07-04.

### P20-08 ⬜ `agents` + `ide` (deps: P20-01, P20-02)
- **Do**: Orca/Claude Code sessions, PTY over websocket, code-server.
- **Verify**: a terminal survives a tab switch; container module stops cleanly.
- **Notes**: Heaviest processes; first container modules.

### P20-09 ⬜ `sync` + `play` (deps: P20-01, P20-02)
- **Do**: CRDT documents over websocket, Parsec launch, desktop switch.
- **Verify**: two browsers converge; wake then launch works from a phone.
- **Notes**: Small and independent.

### P20-10 ⬜ `alerts` (deps: P20-01, P10-05)
- **Do**: rules, history, notification transport, optional phone call.
- **Verify**: a rule fires once, is delivered, and is recorded.
- **Notes**: Last, because a notification bug during a migration is worst.

### P20-11 ⬜ `accounts` — multi-user (deps: P10-05, P06-01, P07-03)
- **Do**: login, sessions, invitations, passkeys, OIDC, shared dashboard.
- **Verify**: guest sees status only; uninstall demotes to `trusted` and keeps users.
- **Notes**: Post-1.0 by design; the seam already exists (P01-04, P02-03).

### P20-12 ⬜ `terminal` (deps: P20-01)
- **Do**: numbered shells kept open on a machine, shared between devices, over a WebSocket;
  one key per device, checked by the machine and not by the hub.
- **Verify**: a phone cut mid-command finds its shell again; a revoked device is closed at once.
- **Notes**: The hub relays messages it cannot sign: a stolen session opens no shell.

### P20-13 ⬜ `runner` + `docker` (deps: P20-07)
- **Do**: local CI jobs with estimated duration, on-demand builds and history; containers,
  images and logs.
- **Verify**: the tab badge follows the queue; a public repository is refused a local runner.
- **Notes**: Builds go to `ctx.cache_dir`.

### P20-14 ⬜ `stats` + `info` (deps: P20-01)
- **Do**: power, CPU, memory, temperature, network and disk history; command reference.
- **Verify**: one year of samples stays under a fixed size; sampling survives a restart.
- **Notes**: First user of supervised background tasks.

### P20-15 ⬜ `gateway` + `network` + `android` (deps: P20-02, P20-07)
- **Do**: public APIs of projects with keys and rights, private network overview, emulator.
- **Verify**: a key never reaches the project; a read-only key is refused a write.
- **Notes**: Rows of the inventory that had no step yet.
