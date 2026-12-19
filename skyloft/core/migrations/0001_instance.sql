-- Instance-wide key/value facts (instance id, creation date). Never module data.
CREATE TABLE instance_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
