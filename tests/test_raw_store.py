import json
import os
from datetime import date

import pytest

from fakes import make_zip
from runlog.raw_store import RawStore


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "raw")


def test_activity_files_go_where_the_plan_says(store, tmp_path):
    store.save_activity_summary(123, {"activityId": 123})
    store.save_activity_detail(123, {"summaryDTO": {}})
    store.save_activity_file(123, make_zip())
    folder = tmp_path / "raw" / "activities" / "123"
    assert sorted(p.name for p in folder.iterdir()) == [
        "detail.json",
        "original.zip",
        "summary.json",
    ]


def test_wellness_files_are_named_by_date(store, tmp_path):
    store.save_wellness_day(date(2026, 11, 1), {"sleep": {"calendarDate": "2026-11-01"}})
    path = tmp_path / "raw" / "wellness" / "2026-11-01.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"sleep": {"calendarDate": "2026-11-01"}}
    assert store.wellness_path(date(2026, 11, 1)) == path


def test_json_is_saved_readably_and_keeps_non_ascii_text(store):
    store.save_activity_summary(1, {"activityName": "Parkrun à Saint-Étienne"})
    text = (store.activity_dir(1) / "summary.json").read_text(encoding="utf-8")
    assert "Parkrun à Saint-Étienne" in text  # not escaped to à
    assert text.endswith("\n")
    assert "\n  " in text  # indented


def test_the_original_file_is_saved_byte_for_byte(store):
    data = make_zip(b"\x00\x01 exact bytes \xff")
    store.save_activity_file(1, data)
    assert (store.activity_dir(1) / "original.zip").read_bytes() == data


def test_saving_again_replaces_the_old_file(store):
    store.save_activity_summary(1, {"activityName": "old"})
    store.save_activity_summary(1, {"activityName": "new"})
    saved = json.loads((store.activity_dir(1) / "summary.json").read_text(encoding="utf-8"))
    assert saved == {"activityName": "new"}


def test_has_methods_report_what_is_saved(store):
    assert not store.has_activity_summary(1)
    assert not store.has_activity_detail(1)
    assert not store.has_activity_file(1)
    store.save_activity_summary(1, {})
    store.save_activity_detail(1, {})
    store.save_activity_file(1, make_zip())
    assert store.has_activity_summary(1)
    assert store.has_activity_detail(1)
    assert store.has_activity_file(1)
    assert not store.has_activity_detail(2)  # a different activity


def test_no_temporary_files_are_left_behind(store):
    store.save_activity_summary(1, {})
    store.save_activity_file(1, make_zip())
    store.save_wellness_day(date(2026, 11, 1), {})
    leftovers = [p for p in store.root.rglob("*") if p.name.endswith(".tmp")]
    assert leftovers == []


def test_a_failed_write_keeps_the_old_file_and_cleans_up(store, monkeypatch):
    store.save_activity_summary(1, {"activityName": "old"})

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        store.save_activity_summary(1, {"activityName": "new"})
    monkeypatch.undo()

    saved = json.loads((store.activity_dir(1) / "summary.json").read_text(encoding="utf-8"))
    assert saved == {"activityName": "old"}
    assert [p for p in store.root.rglob("*") if p.name.endswith(".tmp")] == []


@pytest.mark.parametrize("bad_id", [0, -5, "abc", "../../etc", "1/../2", None])
def test_activity_ids_must_be_positive_numbers(store, bad_id):
    with pytest.raises((ValueError, TypeError)):
        store.activity_dir(bad_id)
