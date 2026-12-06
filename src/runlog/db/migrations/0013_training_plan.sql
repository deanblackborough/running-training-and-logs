-- The training plan: sessions planned for days, and the runs done against them.
--
-- The plan is written by the runner (it comes from a chat with an AI and is pasted in), so, like the
-- notes and the shoes, it is the runner's own data: sync, parse and backfill never write to these
-- tables. A week need not have a plan, and a run need not have a session: a link is a choice the
-- runner makes by hand, and nothing is ever linked automatically.
--
-- The week and the weekday of a session are not stored. They are worked out from `plan_date`, so
-- they can never disagree with it. A week's label ("test", "step-back") has its own small table,
-- keyed by the Monday that starts the week.

CREATE TABLE plan_sessions (
    id             INTEGER PRIMARY KEY,
    -- The local date the session is planned for, as YYYY-MM-DD: the same kind of date an activity has.
    plan_date      TEXT NOT NULL CHECK (plan_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    -- Two sessions on one day (a run and a ride) are told apart by their place in the day.
    position       INTEGER NOT NULL DEFAULT 1 CHECK (position BETWEEN 1 AND 9),
    -- easy, long, structured, test, race, bike or rest. The list lives in the code, not here, so
    -- adding a type needs no migration; the code checks it before anything is saved.
    type           TEXT NOT NULL CHECK (length(type) BETWEEN 1 AND 20),
    title          TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 100),
    -- The planned total for the session, or NULL. A session may have a distance, a time, or both.
    distance_km    REAL CHECK (distance_km IS NULL OR (distance_km > 0 AND distance_km <= 1000)),
    duration_min   INTEGER CHECK (duration_min IS NULL OR (duration_min > 0 AND duration_min <= 1440)),
    -- In the runner's own zone words ("Z1-Z2", "threshold"), not a heart rate: zones move.
    intensity      TEXT CHECK (intensity IS NULL OR length(intensity) <= 60),
    target_hr_max  INTEGER CHECK (target_hr_max IS NULL OR (target_hr_max >= 60 AND target_hr_max <= 230)),
    fuel_g_per_h   INTEGER CHECK (fuel_g_per_h IS NULL OR (fuel_g_per_h >= 0 AND fuel_g_per_h <= 200)),
    notes          TEXT CHECK (notes IS NULL OR length(notes) <= 1000),
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (plan_date, position)
);

-- A name for a week of the plan, such as "test" or "step-back". `week_start` is that week's Monday.
CREATE TABLE plan_weeks (
    week_start  TEXT PRIMARY KEY CHECK (week_start GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    label       TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 40)
);

-- Which session an activity was done against: at most one per activity, and several activities may
-- share a session (a long run the watch recorded in two parts). Only the app writes here (D5).
-- There is deliberately no ON DELETE CASCADE on either side: with foreign keys on, SQLite refuses to
-- delete an activity that is linked, or a session that has activities, so nothing goes by accident.
-- Deleting a session in the app unlinks its activities first, in one step.
CREATE TABLE plan_links (
    activity_id  INTEGER PRIMARY KEY REFERENCES activities (garmin_activity_id),
    session_id   INTEGER NOT NULL REFERENCES plan_sessions (id),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX plan_links_session ON plan_links (session_id);
