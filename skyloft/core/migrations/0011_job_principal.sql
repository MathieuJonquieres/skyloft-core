-- Who queued the job (JSON principal), so a handler can check permissions for them.
-- NULL for jobs queued by the core or a schedule.
ALTER TABLE jobs ADD COLUMN principal TEXT;
