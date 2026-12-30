"""The Go backup program and the app agree on the files they share (docs/backup-service-plan.md).

The two meet only in files: runlog-YYYYMMDD-HHMMSS.db, a raw/ folder and status.json. These tests
run the real, built program against the app's own database and code: what it backs up has to open
in the app, what it restores has to run under the app, and what it says has to reach the app's
notices and Settings page.

They are skipped unless RUNLOG_BACKUP_BIN names a built binary, which CI makes first:

    (cd backup && go build -o dist/runlog-backup ./cmd/runlog-backup)
    RUNLOG_BACKUP_BIN=backup/dist/runlog-backup uv run pytest tests/test_backup_contract.py
"""

import dataclasses
import html
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from conftest import add_activity, type_id
from go_program import needs_program, program
from runlog import backup_status, notices
from runlog.cli import main
from runlog.db import connect

pytestmark = needs_program


def all_counts(path: Path) -> dict[str, int]:
    """The rows in every table of a database, found the way the program finds them."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        names = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%'"
                " ESCAPE '\\'"
            )
        ]
        return {n: db.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


def notes(path: Path) -> list[str]:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        return sorted(
            r[0] for r in db.execute("SELECT note FROM enrichments WHERE note IS NOT NULL")
        )


@pytest.fixture
def populated(conn, settings):
    """A migrated database with two runs and three enrichment rows (made up), and raw files."""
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
    for rel in ("activities/1.json", "fit/1.fit", "profile.json"):
        path = settings.raw_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"made-up content of {rel}")
    return settings


def tree(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): p.read_text() for p in sorted(folder.rglob("*")) if p.is_file()
    }


# ---------------------------------------------------------------- the program writes, the app reads


def test_a_backup_the_program_makes_is_found_by_the_apps_own_code(populated, tmp_path):
    dest = tmp_path / "backups"
    result = program("run", "--data", str(populated.data_dir), "--to", str(dest))
    assert result.returncode == 0, result.stderr

    found = backup_status.list_backups(dest)
    assert len(found) == 1
    # The app finds it by its name alone: this is what the Settings page and the notices use.
    moment = backup_status.backup_moment(found[0])
    assert moment is not None and abs(datetime.now(UTC) - moment) < timedelta(minutes=2)
    assert backup_status.latest_backup_time(dest) == moment


def test_a_backup_the_program_makes_holds_every_table_and_its_content(populated, tmp_path):
    dest = tmp_path / "backups"
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0
    saved = backup_status.list_backups(dest)[0]

    assert all_counts(saved) == all_counts(populated.db_path)
    assert notes(saved) == ["felt strong"]  # the content came across, not only the counts
    # The app opens it like its own database.
    with closing(connect(saved)) as db:
        assert db.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_the_program_restores_the_database_and_the_raw_files(populated, tmp_path):
    dest = tmp_path / "backups"
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0
    fresh = tmp_path / "new-computer" / "data"

    result = program("restore", "--from", str(dest), "--to", str(fresh))

    assert result.returncode == 0, result.stderr
    assert all_counts(fresh / "runlog.db") == all_counts(populated.db_path)
    assert notes(fresh / "runlog.db") == ["felt strong"]
    assert tree(fresh / "raw") == tree(populated.raw_dir)


def test_the_status_file_has_what_the_app_will_read(populated, tmp_path):
    dest = tmp_path / "backups"
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0
    status = json.loads((dest / "status.json").read_text())

    assert status["schema"] == 1
    assert status["ok"] is True
    assert status["backup"] == backup_status.list_backups(dest)[0].name
    assert status["rows"]["activities"] == 2 and status["rows"]["enrichments"] == 3
    assert status["warnings"] == [] and status["problems"] == []
    assert status["raw"] == {"copied": 3, "unchanged": 0, "failed": 0}
    finished = datetime.fromisoformat(status["finished"])
    assert finished.tzinfo is not None and abs(datetime.now(UTC) - finished) < timedelta(minutes=2)


def test_the_apps_stale_backup_notice_stays_quiet_for_a_fresh_backup_from_the_program(
    populated, tmp_path
):
    dest = tmp_path / "backups"
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0
    reading = dataclasses.replace(populated, backups_dir=dest)
    assert notices.backup_notices(reading, datetime.now(UTC)) == []
    # And it does warn once that backup is old, which proves the notice is reading the program's file.
    later = datetime.now(UTC) + timedelta(days=3)
    assert [n.kind for n in notices.backup_notices(reading, later)] == ["backup"]


# ---------------------------------------------------------------- the app runs on what the program restored


def test_the_app_runs_on_a_database_the_program_restored(populated, tmp_path, monkeypatch, capsys):
    dest = tmp_path / "backups"
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0
    fresh = tmp_path / "new-computer" / "data"
    assert program("restore", "--from", str(dest), "--to", str(fresh)).returncode == 0

    monkeypatch.setenv("RUNLOG_DATA_DIR", str(fresh))
    assert main(["init-db"]) == 0  # nothing to migrate: the schema came across whole
    assert "already up to date" in capsys.readouterr().out
    with closing(connect(fresh / "runlog.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM enrichments").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] > 0


# ---------------------------------------------------------------- the app reads what the program says


def test_the_app_reads_the_status_the_program_wrote(populated, tmp_path):
    dest = tmp_path / "backups"
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0

    status = backup_status.read_status(dest)

    assert status.readable and status.ok is True
    assert status.backup == backup_status.list_backups(dest)[0].name
    assert abs(datetime.now(UTC) - status.finished) < timedelta(minutes=2)
    assert status.rows["activities"] == 2 and status.rows["enrichments"] == 3
    assert status.warnings == () and status.problems == () and status.verify is None

    # A restore check is recorded in the same file, and the next run keeps it.
    assert program("verify", "--from", str(dest)).returncode == 0
    checked = backup_status.read_status(dest).verify
    assert checked.ok is True and checked.backup == status.backup and checked.problem == ""
    assert checked.finished is not None


def test_a_run_that_failed_reaches_the_apps_notices_in_the_programs_words(tmp_path):
    empty = tmp_path / "data"
    empty.mkdir()
    dest = tmp_path / "backups"
    result = program("run", "--data", str(empty), "--to", str(dest))
    assert result.returncode == 1

    status = backup_status.read_status(dest)
    assert status.ok is False and "init-db" in " ".join(status.problems)
    (notice,) = notices.service_notices(dest, datetime.now(UTC))
    assert (notice.kind, notice.level) == ("backup", "error")
    assert notice.text.startswith("The last backup failed (") and "init-db" in notice.text


def test_the_shrink_alert_reaches_the_apps_notices_and_settings_page(conn, populated, tmp_path):
    from fastapi.testclient import TestClient

    from runlog.web.app import create_app

    dest = tmp_path / "backups"
    for number in range(3, 33):
        add_activity(conn, number)
    conn.commit()
    assert program("run", "--data", str(populated.data_dir), "--to", str(dest)).returncode == 0

    conn.execute(
        "DELETE FROM activities WHERE garmin_activity_id > 7"
    )  # a bug that wipes most of the runs
    conn.commit()
    time.sleep(1.1)  # backups are named by the second
    result = program("run", "--data", str(populated.data_dir), "--to", str(dest))
    assert result.returncode == 3, result.stderr  # made, but needs a look

    (notice,) = notices.service_notices(dest, datetime.now(UTC))
    assert (notice.kind, notice.level) == ("backup", "warn")
    assert "The data shrank" in notice.text and "activities 32 → 7" in notice.text
    # Nothing was pruned, and the new one was made.
    assert len(backup_status.list_backups(dest)) == 2

    reading = dataclasses.replace(populated, backups_dir=dest)
    page = TestClient(create_app(reading), base_url="http://localhost").get("/settings").text
    assert "It warned: The data shrank" in html.unescape(page)
    assert "activities 32 → 7" in html.unescape(page)


def test_a_new_install_reading_an_empty_service_folder_shows_nothing_and_says_so(
    populated, tmp_path
):
    reading = dataclasses.replace(populated, backups_dir=tmp_path / "backups")
    assert notices.backup_notices(reading, datetime.now(UTC)) == []
