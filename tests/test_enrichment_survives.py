"""What is yours survives everything the app does to the Garmin data, and a restore (plan M9).

The notes, ratings, note types and settings are the one thing that can't be fetched from Garmin
again (D1, D5). Each piece has its own test elsewhere (a sync, a backfill and a parse each leave
enrichments alone). These tests do it the way a life goes: sync, write notes, let Garmin change
and drop things, sync and backfill and parse again, lose the disk, restore. At every step what the
runner wrote must be exactly what they wrote, down to the saved-at times.
"""

from contextlib import closing
from datetime import date, timedelta

import pytest

from fit_factory import lap, make_fit_zip
from runlog import backup, plan, profile, shoes
from runlog.cli import main
from runlog.config import load_settings
from runlog.db import connect
from runlog.sync.backfill import run_backfill
from runlog.sync.runner import run_sync
from seed import save, set_profile
from sync_helpers import detail, source_with, summary

TODAY = date(2026, 11, 22)


def days_ago(number):
    return TODAY - timedelta(days=number)


def rows(conn, table, order="id"):
    return [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]


def mine(conn):
    """Everything the runner owns, exactly as stored: notes and ratings, their types, settings."""
    return {
        "enrichments": rows(conn, "enrichments"),
        "types": rows(conn, "enrichment_types"),
        "profile": rows(conn, "profile", "key"),
        "shoes": rows(conn, "shoes"),
        "run_shoes": rows(conn, "activity_shoes", "activity_id"),
        "plan_sessions": rows(conn, "plan_sessions"),
        "plan_weeks": rows(conn, "plan_weeks", "week_start"),
        "plan_links": rows(conn, "plan_links", "activity_id"),
    }


def garmin_tables(conn):
    """What Garmin gave us, without the times each row was last looked at."""

    def without(table, order, drop):
        cursor = conn.execute(f"SELECT * FROM {table} ORDER BY {order}")
        names = [d[0] for d in cursor.description]
        return [tuple(v for n, v in zip(names, r, strict=True) if n not in drop) for r in cursor]

    return {
        "activities": without("activities", "garmin_activity_id", ("last_synced_at",)),
        "laps": without("laps", "activity_id, lap_index", ("id",)),
        "wellness": without("wellness_daily", "date", ("last_synced_at",)),
    }


@pytest.fixture
def source(keyed, garmin):
    fake = source_with(
        summary(11, days_ago(3)),
        summary(22, days_ago(5)),
        summary(33, days_ago(6), type_key="indoor_cycling"),
    )
    garmin(fake)
    return fake


@pytest.fixture
def lived_in(conn, keyed, source):
    """Three activities synced from the fake Garmin, then notes and settings added by hand."""
    assert run_sync(keyed, today=TODAY).status == "ok"
    set_profile(
        conn,
        enrichment_start_date="2026-10-01",
        about_me="A made-up background.",
        current_phase="base",
        phase_base="Mostly easy.",
    )
    # Two shoes, one the default: run 11 in the default and run 22 in the other, chosen by hand.
    default = shoes.create_shoe(
        conn,
        {
            "name": "Made-up Pegasus",
            "start_km": "300",
            "as_of_date": "2026-10-01",
            "is_default": "1",
        },
        today=TODAY,
    )
    other = shoes.create_shoe(
        conn, {"name": "Made-up Speedgoat", "as_of_date": "2026-10-01"}, today=TODAY
    )
    shoes.set_run_shoe(conn, 11, default)
    shoes.set_run_shoe(conn, 22, other)
    # A plan: two sessions in one week, a name for the week, and each run linked by hand.
    easy = plan.create_session(
        conn,
        {
            "date": days_ago(3).isoformat(),
            "type": "easy",
            "title": "Made-up easy",
            "distance_km": "8",
        },
    )
    long = plan.create_session(
        conn,
        {
            "date": days_ago(5).isoformat(),
            "type": "long",
            "title": "Made-up long",
            "distance_km": "18",
        },
    )
    plan.set_week_label(conn, days_ago(5) - timedelta(days=days_ago(5).weekday()), "made up")
    plan.link_activity(conn, 11, easy)
    plan.link_activity(conn, 22, long)
    save(conn, 11, "title", text="Out by the river")
    save(conn, 11, "notes", text="legs felt heavy\nthen fine")
    save(conn, 11, "feel", num=2)
    save(conn, 11, "back", num=4, note="from km 5")
    save(conn, 22, "rpe", num=7)
    save(conn, 22, "achilles", num=0)
    conn.execute("UPDATE enrichment_types SET scale_hint = 'my own wording' WHERE key = 'back'")
    conn.commit()
    return mine(conn)


# ---------------------------------------------------------------- Garmin changes things


def test_garmin_changing_a_run_changes_the_run_and_never_the_notes(conn, keyed, source, lived_in):
    before = garmin_tables(conn)
    source.activities[0]["distance"] = 9876.5  # Garmin corrects the distance
    source.activities[0]["activityName"] = "Renamed by Garmin"
    source.details[11] = detail(11, feel=75, effort=50)  # and the watch's answers arrive late
    assert run_sync(keyed, today=TODAY).status == "ok"
    assert garmin_tables(conn)["activities"] != before["activities"]  # the sync did change it
    assert (
        conn.execute("SELECT distance_m FROM activities WHERE garmin_activity_id = 11").fetchone()[
            0
        ]
        == 9876.5
    )
    assert mine(conn) == lived_in


def test_a_run_garmin_stops_listing_is_kept_with_every_note(conn, keyed, source, lived_in):
    del source.activities[1]  # activity 22 vanishes from Garmin's list
    assert run_sync(keyed, today=TODAY).status == "ok"
    flagged = conn.execute(
        "SELECT garmin_activity_id FROM activities WHERE missing_from_garmin_at IS NOT NULL"
    ).fetchall()
    assert [r[0] for r in flagged] == [22]
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 3  # nothing deleted
    assert mine(conn) == lived_in


def test_the_note_on_a_run_garmin_dropped_is_still_there_after_it_comes_back(
    conn, keyed, source, lived_in
):
    run = source.activities.pop(1)
    run_sync(keyed, today=TODAY)
    source.activities.insert(1, run)
    run_sync(keyed, today=TODAY)
    assert (
        conn.execute(
            "SELECT missing_from_garmin_at FROM activities WHERE garmin_activity_id = 22"
        ).fetchone()[0]
        is None
    )
    assert mine(conn) == lived_in


def test_a_backfill_and_a_reparse_leave_the_notes_alone_too(conn, keyed, source, lived_in, capsys):
    source.activities[2]["distance"] = 1.0
    assert run_backfill(keyed, today=TODAY, wellness_days=0).status == "ok"
    assert mine(conn) == lived_in
    assert main(["parse"]) == 0
    assert mine(conn) == lived_in


def test_doing_it_all_again_and_again_changes_nothing_at_all(conn, keyed, source, lived_in):
    run_backfill(keyed, today=TODAY, wellness_days=0)
    settled = {**garmin_tables(conn), **mine(conn)}
    for _ in range(2):
        assert main(["init-db"]) == 0
        assert run_sync(keyed, today=TODAY).status == "ok"
        assert run_backfill(keyed, today=TODAY, wellness_days=0).status == "ok"
        assert main(["parse"]) == 0
    assert {**garmin_tables(conn), **mine(conn)} == settled


def test_the_notes_are_never_in_the_way_of_a_new_sync_when_a_type_has_been_retired(
    conn, keyed, source, lived_in
):
    conn.execute("UPDATE enrichment_types SET active = 0 WHERE key = 'achilles'")
    conn.commit()
    retired = mine(conn)
    run_sync(keyed, today=TODAY)
    assert mine(conn) == retired


# ---------------------------------------------------------------- losing the disk


def make_backup_and_lose_everything(keyed, tmp_path, monkeypatch):
    """Back up to a second folder, then return the settings of an empty new home."""
    second = tmp_path / "second"
    monkeypatch.setenv("RUNLOG_BACKUP_COPY_DIR", str(second))
    settings = load_settings(
        {
            "RUNLOG_DATA_DIR": str(keyed.data_dir),
            "RUNLOG_BACKUP_COPY_DIR": str(second),
            "GARMIN_PERSONAL_API_KEY": "made-up-key",
        }
    )
    assert backup.run_backup(settings).ok
    return second, load_settings(
        {"RUNLOG_DATA_DIR": str(tmp_path / "new-home"), "GARMIN_PERSONAL_API_KEY": "made-up-key"}
    )


def test_a_restore_brings_back_every_note_and_every_run(
    conn, keyed, source, lived_in, tmp_path, monkeypatch
):
    original = {**garmin_tables(conn), **mine(conn)}
    second, new_home = make_backup_and_lose_everything(keyed, tmp_path, monkeypatch)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(new_home.data_dir))
    assert main(["restore", "--from", str(second)]) == 0
    with closing(connect(new_home.db_path)) as restored:
        assert {**garmin_tables(restored), **mine(restored)} == original
        assert profile.all_values(restored)["about_me"] == "A made-up background."


def test_the_activities_can_be_rebuilt_from_the_restored_raw_files(
    conn, keyed, source, lived_in, tmp_path, monkeypatch
):
    """The raw copy is what lets `parse` rebuild the Garmin tables without asking Garmin."""
    from runlog.raw_store import RawStore
    from runlog.sync.parse import parse_all

    original = garmin_tables(conn)
    second, new_home = make_backup_and_lose_everything(keyed, tmp_path, monkeypatch)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(new_home.data_dir))
    assert main(["restore", "--from", str(second)]) == 0
    with closing(connect(new_home.db_path)) as restored:
        restored.execute("DELETE FROM laps")  # lose the Garmin tables, keep the notes
        restored.execute("UPDATE activities SET distance_m = 0, avg_hr = NULL")
        restored.commit()
        parse_all(restored, RawStore(new_home.raw_dir))
        assert garmin_tables(restored) == original
        assert mine(restored) == lived_in


def test_a_sync_after_a_restore_carries_on_with_no_duplicates_and_no_lost_notes(
    conn, keyed, source, lived_in, tmp_path, monkeypatch
):
    second, new_home = make_backup_and_lose_everything(keyed, tmp_path, monkeypatch)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(new_home.data_dir))
    assert main(["restore", "--from", str(second)]) == 0
    source.activities.insert(0, summary(44, days_ago(1)))  # a new run since the backup
    source.files[44] = make_fit_zip([lap(), lap()])
    assert run_sync(new_home, today=TODAY).status == "ok"
    with closing(connect(new_home.db_path)) as restored:
        ids = [
            r[0] for r in restored.execute("SELECT garmin_activity_id FROM activities ORDER BY 1")
        ]
        assert ids == [11, 22, 33, 44]
        after = mine(restored)
        # The new run was given the default shoe (it is the only change); the runs that were
        # already there kept the shoes they had, and everything else of the runner's is as it was.
        assert after["run_shoes"][:2] == lived_in["run_shoes"]
        assert [(run, shoe) for run, shoe, _ in after["run_shoes"]] == [(11, 1), (22, 2), (44, 1)]
        assert {k: v for k, v in after.items() if k != "run_shoes"} == {
            k: v for k, v in lived_in.items() if k != "run_shoes"
        }


def test_the_backup_taken_before_a_change_still_has_the_old_notes(
    conn, keyed, source, lived_in, tmp_path
):
    """A backup is a snapshot: later edits don't reach it, so a mistake can be undone."""
    saved = backup.backup_database(keyed.db_path, tmp_path / "b")
    conn.execute("UPDATE enrichments SET value_num = 9 WHERE value_num = 4")
    conn.execute("DELETE FROM enrichments WHERE value_text = 'Out by the river'")
    conn.commit()
    assert mine(conn) != lived_in
    restored = backup.restore_database(saved, tmp_path / "back-again")
    with closing(connect(restored.database)) as old:
        assert mine(old) == lived_in
