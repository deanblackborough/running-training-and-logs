-- Shoes and the mileage on them.
--
-- Garmin keeps gear in Connect, but neither its Personal API nor the activity files carry it, so
-- the runner keeps their own list here. Like the notes, a shoe is the runner's own data: sync,
-- parse and backfill never write to these tables, and a shoe is never filled in from Garmin.
--
-- A shoe's mileage is not stored. It is worked out each time as `start_km` plus the distance of
-- the runs assigned to it that are dated after `as_of_date`. `start_km` is the mileage the shoe
-- had when it was added (what Garmin or a hand count said), and `as_of_date` is the date of the
-- last run that figure already includes, so no run is counted twice. Moving a run from one shoe
-- to another therefore corrects both totals, with nothing to repair.

CREATE TABLE shoes (
    id             INTEGER PRIMARY KEY,
    -- Names are unique whatever the case ("Pegasus" and "pegasus" are the same shoe).
    name           TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 60),
    start_km       REAL NOT NULL DEFAULT 0 CHECK (start_km >= 0 AND start_km <= 100000),
    as_of_date     TEXT NOT NULL,                  -- the last run date start_km already includes
    replace_at_km  REAL NOT NULL DEFAULT 650 CHECK (replace_at_km > 0 AND replace_at_km <= 100000),
    -- The shoe new runs get when a sync brings them in. At most one shoe is the default.
    is_default     INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    retired_on     TEXT,                           -- NULL while the shoe is in use
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    -- A retired shoe is not given to new runs.
    CHECK (retired_on IS NULL OR is_default = 0)
);
CREATE UNIQUE INDEX shoes_one_default ON shoes (is_default) WHERE is_default = 1;

-- Which shoe a run was done in: at most one per activity, and only the app writes here (D5).
-- There is deliberately no ON DELETE CASCADE on either side: with foreign keys on, SQLite refuses
-- to delete an activity that has a shoe, or a shoe that has runs, so nothing is lost by accident.
CREATE TABLE activity_shoes (
    activity_id  INTEGER PRIMARY KEY REFERENCES activities (garmin_activity_id),
    shoe_id      INTEGER NOT NULL REFERENCES shoes (id),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX activity_shoes_shoe ON activity_shoes (shoe_id);
