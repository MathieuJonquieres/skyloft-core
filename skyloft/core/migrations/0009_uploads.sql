-- Resumable upload sessions. Bytes live in state/uploads/<id>.part until a module claims them.
CREATE TABLE uploads (
    id         TEXT PRIMARY KEY,
    module     TEXT NOT NULL,
    principal  TEXT NOT NULL,
    space      TEXT NOT NULL DEFAULT 'default',
    filename   TEXT NOT NULL,
    size       INTEGER NOT NULL,
    offset     INTEGER NOT NULL DEFAULT 0,
    state      TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'complete', 'claimed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
