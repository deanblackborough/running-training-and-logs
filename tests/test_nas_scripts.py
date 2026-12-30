"""The scripts that update a NAS (scripts/nas-update.sh, scripts/deploy-nas.sh).

nas-update.sh is run for real, with a fake `docker` first on the PATH that writes down what it was
asked to do and exits with the code the test chooses. So what is checked is the script's own
decisions: what it runs, in what order, and what it does when the backup says it failed.
"""

import re
import shutil
import subprocess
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
