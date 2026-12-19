-- Encrypted secrets. The value is AES-GCM ciphertext bound to (scope, name); metadata only
-- in clear. scope is 'instance' (core only) or 'module:<id>'.
CREATE TABLE secrets (
    scope      TEXT NOT NULL,
    name       TEXT NOT NULL,
    nonce      BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    PRIMARY KEY (scope, name)
);
