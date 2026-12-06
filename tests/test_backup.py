import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from conftest import add_activity, type_id
from runlog import backup
from runlog.backup import BackupError, backup_database
from runlog.cli import main

NOW = datetime(2026, 11, 22, 9, 30, 15, tzinfo=UTC)


def counts(path):
    with closing(sqlite3.connect(path)) as db:
        return {
            "activities": db.execute("SELECT COUNT(*) FROM activities").fetchone()[0],
            "enrichments": db.execute("SELECT COUNT(*) FROM enrichments").fetchone()[0],
            "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
        }


@pytest.fixture
def populated(conn, settings):
    """A database with two runs and three enrichment rows (made up)."""
    add_activity(conn, 1)
    add_activity(conn, 2)
    feel = type_id(conn, "feel")
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_num, note) VALUES (1, ?, 4, 'felt strong')",
        (feel,),
    )
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_num) VALUES (2, ?, 2)", (feel,)
    )
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (1, ?, 'Hill reps')",
        (type_id(conn, "title"),),
    )
    conn.commit()
    return settings


def test_the_planned_workout_tables_are_part_of_the_row_check(conn):
    add_activity(conn, 1, is_run=0)
    conn.execute("INSERT INTO workouts (activity_id, name, sport) VALUES (1, 'Easy', 'cycling')")
    conn.execute(
        "INSERT INTO workout_steps (activity_id, step_index, duration_type, target_type)"
        " VALUES (1, 0, 'open', 'open'), (1, 1, 'open', 'open')"
    )
    counted = backup._row_counts(conn)
    assert (counted["workouts"], counted["workout_steps"]) == (1, 2)


def test_the_shoe_tables_are_part_of_the_row_check(conn):
    add_activity(conn, 1)
    conn.execute("INSERT INTO shoes (name, as_of_date) VALUES ('Made-up shoe', '2026-12-01')")
    conn.execute("INSERT INTO activity_shoes (activity_id, shoe_id) VALUES (1, 1)")
    counted = backup._row_counts(conn)
    assert (counted["shoes"], counted["activity_shoes"]) == (1, 1)


def test_a_backup_of_the_shoes_comes_back_in_a_restore(
    conn, settings, tmp_path, monkeypatch, capsys
):
    from runlog import shoes

    add_activity(conn, 1)
    shoe_id = shoes.create_shoe(
        conn,
        {"name": "Made-up shoe", "start_km": "250", "as_of_date": "2026-12-01"},
        today=datetime(2026, 12, 5).date(),
    )
    shoes.set_run_shoe(conn, 1, shoe_id)
    target = backup_database(settings.db_path, tmp_path / "backups", now=NOW)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(target)]) == 0
    assert "1 shoes." in capsys.readouterr().out
    with closing(sqlite3.connect(tmp_path / "restored" / "runlog.db")) as db:
        assert db.execute("SELECT name, start_km FROM shoes").fetchall() == [
            ("Made-up shoe", 250.0)
        ]
        assert db.execute("SELECT activity_id, shoe_id FROM activity_shoes").fetchall() == [(1, 1)]


def test_the_plan_tables_are_part_of_the_row_check(conn):
    add_activity(conn, 1)
    conn.execute(
        "INSERT INTO plan_sessions (plan_date, position, type, title)"
        " VALUES ('2026-12-07', 1, 'easy', 'Made-up session')"
    )
    conn.execute("INSERT INTO plan_weeks (week_start, label) VALUES ('2026-12-07', 'made up')")
    conn.execute("INSERT INTO plan_links (activity_id, session_id) VALUES (1, 1)")
    counted = backup._row_counts(conn)
    assert (counted["plan_sessions"], counted["plan_weeks"], counted["plan_links"]) == (1, 1, 1)


def test_a_backup_of_the_plan_comes_back_in_a_restore(
    conn, settings, tmp_path, monkeypatch, capsys
):
    from runlog import plan

    add_activity(conn, 1)
    session_id = plan.create_session(
        conn, {"date": "2026-12-07", "type": "long", "title": "Made-up long", "distance_km": "18"}
    )
    plan.set_week_label(conn, datetime(2026, 12, 7).date(), "made up")
    plan.link_activity(conn, 1, session_id)
    target = backup_database(settings.db_path, tmp_path / "backups", now=NOW)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(target)]) == 0
    with closing(sqlite3.connect(tmp_path / "restored" / "runlog.db")) as db:
        assert db.execute("SELECT title, distance_km FROM plan_sessions").fetchall() == [
            ("Made-up long", 18.0)
        ]
        assert db.execute("SELECT label FROM plan_weeks").fetchall() == [("made up",)]
        assert db.execute("SELECT activity_id, session_id FROM plan_links").fetchall() == [(1, 1)]


def test_a_backup_made_before_the_plan_existed_can_still_be_made_and_restored(
    tmp_path, monkeypatch
):
    old = tmp_path / "old" / "runlog.db"
    older_database(old, before="0013")  # the shoes are there, the plan is not
    with closing(sqlite3.connect(old)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name = 'shoes'").fetchone()
        assert (
            db.execute("SELECT name FROM sqlite_master WHERE name = 'plan_sessions'").fetchone()
            is None
        )
    target = backup_database(old, tmp_path / "backups", now=NOW)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(target)]) == 0
    assert main(["init-db"]) == 0
    with closing(sqlite3.connect(tmp_path / "restored" / "runlog.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM plan_sessions").fetchone()[0] == 0


def older_database(path, *, before="0012"):
    """A database as an older version of the app left it: only the migrations before `before`."""
    from importlib import resources
    from pathlib import Path

    from runlog.db import connect, migrate

    folder = Path(path).parent / "older-migrations"
    folder.mkdir(parents=True, exist_ok=True)
    package = resources.files("runlog.db") / "migrations"
    for entry in package.iterdir():
        if entry.name.endswith(".sql") and entry.name[:4] < before:
            (folder / entry.name).write_text(entry.read_text(encoding="utf-8"), encoding="utf-8")
    with closing(connect(path)) as db:
        migrate(db, folder)
        db.execute(
            "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
            " VALUES (1, '2026-01-01T07:00:00Z', '2026-01-01', 'running', 1)"
        )
        db.commit()


def test_a_backup_made_before_the_shoes_existed_can_still_be_made_and_restored(
    tmp_path, monkeypatch, capsys
):
    """The backup the deploy takes just before a migration is the one to restore if it goes wrong."""
    old = tmp_path / "old" / "runlog.db"
    older_database(old)
    with closing(sqlite3.connect(old)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name = 'shoes'").fetchone() is None
    target = backup_database(old, tmp_path / "backups", now=NOW)  # the new code, an old database
    assert counts(target)["activities"] == 1

    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(target)]) == 0
    out = capsys.readouterr().out
    assert "1 activities" in out and "shoes" not in out
    assert main(["init-db"]) == 0  # and then the app brings it up to date
    with closing(sqlite3.connect(tmp_path / "restored" / "runlog.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM shoes").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1


def test_a_file_that_is_not_our_database_is_still_refused(tmp_path, monkeypatch, capsys):
    """Leaving out the tables a later migration adds must not make just any database acceptable."""
    other = tmp_path / "runlog-20261122-093015.db"
    with closing(sqlite3.connect(other)) as db:
        db.execute("CREATE TABLE something_else (x INTEGER)")
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(other)]) == 1
    assert "not a database runlog can read" in capsys.readouterr().err


def test_the_backup_opens_and_holds_the_same_enrichment_rows(populated, tmp_path):
    target = backup_database(populated.db_path, tmp_path / "backups", now=NOW)
    assert target.name == "runlog-20261122-093015.db"
    assert counts(target) == {"activities": 2, "enrichments": 3, "integrity": "ok"}
    with closing(sqlite3.connect(target)) as db:
        note = db.execute("SELECT note FROM enrichments WHERE value_num = 4").fetchone()[0]
    assert note == "felt strong"  # the actual content came across, not just the count


def test_the_backup_is_a_separate_copy(populated, tmp_path, conn):
    target = backup_database(populated.db_path, tmp_path / "backups", now=NOW)
    conn.execute("DELETE FROM enrichments")
    conn.commit()
    assert counts(target)["enrichments"] == 3  # later changes don't reach the backup


def test_it_works_while_another_connection_has_the_database_open(populated, tmp_path, conn):
    conn.execute("BEGIN")  # a reader in the middle of something, like the running web app
    conn.execute("SELECT COUNT(*) FROM activities").fetchone()
    target = backup_database(populated.db_path, tmp_path / "backups", now=NOW)
    assert counts(target)["enrichments"] == 3


def test_only_the_newest_backups_are_kept(populated, tmp_path):
    folder = tmp_path / "backups"
    for minutes in range(5):
        backup_database(populated.db_path, folder, keep=3, now=NOW + timedelta(minutes=minutes))
    names = sorted(p.name for p in folder.iterdir())
    assert names == [
        "runlog-20261122-093215.db",
        "runlog-20261122-093315.db",
        "runlog-20261122-093415.db",
    ]


def test_other_files_in_the_folder_are_never_deleted(populated, tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / "notes.txt").write_text("mine", encoding="utf-8")
    (folder / "runlog-old-manual-copy.db").write_text("also mine", encoding="utf-8")
    for minutes in range(3):
        backup_database(populated.db_path, folder, keep=1, now=NOW + timedelta(minutes=minutes))
    assert (folder / "notes.txt").exists() and (folder / "runlog-old-manual-copy.db").exists()
    assert len(list(folder.glob("runlog-????????-??????.db"))) == 1


def test_a_missing_database_is_reported(tmp_path):
    with pytest.raises(BackupError, match="runlog init-db"):
        backup_database(tmp_path / "nope.db", tmp_path / "backups")
    assert not (tmp_path / "backups").exists()


def test_keeping_nothing_is_refused(populated, tmp_path):
    with pytest.raises(BackupError, match="at least one"):
        backup_database(populated.db_path, tmp_path / "backups", keep=0)


def test_an_existing_backup_is_never_overwritten(populated, tmp_path):
    backup_database(populated.db_path, tmp_path / "backups", now=NOW)
    with pytest.raises(BackupError, match="already exists"):
        backup_database(populated.db_path, tmp_path / "backups", now=NOW)


def test_a_copy_that_does_not_match_is_deleted_not_kept(populated, tmp_path, monkeypatch):
    real = backup._row_counts
    calls = []

    def lying_counts(db):
        calls.append(1)
        counts_ = real(db)
        if len(calls) == 3:  # the third call is the one that looks at the finished copy
            counts_["enrichments"] -= 1
        return counts_

    monkeypatch.setattr(backup, "_row_counts", lying_counts)
    with pytest.raises(BackupError, match="same rows"):
        backup_database(populated.db_path, tmp_path / "backups", now=NOW)
    assert list((tmp_path / "backups").iterdir()) == []


def test_a_database_that_changes_during_the_backup_is_detected(populated, tmp_path, monkeypatch):
    real = backup._row_counts
    calls = []

    def changing_counts(db):
        calls.append(1)
        counts_ = real(db)
        if len(calls) == 2:  # the check after copying sees one more row than before
            counts_["activities"] += 1
        return counts_

    monkeypatch.setattr(backup, "_row_counts", changing_counts)
    with pytest.raises(BackupError, match="changed while"):
        backup_database(populated.db_path, tmp_path / "backups", now=NOW)
    assert list((tmp_path / "backups").iterdir()) == []


# ---------------------------------------------------------------- the command


def test_the_command_backs_up_into_the_data_folder(populated, capsys):
    assert main(["backup"]) == 0
    folder = populated.data_dir / "backups"
    [created] = list(folder.iterdir())
    assert created.name.startswith("runlog-") and counts(created)["enrichments"] == 3
    assert str(created) in capsys.readouterr().out


def test_the_command_also_writes_to_a_second_folder_when_one_is_set(
    populated, monkeypatch, tmp_path
):
    second = tmp_path / "elsewhere"
    monkeypatch.setenv("RUNLOG_BACKUP_COPY_DIR", str(second))
    assert main(["backup"]) == 0
    [created] = list(second.iterdir())
    assert counts(created)["enrichments"] == 3


def test_the_command_reports_a_missing_database_and_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "empty"))
    assert main(["backup"]) == 1
    assert "Backup failed" in capsys.readouterr().err


def test_the_command_passes_keep_along(populated, monkeypatch):
    seen = []

    def fake_backup(db_path, destination, *, keep):
        seen.append((destination.name, keep))
        return destination / "runlog-fake.db"

    monkeypatch.setattr(backup, "backup_database", fake_backup)
    assert main(["backup", "--keep", "5"]) == 0
    assert main(["backup"]) == 0
    assert seen == [("backups", 5), ("backups", 14)]  # 14 is the default


# ---------------------------------------------------------------- finding backups (M9)


def touch_backup(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("x", encoding="utf-8")


def test_backups_are_listed_newest_first_and_other_files_are_ignored(tmp_path):
    for name in ("runlog-20261120-060000.db", "runlog-20261122-063000.db", "notes.txt", "x.db"):
        touch_backup(tmp_path, name)
    assert [p.name for p in backup.list_backups(tmp_path)] == [
        "runlog-20261122-063000.db",
        "runlog-20261120-060000.db",
    ]


def test_a_folder_that_is_not_there_has_no_backups(tmp_path):
    assert backup.list_backups(tmp_path / "nope") == []
    assert backup.latest_backup_time(tmp_path / "nope") is None


def test_a_backups_time_is_read_from_its_name_in_utc(tmp_path):
    assert backup.backup_moment(tmp_path / "runlog-20261122-093015.db") == NOW
    assert backup.backup_moment(tmp_path / "runlog-2026ab22-093015.db") is None
    assert backup.backup_moment(tmp_path / "runlog-20261322-093015.db") is None  # month 13


def test_the_latest_backup_time_skips_a_name_that_only_looks_like_one(tmp_path):
    touch_backup(tmp_path, "runlog-20261120-060000.db")
    touch_backup(tmp_path, "runlog-99999999-999999.db")  # matches the pattern, is no date
    assert backup.latest_backup_time(tmp_path) == datetime(2026, 11, 20, 6, 0, tzinfo=UTC)


# ---------------------------------------------------------------- copying the raw files (M9)


def make_raw(root, files=None):
    """A small made-up raw folder. The contents are invented, never Garmin's."""
    files = files or {
        "activities/11/summary.json": "{}",
        "activities/11/detail.json": '{"a": 1}',
        "activities/11/original.zip": "zip-bytes" * 100,
        "wellness/2026-11-20.json": '{"day": 1}',
        "profile/heart_rate_zones.json": "[]",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def tree(root):
    return {
        str(p.relative_to(root)): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_the_first_copy_brings_every_file_across_in_its_folders(tmp_path):
    source = make_raw(tmp_path / "raw")
    result = backup.copy_raw(source, tmp_path / "elsewhere" / "raw")
    assert (result.copied, result.unchanged, result.failures) == (5, 0, 0)
    assert result.bytes_copied == sum(p.stat().st_size for p in source.rglob("*") if p.is_file())
    assert tree(tmp_path / "elsewhere" / "raw") == tree(source)


def test_copying_again_copies_nothing(tmp_path):
    source = make_raw(tmp_path / "raw")
    backup.copy_raw(source, tmp_path / "copy")
    again = backup.copy_raw(source, tmp_path / "copy")
    assert (again.copied, again.unchanged, again.bytes_copied) == (0, 5, 0)


def test_only_a_new_file_is_copied(tmp_path):
    source = make_raw(tmp_path / "raw")
    backup.copy_raw(source, tmp_path / "copy")
    make_raw(source, {"activities/22/summary.json": "{}"})
    result = backup.copy_raw(source, tmp_path / "copy")
    assert (result.copied, result.unchanged) == (1, 5)
    assert (tmp_path / "copy" / "activities" / "22" / "summary.json").exists()


def test_a_changed_file_is_copied_again_whether_its_size_or_only_its_time_changed(tmp_path):
    import os

    source = make_raw(tmp_path / "raw")
    backup.copy_raw(source, tmp_path / "copy")
    (source / "activities/11/detail.json").write_text('{"a": 12345}', encoding="utf-8")  # size
    stamp = (source / "wellness/2026-11-20.json").stat().st_mtime + 60
    os.utime(source / "wellness/2026-11-20.json", (stamp, stamp))  # same size, a minute later
    result = backup.copy_raw(source, tmp_path / "copy")
    assert (result.copied, result.unchanged) == (2, 3)
    assert tree(tmp_path / "copy") == tree(source)


def test_a_time_a_second_off_counts_as_the_same_file(tmp_path):
    """Some disks and shares keep times to two seconds: that must not copy everything every day."""
    import os

    source = make_raw(tmp_path / "raw")
    backup.copy_raw(source, tmp_path / "copy")
    target = tmp_path / "copy" / "profile" / "heart_rate_zones.json"
    stamp = target.stat().st_mtime + 1.5
    os.utime(target, (stamp, stamp))
    assert backup.copy_raw(source, tmp_path / "copy").copied == 0


def test_nothing_is_ever_deleted_from_the_copy(tmp_path):
    source = make_raw(tmp_path / "raw")
    backup.copy_raw(source, tmp_path / "copy")
    (source / "activities/11/summary.json").unlink()  # lost from data/raw/
    (tmp_path / "copy" / "mine.txt").write_text("also mine", encoding="utf-8")
    backup.copy_raw(source, tmp_path / "copy")
    assert (tmp_path / "copy" / "activities/11/summary.json").exists()
    assert (tmp_path / "copy" / "mine.txt").exists()


def test_a_missing_source_copies_nothing_and_makes_no_folder(tmp_path):
    result = backup.copy_raw(tmp_path / "no-raw", tmp_path / "copy")
    assert (result.copied, result.unchanged, result.failures) == (0, 0, 0)
    assert not (tmp_path / "copy").exists()


def test_a_copy_leaves_no_half_written_files_and_an_older_copy_survives_a_failure(
    tmp_path, monkeypatch
):
    source = make_raw(tmp_path / "raw")
    backup.copy_raw(source, tmp_path / "copy")
    (source / "activities/11/detail.json").write_text('{"newer": true}', encoding="utf-8")

    def break_halfway(original, part):
        part.write_text("half", encoding="utf-8")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup.shutil, "copy2", break_halfway)
    result = backup.copy_raw(source, tmp_path / "copy")
    assert result.failures == 1 and "No space left on device" in result.failed[0]
    assert (
        tmp_path / "copy" / "activities/11/detail.json"
    ).read_text() == '{"a": 1}'  # the old one
    assert [p.name for p in (tmp_path / "copy").rglob(".*.part")] == []


def test_a_file_that_goes_while_copying_is_not_a_failure(tmp_path, monkeypatch):
    source = make_raw(tmp_path / "raw")
    real = backup.shutil.copy2

    def vanish(original, part):
        if original.name == "detail.json":
            original.unlink()
            raise FileNotFoundError(2, "gone")
        return real(original, part)

    monkeypatch.setattr(backup.shutil, "copy2", vanish)
    result = backup.copy_raw(source, tmp_path / "copy")
    assert (result.copied, result.failures) == (4, 0)


def test_symbolic_links_are_not_followed(tmp_path):
    source = make_raw(tmp_path / "raw")
    secret = tmp_path / "secret.txt"
    secret.write_text("not raw data", encoding="utf-8")
    (source / "link.txt").symlink_to(secret)
    (source / "linked-folder").symlink_to(tmp_path)
    backup.copy_raw(source, tmp_path / "copy")
    assert not (tmp_path / "copy" / "link.txt").exists()
    assert not (tmp_path / "copy" / "linked-folder").exists()


def test_a_copy_folder_that_cannot_be_written_lists_the_first_failures_and_stops(tmp_path):
    files = {f"activities/{n}/summary.json": "{}" for n in range(1, 40)}
    source = make_raw(tmp_path / "raw", files)
    in_the_way = tmp_path / "not-a-folder"
    in_the_way.write_text("a file where the folder should be", encoding="utf-8")
    result = backup.copy_raw(source, in_the_way)
    assert result.copied == 0 and result.stopped_early
    assert result.failures == backup.MOST_RAW_FAILURES  # it did not try all 39
    assert 1 <= len(result.failed) <= 5 and "summary.json" in result.failed[0]


# ---------------------------------------------------------------- one backup, everywhere (M9)


@pytest.fixture
def with_raw(populated):
    make_raw(populated.raw_dir)
    return populated


def settings_with(populated, monkeypatch, **env):
    from runlog.config import load_settings

    for name, value in env.items():
        monkeypatch.setenv(name, str(value))
    return load_settings(
        {"RUNLOG_DATA_DIR": str(populated.data_dir), **{k: str(v) for k, v in env.items()}}
    )


def test_without_a_second_folder_only_the_data_folder_gets_a_backup(with_raw):
    report = backup.run_backup(with_raw, now=NOW)
    assert report.ok and report.copy is None and report.raw is None
    assert report.database == with_raw.data_dir / "backups" / "runlog-20261122-093015.db"
    assert counts(report.database)["enrichments"] == 3


def test_with_a_second_folder_it_gets_the_backup_and_the_raw_files(with_raw, tmp_path, monkeypatch):
    second = tmp_path / "elsewhere"
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=second)
    report = backup.run_backup(settings, now=NOW)
    assert report.ok
    assert report.copy == second / "runlog-20261122-093015.db"
    assert counts(report.copy) == counts(report.database)
    assert (report.raw.copied, report.raw.unchanged) == (5, 0)
    assert tree(second / "raw") == tree(with_raw.raw_dir)


def test_the_raw_files_go_only_to_the_second_folder_not_into_the_backups_folder(
    with_raw, tmp_path, monkeypatch
):
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=tmp_path / "second")
    backup.run_backup(settings, now=NOW)
    assert not (with_raw.data_dir / "backups" / "raw").exists()


def test_the_number_kept_comes_from_the_settings_and_can_be_overridden(
    with_raw, monkeypatch, tmp_path
):
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_KEEP=2)
    for minutes in range(4):
        backup.run_backup(settings, now=NOW + timedelta(minutes=minutes))
    assert len(backup.list_backups(settings.backup_dir)) == 2
    backup.run_backup(settings, now=NOW + timedelta(minutes=9), keep=1)
    assert len(backup.list_backups(settings.backup_dir)) == 1


def test_a_missing_database_is_a_problem_in_the_report_not_an_exception(tmp_path):
    from runlog.config import load_settings

    report = backup.run_backup(load_settings({"RUNLOG_DATA_DIR": str(tmp_path / "empty")}))
    assert not report.ok and "runlog init-db" in report.problems[0]
    assert report.database is None


def test_a_second_folder_that_cannot_be_written_does_not_stop_the_local_backup(
    with_raw, tmp_path, monkeypatch
):
    in_the_way = tmp_path / "not-a-folder"
    in_the_way.write_text("a file", encoding="utf-8")
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=in_the_way)
    report = backup.run_backup(settings, now=NOW)
    assert report.database is not None and counts(report.database)["enrichments"] == 3
    assert report.copy is None and not report.ok
    assert any(str(in_the_way) in problem for problem in report.problems)


def test_raw_files_that_cannot_be_copied_are_summed_up_in_one_problem(
    with_raw, tmp_path, monkeypatch
):
    second = tmp_path / "second"
    second.mkdir()
    (second / "raw").write_text("a file where the raw folder goes", encoding="utf-8")
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=second)
    report = backup.run_backup(settings, now=NOW)
    assert report.copy is not None  # the database copy worked
    (problem,) = report.problems
    assert problem.startswith("5 raw files could not be copied to ")


def test_the_second_folder_may_not_be_inside_the_raw_files_or_hold_them(with_raw, monkeypatch):
    """Copying data/raw/ into a folder inside itself would never end."""
    inside = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=with_raw.raw_dir / "copy")
    report = backup.run_backup(inside, now=NOW)
    assert any("must be somewhere else" in problem for problem in report.problems)
    assert not (with_raw.raw_dir / "copy").exists()  # nothing was written there
    holder = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=with_raw.data_dir)
    assert any("must be somewhere else" in p for p in backup.run_backup(holder, now=NOW).problems)


def test_each_place_can_be_asked_for_alone(with_raw, tmp_path, monkeypatch):
    second = tmp_path / "second"
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=second)
    only_copy = backup.run_backup(settings, now=NOW, local=False)
    assert only_copy.database is None and only_copy.copy is not None and only_copy.raw is not None
    assert backup.list_backups(settings.backup_dir) == []
    only_local = backup.run_backup(settings, now=NOW + timedelta(minutes=1), copy=False)
    assert only_local.database is not None and only_local.copy is None and only_local.raw is None
    assert len(backup.list_backups(second)) == 1


# ---------------------------------------------------------------- getting it back (M9)


def test_a_backup_is_restored_into_an_empty_data_folder(with_raw, tmp_path):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    fresh = tmp_path / "new-computer" / "data"
    restored = backup.restore_database(saved, fresh)
    assert restored.database == fresh / "runlog.db"
    assert counts(restored.database) == {"activities": 2, "enrichments": 3, "integrity": "ok"}
    assert restored.counts["enrichments"] == 3 and restored.raw is None
    with closing(sqlite3.connect(restored.database)) as db:
        notes = sorted(
            r[0] for r in db.execute("SELECT note FROM enrichments WHERE note IS NOT NULL")
        )
    assert notes == ["felt strong"]  # the content came back, not only the count


def test_the_raw_files_come_back_with_it(with_raw, tmp_path):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    copy = make_raw(tmp_path / "copy-of-raw")
    restored = backup.restore_database(saved, tmp_path / "fresh", raw_from=copy)
    assert restored.raw.copied == 5
    assert tree(tmp_path / "fresh" / "raw") == tree(copy)


def test_a_database_that_is_already_there_is_never_replaced(with_raw, tmp_path):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    before = with_raw.db_path.read_bytes()
    with pytest.raises(BackupError, match="already a database"):
        backup.restore_database(saved, with_raw.data_dir)
    assert with_raw.db_path.read_bytes() == before


def test_a_missing_or_unreadable_backup_is_refused_and_leaves_nothing_behind(tmp_path):
    notdb = tmp_path / "runlog-20261122-093015.db"
    notdb.write_bytes(b"this is not a database at all" * 50)
    with pytest.raises(BackupError, match="not a database runlog can read"):
        backup.restore_database(notdb, tmp_path / "fresh")
    assert not (tmp_path / "fresh" / "runlog.db").exists()


def test_a_database_that_is_not_ours_is_refused(tmp_path):
    other = tmp_path / "runlog-20261122-093015.db"
    with closing(sqlite3.connect(other)) as db:
        db.execute("CREATE TABLE recipes (name TEXT)")
    with pytest.raises(BackupError, match="not a database runlog can read"):
        backup.restore_database(other, tmp_path / "fresh")
    assert not (tmp_path / "fresh" / "runlog.db").exists()


def test_a_backup_that_fails_the_integrity_check_is_not_used(with_raw, tmp_path, monkeypatch):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    real = sqlite3.connect

    class Damaged:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, sql, *args):
            if sql == "PRAGMA integrity_check":
                return self.inner.execute("SELECT 'row 5 missing from index'")
            return self.inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def close(self):
            self.inner.close()

    monkeypatch.setattr(backup.sqlite3, "connect", lambda *a, **k: Damaged(real(*a, **k)))
    with pytest.raises(BackupError, match="failed SQLite's integrity check"):
        backup.restore_database(saved, tmp_path / "fresh")
    assert not (tmp_path / "fresh" / "runlog.db").exists()


def test_find_backup_takes_a_file_as_it_is(with_raw, tmp_path):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    assert backup.find_backup(saved) == (saved, None)


def test_find_backup_takes_the_newest_in_a_folder_and_its_raw_folder(with_raw, tmp_path):
    folder = tmp_path / "second"
    older = backup_database(with_raw.db_path, folder, now=NOW)
    newer = backup_database(with_raw.db_path, folder, now=NOW + timedelta(days=1))
    assert backup.find_backup(folder) == (newer, None)  # no raw folder yet
    make_raw(folder / "raw")
    assert backup.find_backup(folder) == (newer, folder / "raw")
    assert older.exists()


def test_find_backup_says_when_there_is_nothing(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(BackupError, match="no backup"):
        backup.find_backup(tmp_path / "empty")
    with pytest.raises(BackupError, match="no backup at"):
        backup.find_backup(tmp_path / "nope.db")


def test_a_full_round_trip_through_the_second_folder_gives_the_same_notes(
    with_raw, tmp_path, monkeypatch, conn
):
    """Back up to the second folder, lose everything, restore from it alone."""
    second = tmp_path / "second"
    settings = settings_with(with_raw, monkeypatch, RUNLOG_BACKUP_COPY_DIR=second)
    assert backup.run_backup(settings, now=NOW).ok
    before = [tuple(r) for r in conn.execute("SELECT * FROM enrichments ORDER BY id")]
    activities = [tuple(r) for r in conn.execute("SELECT * FROM activities ORDER BY 1")]

    new_home = tmp_path / "new-home"
    backup_file, raw = backup.find_backup(second)
    backup.restore_database(backup_file, new_home, raw_from=raw)
    with closing(sqlite3.connect(new_home / "runlog.db")) as restored:
        assert [
            tuple(r) for r in restored.execute("SELECT * FROM enrichments ORDER BY id")
        ] == before
        assert [
            tuple(r) for r in restored.execute("SELECT * FROM activities ORDER BY 1")
        ] == activities
    assert tree(new_home / "raw") == tree(with_raw.raw_dir)


# ---------------------------------------------------------------- the commands (M9)


def test_the_backup_command_says_what_it_copied(with_raw, tmp_path, monkeypatch, capsys):
    second = tmp_path / "second"
    monkeypatch.setenv("RUNLOG_BACKUP_COPY_DIR", str(second))
    assert main(["backup"]) == 0
    out = capsys.readouterr().out
    assert out.count("Backed up to ") == 2
    assert f"Raw files in {second / 'raw'}: 5 copied" in out and "0 already there" in out
    for made in [*backup.list_backups(with_raw.backup_dir), *backup.list_backups(second)]:
        made.unlink()  # a second backup in the same second would be refused: start clean
    assert main(["backup"]) == 0
    assert "0 copied (0.0 MB), 5 already there" in capsys.readouterr().out


def test_the_backup_command_fails_when_the_second_folder_does_not_work(
    with_raw, tmp_path, monkeypatch, capsys
):
    in_the_way = tmp_path / "not-a-folder"
    in_the_way.write_text("a file", encoding="utf-8")
    monkeypatch.setenv("RUNLOG_BACKUP_COPY_DIR", str(in_the_way))
    assert main(["backup"]) == 1
    captured = capsys.readouterr()
    assert "Backed up to " in captured.out  # the local one was made
    assert "Backup failed: The copy in " in captured.err


def test_the_restore_command_fills_an_empty_data_folder(with_raw, tmp_path, monkeypatch, capsys):
    second = tmp_path / "second"
    monkeypatch.setenv("RUNLOG_BACKUP_COPY_DIR", str(second))
    assert main(["backup"]) == 0
    capsys.readouterr()
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    monkeypatch.delenv("RUNLOG_BACKUP_COPY_DIR")
    assert main(["restore", "--from", str(second)]) == 0
    out = capsys.readouterr().out
    assert "Restored runlog-" in out and "2 activities" in out and "3 notes and ratings" in out
    assert "Raw files: 5 copied, 0 already there." in out
    assert "runlog init-db" in out
    assert counts(tmp_path / "restored" / "runlog.db")["enrichments"] == 3


def test_the_restore_command_takes_a_single_file_and_says_raw_files_were_not_restored(
    with_raw, tmp_path, monkeypatch, capsys
):
    saved = backup_database(with_raw.db_path, tmp_path / "b", now=NOW)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(saved)]) == 0
    assert "No raw files were restored. `runlog backfill` fetches them" in capsys.readouterr().out


def test_the_restore_command_can_be_given_the_raw_folder_separately(
    with_raw, tmp_path, monkeypatch, capsys
):
    saved = backup_database(with_raw.db_path, tmp_path / "b", now=NOW)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(saved), "--raw", str(with_raw.raw_dir)]) == 0
    assert "Raw files: 5 copied" in capsys.readouterr().out
    assert tree(tmp_path / "restored" / "raw") == tree(with_raw.raw_dir)


def test_the_restore_command_refuses_to_replace_a_database_and_says_how(with_raw, tmp_path, capsys):
    saved = backup_database(with_raw.db_path, tmp_path / "b", now=NOW)
    assert main(["restore", "--from", str(saved)]) == 1  # the data folder already has one
    err = capsys.readouterr().err
    assert err.startswith("Restore failed: There is already a database at ")
    assert "move that file aside" in err


@pytest.mark.parametrize("args", [["--from", "/nowhere/at/all.db"], ["--from", "."]])
def test_the_restore_command_reports_a_backup_it_cannot_find(args, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", *args]) == 1
    assert "Restore failed: There is no backup" in capsys.readouterr().err
    assert not (tmp_path / "restored").exists()


def test_the_restore_command_reports_a_missing_raw_folder(with_raw, tmp_path, monkeypatch, capsys):
    saved = backup_database(with_raw.db_path, tmp_path / "b", now=NOW)
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path / "restored"))
    assert main(["restore", "--from", str(saved), "--raw", str(tmp_path / "nope")]) == 1
    assert "There is no raw folder at" in capsys.readouterr().err
    assert not (tmp_path / "restored" / "runlog.db").exists()  # nothing half done


def test_the_restore_command_needs_to_be_told_where_from(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["restore"])
    assert stopped.value.code == 2


def test_a_restore_that_does_not_hold_the_same_rows_is_deleted_not_kept(
    with_raw, tmp_path, monkeypatch
):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    real = backup._row_counts
    calls = []

    def lying_counts(db):
        calls.append(1)
        counts_ = real(db)
        if len(calls) == 2:  # the second look is at the restored database
            counts_["enrichments"] -= 1
        return counts_

    monkeypatch.setattr(backup, "_row_counts", lying_counts)
    with pytest.raises(BackupError, match="does not hold the same rows"):
        backup.restore_database(saved, tmp_path / "fresh")
    assert not (tmp_path / "fresh" / "runlog.db").exists()


def test_a_restore_that_cannot_be_written_says_so_and_leaves_no_half_database(
    with_raw, tmp_path, monkeypatch
):
    saved = backup_database(with_raw.db_path, tmp_path / "backups", now=NOW)
    real = sqlite3.connect

    class FullDisk:
        """A connection whose backup writes a little and then runs out of room."""

        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.inner.close()

        def __getattr__(self, name):
            return getattr(self.inner, name)

    class Source:
        def __init__(self, inner):
            self.inner = inner

        def backup(self, target):
            self.inner.backup(target.inner if isinstance(target, FullDisk) else target)
            raise sqlite3.OperationalError("database or disk is full")

        def __getattr__(self, name):
            return getattr(self.inner, name)

    def connect(name, *args, **kwargs):
        opened = real(name, *args, **kwargs)
        return Source(opened) if kwargs.get("uri") else FullDisk(opened)

    monkeypatch.setattr(backup.sqlite3, "connect", connect)
    with pytest.raises(BackupError, match="Could not write .*runlog.db: database or disk is full"):
        backup.restore_database(saved, tmp_path / "fresh")
    assert not (tmp_path / "fresh" / "runlog.db").exists()
