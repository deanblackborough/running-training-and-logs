import inspect
from datetime import date

import pytest
import requests
from garmin_personal_api import GarminPersonalApiClient, GarminPersonalApiError

from fakes import (
    FakeClock,
    FakeWrapperClient,
    battery_entry,
    hrv_entry,
    http_error,
    make_activity,
    make_detail,
    make_zip,
    sleep_entry,
    summary_entry,
    vo2_entry,
)
from runlog.garmin import (
    GarminAuthError,
    GarminDataError,
    GarminError,
    GarminHttpError,
    GarminNoFileError,
    PersonalApiSource,
    RetryPolicy,
    open_source,
    personal_api,
)


def make_source(client, throttle_s=0.0, retry=None):
    """A source that never really sleeps. Returns (source, clock)."""
    clock = FakeClock()
    source = PersonalApiSource(
        client,
        lambda: "new-token",
        throttle_s=throttle_s,
        retry=retry,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    return source, clock


# ---------------------------------------------------------------- throttle


def test_requests_are_spaced_by_the_throttle():
    client = FakeWrapperClient(get_activity=[make_detail(1)])
    source, clock = make_source(client, throttle_s=1.0)
    source.activity_detail(1)
    assert clock.sleeps == []  # nothing to wait for before the first request
    source.activity_detail(1)
    assert clock.sleeps == [1.0]  # the second one waited a full second
    clock.now += 5  # time passes by itself, so no need to wait
    source.activity_detail(1)
    assert clock.sleeps == [1.0]


def test_a_throttle_of_zero_never_waits():
    client = FakeWrapperClient(get_activity=[make_detail(1)])
    source, clock = make_source(client, throttle_s=0)
    source.activity_detail(1)
    source.activity_detail(1)
    assert clock.sleeps == []


# ---------------------------------------------------------------- retries


def test_a_server_error_is_retried_with_growing_delays():
    client = FakeWrapperClient(get_activity=[http_error(503), http_error(502), make_detail(1)])
    source, clock = make_source(client)
    assert source.activity_detail(1)["summaryDTO"]
    assert clock.sleeps == [2.0, 4.0]
    assert len(client.calls_to("get_activity")) == 3


def test_too_many_requests_is_retried_too():
    client = FakeWrapperClient(get_activity=[http_error(429), make_detail(1)])
    source, clock = make_source(client)
    source.activity_detail(1)
    assert clock.sleeps == [2.0]


def test_it_gives_up_after_the_allowed_retries():
    client = FakeWrapperClient(get_activity=[http_error(503)])  # fails every time
    source, clock = make_source(client)
    with pytest.raises(GarminError, match="gave up after 4 retries"):
        source.activity_detail(1)
    assert clock.sleeps == [2.0, 4.0, 8.0, 16.0]
    assert len(client.calls_to("get_activity")) == 5  # the first attempt plus four retries


def test_the_delay_never_exceeds_the_maximum():
    client = FakeWrapperClient(get_activity=[http_error(503)])
    source, clock = make_source(
        client, retry=RetryPolicy(max_retries=3, base_delay_s=40, max_delay_s=60)
    )
    with pytest.raises(GarminError):
        source.activity_detail(1)
    assert clock.sleeps == [40.0, 60.0, 60.0]


@pytest.mark.parametrize("status", [400, 404, 422])
def test_a_client_error_is_not_retried(status):
    client = FakeWrapperClient(get_activity=[http_error(status)])
    source, clock = make_source(client)
    with pytest.raises(GarminHttpError) as caught:
        source.activity_detail(1)
    assert caught.value.status_code == status
    assert len(client.calls_to("get_activity")) == 1
    assert clock.sleeps == []


@pytest.mark.parametrize("trouble", [requests.ConnectionError(), requests.Timeout()])
def test_network_trouble_is_retried(trouble):
    client = FakeWrapperClient(get_activity=[trouble, make_detail(1)])
    source, clock = make_source(client)
    source.activity_detail(1)
    assert clock.sleeps == [2.0]


def test_other_request_errors_are_not_retried():
    client = FakeWrapperClient(get_activity=[requests.exceptions.InvalidURL()])
    source, _ = make_source(client)
    with pytest.raises(GarminError, match="InvalidURL"):
        source.activity_detail(1)
    assert len(client.calls_to("get_activity")) == 1


def test_a_reply_that_is_not_json_is_a_data_error():
    client = FakeWrapperClient(get_activity=[requests.exceptions.JSONDecodeError("bad", "doc", 0)])
    source, _ = make_source(client)
    with pytest.raises(GarminDataError, match="not valid JSON"):
        source.activity_detail(1)


# ---------------------------------------------------------------- authentication


def test_a_401_gets_one_fresh_token_and_then_works():
    client = FakeWrapperClient(get_activity=[http_error(401), make_detail(1)])
    source, _ = make_source(client)
    assert source.activity_detail(1)
    assert client.tokens == ["new-token"]
    assert len(client.calls_to("get_activity")) == 2


def test_a_401_that_survives_a_fresh_token_is_an_auth_error():
    client = FakeWrapperClient(get_activity=[http_error(401)])
    source, _ = make_source(client)
    with pytest.raises(GarminAuthError, match="API key"):
        source.activity_detail(1)
    assert client.tokens == ["new-token"]  # refreshed once, not in a loop
    assert len(client.calls_to("get_activity")) == 2


def test_a_403_is_an_auth_error_without_a_refresh():
    client = FakeWrapperClient(get_activity=[http_error(403)])
    source, _ = make_source(client)
    with pytest.raises(GarminAuthError):
        source.activity_detail(1)
    assert client.tokens == []


def test_failing_to_get_a_new_token_is_an_auth_error():
    client = FakeWrapperClient(get_activity=[http_error(401)])
    clock = FakeClock()

    def refusing_refresh():
        raise http_error(401)

    source = PersonalApiSource(
        client, refusing_refresh, throttle_s=0, sleep=clock.sleep, clock=clock.clock
    )
    with pytest.raises(GarminAuthError, match="new token"):
        source.activity_detail(1)


# ---------------------------------------------------------------- the activity list


def page(*ids):
    return [make_activity(activity_id) for activity_id in ids]


def test_the_list_is_paged_until_an_empty_page():
    client = FakeWrapperClient(search_activities=[page(1, 2, 3), page(4, 5, 6), page(7), []])
    source, _ = make_source(client)
    ids = [item["activityId"] for item in source.list_activities(page_size=3)]
    assert ids == [1, 2, 3, 4, 5, 6, 7]
    offsets = [kwargs["start"] for _, kwargs in client.calls_to("search_activities")]
    assert offsets == [0, 3, 6, 7]  # a short page does not end the list; only an empty one does


def test_the_date_window_is_passed_to_garmin():
    client = FakeWrapperClient(search_activities=[[]])
    source, _ = make_source(client)
    list(source.list_activities(start_date=date(2026, 10, 1), end_date=date(2026, 10, 31)))
    _, kwargs = client.calls_to("search_activities")[0]
    assert kwargs["start_date"] == date(2026, 10, 1)
    assert kwargs["end_date"] == date(2026, 10, 31)


def test_an_activity_pushed_onto_the_next_page_is_not_a_problem():
    # A new activity appeared between pages, so 3 shows up again at the top of page two.
    client = FakeWrapperClient(search_activities=[page(1, 2, 3), page(3, 4, 5), []])
    source, _ = make_source(client)
    ids = [item["activityId"] for item in source.list_activities(page_size=3)]
    assert ids == [1, 2, 3, 4, 5]


def test_paging_that_does_not_advance_is_detected():
    client = FakeWrapperClient(search_activities=[page(1, 2, 3), page(1, 2, 3)])
    source, _ = make_source(client)
    with pytest.raises(GarminDataError, match="not advancing"):
        list(source.list_activities(page_size=3))


def test_an_item_without_an_activity_id_is_a_data_error():
    client = FakeWrapperClient(search_activities=[[{"activityName": "no id"}]])
    source, _ = make_source(client)
    with pytest.raises(GarminDataError, match="activityId"):
        list(source.list_activities())


def test_a_list_that_goes_on_forever_is_stopped():
    pages = [page(i) for i in range(1, 10)]
    client = FakeWrapperClient(search_activities=pages)
    source, _ = make_source(client)
    with pytest.raises(GarminDataError, match="past 3 pages"):
        list(source.list_activities(page_size=1, max_pages=3))


def test_a_list_that_is_not_a_list_is_a_data_error():
    client = FakeWrapperClient(search_activities=[{"unexpected": "object"}])
    source, _ = make_source(client)
    with pytest.raises(GarminDataError, match="expected a list"):
        list(source.list_activities())


# ---------------------------------------------------------------- one activity


def test_activity_detail_must_have_a_summary():
    source, _ = make_source(FakeWrapperClient(get_activity=[{"activityId": 1}]))
    with pytest.raises(GarminDataError, match="summaryDTO"):
        source.activity_detail(1)


def test_activity_detail_must_be_an_object():
    source, _ = make_source(FakeWrapperClient(get_activity=[["not", "an", "object"]]))
    with pytest.raises(GarminDataError):
        source.activity_detail(1)


def test_the_activity_file_is_returned_byte_for_byte():
    data = make_zip(b"made-up content")
    source, _ = make_source(FakeWrapperClient(download_activity=[data]))
    assert source.activity_file(1) == data


def test_a_file_that_is_not_a_zip_is_a_data_error():
    source, _ = make_source(FakeWrapperClient(download_activity=[b"plain text, not a zip"]))
    with pytest.raises(GarminDataError, match="not a ZIP"):
        source.activity_file(1)


def test_an_empty_file_reply_means_no_file():
    # The wrapper raises its own plain error when the download is empty.
    empty = GarminPersonalApiError("The original activity file response was empty")
    source, _ = make_source(FakeWrapperClient(download_activity=[empty]))
    with pytest.raises(GarminNoFileError):
        source.activity_file(1)


def test_a_404_for_the_file_means_no_file():
    source, _ = make_source(FakeWrapperClient(download_activity=[http_error(404)]))
    with pytest.raises(GarminNoFileError):
        source.activity_file(1)


def test_server_errors_downloading_a_file_are_still_retried():
    client = FakeWrapperClient(download_activity=[http_error(503), make_zip()])
    source, clock = make_source(client)
    assert source.activity_file(1)
    assert clock.sleeps == [2.0]


def test_activity_types_can_be_listed():
    source, _ = make_source(FakeWrapperClient(get_activity_types=[[{"key": "running"}]]))
    assert source.activity_types() == [{"key": "running"}]


# ---------------------------------------------------------------- wellness


def wellness_client(**overrides):
    scripts = {
        "get_daily_sleep_summaries": [[sleep_entry("2026-11-01"), sleep_entry("2026-11-02")]],
        "get_daily_hrv_summaries": [{"hrvSummaries": [hrv_entry("2026-11-02")]}],
        "get_daily_body_battery": [[battery_entry("2026-11-01")]],
        "get_daily_vo2_max": [[vo2_entry("2026-11-02")]],
        "get_daily_summaries": [
            {"data": [summary_entry("2026-11-01"), summary_entry("2026-11-02")]}
        ],
    }
    scripts.update(overrides)
    return FakeWrapperClient(**scripts)


def test_wellness_is_grouped_by_day():
    source, _ = make_source(wellness_client())
    days = source.wellness_days(date(2026, 11, 1), date(2026, 11, 2))
    assert list(days) == [date(2026, 11, 1), date(2026, 11, 2)]  # in date order
    assert set(days[date(2026, 11, 1)]) == {"sleep", "body_battery", "daily_summary"}
    assert set(days[date(2026, 11, 2)]) == {"sleep", "hrv", "vo2max", "daily_summary"}
    assert days[date(2026, 11, 2)]["hrv"]["lastNightAvg"] == 40


def test_long_windows_are_split_into_chunks_of_30_days():
    client = wellness_client()
    source, _ = make_source(client)
    source.wellness_days(date(2026, 10, 1), date(2026, 11, 14))  # 45 days
    for method in [
        "get_daily_sleep_summaries",
        "get_daily_hrv_summaries",
        "get_daily_body_battery",
        "get_daily_vo2_max",
        "get_daily_summaries",
    ]:
        windows = [args for args, _ in client.calls_to(method)]
        assert windows == [
            (date(2026, 10, 1), date(2026, 10, 30)),
            (date(2026, 10, 31), date(2026, 11, 14)),
        ], method


def test_a_single_day_window_works():
    client = wellness_client()
    source, _ = make_source(client)
    source.wellness_days(date(2026, 11, 1), date(2026, 11, 1))
    assert [args for args, _ in client.calls_to("get_daily_sleep_summaries")] == [
        (date(2026, 11, 1), date(2026, 11, 1))
    ]


def test_empty_answers_mean_no_data():
    client = wellness_client(
        get_daily_sleep_summaries=[None],
        get_daily_hrv_summaries=[None],
        get_daily_body_battery=[[]],
        get_daily_vo2_max=[[]],
        get_daily_summaries=[None],
    )
    source, _ = make_source(client)
    assert source.wellness_days(date(2026, 11, 1), date(2026, 11, 2)) == {}


def test_the_empty_placeholder_for_a_day_with_no_sleep_is_skipped():
    # Garmin sends an entry with every value null, the date included, when no sleep was recorded.
    placeholder = {
        "calendarDate": None,
        "sleepTimeSeconds": None,
        "deepSleepSeconds": None,
        "deviceRemCapable": True,
        "sleepNeed": {"calendarDate": "2026-11-01"},
    }
    source, _ = make_source(
        wellness_client(get_daily_sleep_summaries=[[placeholder, sleep_entry("2026-11-02")]])
    )
    days = source.wellness_days(date(2026, 11, 1), date(2026, 11, 2))
    assert days[date(2026, 11, 2)]["sleep"]["sleepTimeSeconds"] == 27000
    assert date(2026, 11, 1) not in days or "sleep" not in days[date(2026, 11, 1)]


def test_a_sleep_entry_with_data_but_no_date_is_still_an_error():
    broken = {"calendarDate": None, "sleepTimeSeconds": 27000}
    source, _ = make_source(wellness_client(get_daily_sleep_summaries=[[broken]]))
    with pytest.raises(GarminDataError, match="sleep entry has no usable date"):
        source.wellness_days(date(2026, 11, 1), date(2026, 11, 2))


def test_vo2_max_can_carry_its_date_in_the_cycling_part():
    entry = {"generic": None, "cycling": {"calendarDate": "2026-11-03", "vo2MaxValue": 45.0}}
    source, _ = make_source(wellness_client(get_daily_vo2_max=[[entry]]))
    days = source.wellness_days(date(2026, 11, 1), date(2026, 11, 3))
    assert "vo2max" in days[date(2026, 11, 3)]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"get_daily_hrv_summaries": [{"somethingElse": []}]}, "hrvSummaries"),
        ({"get_daily_summaries": [{"unexpected": []}]}, "'data'"),
        (
            {"get_daily_sleep_summaries": [[{"sleepTimeSeconds": 1}]]},
            "sleep entry has no usable date",
        ),
        ({"get_daily_body_battery": [[{"date": "not a date"}]]}, "body_battery entry"),
        ({"get_daily_vo2_max": [[{"generic": None, "cycling": None}]]}, "vo2max entry"),
        ({"get_daily_sleep_summaries": [{"an": "object"}]}, "expected a list"),
    ],
)
def test_wellness_answers_missing_what_we_rely_on_fail_loudly(override, message):
    source, _ = make_source(wellness_client(**override))
    with pytest.raises(GarminDataError, match=message):
        source.wellness_days(date(2026, 11, 1), date(2026, 11, 2))


# ---------------------------------------------------------------- the wrapper itself


def test_the_wrapper_still_has_every_method_we_call():
    """If a wrapper upgrade renames a method or an argument, this fails straight away."""
    expected_calls = [
        ("get_activity_types", {}),
        ("get_activity", {"activity_id": 1}),
        ("download_activity", {"activity_id": 1}),
        (
            "search_activities",
            {
                "start": 0,
                "limit": 100,
                "start_date": date(2026, 1, 1),
                "end_date": date(2026, 1, 2),
            },
        ),
        (
            "get_daily_sleep_summaries",
            {"start_date": date(2026, 1, 1), "end_date": date(2026, 1, 2)},
        ),
        ("get_daily_hrv_summaries", {"start_date": date(2026, 1, 1), "end_date": date(2026, 1, 2)}),
        ("get_daily_body_battery", {"start_date": date(2026, 1, 1), "end_date": date(2026, 1, 2)}),
        ("get_daily_vo2_max", {"start_date": date(2026, 1, 1), "end_date": date(2026, 1, 2)}),
        ("get_daily_summaries", {"start_date": date(2026, 1, 1), "end_date": date(2026, 1, 2)}),
    ]
    for name, kwargs in expected_calls:
        method = getattr(GarminPersonalApiClient, name, None)
        assert method is not None, f"the wrapper no longer has {name}"
        inspect.signature(method).bind(None, **kwargs)  # raises TypeError if an argument changed
    assert hasattr(GarminPersonalApiClient, "update_bearer_token")


# ---------------------------------------------------------------- connecting for real (with fakes)


class FakeToken:
    def __init__(self, access_token):
        self.access_token = access_token
        self.expires_at = 9e9


def install_fake_wrapper(monkeypatch, client, obtain_error=None):
    """Replace the wrapper's authenticator and client class. Returns a record of what happened."""
    record = {"obtain_calls": [], "cache_files": []}

    class FakeAuthenticator:
        def __init__(self, *, bearer_token_cache_file):
            record["cache_files"].append(bearer_token_cache_file)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def obtain_token(self, api_key, *, force_refresh=False):
            record["obtain_calls"].append((api_key, force_refresh))
            if obtain_error is not None and not force_refresh:
                raise obtain_error
            return FakeToken("forced-token" if force_refresh else "first-token")

    monkeypatch.setattr(personal_api, "PersonalApiAuthenticator", FakeAuthenticator)
    monkeypatch.setattr(personal_api, "GarminPersonalApiClient", lambda token: client)
    return record


def test_open_source_exchanges_the_key_and_creates_the_token_folder(monkeypatch, tmp_path):
    client = FakeWrapperClient(get_activity=[make_detail(1)])
    record = install_fake_wrapper(monkeypatch, client)
    token_file = tmp_path / "data" / "bearer-token.json"
    with open_source("made-up-key", token_file, throttle_s=0) as source:
        assert source.activity_detail(1)
    assert record["obtain_calls"] == [("made-up-key", False)]
    assert record["cache_files"] == [token_file]
    assert token_file.parent.is_dir()
    assert client.closed


def test_a_mid_run_401_forces_a_fresh_token_through_the_authenticator(monkeypatch, tmp_path):
    client = FakeWrapperClient(get_activity=[http_error(401), make_detail(1)])
    record = install_fake_wrapper(monkeypatch, client)
    with open_source("made-up-key", tmp_path / "token.json", throttle_s=0) as source:
        source.activity_detail(1)
    assert record["obtain_calls"] == [("made-up-key", False), ("made-up-key", True)]
    assert client.tokens == ["forced-token"]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_an_auth_error_that_does_not_show_the_key(monkeypatch, tmp_path, status):
    install_fake_wrapper(monkeypatch, FakeWrapperClient(), obtain_error=http_error(status))
    with pytest.raises(GarminAuthError, match="did not accept the API key") as caught:
        with open_source("made-up-key", tmp_path / "token.json"):
            pass
    assert "made-up-key" not in str(caught.value)


def test_a_server_error_during_the_key_exchange_is_a_plain_error(monkeypatch, tmp_path):
    install_fake_wrapper(monkeypatch, FakeWrapperClient(), obtain_error=http_error(503))
    with pytest.raises(GarminError, match="HTTP 503") as caught:
        with open_source("made-up-key", tmp_path / "token.json"):
            pass
    assert not isinstance(caught.value, GarminAuthError)


def test_being_unable_to_reach_garmin_is_a_plain_error(monkeypatch, tmp_path):
    install_fake_wrapper(monkeypatch, FakeWrapperClient(), obtain_error=requests.ConnectionError())
    with pytest.raises(GarminError, match="could not reach Garmin"):
        with open_source("made-up-key", tmp_path / "token.json"):
            pass


# ---------------------------------------------------------------- heart rate zones


def zones_entry(sport, **extra):
    return {"sport": sport, "maxHeartRateUsed": 190, **extra}


def test_the_running_zones_are_preferred_then_the_default_then_the_first():
    both = [zones_entry("DEFAULT", marker="default"), zones_entry("RUNNING", marker="running")]
    source, _ = make_source(FakeWrapperClient(get_heart_rate_zones=[both]))
    assert source.heart_rate_zones()["marker"] == "running"

    default_only = [
        zones_entry("CYCLING", marker="cycling"),
        zones_entry("DEFAULT", marker="default"),
    ]
    source, _ = make_source(FakeWrapperClient(get_heart_rate_zones=[default_only]))
    assert source.heart_rate_zones()["marker"] == "default"

    first = [zones_entry("CYCLING", marker="cycling"), zones_entry("SWIMMING", marker="swimming")]
    source, _ = make_source(FakeWrapperClient(get_heart_rate_zones=[first]))
    assert source.heart_rate_zones()["marker"] == "cycling"


def test_no_zones_means_none():
    for nothing in ([], None):
        source, _ = make_source(FakeWrapperClient(get_heart_rate_zones=[nothing]))
        assert source.heart_rate_zones() is None


def test_zones_in_an_unexpected_shape_are_a_data_error():
    source, _ = make_source(FakeWrapperClient(get_heart_rate_zones=[{"not": "a list"}]))
    with pytest.raises(GarminDataError, match="expected a list"):
        source.heart_rate_zones()


def test_the_wrapper_still_has_the_zones_method():
    assert hasattr(GarminPersonalApiClient, "get_heart_rate_zones")
    inspect.signature(GarminPersonalApiClient.get_heart_rate_zones).bind(None)
