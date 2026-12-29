# P07 — HTTP surface

Goal: a module can stream a video, receive an upload, expose a signed webhook and answer a
public share link without owning any of the plumbing.

### P07-01 ✅ Streaming and `Range` pass-through (deps: P02-02)
- **Do**: streamed responses, `Range`, `Content-Disposition`, backpressure, timeouts.
- **Verify**: seeking in a 1 GB video does not read the whole file.
- **Notes**: Everything stays same-origin and guarded. `ctx.file_response()` and
  `stream_response()` in `skyloft/core/http.py`.

### P07-02 ✅ Central upload limits and chunk handling (deps: P07-01)
- **Do**: max body size, chunked uploads, resumable offsets, timeout, temp storage.
- **Verify**: exceeding the limit is refused before the first byte is stored.
- **Notes**: The drive (P20-02) consumes this; no module parses multipart by hand.
  `BodyLimitMiddleware` + `/api/uploads` (`skyloft/core/uploads.py`), `ctx.uploads.claim()`.

### P07-03 ✅ Public routes and rate limiting (deps: P02-03)
- **Do**: `[public] paths` in `module.toml`, mounted without the guard, token validated by
  the module, per-token rate limit in the core.
- **Verify**: a public share link works with no cookie; the same token is throttled.
- **Notes**: Needed for share links, login, OAuth callbacks and webhooks. Defaults: 30/min
  per public token, 600/min per principal (`skyloft/core/ratelimit.py`).

### P07-04 ✅ Webhook signature helper (deps: P07-03)
- **Do**: HMAC + timestamp + replay window, constant-time compare.
- **Verify**: a replayed or altered payload is refused.
- **Notes**: GitHub and alert providers use it. `ctx.webhooks.verify()` /
  `verify_github()`; replays remembered in the core DB (`skyloft/core/webhooks.py`).

### P07-05 ✅ Error envelope and request id (deps: P06-04)
- **Do**: `{code, message, hint?, request_id}` for every 4xx/5xx, no stack traces.
- **Verify**: an unhandled module exception returns the envelope, not HTML.
- **Notes**: Modules raise typed errors (`ApiError`), the core renders them. `core/envelope.py`; 413 and
  404 shell paths use the same shape.

### P07-06 ✅ Proxy awareness, static assets, security headers (deps: P07-01)
- **Do**: forwarded proto/host, HTTPS detection, immutable hashed assets, CORS off.
- **Verify**: `doctor` detects plain HTTP and warns about degraded features.
- **Notes**: One origin, one Caddy, one auth middleware. `core/edge.py` (trusted proxies, security
  headers, shell CSP); module bundles at `/api/m/<id>/ui/`; `skyloft doctor --url` transport check.

### P07-07 ✅ Readiness, metrics, principal in logs (deps: P07-05, P06-04)
- **Do**: `/api/system/ready` (DB, modules, jobs), optional metrics endpoint off by
  default, principal on every log record.
- **Verify**: readiness flips on a failed dependency; metrics 404 unless enabled.
- **Notes**: Gate J. No telemetry, ever. `test_observability.py`; `SKYLOFT_METRICS=true`
  enables Prometheus text at `/api/system/metrics`.

### P07-08 ✅ User files served in a sandbox (deps: P07-01, P07-06)
- **Do**: `file_response` and `stream_response` send `Content-Security-Policy: sandbox` with
  no script source.
- **Verify**: in a browser, an uploaded HTML page opened inline runs no script.
- **Notes**: From the v1 delta; threat T6 relied on the shell's CSP, which does not cover files.

### P07-09 ✅ Never public (deps: P07-06, P08-05)
- **Do**: `[server] listen` on a private address; the core refuses public visitors, foreign
  host names and cross-site changes ([ADR-016](../adr/ADR-016-private-network-only.md)).
- **Verify**: a public address cannot be configured; a forwarded public visitor gets a 403.
- **Notes**: Owner's decision, 2026-12-29. Caddy is opt-in and signs its own certificate.
