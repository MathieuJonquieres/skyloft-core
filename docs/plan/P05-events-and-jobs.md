# P05 — Events, jobs and scheduling

Goal: a module can push an event to the browser and run work in the background without
building its own queue, websocket or scheduler.

### P05-01 ✅ Event bus with permission filtering (deps: P02-03, P04-01)
- **Do**: publish from a module or the core; subscribers filtered by principal and role.
- **Verify**: a guest subscriber never receives an admin event.
- **Notes**: No module-to-module subscription; contracts only. Done in `skyloft/core/events.py`
  (`ctx.publish`, owner-only by default); SSE consumes `subscribe`/`since` in P05-02.

### P05-02 ✅ SSE endpoint with heartbeat and reconnect (deps: P05-01)
- **Do**: `/api/events`, `Last-Event-ID`, heartbeat, clean disconnect.
- **Verify**: reconnect resumes after the last received id; no leak on disconnect.
- **Notes**: The shell consumes it through the UI SDK (P03-04). Done in `skyloft/api/events.py`;
  `event: resync` when replay cannot cover the gap.

### P05-03 ✅ WebSocket support behind the guard (deps: P05-01)
- **Do**: upgrade handshake resolves the principal, permission checked once, close codes.
- **Verify**: anonymous upgrade refused; revoked session closes the socket.
- **Notes**: Needed by terminal (P27), CRDT sync (P28) and live logs. Same guard as HTTP;
  1008 on refusal, 4401 via `runtime.sockets.revoke(principal_id)`.

### P05-04 ✅ Job queue with retries, timeout and cancellation (deps: P04-01)
- **Do**: enqueue, idempotency key, backoff, timeout, cancel, persisted state.
- **Verify**: a job survives a restart and resumes or fails with a reason.
- **Notes**: One scheduler, not twelve; modules declare jobs in `[[jobs]]`. Done in
  `skyloft/core/jobs.py`; list/cancel at `/api/system/jobs`, UI events in P05-06.

### P05-05 ✅ Persisted scheduler (deps: P05-04)
- **Do**: interval, cron and one-shot `run_at` schedules, per-module ownership, visible
  next run.
- **Verify**: a schedule survives restart and does not double-fire.
- **Notes**: Alerts (P29) and Renovate (P26) depend on it. Done in `skyloft/core/scheduler.py`
  and `cron.py` (no dependency); visible at `/api/system/schedules`.

### P05-06 ✅ Job lifecycle events to the UI (deps: P05-02, P05-04)
- **Do**: queued/running/failed/done events, progress percentage.
- **Verify**: the drive upload shows progress without polling.
- **Notes**: Defined once here so no module invents its own progress protocol. `core.job.<state>`
  and `core.job.progress` via `job.progress(pct)`; receivers need `<module>:jobs`. Drive: P20.

### P05-07 ✅ Core notifications (deps: P05-01, P06-01)
- **Do**: `notifications.transport` provided by the core: inbox, live delivery over SSE,
  deep link, actions with reply routed to the sending module, quiet hours in settings.
- **Verify**: a module notifies, the principal receives it live with its link; a reply
  reaches the module; quiet hours hold non-critical messages.
- **Notes**: Done: `core/notifications.py`, `/api/notifications`, `ctx.on_notification_action`.
  External channels (ntfy, web push) come as modules later.

### P05-08 ✅ Supervised background tasks (deps: P05-04, P06-04)
- **Do**: `@ctx.background("name")` on an async function; started with the core, restarted
  with backoff, cancelled on shutdown, state in `/api/system/modules`.
- **Verify**: a crashing task restarts and shows `degraded`; it never stops the core.
- **Notes**: From the v1 delta: 10 s sampling and watchers do not fit the job queue.
  `core/background.py`; only `serve` starts them, never `doctor` or `gc`.
