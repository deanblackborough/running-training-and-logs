-- Planned workouts: what a run or ride was planned to be, next to what was done (plan M10).
--
-- When an activity is started from a structured workout (made in Garmin Connect or on the
-- watch), its FIT file, already downloaded, holds the plan: the workout's name, each step with
-- its duration and target, and on every lap the number of the step that lap was done against.
-- `parse` reads that in. Nothing here comes from a new Garmin request, and the tables hold only
-- Garmin's derived data: running `parse` again rebuilds them.
--
-- Only running and cycling workouts with a real plan are kept (see garmin/fit.py): the watch's
-- placeholder with no duration and no target, and strength or breathing workouts, are not.
-- An activity without a row in `workouts` was not done against a plan we can see. That is not
-- the same as no plan: a workout that was scheduled but never started leaves nothing at all.

CREATE TABLE workouts (
    activity_id  INTEGER PRIMARY KEY REFERENCES activities (garmin_activity_id) ON DELETE CASCADE,
    name         TEXT,                    -- as typed in Garmin Connect, for example 'Easy 20 mins'
    sport        TEXT NOT NULL CHECK (sport IN ('running', 'cycling'))
);

-- One row per step of the plan, in the file's own numbering (the laps refer to it). A repeat step
-- is a marker only: it says to go back to step `repeat_from` and do the steps in between
-- `repeat_times` times in all.
CREATE TABLE workout_steps (
    activity_id    INTEGER NOT NULL REFERENCES workouts (activity_id) ON DELETE CASCADE,
    step_index     INTEGER NOT NULL,
    name           TEXT,
    intensity      TEXT CHECK (intensity IN
                       ('warmup', 'active', 'interval', 'recovery', 'rest', 'cooldown')),
    duration_type  TEXT NOT NULL
                   CHECK (duration_type IN ('time', 'distance', 'open', 'repeat', 'other')),
    duration_s     REAL,                  -- for 'time'
    duration_m     REAL,                  -- for 'distance'
    repeat_from    INTEGER,               -- for 'repeat'
    repeat_times   INTEGER,               -- for 'repeat'
    target_type    TEXT NOT NULL
                   CHECK (target_type IN ('open', 'heart_rate', 'speed', 'cadence', 'other')),
    -- A target is a zone or a custom range, never both. Units: beats per minute, metres per
    -- second, steps per minute (running, both feet) or revolutions per minute (cycling).
    target_zone    INTEGER,
    target_low     REAL,
    target_high    REAL,
    PRIMARY KEY (activity_id, step_index)
);

-- Which step each lap was done against, and how long the lap was inside the step's heart rate or
-- pace range. NULL means "not known" (no plan, a lap outside the plan, a step with no range, or no
-- readings), never zero. Laps are kept for a ride only when it has a plan.
ALTER TABLE laps ADD COLUMN planned_step INTEGER;
ALTER TABLE laps ADD COLUMN in_range_s REAL;
ALTER TABLE laps ADD COLUMN below_range_s REAL;
ALTER TABLE laps ADD COLUMN above_range_s REAL;

-- Garmin's own score for how closely the workout was followed (detail JSON, 0 to 100). How it is
-- worked out is not published, so it is kept and shown as Garmin's figure and nothing more.
ALTER TABLE activities ADD COLUMN workout_compliance INTEGER;
