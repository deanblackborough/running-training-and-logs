"""Folders the app makes for health data are private to their owner; existing ones are left alone."""

import os
import stat

import pytest

from runlog.backup import backup_database, restore_database
from runlog.cli import data_dir_problem
from runlog.db import connect

pytestmark = pytest.mark.skipif(os.name == "nt", reason="folder modes are a Unix idea")


@pytest.fixture(autouse=True)
def usual_umask():
    """The umask most systems have, which would make a new folder readable by everyone."""
    before = os.umask(0o022)
    yield
    os.umask(before)


def mode_of(folder) -> int:
    return stat.S_IMODE(folder.stat().st_mode)


def test_opening_the_database_makes_a_missing_data_folder_private(tmp_path):
    folder = tmp_path / "data"
    connect(folder / "runlog.db").close()
    assert mode_of(folder) == 0o700


def test_the_start_up_check_makes_a_missing_data_folder_private(tmp_path):
    folder = tmp_path / "data"
    assert data_dir_problem(folder) is None
    assert mode_of(folder) == 0o700


def test_a_backup_folder_the_app_makes_is_private(conn, settings, tmp_path):
    backup_database(settings.db_path, tmp_path / "elsewhere" / "backups")
    assert mode_of(tmp_path / "elsewhere" / "backups") == 0o700


def test_a_restored_data_folder_is_private(conn, settings, tmp_path):
    saved = backup_database(settings.db_path, tmp_path / "backups")
    restore_database(saved, tmp_path / "new-computer" / "data")
    assert mode_of(tmp_path / "new-computer" / "data") == 0o700


def test_a_folder_that_already_exists_is_never_changed(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    folder.chmod(0o755)  # the owner's choice, or an ACL the app must not disturb
    connect(folder / "runlog.db").close()
    assert data_dir_problem(folder) is None
    assert mode_of(folder) == 0o755
