# Core completeness checklist

Normative. The core is 1.0 when every box is checked **and** the named test exists and
passes in CI. A module that needs something absent from this list means the list is
incomplete — add it here, implement it, test it, before 1.0
([ADR-015](../adr/ADR-015-core-first-and-sdk-freeze.md)). Work is tracked by numbered part
and step in [docs/plan/STATUS.md](../plan/STATUS.md); this file says *what*, the tracker
says *where we are*.

Legend: `[x]` shipped, with the proving tests in brackets · `[ ]` required before 1.0,
with the plan step that delivers it after the arrow · **Fixture** = a module under
`tests/fixtures/`, never shipped.

## A. Runtime and isolation

- [x] Discover `modules/*/module.toml`, validate, report `path: field: message` + hint.
- [x] Refuse a directory whose name differs from `module.id`.
- [x] Import a module backend under its own package; two modules with `backend/` coexist.
- [x] Mount `/api/m/<id>` with a per-module guard; a broken module never stops the core.
- [x] Mark a module `failed` with a cause; unmount its routes; keep the rest serving.
- [x] Refuse two providers of the same contract; keep the first, name both.
- [x] Boot with zero modules.
- [x] Load order by contract dependency; a missing provider produces the exact install hint. (test_conformance, test_loader)
- [x] Container runtime: merge a compose fragment, health gate, logs, stop/start, no host
      port collision. **Fixture:** `container-fake`. (test_container_runtime,
      test_deploy, proved on the VM)
- [x] In-process module isolation: a module crash in a route returns 500 for that module,
      not for the core. **Fixture:** `crash-fake`. (test_error_envelope, test_conformance)
- [x] Reload semantics documented and tested: in-process requires restart, container does
      not. (test_startup, test_container_runtime)
- [x] Startup budget: 50 modules discovered in under 2 s when none is a container. (test_startup)

## B. Contracts

Each contract needs: a protocol, DTOs, an error model, a version, a fake provider, a fake
consumer, and conformance tests (happy path, provider down, timeout, partial data,
pagination where relevant).

| Contract | Direction | Status |
|---|---|---|
| `devices.inventory` | provider → core/consumers | 1.0: protocol, DTOs, errors, fact visibility; fakes + conformance |
| `services.registry` | core → modules | 1.0: core provider over `machines.toml`, per-caller, structured errors |
| `files.storage` | `drive` → consumers | 1.0 protocol and DTOs; provider is P20-02 |
| `files.backend` | providers → `drive` | 1.0 protocol and DTOs; provider is P20-03 |
| `ai.inference` | provider → consumers | 1.0: protocol, DTOs, errors; fake + conformance |
| `voice.transcription` / `voice.synthesis` | provider → consumers | 1.0 protocol and DTOs |
| `notifications.transport` | core → modules | 1.0 protocol; provided by the core (inbox, SSE, actions, quiet hours) |
| `backup.target` | providers → core engine | 1.0 protocol and DTOs |
| `backup.engine` | core → CLI/modules | the core engine and CLI (P04-04, P08-08) |
| `auth.provider` | `accounts` → core | 1.0 protocol; provider is P11 |

- [x] Contract resolution is caller-aware where the data is (`local|lan|tailnet|public`). (test_contracts_versioned)
- [x] A provider that raises a contract error produces a structured resolution error naming
      every candidate tried, never a traceback. (test_services_registry)
- [x] Contract version negotiation: a consumer declaring `^1.0` refuses a `2.0` provider
      with an actionable message. (test_contracts_versioned)
- [x] No module can reach another module except through a contract (proven by a fixture that
      tries and fails). (test_lint, test_sdk_surface)

## C. Identity and authorization

- [x] `Principal`, `Role` (`owner|admin|member|guest`), rank comparison.
- [x] `@permission("x")` on a route; undeclared route = operator-only (fail closed).
- [x] `[access]` role floors in `module.toml`, registered at load.
- [x] `/api/system/*` operator-only; `/api/health` public.
- [x] `trusted` mode resolver: synthetic owner, no user record, no login.
- [x] `ctx.principal` available inside a handler without reading `request.state` manually. (test_principal_secrets)
- [x] Fact visibility: a DTO field can be marked for a minimum role and is stripped by the
      core, not by the module (guest sees `up`, never an address or an SSH user). (test_contracts_versioned)
- [x] Per-user secrets: `secret()` resolves to the user scope when `accounts` is active,
      falls back to the instance scope in `trusted` mode. (test_principal_secrets)
- [x] `authz.require(principal, permission)` usable from a job or a websocket, not only a
      route. (test_principal_secrets)
- [x] Sessions and CSRF story defined for cookie-based auth (P11 depends on it). (ADR-012 §7, accounts-and-permissions)
- [x] Audit records the principal for every mutating route and every secret access. (test_audit)

## D. Data

- [x] Core SQLite: WAL, foreign keys, busy timeout, one connection per request scope. (test_db)
- [x] Transactional migration runner: ordered, idempotent, fails closed, records version. (test_db)
- [x] One database per module, created on install, backed up by the core engine. (test_module_db, test_backup)
- [x] Secret store: encrypted at rest, master key from env or `state/secrets.key` (0600),
      per-module namespace, scope patterns enforced, rotation documented. (test_secrets, test_principal_secrets; docs/guides/secrets.md)
- [x] Secret access is audited; listing returns names and metadata, never values. (test_audit, test_secrets)
- [x] Secrets may carry an expiry date; the core warns ahead of it (UI, notification,
      `doctor`) and documents the rotation path. (test_secrets, test_principal_secrets)
- [x] Backups: consistent snapshot of core DB + module DBs + state dirs, with a manifest of
      schema versions; restore refuses a future schema it cannot migrate. (test_backup)
- [x] The last successful restore test is recorded; a reminder fires when it is too old. (test_backup)
- [x] The core takes a snapshot every day, prunes only those, and tells the owner when one
      fails or no restore was tested for a while. (test_upkeep)
- [x] Quota accounting hooks (bytes per space, per module) available to modules. (test_storage, test_uploads)
- [x] Garbage collection for orphan blobs and expired jobs, runnable from the CLI. (test_storage)
- [x] A module has a directory for data it can rebuild: never in a backup, emptied from the
      CLI, movable to another disk. (test_cache)

## E. Events, jobs, scheduling

- [x] Event bus: publish from a module or the core, subscribe per principal/permission. (test_events)
- [x] SSE endpoint with heartbeat, reconnect (`Last-Event-ID`), and role-filtered events. (test_sse)
- [x] WebSocket support for interactive streams (terminal, CRDT), with the same guard. (test_websocket)
- [x] Jobs: enqueue, retry with backoff, timeout, cancellation, idempotency key. (test_jobs)
- [x] Scheduler: cron, interval and one-shot `run_at`, persisted across restarts, visible
      in the UI. (test_system_page)
- [x] Notifications: a message carries a deep link (tab + object) and optional actions
      such as reply; quiet hours are enforced by the core, not by each module.
      (test_notifications)
- [x] Job events reach the UI (queued, running, failed, done) without polling. (test_system_page)
- [x] A job survives a core restart and resumes or fails with a reason, never disappears. (test_jobs)
- [x] Supervised background tasks: started with the core, restarted with backoff after a
      crash, stopped cleanly, visible on the system page. (test_background)

## F. HTTP surface

- [x] One origin, `/api/system/*`, `/api/m/<id>`, OpenAPI at `/api/docs`.
- [x] Streaming responses and `Range` requests pass through the guard unchanged (video
      seek, large downloads). (test_streaming)
- [x] Upload limits, chunked bodies and timeouts configured centrally, not per module. (test_uploads)
- [x] Public route declaration (`[public] paths`) mounted without the guard; the module
      validates its own token; the core applies rate limiting and size limits. (test_public_routes)
- [x] Webhook signature helper (HMAC + timestamp + replay window) in the SDK. (test_webhooks)
- [x] Structured error envelope `{code, message, hint?, request_id}` for every 4xx/5xx. (test_error_envelope)
- [x] Request id propagated to logs, audit and the UI error toast. (test_request_ids, test_ui_sdk)
- [x] Reverse-proxy awareness: `X-Forwarded-Proto/Host`, correct absolute URLs, HTTPS
      detection for secure-context warnings. (test_edge)
- [x] CORS off by default; no wildcard. (test_edge)
- [x] Static assets for modules served from the module namespace with cache headers and
      immutable hashing. (test_edge)
- [x] Rate limiting per principal and per public token, with a documented default. (test_public_routes)
- [x] A user's file served inline can never run a script in the shell's origin. (test_user_files)

## G. Web shell and UI SDK

- [x] Shell served by the core, same origin, no build step at install time. (test_shell)
- [x] Import map pinning `react`, `react-dom`, `@skyloft/sdk`; one React instance enforced. (test_import_map)
- [x] Runtime tab registry from `/api/system/modules`; group, order, icon, audience. (test_runtime_tabs (served at /api/shell/tabs))
- [x] Per-tab error boundary and loading state; a broken bundle cannot blank the shell. (test_runtime_tabs)
- [x] Lazy ESM loading and code splitting per tab; a tab is fetched on first open. (test_runtime_tabs)
- [x] UI SDK: `usePrincipal`, `usePermission`, `api` client (base URL, errors, retries),
      `useEvent`, `useJob`, `useSettings`, toast/dialog primitives. (test_system_page)
- [x] Design tokens and layout primitives so modules look native without importing the
      shell's internals. (test_system_page)
- [x] Mobile-first: navigation, touch targets, safe areas, upload from camera roll. (test_system_page)
- [x] PWA manifest + service worker caching the shell only; offline banner. (test_pwa)
- [x] A new shell build is detected and a reload is offered, never swapped silently. (test_pwa)
- [x] Audience filtering: a guest never receives the bundle of a tab they cannot open. (test_system_page)
- [x] Theme (light/dark) and accessibility baseline (focus, labels, contrast). (test_system_page)
- [x] Menu on the left, a drawer on a phone, tab icons, one tile per tab at home, contrast
      checked in both themes. (test_shell_look)
- [x] A module sets a badge on its tab, live, for everyone or for one principal. (test_badges)
- [x] A link below a tab opens the object it names; the tab receives the rest of the path. (test_badges)

## H. CLI and deployment

- [x] `skyloft init`: instance name, hostname, paths, writes
      `skyloft.toml`. (test_deploy, proved on the VM)
- [x] `skyloft start`: idempotent, `--dry-run`, generates Compose, builds, starts, health
      gate, prints the URL. (test_deploy, proved on the VM)
- [x] `install.sh`: from a clone to a running instance, Docker included, on Debian and
      Ubuntu; `skyloft init` asks its questions at a terminal. (test_install_script,
      test_questions, proved on the VM)
- [x] `skyloft uninstall`: containers gone, data kept; `--purge` deletes it, never the
      backups. (test_uninstall, proved on the VM)
- [x] `skyloft stop` and `skyloft status`: stop without deleting, say what runs with a
      meaningful exit code. (test_instance_commands)
- [x] Never public: private listen address only, public visitors, foreign host names and
      cross-site changes refused. (test_private_network)
- [x] `skyloft doctor`: Docker, Compose, ports, permissions, HTTPS/secure context, clock,
      disk space, backup age, module state — one line per check, exit code meaningful.
      (test_cli, test_deploy, proved on the VM)
- [x] `skyloft serve` (dev and prod), `--host`, `--port`, `--reload` only in dev. (test_cli)
- [x] `skyloft module install/uninstall/update/list/info/audit`, `--dry-run`, `--purge`,
      `--trust`. (test_cli)
- [x] `skyloft backup now/list/verify`, `skyloft restore <snapshot>`. (test_backup_cli)
- [x] Shell completion and `--json` on every read command. (test_cli)
- [x] Exit codes documented and stable. (test_cli)
- [x] Instance update reachable from the shell (admin only): same transaction as the CLI,
      health gate and rollback; the browser never gets a shell on the host. (test_instance_update,
      proved on the VM)
- [x] The core tells when the generated deployment is out of date and names the command
      (system page, `doctor`). (test_deployment_state)
- [x] One command proves the whole deployment path against a real Docker, on a disposable
      machine. (test_prove_deployment, proved on the VM)

## I. Lifecycle and distribution

- [x] Presence = installed; no enable flag anywhere.
- [x] `skyloft.lock` written on install, committed, read on `start`; drift detected.
      (test_lockfile, test_deploy, proved on the VM)
- [x] Artifact verification: sha256 + Ed25519, trust levels (`official`, `community`,
      `--trust`), key rotation documented. (test_artifacts; key rotation in releasing.md)
- [x] Install transaction: verify → unpack to temp → validate manifest → venv → migrate →
      atomic move → register; failure leaves no partial module. (test_install)
- [x] Uninstall transaction: refuse if another module requires a provided contract; keep
      state by default; `--purge` explicit; restart only what is needed. (test_uninstall)
- [x] Update: version range check, migration, rollback on failure, lockfile update. (test_update)
- [x] Code/state separation enforced: deleting `modules/<id>/` never deletes
      `state/modules/<id>/`. (test_uninstall, test_module_db)
- [x] Orphan detection: a service binding or contract requirement with no provider is shown,
      never silently dropped. (test_services_registry)
- [x] Registry client with a local cache and a documented offline mode. (test_artifacts; offline mode in releasing.md)

## J. Observability and audit

- [x] Structured logs with module id, request id, principal, duration. (test_request_ids, test_observability)
- [x] `/api/health` (liveness) and `/api/system/ready` (readiness: DB, modules, jobs). (test_api, test_observability)
- [x] Per-module health and last error surfaced in `/api/system/modules` and the UI. (test_system_page)
- [x] Audit log queryable by principal, module, action, date; export as JSON. (test_audit)
- [x] Metrics endpoint (counters, gauges) optional and off by default, no telemetry. (test_observability)
- [x] Doctor explains a failed module in one sentence plus the command to fix it. (test_cli)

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

- [x] `api` major check at load with an actionable message.
- [x] SDK range check at load (caret ranges translated); unsatisfiable range refuses.
- [x] Upgrade test: instance with modules on N boots on N+1, state intact, `doctor` clean.
- [x] Downgrade test and documented procedure.
- [x] Deprecation policy: warning for one minor, removal at the next major.
- [x] Core supports N and N-1 API majors simultaneously.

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
- [x] Container modules run non-root, read-only root where possible, no host network by
      default. (test_deploy: fragments hardened or refused)

## Deliberately out of scope for 1.0

- Multi-instance federation, clustering, database replication.
- A marketplace with ratings, reviews or payments.
- Native clients, desktop sync folders, offline-first editing.
- A generic workflow engine, a second package ecosystem, hot reload in production.
- Email delivery (invitations use links and notifications).
