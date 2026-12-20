-- Background jobs, owned by a module (or 'core'). A row never disappears on its own:
-- it ends in done, failed or cancelled; garbage collection is P04-05.
CREATE TABLE jobs (
    id               TEXT PRIMARY KEY,
    module           TEXT NOT NULL,
    kind             TEXT NOT NULL,
    payload          TEXT NOT NULL DEFAULT '{}',
    state            TEXT NOT NULL DEFAULT 'queued'
                     CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL,
    timeout_s        REAL NOT NULL,
    idempotency_key  TEXT,
    run_after        TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT,
    result           TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    UNIQUE (module, idempotency_key)
);

CREATE INDEX jobs_due ON jobs (state, run_after);
