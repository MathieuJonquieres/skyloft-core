-- Storage accounting per module and space, optional limits, and blob reference counts.
CREATE TABLE quota_usage (
    module     TEXT NOT NULL,
    space      TEXT NOT NULL,
    bytes      INTEGER NOT NULL DEFAULT 0,
    limit_bytes INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (module, space)
);

CREATE TABLE blobs (
    module     TEXT NOT NULL,
    blob       TEXT NOT NULL,
    space      TEXT NOT NULL,
    size       INTEGER NOT NULL,
    refcount   INTEGER NOT NULL CHECK (refcount >= 0),
    created_at TEXT NOT NULL,
    orphaned_at TEXT,
    PRIMARY KEY (module, blob)
);

CREATE INDEX blobs_orphans ON blobs (orphaned_at) WHERE refcount = 0;
