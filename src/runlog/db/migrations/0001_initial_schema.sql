-- Initial schema. The design is in docs/PLAN.md, section 4 (data model).
--
-- Conventions:
--   * Dates and times are ISO 8601 text. Timestamps we write ourselves are UTC, like
--     2026-11-21T10:45:00Z.
--   * Booleans are 0 or 1.
--   * The raw Garmin JSON and FIT files are NOT stored here. They live under
--     data/raw/activities/<id>/ and data/raw/wellness/<date>.json (decision D4), so these
--     tables only hold the columns we query.

-- Activities of every type, pulled from Garmin (D15). Sync writes this table and never
-- touches enrichments (D5).
CREATE TABLE activities (
    garmin_activity_id        INTEGER PRIMARY KEY,
    start_time_utc            TEXT NOT NULL,
    local_date                TEXT NOT NULL,
    type                      TEXT NOT NULL,       -- Garmin type key, for example 'running'
    is_run                    INTEGER NOT NULL DEFAULT 0 CHECK (is_run IN (0, 1)),
    garmin_name               TEXT,
    distance_m                REAL,
    duration_s                REAL,
    elapsed_s                 REAL,
    avg_hr                    INTEGER,
    max_hr                    INTEGER,
    avg_cadence               REAL,
    elev_gain_m               REAL,
    aerobic_training_effect   REAL,
    anaerobic_training_effect REAL,
    training_load             REAL,
    source                    TEXT NOT NULL DEFAULT 'api' CHECK (source IN ('api', 'export')),
    first_seen_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_synced_at            TEXT,
    -- Set when Garmin stops returning the activity. The row is kept, with its enrichment (D16).
    missing_from_garmin_at    TEXT
);
CREATE INDEX activities_local_date ON activities (local_date);
CREATE INDEX activities_is_run_start ON activities (is_run, start_time_utc);

-- Laps come from the FIT file: the JSON detail doesn't have them (Phase 0 finding).
CREATE TABLE laps (
    id           INTEGER PRIMARY KEY,
    activity_id  INTEGER NOT NULL REFERENCES activities (garmin_activity_id) ON DELETE CASCADE,
    lap_index    INTEGER NOT NULL,
    distance_m   REAL,
    duration_s   REAL,
    avg_hr       INTEGER,
    max_hr       INTEGER,
    avg_cadence  REAL,
    elev_gain_m  REAL,
    -- 1 for a tiny trailing lap, for example the last 9 m of an 18 km run.
    is_partial   INTEGER NOT NULL DEFAULT 0 CHECK (is_partial IN (0, 1)),
    UNIQUE (activity_id, lap_index)
);

CREATE TABLE wellness_daily (
    date               TEXT PRIMARY KEY,
    resting_hr         INTEGER,
    hrv_last_night     INTEGER,
    hrv_weekly_avg     INTEGER,
    hrv_status         TEXT,
    sleep_duration_s   INTEGER,
    sleep_score        INTEGER,
    body_battery_high  INTEGER,
    body_battery_low   INTEGER,
    stress_avg         INTEGER,
    vo2max             REAL,
    steps              INTEGER,
    last_synced_at     TEXT
);

-- Enrichment types are data, not code (D8): add a row to add a kind of note.
-- Retire a type by setting active = 0 rather than deleting it, and don't change a scale
-- once the type has data. Add a new type instead.
CREATE TABLE enrichment_types (
    id               INTEGER PRIMARY KEY,
    key              TEXT NOT NULL UNIQUE
                     CHECK (key GLOB '[a-z]*' AND key NOT GLOB '*[^a-z0-9_]*'),
    label            TEXT NOT NULL,
    value_kind       TEXT NOT NULL CHECK (value_kind IN ('scale', 'number', 'text', 'bool')),
    scale_min        INTEGER,
    scale_max        INTEGER,
    scale_hint       TEXT,                -- for example '0 = no pain, 10 = unable to run'
    show_by_default  INTEGER NOT NULL DEFAULT 1 CHECK (show_by_default IN (0, 1)),
    sort_order       INTEGER NOT NULL DEFAULT 0,
    active           INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (value_kind <> 'scale'
           OR (scale_min IS NOT NULL AND scale_max IS NOT NULL AND scale_min < scale_max))
);

-- One row per activity and type. Only the app writes here, never sync (D5).
-- A scale or number goes in value_num (a bool is 0 or 1), text goes in value_text, and a
-- scale can carry an optional free-text note such as 'from km 5'. The app checks each value
-- against its type.
--
-- There is deliberately no ON DELETE CASCADE on activity_id: with foreign keys on, SQLite
-- refuses to delete an activity that has enrichment, so enrichment can't be lost by accident (D16).
CREATE TABLE enrichments (
    id           INTEGER PRIMARY KEY,
    activity_id  INTEGER NOT NULL REFERENCES activities (garmin_activity_id),
    type_id      INTEGER NOT NULL REFERENCES enrichment_types (id),
    value_num    REAL,
    value_text   TEXT,
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (activity_id, type_id),
    CHECK (value_num IS NOT NULL OR value_text IS NOT NULL)
);
CREATE INDEX enrichments_type ON enrichments (type_id);

-- Settings and athlete details: max HR, LTHR, zones, enrichment_start_date and so on.
CREATE TABLE profile (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    source      TEXT,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE sync_runs (
    id               INTEGER PRIMARY KEY,
    kind             TEXT NOT NULL,       -- for example 'fetch', 'backfill' or 'sync'
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    status           TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    activities_seen  INTEGER,
    activities_new   INTEGER,
    wellness_days    INTEGER,
    error            TEXT
);
