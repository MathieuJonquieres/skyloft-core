# Plan journal

Long details live here, never in the step headings. One section per step, same id.

## P01-10

- Created the numbered tracker (`docs/plan/`), the generator
  (`scripts/plan_status.py`) and the consistency test.
- Encoded the user directive "finish the core before the modules" in ADR-015 and in the
  part order: P01–P10 are the core, P20 is the module track.
- Statuses are read from headings, so the overview is generated and cannot drift.

## P02-01 … P02-06

- Delivered as M1a: 36 tests, ruff clean, `skyloft serve` / `skyloft modules`.
- Error style is part of the spec: `path: field: message` plus a `hint:` line.
- `hello` ships as an SDK smoke test; it is not counted as a feature module.

## P01-13

- The user's rule: any change to a running server can break the machine hosting it, so the
  public instance gets its own VM. The host keeps code, tests and the browser.
- `docs/planning/dev-sandbox.md` was replaced by `docs/planning/environments.md`: the VM is
  no longer a "level 2 you may use later", it is the server. The loopback runner survives
  as a throwaway smoke loop only.
- Transport is git, not a shared folder: shared folders lose the executable bit, kill
  `inotify`, and SQLite WAL on a network filesystem risks corruption. `/srv/skyloft.git`
  is bare, a `post-receive` hook checks out into `/srv/skyloft`, so `git push vm main`
  deploys.
- The sudoers rule grants only `systemctl {restart,stop,start,status} skyloft.service`, so
  the deploy works over a non-interactive SSH without a password.
- `tests/test_links.py` added after the rename: a broken relative link sends a memoryless
  session to an empty page.
- The guest is **Debian 13**, not Ubuntu. Two Debian traps handled: the installer only adds
  the user to `sudo` (and installs it) when the root password is left empty, so the
  bootstrap installs `sudo` and fixes the group; and Debian never copies an SSH key, so
  `ssh-copy-id` is an explicit setup step. Debian 13 ships Python 3.13, the project floor.

## P01-14

- Skipped: it opened one address of a laptop to its VM. The `ai` module (P20-04) reaches a
  model through the inventory and `check_url`, like any other service.

## P03-01

- The shell ships as package data under `skyloft/web`; `mount_shell` registers `/`,
  `/assets/{path}` and a history fallback last, so it never shadows an API route.
- `GET /` is public and carries no CORS header. `index.html` is `no-cache`; an asset with a
  content hash in its name is `immutable`, anything else revalidates.
- Unknown `/api/*` paths and missing assets stay JSON 404 instead of returning the shell;
  asset paths are resolved and must stay inside `assets/`.

## P04-01

- `skyloft/core/db.py`: `connect()` (WAL, foreign keys, 5 s busy timeout, autocommit so
  the runner owns transactions), `load_migrations()` (`NNNN_name.sql`, no gap, no
  statement-level BEGIN/COMMIT; trigger bodies allowed), `migrate()` (one `BEGIN IMMEDIATE`
  per migration, recorded in `schema_migrations` with a sha256).
- Fails closed: an edited applied migration, a database newer than the code, or a failing
  statement raise `MigrationError` (`path: message` + `hint:`); the failing migration
  leaves no table and no ledger row.
- `create_app` migrates `state/core.db` first; `skyloft serve` and `skyloft modules` run
  the same step up front and print the error instead of a traceback (exit 1).
- First core migration: `instance_meta` only. Per-module databases are P04-03.

## P04-02

- `skyloft/core/secrets.py`: AES-256-GCM (`cryptography`), random 96-bit nonce per write,
  associated data `scope\0name` so a row moved to another scope or renamed fails to
  decrypt. Table `secrets` (migration 0002): metadata in clear, value never.
- Master key: `SKYLOFT_SECRET_KEY` (base64, 32 bytes) or `state/secrets.key`, created
  0600 with `O_EXCL`; a group/world-readable key file is refused with a `chmod` hint.
  Losing the key loses every secret: it must be backed up apart (P04-04 decides how).
- Scopes: `instance` (core only) and `module:<id>`; `ModuleContext.secret()` fixes the
  module scope and checks `[permissions].secrets` patterns first. User scope is P11.
- `skyloft secret set/list/rm` (value prompted hidden or `--stdin`, never argv;
  `--expires`); `create_app` logs secrets expired or expiring within 14 days.
- `purge(scope)` is ready for `uninstall --purge` (P08-04).

## P05-04

- `skyloft/core/jobs.py`, table `jobs` (migration 0003). States: queued → running →
  done | failed | cancelled; a row is never deleted by the queue (GC is P04-05).
- Modules declare kinds in `[[jobs]]` (`id`, `timeout`, `attempts`), register with
  `@ctx.job(id)` (undeclared → module `failed` with a hint) and call `ctx.enqueue()`.
- Idempotency key unique per module; exponential backoff 5 s → 30 min cap; timeout via
  `asyncio.wait_for`. Sync handlers run in a thread and cannot be interrupted: on
  timeout/cancel their result is discarded; they can poll `run.cancel_requested`.
- Restart: `recover()` requeues running jobs with "interrupted by a core restart", or
  fails them when no attempt is left. Shutdown leaves running jobs as `running` on
  purpose so the next start recovers them. Jobs of a module not loaded stay queued.
- Worker started by the FastAPI lifespan (concurrency 4, 0.5 s poll, woken on enqueue).
  `GET /api/system/jobs`, `POST /api/system/jobs/{id}/cancel` (operator-only for now).

## P04-03

- Module state moved to `state/modules/<id>/` (was `state/<id>/`), so core files
  (`core.db`, `secrets.key`) and module state never share a directory.
- `migrate_module()` creates `data.db` and applies `backend/migrations/*.sql` with the same
  runner as the core (checksums, no gaps, fail closed). It runs before `register(ctx)`.
- `ModuleContext.db_path` / `ctx.db()` give the module its own connection; nothing in the
  context points at the core database.
- No install transaction yet: load stands in for install. Uninstall = removing the code
  directory, which keeps `data.db` and its rows (tested).

## P05-05

- `skyloft/core/cron.py`: five-field cron, ranges, steps, lists, dom OR dow when both are
  restricted, IANA time zone per schedule; a wall time skipped by DST does not fire.
- `skyloft/core/scheduler.py`, table `schedules` (migration 0004). Kinds: `interval`,
  `cron`, `once`. Origins: `manifest` (`[[schedules]]`, synced at each load, dropped ones
  deleted) and `code` (`ctx.schedule_once/every/cron`, `ctx.unschedule`).
- No double fire: enqueue first with idempotency key `schedule:<id>:<next_run>`, then
  advance `next_run` with a conditional update. Missed runs fire once, then resume from
  now. A schedule of a module not loaded stays due.
- An unchanged definition keeps its `next_run` across restarts; a changed one is
  recomputed. Poll every second from the app lifespan, next to the job worker.

## P05-01

- `skyloft/core/events.py`: in-process bus. Modules only publish (`ctx.publish`), under
  their own namespace `<module>.<name>`; only the core subscribes, per principal.
- Each event names the permission needed to receive it, checked by the same authorizer as
  routes; default `<module>:events` = owner only until granted in `[access]`. Optional
  `to` addresses one principal id.
- Ring buffer (1000) for replay with `since(last_id, principal)`, filtered again, with a
  `gap` flag when evicted or after a restart. Ids start from the clock: monotonic across
  restarts. Not persisted: events are notifications, state lives in the databases.
- Thread-safe publish (sync job handlers run in threads); slow subscriber: bounded queue,
  oldest dropped, `lost` flag so the client can resync.

## P05-02

- `GET /api/events` (`skyloft/api/events.py`): open to every principal, each event
  filtered by the bus for the one connected. `retry: 3000`, heartbeat comment every 15 s,
  `Cache-Control: no-cache` and `X-Accel-Buffering: no` for reverse proxies.
- Reconnect: `Last-Event-ID` header (or `?since=`); subscribe first, then replay from the
  buffer, then drop duplicates by id, so nothing published during the replay is lost.
- `event: resync` (`gap` or `slow-client`) tells the client to reload its state when the
  buffer cannot cover what it missed (eviction, core restart, bounded queue overflow).
- The subscription is closed in a `finally`: client disconnect or generator close never
  leaks one (tested with `subscriber_count`).

## P05-06

- The job queue publishes on the bus at every state change: `core.job.queued`,
  `running`, `done`, `failed`, `cancelled` (a retry shows as `queued` again with
  `last_error` and `run_after`), plus `core.job.progress` from `job.progress(pct, msg)`.
- Progress stored in `jobs.progress` / `progress_message` (migration 0005), so a client
  that reconnects after a gap reads it from `GET /api/system/jobs`.
- Receivers need `<module>:jobs` (owner only unless granted in `[access]`). The event
  never carries the job's payload or result, only ids, state, attempts, progress, error.
- A publish failure is logged and never breaks the queue. The "drive upload" check of the
  step is proven with a test module streaming progress over SSE; the real drive is P20-02.

## P05-03

- `make_guard` now takes an `HTTPConnection`: the same dependency guards HTTP routes and
  `@router.websocket` routes of modules and of the core. Permission checked once, at the
  upgrade; refusal (no principal, missing permission, undeclared = operator only) closes
  the handshake with 1008 before it is accepted.
- `SocketRegistry` (`runtime.sockets`) tracks accepted sockets per principal id;
  `revoke(principal_id)` closes them with 4401. The accounts module (P20-11) calls it when
  a session is revoked. Registration is a yield dependency, so a closed socket is removed.
- SDK exports `WebSocket`, `WebSocketDisconnect`, `WS_FORBIDDEN`, `WS_REVOKED`.

## P04-04

- `skyloft/core/backup.py`: one `skyloft-<time>.tar.gz` = `manifest.json` + `state/`.
  SQLite files copied with the online backup API (consistent under WAL, an open
  transaction is not captured); `-wal`/`-shm` never archived; manifest = schema version per
  database + sha256 per file.
- `secrets.key` excluded unless `include_key=True` (an archive with key and ciphertexts
  gives every secret away); on restore the current key is kept when the archive has none.
- `verify()` unpacks to scratch, checks hashes and `PRAGMA integrity_check`. `restore()`
  refuses a core schema (or an installed module's schema) newer than the code, unpacks next
  to the target with `tarfile` filter `data`, swaps, keeps `state.pre-restore-<time>`.
- `restore_test()` = drill into a scratch dir, recorded in `instance_meta`;
  `restore_test_due()` (30 days) logged at startup once a snapshot exists. Retention:
  `prune(keep=N)`. Destination inside `state/` refused.

## P04-05

- `skyloft/core/storage.py`, migration 0006 (`quota_usage`, `blobs`). Bytes per
  (module, space), optional limit, `check()` raises `QuotaExceeded` with a hint,
  `near_limit` at 90 % (the drive warning).
- Blob refcounts: first `ref` accounts the size once; `unref` to zero marks the blob
  orphaned with a timestamp; a new `ref` before collection resurrects it. Only `gc()`
  deletes, after a 1 h grace, through the deleter the module registered
  (`@ctx.storage.on_release`); missing or failing deleter keeps the row for next run.
- `gc()` also deletes finished jobs older than 30 days. `skyloft gc [--dry-run]
  [--jobs-days] [--grace-hours]` loads modules first so their deleters exist.

## P06-01

- `skyloft/core/settings.py`, migration 0007 (`settings`: scope, key, JSON value). Scopes:
  `instance` (core schema: name, timezone, restore drill days, secret warning days) and
  `module:<id>` from `[settings] schema = "settings.json"`, loaded before `register()`.
- Schema = flat JSON Schema subset, four kinds (string, number/integer, boolean, enum)
  with title, description, default, required, bounds, pattern; `format: "secret"` stores a
  secret *name*, checked against `[permissions].secrets`. Anything else is refused with
  a `path: field: message` + hint; a bad schema file fails only that module.
- `set()` validates all values, then writes all or nothing; `null` resets to default.
  Effective value = stored, else default. `describe()` returns form metadata (P06-02).
- API (operator only for now): `GET /api/system/settings`, `GET|PUT
  /api/system/settings/{scope}`; invalid value → 422 `{code, field, message, hint}`.

## P06-02

- Form metadata per field from `SettingsRegistry.describe()`: key, kind (string, number,
  boolean, enum), type, label, help, default, required, options, min/max, secret, value.
- The shell renders every scope at `#/settings` with a framework-free renderer
  (`assets/settings.<hash>.js`), PUTs changes and shows `field: message` on refusal.
  P03 will host it in the tab shell; the protocol does not change.
- `hello` declares four settings (one per kind) and its greeting reads them: no front-end
  code in the module.
- No JS runtime on this machine: the renderer is checked structurally by a test; asset
  names are now real content hashes, enforced by `scripts/hash_assets.py --check`.

## P06-03

- `skyloft/core/audit.py`, migration 0008 (`audit`: at, principal, role, module, action,
  target, outcome ok|denied|error, status, request_id, detail).
- HTTP middleware records POST/PUT/PATCH/DELETE under `/api/` after the response, with the
  principal the guard resolved (`anonymous` when none) and the route pattern the guard
  stores in `request.state.route_template` (FastAPI 0.168 wraps included routers, so the
  pattern cannot be read back from the app routes). Bodies are never recorded.
- The secret store records `secret.read|write|delete|purge` (target `scope/name`,
  outcome ok|missing|error), principal `system`; values never appear.
- `query()` filters by principal, module, outcome, action prefix (`secret.`), time range,
  newest first; `/api/system/audit/export` returns JSON oldest first as an attachment.
- A failing audit insert is logged and never blocks the action.

## P06-04

- `skyloft/core/logs.py`: outermost middleware assigns the request id (incoming
  `X-Request-ID` if it matches `[A-Za-z0-9._:-]{1,64}`, else 16 hex), returns it in the
  response header, stores it in `request.state` (the audit row picks it up) and in a
  contextvar; one `skyloft.access` line per `/api/` request with method, path, status,
  principal and `duration_ms`.
- A log record factory attaches `request_id` and `module_id` to every record, whatever
  logger or handler (also from sync endpoints run in threads, and from third-party
  loggers). The guard sets the module; job handlers get `job:<id>` and their module.
- `configure_logging()` replaces `basicConfig`: idempotent, text `key=value` suffix by
  default, `SKYLOFT_LOG_FORMAT=json` for one object per line.

## P07-01

- `skyloft/core/http.py`. `ctx.file_response(relative, filename=, inline=, media_type=)`
  serves a file of the module's state dir (resolved path must stay inside: 404 otherwise)
  through Starlette's `FileResponse`: `Accept-Ranges`, single and multipart ranges, 416,
  ETag/Last-Modified, RFC 5987 `Content-Disposition`, `nosniff`.
- `stream_response(source, media_type=, filename=, idle_timeout=30)` for generated bytes;
  a producer idle longer than the timeout ends the body (headers are already sent).
  Backpressure is the ASGI server's: the next chunk is pulled after the previous is sent.
- Proven through the guard and both HTTP middlewares (request id, audit): a `Range` read
  at the end of a sparse 1 GB file returns 4 bytes in well under a second.

## P07-02

- `BodyLimitMiddleware` (pure ASGI, outermost): `Content-Length` above the cap → 413 JSON
  before the app reads anything; a chunked body is counted and answered 413 at the cap
  (the app then sees a disconnect, its own answer is dropped). Caps: 10 MiB per request,
  64 MiB per upload chunk (`SKYLOFT_MAX_BODY_BYTES`, `SKYLOFT_UPLOAD_CHUNK_MAX_BYTES`).
- Resumable uploads, migration 0009: `POST /api/uploads` (needs `<module>:upload`, checks
  the 10 GiB cap and the module's quota), `PATCH` with `Upload-Offset` streamed to
  `state/uploads/<id>.part` (409 + current offset on mismatch, 413 before writing when the
  chunk passes the declared size), `HEAD` for the resume offset. Private to the principal.
- `ctx.uploads.claim(id, relative)` moves a complete upload into the module's state;
  `Uploads.purge_expired()` removes unfinished ones after 24 h.

## P07-03

- `[public] paths` in `module.toml`: the loader splits the module router; listed routes
  are mounted under the same `/api/m/<id>` prefix without principal resolution, with a
  public guard that sets a guest `anonymous` principal (for the audit) and throttles per
  module and token (first path parameter, else client address). A declared path with no
  matching route fails the module with a hint.
- `skyloft/core/ratelimit.py`: in-memory token buckets, 429 + `Retry-After`. Defaults
  `SKYLOFT_PUBLIC_RATE_PER_MINUTE=30`, `SKYLOFT_PRINCIPAL_RATE_PER_MINUTE=600` (the latter
  applied by the guard to every guarded HTTP route, core and modules).
- Body size limits from P07-02 apply to public routes too; replay protection for webhooks
  is P07-04.

## P07-04

- `skyloft/core/webhooks.py`: `ctx.webhooks.verify(secret, body, header)` for the Skyloft
  scheme `t=<unix>,v1=<hmac-sha256 of "t.body">` (±5 min, replay of the same signature
  refused for twice the window) and `verify_github(secret, body, signature, delivery)`
  (`sha256=` + `X-GitHub-Delivery`, replay by delivery id for 24 h). `sign()` builds a
  header for tests and outgoing webhooks.
- `hmac.compare_digest` everywhere; every refusal is the same 401 body, the reason is
  kept on the exception for logs and tests only.
- Replays persisted per module in `webhook_seen` (migration 0010), expired rows purged on
  each check, so a restart does not reopen the window.

## P07-05

- `skyloft/core/envelope.py` installs handlers for HTTPException, validation errors, `ApiError`,
  `SkyloftError` and any `Exception`; every body is `{code, message, hint?, request_id, ...}`.
- Unhandled exceptions log the traceback with the request id restored (the handler runs in
  `ServerErrorMiddleware`, after the request middleware reset the contextvar).
- The body-limit middleware builds the same envelope itself and sets `X-Request-ID`.

## P07-06

- `ProxyHeadersMiddleware` honours `X-Forwarded-Proto/Host/For` only from
  `SKYLOFT_TRUSTED_PROXIES` (default loopback); `serve` turns uvicorn's own proxy handling off
  so the client address is rewritten once, by the core.
- `SecurityHeadersMiddleware`: nosniff, same-origin referrer and COOP/CORP, SAMEORIGIN frames,
  HSTS over HTTPS only. The CSP is set on the shell document only, so Swagger keeps working;
  P03-02 must add the import map's hash to `SHELL_CSP`.
- CORS: no middleware, no `Access-Control-Allow-Origin`, tested.
- Module bundles: `ui/dist` (or the entry's directory) served at `/api/m/<id>/ui/<file>` to any
  resolved principal; hashed names immutable, others `no-cache`; path escapes are 404.
- `/api/health` reports `scheme` and `secure_context`; `skyloft doctor --url` warns on plain
  HTTP (lists degraded features) and when HTTPS is not forwarded. Exit 0/1/2.

## P03-02

- `scripts/vendor_ui.py` pins React/ReactDOM 19.1.0 (MIT) and downloads standalone ES builds;
  each file may import only shared specifiers, so `react-dom/client` imports `react-dom`, which
  imports `react`: one instance of each. Then `hash_assets.py` names them.
- `shell.py` replaces `<!-- skyloft:importmap -->` with a map built from the hashed files on
  disk (`IMPORT_MAP`: react, react/jsx-runtime, react-dom, react-dom/client, @skyloft/sdk) and
  allows the inline script by its sha256 in the CSP.
- `@skyloft/sdk` is a stub exporting `SDK_VERSION`; P03-04 fills it.
- Browser tests (`tests/browser.py`): uvicorn on a free port + headless Chromium; any cached
  Playwright Chromium is accepted; skipped when none is installed.

## P03-03

- `GET /api/shell/tabs` (any principal): tabs of loaded modules, sorted group/order/id, each with
  `entry` (`/api/m/<id>/ui/<file>`) and `allowed` (role ≥ audience); disabled tabs stay visible.
- UI contract: the entry's default export is a React component receiving `{tab, module}`.
- `tabs.js`: nav, lazy `import()` on first open, import errors and render errors both caught
  per tab (class error boundary); the shell keeps running.
- Fix: the loader dropped a cached module package whose directory changed (same id reinstalled
  elsewhere), instead of running stale code.

## P03-04

- `@skyloft/sdk` (`skyloft-sdk.js`): `api` (+ `api.module(id)`), `ApiError` carrying the envelope and
  `requestId`, `usePrincipal`, `usePermission`, `useSettings` (with `save`, operator-only),
  `toast` (an error shows its request id), `confirm` (native `<dialog>`). One cache per page.
- `/api/shell/me`, `/api/shell/permissions?name=…`, `/api/shell/settings/{module}` (secret-format
  fields never returned). Open to any principal; routes keep their own checks.
- Browser waits use `expect` locators: the shell CSP forbids eval, which `wait_for_function` needs.

## P03-06

- `modules/hello/ui/dist/index.js`: plain ESM (no JSX, no build), React + SDK external. Greeting via
  `api.module('hello')`, principal line, echo form disabled unless `hello:write`.
- Playwright: phone viewport (390×844, touch), tab within the screen and ≥ 44 px tall, member
  echoes, guest sees the form disabled.

## P03-05

- `manifest.webmanifest` (standalone, SVG + 192/512 PNG icons from `scripts/make_icons.py`, pure
  stdlib rasteriser) and `/sw.js` generated per build: `BUILD` = hash of the rendered index and
  asset names, precache = `/` + every asset. `/api/*` is never intercepted.
- Navigation is network-first, cached shell offline; the shell shows `[data-offline]`.
- A new build installs and waits; `pwa.js` shows `[data-update]`, the click posts `activate`
  (skipWaiting) and the page reloads on `controllerchange`. Never automatic.
- Verified with Chromium's CDP installability check instead of Lighthouse (not installed).

## P08-08

- `skyloft backup now|list|verify` and `skyloft restore <id|file|path> [--yes]` over the P04-04
  engine. Snapshots go to `SKYLOFT_BACKUP_DIR` (default `<home>/backups`).
- `verify` runs the restore drill (scratch restore + hash compare) and records it, which clears
  the 30-day reminder. `restore` refuses while something answers on the core's host:port and
  keeps the previous state as `state.pre-restore-<time>`; the current key is carried over.

## P08-01

- `skyloft.lock` (TOML, `<home>/skyloft.lock`): `format`, `checksum`, then `[modules.<id>]` with
  `version`, `source`, `tree` (sha256 over files, `.venv`/caches excluded), `sdk`, `provides`,
  `requires`, and `sha256` of the artifact once P08-02 installs from one. No `enabled`.
- The `checksum` covers every entry: any hand edit is refused with a hint (revert, or re-lock).
- Drift: `missing`, `unlocked`, `version`, `modified`, `invalid`. Boot adds drift as module
  warnings and keeps serving; `skyloft lock --check` exits 1 (CI/`make` gate).
- Written atomically (`.partial` + replace). TOML is emitted by hand (strings and string lists
  only), so no new dependency.

## P08-02

- Artifact: `<id>-<version>.tar.gz` = module files + `checksums.txt` + optional
  `signature.ed25519` (Ed25519 over `checksums.txt`). gzip instead of zstd: no dependency.
- `verify_artifact` works in memory: registry sha256, safe members only (no links, devices,
  `..`, absolute, > 256 MiB), exact file set, every hash, signature against the keyring,
  manifest. `extract` writes the verified bytes to a fresh staging dir afterwards.
- Trust: `official` = key in `skyloft/trust/official.keys` (shipped, empty for now);
  `community` = key from `trust.toml` or unsigned; needs `allow` ⊇ community (`--trust
  community`). Local keys can never be official.
- `RegistryClient`: `registry.json` (relative URLs allowed), newest SDK-compatible release,
  artifacts cached by sha256, last index reused offline.
- CLI: `module keygen|pack|verify`, `trust add|list`. Ruff: typer calls marked immutable (B008).

## P08-03

- `Installer.install(source)`: source = artifact file or registry id. Steps: verify → unpack
  (to `modules/.staging-*`) → validate (not installed, SDK range, required contracts present)
  → venv (only with `entry.dependencies`) → migrate (`state/modules/<id>/data.db`) →
  healthcheck (import backend + `entry.health`, as at boot) → rename into `modules/` → lock.
- Each step pushes its undo; any failure unwinds: no module dir, no lock entry, state dir
  removed or restored from a copy taken before migrating. Tests fail every step.
- New manifest field `entry.dependencies` (PEP 508). The loader appends the module venv's
  site-packages to `sys.path` (never prepends: a module cannot shadow core libraries).
- Loader ignores dot directories in `modules/`. `--dry-run` prints the plan after verifying.

## P08-04

- `skyloft module uninstall <id> [--purge]`. Refused when an installed module requires a
  contract no other installed module provides; the hint is the exact command chain
  (`skyloft module uninstall power && skyloft module uninstall devices`).
- Code is renamed aside, the lock updated, then the code deleted; a lock failure renames it
  back. State is kept and its size printed; `--purge` removes `state/modules/<id>`, the
  module's settings rows and its secrets (rows only: no key needed, none created).
- Unmounting happens on the next core start (restart policy: P08-05).

## P08-05

- `update`: newer version only, SDK range (manifest validation, caught at `verify`), contracts
  still provided for dependents. New code staged, venv built, a **copy** of the state migrated
  and healthchecked; then code, state and lock swap together, any failure undoes the swap.
- The replaced code, state and lock entry go to `modules/.previous/<id>/`; `rollback` swaps them
  back (state as it was at update time). One step of history.
- Restart policy (`core/restart.py`): under systemd (`INVOCATION_ID`) or
  `SKYLOFT_SUPERVISED=1` the core SIGTERMs itself after answering; otherwise it only sets
  `restart_required` (shown in `/api/system/info`).
- Shell path: `POST /api/system/modules/{id}/update` (`{version?, trust?}`) and `/rollback`,
  permission `core:modules.update` granted to admin. Errors: 409 `lifecycle_failed` + hint.
  The health gate is inside the transaction; no command execution is reachable.

## P09-01

- `skyloft.sdk` now also exports what a module receives: `JobRun`, `JobError`, `ModuleStorage`,
  `ModuleUploads`, `ModuleWebhooks`, `Upload`, `UploadError`, `Usage`, `QuotaExceeded`,
  `BlobDeleter`, `SDK_VERSION`. A test walks the type hints of every public member of those
  classes and fails if a `skyloft.*` type is reachable but not exported.
- `DEPRECATED` + module `__getattr__`: old names keep working with a `DeprecationWarning`;
  any other unknown name raises with a pointer to the reference. Empty at 1.0.
- `scripts/sdk_reference.py` writes `docs/reference/sdk.md` (Python signatures + first doc
  paragraph, JS exports + their comment); `--check` runs in the tests.
- Both surfaces are frozen as explicit sets in `tests/test_sdk_surface.py`; `modules/` may only
  import `skyloft.sdk`.

## P09-02

- `skyloft/contracts/`: the 12 contracts of the inventory (devices.inventory, services.registry,
  files.storage, files.backend, projects.workspace, vcs.remote, ai.inference,
  voice.transcription, voice.synthesis, notifications.transport, backup.target, auth.provider),
  each a runtime-checkable Protocol + frozen dataclass DTOs + documented error codes, in
  `CONTRACTS` (name → spec: version, protocol, provided_by, summary, wrap).
- Versions: `[provides] "name@1.0"`, `[requires] "name@^1.0"` (plain name = current version /
  `^major.0`). Registry records the provider version; `check`/`resolve` raise
  `ContractVersionMismatch` naming consumer, range, provider and version, with a hint. The
  loader fails only the consumer; install refuses it at validate.
- Caller-aware: `Caller(principal, network)`; `network_of` classifies the client address
  (local/lan/tailnet(100.64/10)/public); `caller_from(request)`. `devices.inventory`
  providers are wrapped by `RedactingInventory`: facts above the caller's role and machine
  addresses/SSH below admin are removed centrally.
- `ContractCallError(code, message, hint, **details)` is the error model for every call.
- SDK: `contracts`, `Caller`, `ContractCallError`, `ContractVersionMismatch`, `caller_from`
  added (minor); reference gains a contracts section. `core/contracts.py` re-exports the
  device/service DTOs for existing imports.

## P09-03

- `tests/fixtures/modules/`: `fake-devices` (modes happy/down/timeout/partial via
  `FAKE_DEVICES_MODE`), `fake-ai` (ai.inference over devices.inventory, probes with a
  0.3 s budget and reports `degraded`), `fake-chat` (consumer), `crash` (register raises),
  `container-fake` (unsupported until P08-07).
- `skyloft/testing.py`: `check_provider` / `assert_conforms` — structural checks for every
  contract (Protocol, parameter names), behavioural checks for devices.inventory and
  ai.inference (DTO types, documented error codes, stream ends with `done`).
- `test_conformance.py`: the three-module stack in each mode, crash/unsupported states, a
  consumer without provider, the kit catching leaks, and absent → installed → running →
  updated → rolled back → uninstall refused → uninstalled.
- Loader fix: `entry.provider` may name a class (instantiated) or a factory (called once).
- SDK: `Request` exported (modules need it for `caller_from`).
- CI: `.github/workflows/ci.yml` (ruff, plan, asset hashes, SDK reference, Chromium, pytest).

## P09-04

- `skyloft module new <id> [--template minimal|tab-job] [--name] [--dir]` (`skyloft/scaffold.py`):
  `base` layer (README with signing, CI that packs and signs from a repository secret,
  dev `pyproject.toml` pulling `skyloft[testing]`, `.gitignore`) plus the template's files.
  `dot-` path parts become dot files; every template file ends in `.tmpl`.
- `skyloft.testing.module_client(dir, role=...)`: boots a throwaway core with one module,
  exposes `client.module` (state, error); jobs run while it is open. New extra `testing`.
- `pack` leaves out top-level dev entries (`dist`, `tests`, `.github`, `pyproject.toml`, …)
  and every `*.key` / `*.pem`.
- `test_scaffold.py`: each template passes its own pytest, ruff and format; packs signed,
  installs as community, boots. Bad id/template/non-empty target refused with a hint.
- Fix: `modules/hello/ui/dist/` was ignored by `dist/` in `.gitignore` and never committed.

## P09-05

- `skyloft/lint.py`: `lint_module(dir) -> LintReport` (errors, warnings); findings render
  as `level: path: field: message` + `hint:`. CLI `skyloft module lint [dir] [--strict]`.
- Rules: manifest parse; SDK admits this core and has an upper bound; contracts known, a
  provided version equal to the core's, a required range admitting it; UI without React
  internals markers and with only import-map, relative or own `/api/m/<id>/` imports;
  backend AST imports limited to `skyloft.sdk` / `skyloft.contracts`, no `modules.*`, no
  relative import above the root; 10 MB per file, 25 MB total (warning above 5 MB).
- Lint walks the packed file set (`artifacts.files_to_pack`), so `tests/` may import core
  internals. Installer runs it on the staged tree in install and update (`validate`).
- Template CI and README gain the lint step.

## P09-06

- `docs/guides/authoring.md`: scaffold, the six enforced rules, "no account exists",
  public routes and webhooks, jobs/schedules/events, settings and secrets, tests, signing
  and release, the operator's side. Linked from the README.
- `test_authoring_guide.py`: every `skyloft …` command and option in the guide exists,
  every `from skyloft.sdk|testing import …` name exists.
- Lint gains a warning for a `@permission` with no floor in `[access]` (owner only).
- Gate section K ticked. The real acceptance (an outside author, no question) is P10-05.

## P10-01

- `core/upgrade.py`: `core_schema(state)` (current vs target), `snapshot_before_upgrade`
  called by `create_app` and the CLI before `migrate_core`: an existing database with
  pending migrations is archived first, manifest `reason = "pre-upgrade 0010→0011"`
  (shown by `backup list`). Fresh and current instances take no snapshot.
- Doctor reads the local state when present: `schema` (ok / pending warn / ahead error
  with the restore hint) and `lockfile` (drift warn with details).
- `test_upgrade.py`: N = this code, N+1 = this code plus a migration (monkeypatched dir).
  Module with rows, secret, settings, job run, lock; N→N+1 intact + doctor clean; N refuses
  N+1's database, doctor exit 2; restore the pre-upgrade snapshot; N intact + clean.
- `docs/guides/upgrade.md`: upgrade and rollback procedure.

## P10-02

- `docs/security/threat-model.md`: 38 threats in six groups (untrusted module, authority
  and stolen credentials, upload and traversal, SSRF, exfiltration, supply chain), each
  with a test reference or an accepted limit (in-process code, same-origin module UIs,
  `trusted` mode, registry redirects). `test_threat_model.py` checks every reference.
- SSRF: `artifact_url_problem` — a registry index may only point at its own origin or a
  public https host; refused before any request. SDK gains `check_url` / `UnsafeUrl`
  (`core/outbound.py`): resolves, refuses non-public addresses unless allowed by host or
  network, returns the checked addresses (pin them against rebinding).
- New tests: upload claim outside the module state, hostile upload file name.
- CI: `pip-audit` over `uv export --frozen` (no known vulnerabilities at the time of writing).
- Gate M ticked except container hardening (P08-07).

## P10-03

- `manifest.check_compat` replaces the two model validators: errors now carry the field
  (`module.api`, `module.sdk`) and a hint naming the side to upgrade. `supported_apis()`
  = N and N-1; an N-1 module loads with a warning ("support ends with API vN+1").
- `test_compat.py`: `^1.0` loads on 1.0/1.1/1.7.3/1.99 and fails on 2.0 with the hint while
  the core serves; a module ahead of the core asks to upgrade Skyloft; API majors under a
  monkeypatched core API 2 and 3; deprecations end at the next major and leave `__all__`.
- `docs/guides/compatibility.md`. Gate section L complete.

## P10-04

- `skyloft registry publish <artifact> --dir registry` (`artifacts.publish`): verifies,
  requires a signature (unless `--allow-unsigned`), copies to `<id>/<id>-<v>.tar.gz`,
  updates `registry.json`; a published version is immutable.
- `Dockerfile` (python:3.13-slim, `uv sync --frozen --no-dev`, uid 10001, `/data` volume,
  healthcheck) + `.dockerignore`; CI job builds it and polls `/api/health`.
- `.github/workflows/release.yml` on `v*`: tests, scan, wheel/sdist, hello packed with
  `SKYLOFT_OFFICIAL_KEY` into a seed registry, image to GHCR, GitHub release.
- `scripts/scan_personal_data.py` (tree in CI, `--history` before a release); never
  prints the match. Tree cleaned (private checkout path in AGENTS.md, a user name in
  ADR-010).
- `CONTRIBUTING.md`, `docs/guides/releasing.md`. `test_release.py`: registry over HTTP
  installs `hello` as official and it boots.
- Open: `--history` still reports the author email on 55 commits and the old path in one
  commit: rewriting public history and creating the official key are owner decisions.

## Gate audit (2026-12-24)

- `core-completeness.md` had most boxes unticked although P02–P09 shipped them. Each item
  was checked against the code and tests: 79 ticked with the proving test files in
  brackets, 33 open, each pointing at the step that delivers it.
- Real gaps found: the core implementations of `services.registry` and
  `notifications.transport`, `ctx.principal`, user-scoped secrets, `useEvent`/`useJob`,
  design tokens, audience-filtered bundles, readiness/metrics, principal in logs, CLI
  `--json`/completion/exit codes, doctor local checks, startup budget.
- New steps: P02-07, P03-07, P04-06, P05-07, P06-05, P07-07, P08-09, P08-10; P10-05 now
  waits on all of them. Releasing guide gains key rotation and offline installs.

## P02-07

- `test_startup.py`: 50 generated in-process modules boot in under 2 s (measured after a
  warm-up app so imports of the core are not counted); a module added or edited while
  running is invisible until the restart, then served.
- Loader: `forget_module_code(id)` at the start of every boot, so a second app in the same
  process (in-place restart, tests) never runs code imported earlier. Lint now also
  catches imports of the internal `skyloft_mod_*` packages.
- `module-format.md`: "Reload semantics" replaces the stale `skyloft dev` paragraph. The
  gate item on reload stays open for the container half (P08-07).

## P07-07

- `/api/system/ready` (public, like `/api/health`): database `SELECT 1`, job worker and
  scheduler loops alive (`running` properties), module counts by state without names;
  503 when a check fails. A failed module does not make the core unready.
- `core/metrics.py`: off by default; `SKYLOFT_METRICS=true` counts responses by status
  class and serves `/api/system/metrics` (operator only) with uptime, modules and jobs
  by state (`JobQueue.counts()`); 404 with a hint when off.
- `core/current.py`: `principal_var`, set by the guard and the core routes; every log
  record carries `principal_id`, printed as `principal=` (text) or `"principal"` (JSON).

## P06-05

- `ctx.principal` (request-scoped `principal_var`), `ctx.require(perm, principal=None)`
  for jobs and sockets. Jobs store who queued them (migration 0011, `JobRun.principal`,
  `principal` in job listings); a `Forbidden` in a job fails it at once, no retry.
- User secrets: `ctx.user_secret` / `ctx.set_user_secret`, scope
  `user:<id>:module:<id>`, the module scope in `trusted` mode or without a principal;
  names still limited to `[permissions] secrets`.
- Secret audit rows carry the requesting principal (system otherwise).
- `SecretStore.rekey` (one transaction, all or nothing) and `skyloft secret rotate-key`
  (key staged in `secrets.key.next`, core must be stopped, refused for an env key).
- Doctor `secrets` check without the key: expired → error, within 14 days → warn.
- `docs/guides/secrets.md`; authoring guide updated.

## P04-06

- `core/services.py`: `load_machines` validates `machines.toml` (kebab ids, address kinds,
  IP literals for static/tailscale, duplicates, exposure, ports) with `path: field` + hint;
  a missing file means no machines. Read fresh on each call: the operator may edit it.
- `CoreServicesRegistry` provided by the core as `services.registry`: binding → provider
  module must be loaded and declare the service (port/scheme defaults from its schema);
  candidates filtered by exposure, the caller's network kinds first, then operator order;
  TCP probes cached 15 s; errors `unknown_machine`, `service_unavailable`, `unreachable`
  with `tried` (address, kind, port, reason). UDP: first candidate, no probe.
- Orphaned bindings: logged at boot, listed by `/api/system/services` and the doctor
  `services` check (warn); a broken file is an error there, never a crash.

## P05-07

- Migration 0012: `notifications` table (recipient, sending module, link, actions JSON,
  held, delivered/read/answered timestamps).
- `core/notifications.py`: `CoreNotifications` provided as `notifications.transport`.
  `send` validates (title, level, shell-only link, kebab unique action ids), stores in the
  inbox and publishes `core.notification` to the recipient only; non-critical messages
  are held during quiet hours (`quiet_hours_start/end` + `timezone` instance settings,
  windows may cross midnight) and released by a 60 s loop in the lifespan.
- `Action(id, label, reply)` added to the contract; answers go to the sending module's
  `ctx.on_notification_action` handler (`Answer`), codes `not_found`, `invalid_action`,
  `reply_required`, `already_answered`, `no_handler`.
- API: `GET /api/notifications[?unread=true]`, `POST …/{id}/read`,
  `POST …/{id}/actions/{action}` — every principal sees only its own inbox.

## P03-07

- UI SDK: `subscribe`/`useEvent` (one EventSource, `?plain=true` so every topic arrives
  as `message`; `.*` prefixes), `useJob` (`/api/shell/jobs/{id}` + `core.job.*`),
  `pickFile` (camera roll / capture) and resumable chunked `upload`, primitives `Stack`,
  `Row`, `Card`, `Button`, `Field` (label/hint/error wired for screen readers),
  `getTheme`/`setTheme`. Frozen JS surface and reference updated.
- Design tokens `--sky-*` (light, dark by system or toggle), focus ring, skip link,
  reduced motion, sticky header with a scrolling tab strip, 44 px touch targets.
- Job events: the principal who queued a job gets its own copy (`core:jobs.own`, every
  role) unless `<module>:jobs` already covers them; `/api/shell/jobs/{id}` answers the
  queuer or a `<module>:jobs` holder, 404 otherwise.
- Bundles: `/api/m/<id>/ui/*` is 404 below the lowest tab audience; `/api/shell/tabs`
  drops `entry` for tabs the principal cannot open.
- Health: `registry.note_error` from the 500 handler (module routes) and failed jobs;
  `/api/system/modules` gives `health` (ok/degraded/failed) and `last_error`.
- Shell views `#/system` (modules, recent jobs with cancel, schedules; live) and
  `#/notifications` (inbox, actions, reply, mark read; unread badge live).

## P08-09

- `skyloft/exit_codes.py`: `ExitCode` OK 0, FAILED 1, USAGE 2, CORE_RUNNING 3 (restore and
  `secret rotate-key` now exit 3 when the core runs). An AST test forbids bare integers
  in `typer.Exit`/`_fail`; another compares the table in docs/guides/cli.md to the enum.
- `--json` on every read command (doctor, modules, module info/audit/lint/verify, secret
  list, backup list, lock --check, trust list, version); typer completion enabled.
- `skyloft module info <id>` (state, health, last error, manifest summary, lock entry,
  state size) and `skyloft module audit <id> [--since] [--action] [--limit]`.
- `serve --reload` refused without `SKYLOFT_DEV=1` (exit 2, hint).
- Doctor host checks: port (free vs taken), clock floor, permissions (state not
  group/other-writable, key 600), disk (1 GiB warn, 256 MiB error), backup age (7 days),
  failed modules with one sentence and the fixing command; loaded only once the schema
  check is clean. `migrate_core` creates `state/` as 0700 and drops group/other write.

## P08-06

- `skyloft/deploy.py`: `init_instance` writes `skyloft.toml` (format 1: instance name and
  hostname, server port/proxy/image, backup local/remote), `machines.toml`, `modules/`,
  `state/` (0700); idempotent; a hostname change needs `--change-hostname` (passkeys).
  Warnings until backups are on another disk and offsite.
- `render_compose`: core image `ghcr.io/<owner>/skyloft:v<version>`, root mounted at
  `/data`, run as the operator's uid:gid, port on 127.0.0.1 only, Caddy (80/443,
  generated Caddyfile) unless `proxy = "none"`; container modules from the lock merged
  as `mod-<id>-<svc>` and hardened (no ports, host network, privileged, caps, devices or
  host mounts; user 10001, read-only, no-new-privileges, state at /state).
- `make`: preflight (Docker with the sudo plan, Compose, lock drift), write only what
  changed, `pull`, `up -d --remove-orphans`, health gate with the last 50 log lines on
  failure; `--dry-run` writes and starts nothing. Every Docker call goes through a
  `Runner`; tests use a fake one and never touch the host's Docker.
- Doctor: `docker` and `compose` checks (containers running, none unhealthy) when the
  home holds `compose.yml`. Release workflow lowercases the image owner.
- Remaining: the run on the VM from a pristine snapshot (step Verify).

## P08-07

- `core/proxy.py`: container modules are mounted like in-process ones (UI bundle, guard)
  but their API is proxied to `entry.upstream` (`<service>:<port>` →
  `http://mod-<id>-<service>:<port>`, or `container_upstreams` in settings for dev and
  tests). Permission `<id>:access`; principal, request id and prefix sent as headers,
  client `X-Skyloft-*` dropped; bodies stream both ways; one pooled httpx client per
  event loop. Down container: 502 `module_unavailable` with the commands, `degraded`.
- Manifest: `entry.upstream` required for containers; `entry.health` is an HTTP path
  there (probed every 30 s by the lifespan; recovery clears the error); containers cannot
  provide contracts in 1.0. `httpx` becomes a core dependency.
- CLI `skyloft module start|stop|logs <id>`: `docker compose` on the module's services
  only (found by the `org.skyloft.module` label `make` writes).
- Tests: a local server stands in for the container; Docker through a fake runner. The
  real run of `container-fake` on the VM remains.

## P08-10

- `POST /api/system/update {version}` (`core:instance.update`, admin): validates the
  version (newer than the running core), refuses when not deployed by `make` or when an
  update is pending; writes `update-request.json` atomically. `GET` returns the status.
- Host side: `make` writes `systemd/skyloft-updater.{path,service}` (user units; the path
  unit fires on the request file). `skyloft update [VERSION] [--from-request]` consumes
  the request and runs `run_update`: snapshot `pre-update <v>`, image tag in
  `skyloft.toml`, `make` with the health gate; on failure old image, `compose stop
  skyloft`, restore the snapshot, `make` again → `rolled_back` (or `failed` with the
  commands). Progress in `update-status.json`, shown on the system page (polled while
  running).
- Threat model rows A10 (no host command from a session) and A11 (container identity).

## Deployment root (no step)

- `Settings.home` defaults to the nearest parent holding `skyloft.toml` (else the
  current directory): `skyloft <command>` works anywhere inside a root; `SKYLOFT_HOME`
  and `--dir` still win. `make`, `update` and `module start|stop|logs` use it.
- `make` pulls with `--ignore-pull-failures`, so a locally built image works before
  releases exist. Install docs and the scaffold point at the real repository.

## P03-08

- `ctx.badge(tab, count, to=None)` → `core/badges.py`: in memory, a shared count and
  per-principal ones that win. `core.tab.badge` carries only the tab id, under a permission
  per audience (`core:tabs.<role>`); each shell then reads its own `/api/shell/badges`.
- Shell route `#/m/<id>/<tab>/<path>`: `path` prop, decoded once. Same tab, new path:
  the prop changes and the state stays; the error boundary retries on a new path.
- Every navigation has a turn number: a view whose code arrives after a newer navigation is
  dropped (before, it replaced the newer one).
- UI SDK: `copyText` (falls back to a hidden selection on plain HTTP), `CopyButton`.

## P07-08

- `file_response` and `stream_response` add `sandbox; default-src 'none'; style-src
  'unsafe-inline'; img-src data:`. PDF is exempt: browsers refuse their viewer in a sandbox.
- Not covered on purpose: what a module returns by itself (`HTMLResponse`, a container
  behind the proxy) is module code, trusted at installation (threat U8).

## P05-08

- `@ctx.background("name")`: async only, name unique per module. Delay 1 s doubling to 60 s;
  60 s of running forgives earlier crashes and clears the module's `degraded` mark, unless
  another of its tasks still fails. `return` ends the task for good.
- Started by the lifespan, so `doctor` and `gc` load modules without running them. Stopped
  first on shutdown, 10 s of grace in total.

## P04-07

- `ctx.cache_dir` → `<cache>/modules/<id>`; default `state/cache`, or `[server] cache`
  (mounted at `/cache`, `SKYLOFT_CACHE_DIR`). Snapshots skip `state/cache` only at the top:
  a module's own folder called `cache` inside its state is still saved.
- Found on the way, fixed with a test each:
  - on the host, `backup now` and `doctor` ignored `[backup] local` and used `backups/`;
  - a fragment could mount the host with the long volume syntax or a variable, and run as
    root; named volumes were accepted but never declared, which broke `compose up`;
  - containers ran as 10001 while their state belonged to the operator: unwritable, and
    private files would have made snapshots fail. They now share the core's identity, and
    `make` creates the mounted directories (Docker would, as root).

## P08-12

- `deployment_state(root)` renders what this core would generate and compares it with
  `compose.yml`, service by service, plus the `Caddyfile`. Reads files only, so it works in
  the container: `SKYLOFT_HOST_ROOT` gives the path on the host. The core adds "modules
  changed since it started" by comparing the lock with the one it booted on.
- The command shown upgrades the host's `skyloft` first when an older one generated the file.
- The core carries the lock's digest as a label: `make` after a Python module install
  recreates it (before, Compose saw no change and the module never loaded).

## P08-11

- `scripts/prove_deployment.py`: ten steps, own temporary root, compose project
  `skyloft-proof`, port 8123, images under a registry name nobody serves. Refuses without
  `--this-machine-is-disposable` and on any machine that has containers.
- `tests/docker_shim.py` stands in for `docker` and runs the generated file as processes, so
  the script itself is tested on every push. Docker's own part (image, users, mounts,
  network, systemd units) is what the VM run proves.
- Found by writing and trying it, fixed with a test each:
  - a container module with `entry.health` could not be installed at all;
  - the Docker plan named an Ubuntu package that Debian does not have;
  - host commands ignored `[server] port`: `restore` could run under a live core;
  - after a rollback or a restore, container modules kept writing to the replaced state;
  - an unsafe fragment is now refused at install, not at the next `make`.
- Remaining: the run in the VM.

## P08-13

- `skyloft make` is now `skyloft start`, with no alias: nothing was released. Entries above
  keep the old name.
- `stop` is `docker compose stop`: Docker's `unless-stopped` policy then leaves the instance
  down after a reboot, until `start`.
- `status` answers "does it run", `doctor` "why not". States: `running`, `degraded`,
  `stopped`, `not started`, `unknown` (Docker does not answer). A program answering on the
  port while every container is down does not count as the instance.
- `status` also compares the lock with the label of the last `start`, so a Python module
  installed since is listed. The proof script covers stop, status and start again.

## P07-09

- Before: `init` required a hostname and opened 80/443 through Caddy for a public
  certificate, with no login behind. Now loopback by default, `--listen` for a private
  address, `--hostname` optional, Caddy opt-in with `tls internal`.
- `skyloft/core/private.py` sits inside the proxy-header middleware, so it judges the
  real client and host. It runs before modules, `[public]` routes and webhooks. No opt-out.
- Ports are always published on loopback too: the health gate and the CLI use it.
- `Origin` is compared by name, not port or scheme: HTTPS is often made on the host.
- Tests never ask a DNS server (`tests/conftest.py`).

## P08-11: the run on a real Docker (2026-12-29)

- Debian 13 VM, Docker 26.1.5, Compose 2.26.1, 4 vCPU, 4 GB. All twelve steps `ok`, the
  update through the systemd units, the rollback from a release that never starts.
- What the stand-in could not show, fixed with a test each:
  - the user's systemd session had started before it joined the `docker` group: the updater
    was refused by Docker, then "rolled back" by swapping the state under running containers,
    and hid the cause. An update now runs the preflight before it changes anything, never
    swaps the state when `compose stop` fails, and names the cause. The plan says to restart
    the machine, not only to log in again;
  - a new hostname rewrote `Caddyfile` but Compose saw no change, so Caddy kept the old
    certificate. Its label now carries the file's digest.
- Also tried by hand: `--listen` on the VM's address, plain and with `--proxy caddy`, with a
  name and with the bare address; HTTPS verified against Caddy's own root.
- One run was cut: Docker had given the proof's network the range the SSH client came from.
  Not a core defect, but likely on a company network: deploy.md says how to reserve a range.
- Not tried: `tailscale serve`, and a visitor from another physical machine.

## P08-14

- Proved on the Debian 13 VM with Docker removed and a new user: `./install.sh` at a
  terminal, Enter to every question, ends on a healthy core in 64 s. Also: a second run
  (settings kept), `--yes -- --listen <LAN address> --port 8124` in a path with a space,
  then `status`, `logs`, `restart`, `stop`.
- `sg docker` gives the new group to the script; the session and the updater service only
  have it after a restart of the machine, so the script says so.
- Two instances with the same name replaced each other's containers without a word, since
  Compose only knows the name. The preflight now refuses the second one.
- Tailscale: the question keeps the core on loopback and prints `tailscale serve`. A port
  published on the VPN address must exist when Docker starts, which is not certain at boot.
- Not tried: `tailscale serve` itself, Ubuntu, and the script through `curl`, which needs a
  public repository and a published release.

## P08-15

- Proved on the VM with Caddy, the update service enabled and a backup: `uninstall`, then
  `start` finds the data again; `--purge` with a wrong name deletes nothing, with the right
  one it leaves only `backups/`.
- That run found what the fake could not: `systemctl disable --now` fails on the updater's
  service, whose link it has just removed. Only the watcher is stopped now.
- Caddy's volume stays without `--purge`: devices already trust that certificate.

## Release decisions (2026-12-29)

- Owner decisions: the code is published as a new repository, `skyloft-core`, with a cleaned
  history, since pull request refs would keep the old commits; the official key exists (its
  public half is shipped, the private one is with the owner); the VM on the owner's server is
  the reference one.
- The whole authoring guide was run on the VM. Fixed: `keygen` crashed when the folder of
  `--out` did not exist, which is what the guide tells to type; `verify` on a missing file
  printed a traceback; the default registry named an organisation nobody owns, so anyone
  could have claimed it; the guide verified an artifact before trusting its key, which is
  always refused.
- Published 2026-12-29. The three public CI jobs pass, `deployment` included; on the VM,
  `install.sh` and the module template work from the public address. Next: the owner's module
  trial, then the tag, the image made public and the registry filled.

## P03-09

- Still no build step: the hub's Tailwind classes were rewritten as plain CSS over the
  `--sky-*` tokens. Tokens added: `sidebar`, `hover`, `input`, `link`, `danger-fill`,
  `radius-card`, `shadow`, `control-font`.
- One deliberate difference: in the dark theme white on the hub's blue is 3.8:1. The button
  fill is slightly darker (5.2:1) and the hub's blue stays for links (`--sky-link`).
- Controls are 36 px high with a mouse, 44 px with a finger (`pointer: coarse`).
- Icons: 107 Lucide shapes in one 23 KB module, shared by the menu and the SDK.
- `main` is the first group of the menu; it used to follow `dev` or `apps`.

## P04-08

- `skyloft/core/upkeep.py`, one pass every 15 minutes. A snapshot is due a day after the last
  one of any kind; only those marked `automatic` are pruned, so a manual or pre-upgrade one
  never disappears.
- Found while reading the settings before the freeze: `name`, `restore_test_days` and
  `secret_expiry_warning_days` were shown and stored but read by nothing. They now act: the
  name in the shell, the two delays in the reminders, the log and `doctor`.
- `init --remote` and `[backup] remote` were written and never used: removed. An offsite copy
  is P20-06 (`backup.target`), and adding an option later is a minor change.
- `skyloft --help` groups commands: instance, data, modules, advanced; `skyloft module --help`
  separates using a module from writing one.

## P10-05

- The authoring guide was followed again on the VM with a new module (a shopping list: table,
  setting, tab, badge, job), starting from the public repository: install on 0.1.0, core
  upgraded to 1.0.0 with the data kept, module updated, rolled back and uninstalled, `doctor`
  clean, no core patch needed. Done by the maintainer, not by an outside author: the first
  outside feedback goes into 1.0.x.
- What it found, now fixed and tested: the guide's `ctx.publish` example was refused by the
  core, it never showed a table; the documented manifest excluded core 1.0; `[requires]
  skyloft` was accepted but never checked; `uninstall --purge` left `trust.toml`; a plain form
  glued its button to the field.
- The release workflow now stops before anything is public when the tag, the version, the
  changelog or the official key is wrong.
- Released 2026-12-29: tag `v1.0.0`, GitHub release, public `amd64` image, `hello` signed with
  the official key in `skyloft-registry`. Checked afterwards on the VM as a stranger would:
  `install.sh` through `curl` with the published image, then `skyloft module install hello`
  by name.

## After 1.0

- 1.1.0: `skyloft update` without a version. The core goes first, with the transaction it
  already had; only then uv installs the wheel of the same release for the command, and the new
  command runs `start`. A clone's `skyloft:local` image has no next release, so the published
  one takes over. Proved on the VM from a clone marked 0.9.9 to the real 1.0.0.
- 1.2.0: modules from the browser and several at once. `skyloft/core/shelf.py` turns what was
  asked into one plan (each module once, required ones first), and the command and the API both
  apply it, all or nothing. Found on the VM, both in 1.1.0: under Docker the core did not restart
  by itself after a module change, and uv had no writable cache inside the container.
