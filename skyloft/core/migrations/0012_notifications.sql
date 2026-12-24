-- The core's notification inbox (notifications.transport). One row per message and
-- recipient; a reply to an action is kept with it.
CREATE TABLE notifications (
    id            TEXT PRIMARY KEY,
    recipient     TEXT NOT NULL,
    module        TEXT NOT NULL,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    level         TEXT NOT NULL CHECK (level IN ('info', 'warning', 'critical')),
    link          TEXT,
    actions       TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL,
    held          INTEGER NOT NULL DEFAULT 0,
    delivered_at  TEXT,
    read_at       TEXT,
    action        TEXT,
    reply         TEXT,
    answered_at   TEXT
);

CREATE INDEX notifications_inbox ON notifications (recipient, created_at);
