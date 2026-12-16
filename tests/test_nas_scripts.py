"""The scripts that update a NAS (scripts/nas-update.sh, scripts/deploy-nas.sh) and the helper for
the week the app's and the backup service's backups run side by side (scripts/compare-backups.py).

nas-update.sh is run for real, with a fake `docker` first on the PATH that writes down what it was
asked to do and exits with the code the test chooses. So what is checked is the script's own
decisions: what it runs, in what order, and what it does when the backup says it failed.
"""

import importlib.util
import os
import re
import shutil
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# A stand-in for docker. It logs every call, and answers the few the script depends on.
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$*" in
    "compose version") echo "Docker Compose version v2.20.0" ;;
    "compose ps -q app") echo cid123 ;;
    "compose exec -T app python -") cat > /dev/null; echo 0 ;;
    "compose run --rm backup run")
        echo "Backed up the database (fake)"
        echo "Warning: the data shrank (fake)" >&2
        exit "${FAKE_BACKUP_EXIT:-0}" ;;
    "inspect --format"*) echo healthy ;;
esac
exit 0
"""


@pytest.fixture
def project(tmp_path):
    """A project folder with the real nas-update.sh, an empty compose.yaml and .env, a database file
    and a fake docker on the PATH."""
    folder = tmp_path / "runlog"
    (folder / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "nas-update.sh", folder / "scripts" / "nas-update.sh")
    (folder / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (folder / ".env").write_text("", encoding="utf-8")
    (folder / "data").mkdir()
    (folder / "data" / "runlog.db").write_bytes(b"")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(FAKE_DOCKER, encoding="utf-8")
    fake.chmod(0o755)
    return folder


def update(project, backup_exit=0):
    """Run nas-update.sh in `project`. Returns (result, the docker calls it made, in order)."""
    log = project.parent / "docker.log"
    log.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{project.parent / 'bin'}:/usr/bin:/bin",
        "FAKE_LOG": str(log),
        "FAKE_BACKUP_EXIT": str(backup_exit),
        "HOME": str(project.parent),
    }
    result = subprocess.run(
        ["sh", "scripts/nas-update.sh", "abc1234"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, log.read_text(encoding="utf-8").splitlines()


def position(calls, text):
    """Where in the calls the first one that is exactly `text` is."""
    return calls.index(text)


# ---------------------------------------------------------------- nas-update.sh


def test_the_pre_update_backup_is_the_backup_services_run(project):
    result, calls = update(project)
    assert result.returncode == 0, result.stderr
    assert "compose run --rm backup run" in calls
    assert "compose run --rm app runlog backup" not in calls  # the app's own is not the safety step


def test_the_backup_comes_before_anything_is_changed(project):
    result, calls = update(project)
    assert result.returncode == 0, result.stderr
    backup = position(calls, "compose run --rm backup run")
    for later in ("compose build", "compose run --rm app runlog init-db", "compose up -d"):
        assert backup < position(calls, later), later
    assert position(calls, "compose build") < position(calls, "compose run --rm app runlog init-db")
    assert position(calls, "compose run --rm app runlog init-db") < position(calls, "compose up -d")


def test_a_good_update_records_the_commit_and_says_nothing_extra(project):
    result, _ = update(project)
    assert result.returncode == 0
    assert (project / ".deployed-commit").read_text(encoding="utf-8").strip() == "abc1234"
    assert "The NAS is running commit abc1234." in result.stdout
    assert "Note:" not in result.stdout


def test_a_backup_that_was_made_with_a_warning_does_not_stop_the_update_but_is_repeated_at_the_end(
    project,
):
    result, calls = update(project, backup_exit=3)  # made, but it had something to say
    assert result.returncode == 0, result.stderr
    assert "compose up -d" in calls and (project / ".deployed-commit").exists()
    assert "the data shrank (fake)" in result.stderr  # the program's own words, as it printed them
    tail = result.stdout.split("The NAS is running commit abc1234.")[1]
    assert "Note: The backup was made, but the backup service had something to say" in tail


@pytest.mark.parametrize("code", [1, 2, 126, 137])
def test_a_backup_that_failed_stops_the_update_before_anything_changes(project, code):
    result, calls = update(project, backup_exit=code)
    assert result.returncode == 1
    assert f"the backup failed (exit {code}), so nothing was changed" in result.stderr
    assert "permission denied" in result.stderr and "RUNLOG_BACKUP_HOST_DIR" in result.stderr
    for changed in ("compose build", "compose run --rm app runlog init-db", "compose up -d"):
        assert changed not in calls, changed
    assert not (project / ".deployed-commit").exists()


def test_with_no_database_yet_there_is_nothing_to_back_up_and_the_update_goes_on(project):
    (project / "data" / "runlog.db").unlink()
    result, calls = update(project, backup_exit=1)  # it would fail if it were asked
    assert result.returncode == 0, result.stderr
    assert "compose run --rm backup run" not in calls
    assert "There is no database yet, so there is nothing to back up." in result.stdout
    assert "compose up -d" in calls


def test_it_stops_when_there_is_no_env_file(project):
    (project / ".env").unlink()
    result, calls = update(project)
    assert result.returncode == 1 and "there is no .env" in result.stderr
    assert not any(call.startswith("compose run") for call in calls)


# ---------------------------------------------------------------- deploy-nas.sh


def replaced_folders():
    """The folders deploy-nas.sh deletes on the NAS before it unpacks the new files."""
    text = (ROOT / "scripts" / "deploy-nas.sh").read_text(encoding="utf-8")
    (listed,) = re.findall(r"&& rm -rf ([a-z ]+?) &&", text)
    return listed.split()


def test_the_folders_replaced_on_the_nas_are_the_source_and_never_the_data_or_the_backups():
    folders = replaced_folders()
    assert folders == ["src", "tests", "scripts", "backup"]  # `backup` is the Go source
    # `backups` is where backups can be (the default, on a NAS that has not moved them), and `data`
    # and `.env` are the user's: a slip in this list would delete them.
    for never in ("backups", "data", ".env", "."):
        assert never not in folders


def test_every_source_folder_in_git_is_replaced_or_left_alone_on_purpose():
    """A folder added to the repository that the NAS needs must be added to the replaced list, or a
    file deleted from it would stay on the NAS. This names the ones that are on purpose not."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    top = {name.split("/")[0] for name in tracked if "/" in name}
    on_purpose_not_replaced = {
        "docs",  # read in the repository, not on the NAS
        ".github",  # CI
    }
    assert top - on_purpose_not_replaced - set(replaced_folders()) == set(), (
        "a folder is in git but is neither replaced on the NAS nor listed here as left alone"
    )


# ---------------------------------------------------------------- compare-backups.py


@pytest.fixture(scope="module")
def compare():
    spec = importlib.util.spec_from_file_location(
        "compare_backups", ROOT / "scripts" / "compare-backups.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def make_db(path, **tables):
    """A small database with `tables` ({name: row count})."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    for name, rows in tables.items():
        db.execute(f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY)')
        db.executemany(f'INSERT INTO "{name}" (id) VALUES (?)', [(n,) for n in range(rows)])
    db.commit()
    db.close()
    return path


@pytest.fixture
def folders(tmp_path):
    return {
        "live": tmp_path / "data" / "runlog.db",
        "app": tmp_path / "data" / "backups",
        "service": tmp_path / "backups",
    }


def run_compare(compare, folders, capsys, *extra):
    code = compare.main(
        [
            "--live",
            str(folders["live"]),
            "--app-backups",
            str(folders["app"]),
            "--service-backups",
            str(folders["service"]),
            *extra,
        ],
        now=NOW,
    )
    return code, capsys.readouterr().out


def test_two_backups_with_the_same_rows_are_reported_as_the_same(compare, folders, capsys):
    make_db(folders["live"], activities=5, notes=2)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5, notes=2)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=5, notes=2)
    code, out = run_compare(compare, folders, capsys)
    assert code == 0
    assert "same number of rows in every table" in out
    assert "runlog-20261217-063000.db (made 6 hours ago)" in out
    assert "runlog-20261217-070000.db (made 5 hours ago)" in out
    assert re.search(r"activities\s+5\s+5\s+5\n", out) and "*" not in out.split("table")[1]


def test_the_newest_backup_of_each_is_the_one_compared(compare, folders, capsys):
    make_db(folders["live"], activities=9)
    make_db(folders["app"] / "runlog-20261216-063000.db", activities=1)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=8)
    make_db(folders["service"] / "runlog-20261215-070000.db", activities=2)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=8)
    (folders["service"] / "status.json").write_text("{}", encoding="utf-8")  # not a backup
    (folders["service"] / "runlog-nonsense.db").write_bytes(b"")  # not named like one
    code, out = run_compare(compare, folders, capsys)
    assert code == 0 and "runlog-20261217-063000.db" in out and "runlog-20261217-070000.db" in out
    assert "20261216" not in out and "20261215" not in out


def test_a_table_that_differs_is_marked_and_named(compare, folders, capsys):
    make_db(folders["live"], activities=12, notes=3)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=10, notes=3)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=12, notes=3)
    code, out = run_compare(compare, folders, capsys)
    assert code == 0  # different times, so different rows is not a failure by itself
    assert re.search(r"activities\s+12\s+10\s+12\s+\*", out)
    assert not re.search(r"notes.*\*", out)
    assert "They differ in 1 of 2 tables (*): activities." in out


def test_a_table_only_one_has_is_shown_with_a_dash_and_marked(compare, folders, capsys):
    make_db(folders["live"], activities=5)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=5, shoes=1)
    _, out = run_compare(compare, folders, capsys)
    assert re.search(r"shoes\s+-\s+-\s+1\s+\*\n", out)  # live and the app's have none


def test_a_missing_backup_is_a_problem_and_exits_1(compare, folders, capsys):
    make_db(folders["live"], activities=5)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    code, out = run_compare(compare, folders, capsys)  # the service's folder is not there
    assert code == 1
    assert "no backup in" in out and "There is not a backup from each to compare." in out
    assert "1 problem(s) above" in out


def test_a_backup_that_is_not_a_database_is_a_problem_and_exits_1(compare, folders, capsys):
    make_db(folders["live"], activities=5)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    broken = folders["service"] / "runlog-20261217-070000.db"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"this is not a database" * 100)
    code, out = run_compare(compare, folders, capsys)
    assert code == 1
    assert "integrity: could not be read (file is not a database)" in out
    assert "The service backup failed its integrity check, so the rows were not compared." in out
    assert "They differ" not in out and "*" not in out.split("table")[1]  # nothing to compare
    assert "1 problem(s) above" in out


def test_a_restored_copy_is_compared_as_well(compare, folders, capsys, tmp_path):
    make_db(folders["live"], activities=5)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=5)
    restored = make_db(tmp_path / "restore-test" / "runlog.db", activities=5)
    code, out = run_compare(compare, folders, capsys, "--restored", str(restored))
    assert code == 0 and "restored" in out
    assert re.search(r"activities\s+5\s+5\s+5\s+5\n", out)
    code, out = run_compare(compare, folders, capsys, "--restored", str(tmp_path / "nope.db"))
    assert code == 1 and "(not there)" in out


def test_it_changes_nothing_in_either_folder(compare, folders, capsys):
    make_db(folders["live"], activities=5)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=5)

    def listing():
        return sorted(
            (str(p.relative_to(folders["live"].parent.parent)), p.stat().st_mtime_ns)
            for p in folders["live"].parent.parent.rglob("*")
            if p.is_file()
        )

    before = listing()
    run_compare(compare, folders, capsys)
    assert listing() == before  # no -wal, -shm or journal files appear beside a backup


def test_it_reads_a_backup_folder_that_it_is_not_allowed_to_write_to(compare, folders, capsys):
    """The service's folder is a read-only mount in the app container."""
    if os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    make_db(folders["live"], activities=5)
    app = make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    service = make_db(folders["service"] / "runlog-20261217-070000.db", activities=5)
    locked = [app.parent, service.parent]
    for folder in locked:
        folder.chmod(0o500)
    try:
        code, out = run_compare(compare, folders, capsys)
    finally:
        for folder in locked:
            folder.chmod(0o700)
    assert code == 0, out
    assert "same number of rows in every table" in out


def test_it_runs_from_standard_input_the_way_the_nas_docs_say(folders):
    """`python - < scripts/compare-backups.py` is how it reaches the app container."""
    make_db(folders["live"], activities=5)
    make_db(folders["app"] / "runlog-20261217-063000.db", activities=5)
    make_db(folders["service"] / "runlog-20261217-070000.db", activities=5)
    result = subprocess.run(
        [
            "python3",
            "-I",
            "-",
            "--live",
            str(folders["live"]),
            "--app-backups",
            str(folders["app"]),
            "--service-backups",
            str(folders["service"]),
        ],
        stdin=(ROOT / "scripts" / "compare-backups.py").open("rb"),
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ["PATH"]},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "same number of rows in every table" in result.stdout
