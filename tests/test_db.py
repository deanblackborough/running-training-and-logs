import sqlite3
from contextlib import closing

import pytest

from conftest import add_activity, type_id
from runlog.db import MigrationError, connect, migrate, read_status
from runlog.db.migrate import load_migrations

# ---------------------------------------------------------------- migrations


def test_a_fresh_database_gets_every_migration(settings):
    with closing(connect(settings.db_path)) as conn:
        applied = migrate(conn)
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert applied == [
        "0001_initial_schema",
        "0002_seed_enrichment_types",
        "0003_watch_self_evaluation",
        "0004_zones_and_run_walk",
        "0005_zone_boundaries",
        "0006_sync_run_details",
        "0007_sync_run_heartbeat",
        "0008_below_zone1",
        "0009_planned_workouts",
        "0010_training_effect_label",
        "0011_auth",
        "0012_shoes",
        "0013_training_plan",
    ]
    assert {
        "activities",
        "laps",
        "workouts",
        "workout_steps",
        "wellness_daily",
        "enrichment_types",
        "enrichments",
        "profile",
        "sync_runs",
        "auth",
        "shoes",
        "activity_shoes",
        "plan_sessions",
        "plan_weeks",
        "plan_links",
        "schema_migrations",
    } <= tables


def test_migrating_twice_changes_nothing(conn):
    assert migrate(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 13
    assert conn.execute("SELECT COUNT(*) FROM enrichment_types").fetchone()[0] == 6


def test_the_seed_types_match_the_plan(conn):
    rows = conn.execute(
        "SELECT key, value_kind, scale_min, scale_max FROM enrichment_types ORDER BY sort_order"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("title", "text", None, None),
        ("notes", "text", None, None),
        ("feel", "scale", 1, 5),
        ("rpe", "scale", 1, 10),
        ("back", "scale", 0, 10),
        ("achilles", "scale", 0, 10),
    ]


def test_a_failing_migration_leaves_no_trace(tmp_path):
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_good.sql").write_text("CREATE TABLE good (id INTEGER);")
    (folder / "0002_bad.sql").write_text(
        "CREATE TABLE half_done (id INTEGER);\nINSERT INTO missing_table VALUES (1);"
    )
    with closing(connect(tmp_path / "test.db")) as conn:
        with pytest.raises(MigrationError, match="0002_bad"):
            migrate(conn, folder)
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
        recorded = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
    assert "good" in tables  # the first migration was fine and stays applied
    assert "half_done" not in tables  # the failed one was rolled back completely
    assert recorded == ["0001_good"]


def test_a_database_newer_than_the_code_is_refused(tmp_path):
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_only.sql").write_text("CREATE TABLE only_one (id INTEGER);")
    with closing(connect(tmp_path / "test.db")) as conn:
        migrate(conn, folder)
        conn.execute(
            "INSERT INTO schema_migrations VALUES ('0002_from_the_future', '2026-01-01T00:00:00Z')"
        )
        conn.commit()
        with pytest.raises(MigrationError, match="0002_from_the_future"):
            migrate(conn, folder)


def test_badly_named_migration_files_are_rejected(tmp_path):
    (tmp_path / "1_wrong.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="named like"):
        load_migrations(tmp_path)


def test_two_migrations_with_the_same_number_are_rejected(tmp_path):
    (tmp_path / "0001_a.sql").write_text("SELECT 1;")
    (tmp_path / "0001_b.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="0001"):
        load_migrations(tmp_path)


def test_other_files_in_the_folder_are_ignored(tmp_path):
    (tmp_path / "0001_a.sql").write_text("SELECT 1;")
    (tmp_path / "notes.txt").write_text("not a migration")
    assert [version for version, _ in load_migrations(tmp_path)] == ["0001_a"]


# ---------------------------------------------------------------- connection settings


def test_foreign_keys_are_on_and_the_journal_is_not_wal(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    # WAL can misbehave on a Docker bind mount, so we keep the default.
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


# ---------------------------------------------------------------- schema rules


def test_one_enrichment_per_activity_and_type(conn):
    add_activity(conn)
    feel = type_id(conn, "feel")
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_num) VALUES (1, ?, 3)", (feel,)
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO enrichments (activity_id, type_id, value_num) VALUES (1, ?, 4)", (feel,)
        )


def test_an_enrichment_needs_a_value(conn):
    add_activity(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO enrichments (activity_id, type_id, note) VALUES (1, ?, 'only a note')",
            (type_id(conn, "feel"),),
        )


def test_an_enrichment_needs_a_real_activity_and_type(conn):
    with pytest.raises(sqlite3.IntegrityError):  # no activity 99
        conn.execute(
            "INSERT INTO enrichments (activity_id, type_id, value_num) VALUES (99, ?, 3)",
            (type_id(conn, "feel"),),
        )
    add_activity(conn)
    with pytest.raises(sqlite3.IntegrityError):  # no type 999
        conn.execute("INSERT INTO enrichments (activity_id, type_id, value_num) VALUES (1, 999, 3)")


def test_an_activity_with_enrichment_cannot_be_deleted(conn):
    """Decision D16: enrichment must never be lost by accident."""
    add_activity(conn, 1)
    add_activity(conn, 2)
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (1, ?, 'Hill reps')",
        (type_id(conn, "title"),),
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = 1")
    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 2")  # no enrichment: fine


def test_laps_go_with_their_activity(conn):
    add_activity(conn)
    conn.execute("INSERT INTO laps (activity_id, lap_index, distance_m) VALUES (1, 0, 1000)")
    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 1")
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 0


def test_a_lap_index_is_unique_within_an_activity(conn):
    add_activity(conn)
    conn.execute("INSERT INTO laps (activity_id, lap_index) VALUES (1, 0)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO laps (activity_id, lap_index) VALUES (1, 0)")


def test_a_scale_type_needs_a_sensible_range(conn):
    for min_max in [("NULL", "NULL"), ("5", "5"), ("10", "0")]:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO enrichment_types (key, label, value_kind, scale_min, scale_max)"
                f" VALUES ('mood', 'Mood', 'scale', {min_max[0]}, {min_max[1]})"
            )


def test_type_keys_must_be_simple_lowercase_words(conn):
    for bad_key in ["Mood", "2fast", "my mood", "mood!", ""]:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO enrichment_types (key, label, value_kind) VALUES (?, 'x', 'text')",
                (bad_key,),
            )
    conn.execute(
        "INSERT INTO enrichment_types (key, label, value_kind)"
        " VALUES ('sleep_quality', 'x', 'text')"
    )


def test_a_new_type_needs_no_schema_change(conn):
    """Decision D8: types are data."""
    add_activity(conn)
    conn.execute(
        "INSERT INTO enrichment_types (key, label, value_kind, scale_min, scale_max, scale_hint)"
        " VALUES ('hamstring', 'Hamstring', 'scale', 0, 10, '0 = no pain')"
    )
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_num, note)"
        " VALUES (1, ?, 2, 'from km 5')",
        (type_id(conn, "hamstring"),),
    )
    assert conn.execute("SELECT COUNT(*) FROM enrichments").fetchone()[0] == 1


def test_is_run_must_be_zero_or_one(conn):
    with pytest.raises(sqlite3.IntegrityError):
        add_activity(conn, is_run=2)


# ---------------------------------------------------------------- status


def test_status_is_none_when_there_is_no_database(settings):
    assert read_status(settings.db_path) is None
    assert not settings.db_path.exists()  # looking must not create the file


def test_status_is_none_when_the_database_is_empty(settings):
    settings.data_dir.mkdir(parents=True)
    sqlite3.connect(settings.db_path).close()
    assert read_status(settings.db_path) is None


def test_status_counts_what_is_there(conn, settings):
    add_activity(conn, 1, is_run=1)
    add_activity(conn, 2, is_run=0)
    assert read_status(settings.db_path) == {
        "schema_version": "0013_training_plan",
        "activities": 2,
        "runs": 1,
        "enrichment_types": 6,
        "pending_migrations": 0,
    }
