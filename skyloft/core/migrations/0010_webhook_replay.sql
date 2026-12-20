-- Signatures or delivery ids already accepted, kept for the replay window.
CREATE TABLE webhook_seen (
    module     TEXT NOT NULL,
    key        TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (module, key)
);
