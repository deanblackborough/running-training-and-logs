import json
from datetime import date

import pytest

from fakes import FakeSource, make_activity, sleep_entry
from runlog.garmin import GarminAuthError, GarminHttpError
from runlog.raw_store import RawStore
from runlog.sync.fetch import fetch_recent

TODAY = date(2026, 11, 21)


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "raw")


def source_with(*ids, **kwargs):
    return FakeSource(activities=[make_activity(i) for i in ids], **kwargs)


def test_everything_for_each_activity_is_saved(store):
    source = source_with(11, 22)
    result = fetch_recent(source, store, days=56, today=TODAY)
    for activity_id in (11, 22):
        assert store.has_activity_summary(activity_id)
        assert store.has_activity_detail(activity_id)
        assert store.has_activity_file(activity_id)
    assert (result.activities_seen, result.activities_new) == (2, 2)
    assert (result.details_saved, result.files_saved, result.files_missing) == (2, 2, 0)
    assert result.failures == []


def test_the_window_is_the_last_n_days_including_today(store):
    source = source_with()
    fetch_recent(source, store, days=56, today=TODAY)
    assert source.listed_window == (date(2026, 9, 27), TODAY)  # 56 calendar days
    assert source.wellness_window == (date(2026, 9, 27), TODAY)


def test_one_day_means_just_today(store):
    source = source_with()
    fetch_recent(source, store, days=1, today=TODAY)
    assert source.listed_window == (TODAY, TODAY)


def test_wellness_days_are_saved_one_file_per_day(store):
    wellness = {
        date(2026, 11, 20): {"sleep": sleep_entry("2026-11-20")},
        date(2026, 11, 21): {"sleep": sleep_entry("2026-11-21")},
    }
    source = FakeSource(wellness=wellness)
    result = fetch_recent(source, store, days=7, today=TODAY)
    assert result.wellness_days == 2
    saved = json.loads(store.wellness_path(date(2026, 11, 21)).read_text(encoding="utf-8"))
    assert saved["sleep"]["calendarDate"] == "2026-11-21"


def test_repeating_a_fetch_downloads_nothing_twice(store):
    source = source_with(11, 22)
    fetch_recent(source, store, days=56, today=TODAY)
    source.detail_calls.clear()
    source.file_calls.clear()

    result = fetch_recent(source, store, days=56, today=TODAY)
    assert source.detail_calls == []
    assert source.file_calls == []
    assert (result.activities_seen, result.activities_new) == (2, 0)
    assert (result.details_saved, result.files_saved) == (0, 0)


def test_the_summary_is_rewritten_every_time_because_it_costs_nothing(store):
    source = source_with(11)
    fetch_recent(source, store, days=56, today=TODAY)
    source.activities[0]["activityName"] = "Renamed in Garmin Connect"
    fetch_recent(source, store, days=56, today=TODAY)
    saved = json.loads((store.activity_dir(11) / "summary.json").read_text(encoding="utf-8"))
    assert saved["activityName"] == "Renamed in Garmin Connect"


def test_refresh_downloads_everything_again(store):
    source = source_with(11)
    fetch_recent(source, store, days=56, today=TODAY)
    source.detail_calls.clear()
    source.file_calls.clear()
    result = fetch_recent(source, store, days=56, today=TODAY, refresh=True)
    assert source.detail_calls == [11]
    assert source.file_calls == [11]
    assert (result.details_saved, result.files_saved) == (1, 1)


def test_one_broken_activity_does_not_stop_the_others(store):
    source = source_with(11, 22, 33)
    source.detail_fails = {22}
    result = fetch_recent(source, store, days=56, today=TODAY)
    assert store.has_activity_detail(11) and store.has_activity_detail(33)
    assert not store.has_activity_detail(22)
    assert store.has_activity_file(22)  # its file was still fetched
    assert len(result.failures) == 1 and "22" in result.failures[0]


def test_a_failed_activity_is_tried_again_next_time(store):
    source = source_with(22)
    source.detail_fails = {22}
    fetch_recent(source, store, days=56, today=TODAY)
    source.detail_fails = set()
    result = fetch_recent(source, store, days=56, today=TODAY)
    assert store.has_activity_detail(22)
    assert result.failures == []


def test_an_activity_without_a_file_is_counted_not_failed(store):
    source = source_with(11)
    source.no_file = {11}
    result = fetch_recent(source, store, days=56, today=TODAY)
    assert result.files_missing == 1
    assert result.failures == []
    assert store.has_activity_detail(11)
    assert not store.has_activity_file(11)


def test_an_authentication_failure_stops_everything(store):
    source = source_with(11, 22)
    source.auth_fails = True
    with pytest.raises(GarminAuthError):
        fetch_recent(source, store, days=56, today=TODAY)
    assert source.detail_calls == [11]  # it did not carry on to activity 22


def test_a_wellness_failure_is_recorded_and_activities_are_still_saved(store):
    source = source_with(11)
    source.wellness_error = GarminHttpError("sleep: Garmin answered HTTP 400", 400)
    result = fetch_recent(source, store, days=56, today=TODAY)
    assert store.has_activity_file(11)
    assert result.wellness_days == 0
    assert len(result.failures) == 1 and "wellness" in result.failures[0]


def test_a_wellness_authentication_failure_stops_the_fetch(store):
    source = source_with(11)
    source.wellness_error = GarminAuthError("refused")
    with pytest.raises(GarminAuthError):
        fetch_recent(source, store, days=56, today=TODAY)


# ---------------------------------------------------------------- heart rate zones


def test_the_heart_rate_zones_are_saved_with_the_rest(store):
    source = source_with()
    source.zones = {"maxHeartRateUsed": 190, "sport": "DEFAULT"}
    result = fetch_recent(source, store, days=7, today=TODAY)
    assert result.profile_saved is True
    assert store.read_profile_data("heart_rate_zones") == {
        "maxHeartRateUsed": 190,
        "sport": "DEFAULT",
    }


def test_no_zones_from_garmin_saves_nothing(store):
    result = fetch_recent(source_with(), store, days=7, today=TODAY)
    assert result.profile_saved is False and result.failures == []
    assert store.read_profile_data("heart_rate_zones") is None


def test_a_zones_failure_is_recorded_and_does_not_stop_the_rest(store):
    source = source_with(11)
    source.zones_error = GarminHttpError("zones: Garmin answered HTTP 500", 500)
    result = fetch_recent(source, store, days=7, today=TODAY)
    assert store.has_activity_file(11)
    assert len(result.failures) == 1 and "heart rate zones" in result.failures[0]


def test_a_zones_authentication_failure_stops_the_fetch(store):
    source = source_with()
    source.zones_error = GarminAuthError("refused")
    with pytest.raises(GarminAuthError):
        fetch_recent(source, store, days=7, today=TODAY)


# ---------------------------------------------------------------- what a sync needs from fetch


def test_wellness_can_have_a_shorter_window_than_the_activities(store):
    source = source_with()
    fetch_recent(source, store, days=14, wellness_days=7, today=TODAY)
    assert source.listed_window == (date(2026, 11, 8), TODAY)  # 14 days
    assert source.wellness_window == (date(2026, 11, 15), TODAY)  # 7 days


def test_without_a_wellness_window_it_follows_the_activity_window(store):
    source = source_with()
    fetch_recent(source, store, days=14, today=TODAY)
    assert source.wellness_window == (date(2026, 11, 8), TODAY)


def test_refreshing_only_the_details_downloads_details_again_and_not_files(store):
    source = source_with(11)
    fetch_recent(source, store, days=14, today=TODAY)
    fetch_recent(source, store, days=14, today=TODAY, refresh_details=True)
    assert source.detail_calls == [11, 11]
    assert source.file_calls == [11]  # the file is not downloaded again


def test_a_plain_second_fetch_downloads_nothing_again(store):
    source = source_with(11)
    fetch_recent(source, store, days=14, today=TODAY)
    fetch_recent(source, store, days=14, today=TODAY)
    assert (source.detail_calls, source.file_calls) == ([11], [11])


def test_a_full_refresh_still_downloads_both_again(store):
    source = source_with(11)
    fetch_recent(source, store, days=14, today=TODAY)
    fetch_recent(source, store, days=14, today=TODAY, refresh=True)
    assert (source.detail_calls, source.file_calls) == ([11, 11], [11, 11])


def test_refreshing_details_still_fetches_a_file_that_was_never_saved(store):
    source = source_with(11)
    source.no_file = {11}
    fetch_recent(source, store, days=14, today=TODAY, refresh_details=True)
    source.no_file = set()
    fetch_recent(source, store, days=14, today=TODAY, refresh_details=True)
    assert source.file_calls == [11, 11]  # it keeps asking until it has one


def test_the_result_lists_the_activities_and_wellness_days_it_saved(store):
    from fakes import make_full_wellness_day

    source = source_with(11, 22)
    source.wellness = {
        date(2026, 11, 20): make_full_wellness_day("2026-11-20"),
        date(2026, 11, 19): make_full_wellness_day("2026-11-19"),
    }
    result = fetch_recent(source, store, days=14, today=TODAY)
    assert result.seen_ids == [11, 22]
    assert result.wellness_dates == [date(2026, 11, 19), date(2026, 11, 20)]  # in order
