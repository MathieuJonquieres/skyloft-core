-- Schedules that enqueue jobs. origin = 'manifest' (synced from [[schedules]] at load)
-- or 'code' (ctx.schedule_once / ctx.schedule_every). A schedule with no next_run is spent.
CREATE TABLE schedules (
    module     TEXT NOT NULL,
    id         TEXT NOT NULL,
    job        TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    kind       TEXT NOT NULL CHECK (kind IN ('interval', 'cron', 'once')),
    spec       TEXT NOT NULL,
    tz         TEXT NOT NULL DEFAULT 'UTC',
    origin     TEXT NOT NULL CHECK (origin IN ('manifest', 'code')),
    next_run   TEXT,
    last_run   TEXT,
    last_job   TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (module, id)
);

CREATE INDEX schedules_due ON schedules (next_run);
