-- What a sync did, in words and numbers (plan M5d, decision D23).
--
-- `sync_runs` has existed since the first migration, with the counts of what was seen and new.
-- A sync from the app also needs how many activities it changed, and the plain-words result that
-- the main page shows ("2 new runs, 1 updated, wellness up to date"), so it still reads the same
-- after the app restarts. `error` keeps the technical reason for a failure.
ALTER TABLE sync_runs ADD COLUMN activities_updated INTEGER;
ALTER TABLE sync_runs ADD COLUMN message TEXT;
