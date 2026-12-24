# Core completeness checklist

Normative. The core is 1.0 when every box is checked **and** the named test exists and
passes in CI. A module that needs something absent from this list means the list is
incomplete — add it here, implement it, test it, before 1.0
([ADR-015](../adr/ADR-015-core-first-and-sdk-freeze.md)). Work is tracked by numbered part
and step in [docs/plan/STATUS.md](../plan/STATUS.md); this file says *what*, the tracker
says *where we are*.

Legend: `[x]` shipped in M1a · `[ ]` required before 1.0 · **Fixture** = a module under
`tests/fixtures/`, never shipped.

## A. Runtime and isolation

- [x] Discover `modules/*/module.toml`, validate, report `path: field: message` + hint.
- [x] Refuse a directory whose name differs from `module.id`.
- [x] Import a module backend under its own package; two modules with `backend/` coexist.
- [x] Mount `/api/m/<id>` with a per-module guard; a broken module never stops the core.
- [x] Mark a module `failed` with a cause; unmount its routes; keep the rest serving.
- [x] Refuse two providers of the same contract; keep the first, name both.
- [x] Boot with zero modules.
- [ ] Load order by contract dependency; a missing provider produces the exact install hint.
- [ ] Container runtime: merge a compose fragment, health gate, logs, stop/start, no host
      port collision. **Fixture:** `container-fake`.
- [ ] In-process module isolation: a module crash in a route returns 500 for that module,
      not for the core. **Fixture:** `crash-fake`.
- [ ] Reload semantics documented and tested: in-process requires restart, container does
      not.
- [ ] Startup budget: 50 modules discovered in under 2 s when none is a container.

## B. Contracts

Each contract needs: a protocol, DTOs, an error model, a version, a fake provider, a fake
consumer, and conformance tests (happy path, provider down, timeout, partial data,
pagination where relevant).

| Contract | Direction | Status |
|---|---|---|
| `devices.inventory` | provider → core/consumers | protocol + DTOs sketched, fixtures pending |
| `services.registry` | core → modules | pending |
| `files.storage` | `drive` → consumers | spec written, protocol pending |
| `files.backend` | providers → `drive` | spec written, protocol pending |
| `ai.inference` | provider → consumers | pending |
| `voice.transcription` / `voice.synthesis` | provider → consumers | pending |
| `notifications.transport` | core → modules | pending |
| `backup.target` | providers → core engine | pending |
| `backup.engine` | core → CLI/modules | pending |
| `auth.provider` | `accounts` → core | pending (P11) |

- [ ] Contract resolution is caller-aware where the data is (`local|lan|tailnet|public`).
- [ ] A provider that raises a contract error produces a structured resolution error naming
      every candidate tried, never a traceback.
- [ ] Contract version negotiation: a consumer declaring `^1.0` refuses a `2.0` provider
      with an actionable message.
- [ ] No module can reach another module except through a contract (proven by a fixture that
      tries and fails).

## C. Identity and authorization

- [x] `Principal`, `Role` (`owner|admin|member|guest`), rank comparison.
- [x] `@permission("x")` on a route; undeclared route = operator-only (fail closed).
- [x] `[access]` role floors in `module.toml`, registered at load.
- [x] `/api/system/*` operator-only; `/api/health` public.
- [x] `trusted` mode resolver: synthetic owner, no user record, no login.
- [ ] `ctx.principal` available inside a handler without reading `request.state` manually.
- [ ] Fact visibility: a DTO field can be marked for a minimum role and is stripped by the
      core, not by the module (guest sees `up`, never an address or an SSH user).
- [ ] Per-user secrets: `secret()` resolves to the user scope when `accounts` is active,
      falls back to the instance scope in `trusted` mode.
- [ ] `authz.require(principal, permission)` usable from a job or a websocket, not only a
      route.
- [ ] Sessions and CSRF story defined for cookie-based auth (P11 depends on it).
- [ ] Audit records the principal for every mutating route and every secret access.

## D. Data

- [ ] Core SQLite: WAL, foreign keys, busy timeout, one connection per request scope.
- [ ] Transactional migration runner: ordered, idempotent, fails closed, records version.
- [ ] One database per module, created on install, backed up by the core engine.
- [ ] Secret store: encrypted at rest, master key from env or `state/secrets.key` (0600),
      per-module namespace, scope patterns enforced, rotation documented.
- [ ] Secret access is audited; listing returns names and metadata, never values.
- [ ] Secrets may carry an expiry date; the core warns ahead of it (UI, notification,
      `doctor`) and documents the rotation path.
- [ ] Backups: consistent snapshot of core DB + module DBs + state dirs, with a manifest of
      schema versions; restore refuses a future schema it cannot migrate.
- [ ] The last successful restore test is recorded; a reminder fires when it is too old.
- [ ] Quota accounting hooks (bytes per space, per module) available to modules.
- [ ] Garbage collection for orphan blobs and expired jobs, runnable from the CLI.

## E. Events, jobs, scheduling

- [ ] Event bus: publish from a module or the core, subscribe per principal/permission.
- [ ] SSE endpoint with heartbeat, reconnect (`Last-Event-ID`), and role-filtered events.
- [ ] WebSocket support for interactive streams (terminal, CRDT), with the same guard.
- [ ] Jobs: enqueue, retry with backoff, timeout, cancellation, idempotency key.
- [ ] Scheduler: cron, interval and one-shot `run_at`, persisted across restarts, visible
      in the UI.
- [ ] Notifications: a message carries a deep link (tab + object) and optional actions
      such as reply; quiet hours are enforced by the core, not by each module.
- [ ] Job events reach the UI (queued, running, failed, done) without polling.
- [ ] A job survives a core restart and resumes or fails with a reason, never disappears.

## F. HTTP surface

- [x] One origin, `/api/system/*`, `/api/m/<id>`, OpenAPI at `/api/docs`.
- [ ] Streaming responses and `Range` requests pass through the guard unchanged (video
      seek, large downloads).
- [ ] Upload limits, chunked bodies and timeouts configured centrally, not per module.
- [ ] Public route declaration (`[public] paths`) mounted without the guard; the module
      validates its own token; the core applies rate limiting and size limits.
- [ ] Webhook signature helper (HMAC + timestamp + replay window) in the SDK.
- [ ] Structured error envelope `{code, message, hint?, request_id}` for every 4xx/5xx.
- [ ] Request id propagated to logs, audit and the UI error toast.
- [ ] Reverse-proxy awareness: `X-Forwarded-Proto/Host`, correct absolute URLs, HTTPS
      detection for secure-context warnings.
- [ ] CORS off by default; no wildcard.
- [ ] Static assets for modules served from the module namespace with cache headers and
      immutable hashing.
- [ ] Rate limiting per principal and per public token, with a documented default.

## G. Web shell and UI SDK

- [ ] Shell served by the core, same origin, no build step at install time.
- [ ] Import map pinning `react`, `react-dom`, `@skyloft/sdk`; one React instance enforced.
- [ ] Runtime tab registry from `/api/system/modules`; group, order, icon, audience.
- [ ] Per-tab error boundary and loading state; a broken bundle cannot blank the shell.
- [ ] Lazy ESM loading and code splitting per tab; a tab is fetched on first open.
- [ ] UI SDK: `usePrincipal`, `usePermission`, `api` client (base URL, errors, retries),
      `useEvent`, `useJob`, `useSettings`, toast/dialog primitives.
- [ ] Design tokens and layout primitives so modules look native without importing the
      shell's internals.
- [ ] Mobile-first: navigation, touch targets, safe areas, upload from camera roll.
- [ ] PWA manifest + service worker caching the shell only; offline banner.
- [ ] A new shell build is detected and a reload is offered, never swapped silently.
- [ ] Audience filtering: a guest never receives the bundle of a tab they cannot open.
- [ ] Theme (light/dark) and accessibility baseline (focus, labels, contrast).

## H. CLI and deployment

- [ ] `skyloft init`: instance name, hostname, paths, optional remote, writes
      `skyloft.toml`.
- [ ] `skyloft make`: idempotent, `--dry-run`, generates Compose, builds, starts, health
      gate, prints the URL.
- [ ] `skyloft doctor`: Docker, Compose, ports, permissions, HTTPS/secure context, clock,
      disk space, backup age, module state — one line per check, exit code meaningful.
- [ ] `skyloft serve` (dev and prod), `--host`, `--port`, `--reload` only in dev.
- [ ] `skyloft module install/uninstall/update/list/info/audit`, `--dry-run`, `--purge`,
      `--trust`.
- [ ] `skyloft backup now/list/verify`, `skyloft restore <snapshot>`.
- [ ] Shell completion and `--json` on every read command.
- [ ] Exit codes documented and stable.
- [ ] Instance update reachable from the shell (admin only): same transaction as the CLI,
      health gate and rollback; the browser never gets a shell on the host.

## I. Lifecycle and distribution

- [x] Presence = installed; no enable flag anywhere.
- [ ] `skyloft.lock` written on install, committed, read on `make`; drift detected.
- [ ] Artifact verification: sha256 + Ed25519, trust levels (`official`, `community`,
      `--trust`), key rotation documented.
- [ ] Install transaction: verify → unpack to temp → validate manifest → venv → migrate →
      atomic move → register; failure leaves no partial module.
- [ ] Uninstall transaction: refuse if another module requires a provided contract; keep
      state by default; `--purge` explicit; restart only what is needed.
- [ ] Update: version range check, migration, rollback on failure, lockfile update.
- [ ] Code/state separation enforced: deleting `modules/<id>/` never deletes
      `state/modules/<id>/`.
- [ ] Orphan detection: a service binding or contract requirement with no provider is shown,
      never silently dropped.
- [ ] Registry client with a local cache and a documented offline mode.

## J. Observability and audit

- [ ] Structured logs with module id, request id, principal, duration.
- [ ] `/api/health` (liveness) and `/api/system/ready` (readiness: DB, modules, jobs).
- [ ] Per-module health and last error surfaced in `/api/system/modules` and the UI.
- [ ] Audit log queryable by principal, module, action, date; export as JSON.
- [ ] Metrics endpoint (counters, gauges) optional and off by default, no telemetry.
- [ ] Doctor explains a failed module in one sentence plus the command to fix it.

## K. Authoring and conformance

- [x] `skyloft module new` scaffolds manifest, backend, UI, tests, CI, README.
- [x] `module lint`: manifest schema, SDK range, unknown contracts, bundled React, missing
      permissions, oversized bundle, forbidden imports (`skyloft.core.*`).
- [x] Conformance kit importable by a module author: `pytest` fixtures for each contract.
- [x] Authoring guide: one document, from empty folder to signed release, including the
      "no account exists" constraint and the public-route pattern.
- [x] SDK reference generated from the source, versioned with the SDK.
- [x] Two example modules in the template repository: one minimal, one with a tab + job.

## L. Compatibility and upgrade

- [ ] `api` major check at load with an actionable message.
- [ ] SDK range check at load (caret ranges translated); unsatisfiable range refuses.
- [x] Upgrade test: instance with modules on N boots on N+1, state intact, `doctor` clean.
- [x] Downgrade test and documented procedure.
- [ ] Deprecation policy: warning for one minor, removal at the next major.
- [ ] Core supports N and N-1 API majors simultaneously.

## M. Security baseline

- [x] Threat model written: untrusted module, untrusted network, stolen token, malicious
      upload, path traversal, SSRF from a module, secret exfiltration.
- [x] Path traversal impossible in every file API (drive, static assets, state dirs).
- [x] SSRF guard available to modules (deny link-local, loopback unless declared).
- [x] Upload: MIME sniffing, size limit, filename sanitisation, no execution from the
      upload directory.
- [x] Secrets never logged, never returned by an API, never in an error message.
- [x] Dependency audit in CI; pinned lockfile.
- [x] Public routes rate limited and replay-protected.
- [ ] Container modules run non-root, read-only root where possible, no host network by
      default.

## Deliberately out of scope for 1.0

- Multi-instance federation, clustering, database replication.
- A marketplace with ratings, reviews or payments.
- Native clients, desktop sync folders, offline-first editing.
- A generic workflow engine, a second package ecosystem, hot reload in production.
- Email delivery (invitations use links and notifications).
