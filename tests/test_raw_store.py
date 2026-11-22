import json
import os
from datetime import UTC, date, datetime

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


# ---------------------------------------------------------------- reading it back


def test_activity_ids_are_listed_in_order_and_only_real_ones(store):
    store.save_activity_summary(300, {})
    store.save_activity_summary(5, {})
    store.save_activity_detail(7, {})  # a folder without a summary doesn't count
    (store.root / "activities" / "not-an-id").mkdir()
    (store.root / "activities" / "stray-file.txt").write_text("x", encoding="utf-8")
    assert store.activity_ids() == [5, 300]


def test_an_empty_store_lists_nothing(store):
    assert store.activity_ids() == []
    assert store.wellness_days() == []


def test_saved_files_can_be_read_back(store):
    store.save_activity_summary(1, {"activityName": "Parkrun à Saint-Étienne"})
    store.save_activity_detail(1, {"summaryDTO": {"distance": 5000.0}})
    zip_bytes = make_zip(b"exact")
    store.save_activity_file(1, zip_bytes)
    assert store.read_activity_summary(1) == {"activityName": "Parkrun à Saint-Étienne"}
    assert store.read_activity_detail(1) == {"summaryDTO": {"distance": 5000.0}}
    assert store.read_activity_file(1) == zip_bytes


def test_missing_optional_files_read_as_none(store):
    store.save_activity_summary(1, {})
    assert store.read_activity_detail(1) is None
    assert store.read_activity_file(1) is None


def test_a_json_file_that_is_not_an_object_is_refused(store):
    store.save_activity_summary(1, {})
    (store.activity_dir(1) / "summary.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        store.read_activity_summary(1)


def test_wellness_days_are_listed_in_order_and_read_back(store):
    store.save_wellness_day(date(2026, 11, 3), {"a": 1})
    store.save_wellness_day(date(2026, 11, 1), {"b": 2})
    (store.root / "wellness" / "notes.txt").write_text("x", encoding="utf-8")
    assert store.wellness_days() == [date(2026, 11, 1), date(2026, 11, 3)]
    assert store.read_wellness_day(date(2026, 11, 1)) == {"b": 2}


def test_the_saved_time_is_the_files_modification_time_in_utc(store):
    store.save_activity_summary(1, {})
    store.save_wellness_day(date(2026, 11, 1), {})
    moment = datetime(2026, 11, 20, 12, 30, 15, tzinfo=UTC)
    for path in (store.activity_dir(1) / "summary.json", store.wellness_path(date(2026, 11, 1))):
        os.utime(path, (moment.timestamp(), moment.timestamp()))
    assert store.activity_saved_at(1) == moment
    assert store.wellness_saved_at(date(2026, 11, 1)) == moment


# ---------------------------------------------------------------- profile files


def test_profile_data_is_saved_and_read_back(store):
    assert store.read_profile_data("heart_rate_zones") is None
    store.save_profile_data("heart_rate_zones", {"maxHeartRateUsed": 190})
    assert store.read_profile_data("heart_rate_zones") == {"maxHeartRateUsed": 190}
    assert store.profile_path("heart_rate_zones").parent.name == "profile"


@pytest.mark.parametrize("bad", ["../escape", "a/b", "with space", "", "a.b"])
def test_profile_file_names_cannot_escape_the_folder(store, bad):
    with pytest.raises(ValueError, match="not a profile file name"):
        store.save_profile_data(bad, {})
