-- A heartbeat for long jobs (plan M6).
--
-- A sync is over in under a minute, so a "running" row that is ten minutes old can safely be called
-- dead. A history backfill takes half an hour or more, so a row's age says nothing about whether
-- its job is alive. A running job now touches `heartbeat_at` every few seconds, and a row only
-- counts as dead when its heartbeat (or, for a row that never had one, its start) is ten minutes
-- old. That keeps the "one at a time" lock honest for jobs of any length.
ALTER TABLE sync_runs ADD COLUMN heartbeat_at TEXT;
