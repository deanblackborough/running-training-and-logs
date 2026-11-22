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
