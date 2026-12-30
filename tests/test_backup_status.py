"""Reading the backup service's folder: the backup file names and status.json.

The service is a separate program that may be newer or older than the app, and those are all the two
share. So the reader takes what it understands and leaves the rest, and never raises: a page must
still show when the file is wrong.
"""

import json
import os
from datetime import UTC, datetime

import pytest

from runlog import backup_status
from runlog.backup_status import read_status

# What the Go program writes after a run and a restore check (made-up numbers).
WRITTEN_BY_THE_SERVICE = {
    "schema": 1,
    "finished": "2026-12-15T06:30:07Z",
    "ok": True,
    "backup": "runlog-20261215-063000.db",
    "rows": {"activities": 879, "laps": 11204, "enrichments": 41},
    "raw": {"copied": 3, "unchanged": 3012, "failed": 0},
    "warnings": [],
    "problems": [],
    "verify": {
        "finished": "2026-12-13T06:35:00Z",
        "ok": True,
        "backup": "runlog-20261213-063000.db",
        "problem": "",
    },
}


def write(folder, content):
    folder.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    (folder / "status.json").write_text(text, encoding="utf-8")


def test_a_folder_with_no_status_file_says_so_with_none(tmp_path):
    assert read_status(tmp_path) is None
    assert read_status(tmp_path / "not-there") is None
    (tmp_path / "a-file").write_text("x", encoding="utf-8")
    assert read_status(tmp_path / "a-file") is None  # a file where the folder should be


def test_what_the_service_writes_is_read_in_full(tmp_path):
    write(tmp_path, WRITTEN_BY_THE_SERVICE)
    status = read_status(tmp_path)
    assert status.readable and status.why_unreadable == ""
    assert status.finished == datetime(2026, 12, 15, 6, 30, 7, tzinfo=UTC)
    assert status.ok is True
    assert status.backup == "runlog-20261215-063000.db"
    assert status.rows == {"activities": 879, "laps": 11204, "enrichments": 41}
    assert status.warnings == () and status.problems == ()
    assert status.verify.ok is True
    assert status.verify.finished == datetime(2026, 12, 13, 6, 35, tzinfo=UTC)
    assert status.verify.backup == "runlog-20261213-063000.db"


def test_warnings_and_problems_come_through_as_the_service_wrote_them(tmp_path):
    write(
        tmp_path,
        {
            **WRITTEN_BY_THE_SERVICE,
            "ok": False,
            "warnings": ["The data shrank since runlog-x.db: activities 879 → 12."],
            "problems": ["There is no database at /data/runlog.db."],
            "verify": {"ok": False, "problem": "it does not restore"},
        },
    )
    status = read_status(tmp_path)
    assert status.ok is False
    assert status.warnings == ("The data shrank since runlog-x.db: activities 879 → 12.",)
    assert status.problems == ("There is no database at /data/runlog.db.",)
    assert status.verify.ok is False and status.verify.problem == "it does not restore"
    assert status.verify.finished is None  # that field was missing, and that is all right


def test_a_file_with_nothing_in_it_is_readable_and_blank(tmp_path):
    write(tmp_path, {})
    status = read_status(tmp_path)
    assert status.readable
    assert status.ok is None and status.finished is None and status.backup == ""
    assert status.rows == {} and status.warnings == () and status.problems == ()
    assert status.verify is None


def test_fields_of_the_wrong_kind_are_ignored_not_trusted(tmp_path):
    write(
        tmp_path,
        {
            "finished": 12345,
            "ok": "yes",  # not a real true
            "backup": ["a", "list"],
            "rows": {"activities": 5, "bad": "many", "worse": [1]},
            "warnings": "one string, not a list",
            "problems": ["real", 7, None, "  ", " padded "],
            "verify": "passed",
        },
    )
    status = read_status(tmp_path)
    assert status.readable
    assert status.finished is None and status.ok is None and status.backup == ""
    assert status.rows == {"activities": 5}
    assert status.warnings == ()
    assert status.problems == ("real", "padded")
    assert status.verify is None


def test_fields_a_newer_service_adds_are_ignored(tmp_path):
    write(tmp_path, {**WRITTEN_BY_THE_SERVICE, "schema": 7, "something_new": {"a": 1}})
    status = read_status(tmp_path)
    assert status.readable and status.ok is True


@pytest.mark.parametrize(
    "written, expected",
    [
        ("2026-12-15T06:30:07Z", datetime(2026, 12, 15, 6, 30, 7, tzinfo=UTC)),
        ("2026-12-15T06:30:07+00:00", datetime(2026, 12, 15, 6, 30, 7, tzinfo=UTC)),
        ("2026-12-15T07:30:07+01:00", datetime(2026, 12, 15, 6, 30, 7, tzinfo=UTC)),
        ("2026-12-15T06:30:07", datetime(2026, 12, 15, 6, 30, 7, tzinfo=UTC)),  # no zone: UTC
        ("not a time", None),
        ("", None),
    ],
)
def test_times_are_read_as_utc_whatever_zone_they_were_written_in(tmp_path, written, expected):
    write(tmp_path, {"finished": written})
    assert read_status(tmp_path).finished == expected


@pytest.mark.parametrize(
    "content, why",
    [
        ("", "not valid JSON"),
        ("{not json", "not valid JSON"),
        ("[1, 2]", "not a JSON object"),
        ('"just a string"', "not a JSON object"),
        ("null", "not a JSON object"),
    ],
)
def test_a_file_that_is_not_a_json_object_is_unreadable_and_says_why(tmp_path, content, why):
    write(tmp_path, content)
    status = read_status(tmp_path)
    assert status.readable is False
    assert why in status.why_unreadable
    assert status.ok is None and status.verify is None


def test_a_file_that_is_not_text_is_unreadable(tmp_path):
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "status.json").write_bytes(b"\xff\xfe\x00\x80 not utf-8")
    assert read_status(tmp_path).readable is False


def test_a_file_that_cannot_be_opened_is_unreadable_and_does_not_raise(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read anything")
    write(tmp_path, WRITTEN_BY_THE_SERVICE)
    (tmp_path / "status.json").chmod(0)
    try:
        status = read_status(tmp_path)
    finally:
        (tmp_path / "status.json").chmod(0o600)
    assert status.readable is False and status.why_unreadable


def test_the_file_name_is_the_one_the_service_writes():
    assert backup_status.STATUS_FILE == "status.json"


# ---------------------------------------------------------------- the backup files


def touch_backup(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("x", encoding="utf-8")


def test_backups_are_listed_newest_first_and_other_files_are_ignored(tmp_path):
    for name in ("runlog-20261120-060000.db", "runlog-20261122-063000.db", "notes.txt", "x.db"):
        touch_backup(tmp_path, name)
    assert [p.name for p in backup_status.list_backups(tmp_path)] == [
        "runlog-20261122-063000.db",
        "runlog-20261120-060000.db",
    ]


def test_a_folder_that_is_not_there_has_no_backups(tmp_path):
    assert backup_status.list_backups(tmp_path / "nope") == []
    assert backup_status.latest_backup_time(tmp_path / "nope") is None


def test_a_backups_time_is_read_from_its_name_in_utc(tmp_path):
    moment = datetime(2026, 11, 22, 9, 30, 15, tzinfo=UTC)
    assert backup_status.backup_moment(tmp_path / "runlog-20261122-093015.db") == moment
    assert backup_status.backup_moment(tmp_path / "runlog-2026ab22-093015.db") is None
    assert backup_status.backup_moment(tmp_path / "runlog-20261322-093015.db") is None  # month 13


def test_the_latest_backup_time_skips_a_name_that_only_looks_like_one(tmp_path):
    touch_backup(tmp_path, "runlog-20261120-060000.db")
    touch_backup(tmp_path, "runlog-99999999-999999.db")  # matches the pattern, is no date
    assert backup_status.latest_backup_time(tmp_path) == datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
