from datetime import date

import pytest

from runlog.formatting import (
    format_date,
    format_duration,
    format_km,
    format_long_date,
    format_number,
    format_pace,
    format_short_date,
    format_type,
    format_when,
)


@pytest.mark.parametrize(
    ("metres", "expected"),
    [(8123.4, "8.12 km"), (1000, "1.00 km"), (9, "0.01 km"), (0, "–"), (None, "–"), (-5, "–")],
)
def test_distance(metres, expected):
    assert format_km(metres) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (2700.6, "45:01"),
        (2700.4, "45:00"),
        (7394, "2:03:14"),
        (59, "0:59"),
        (3600, "1:00:00"),
        (0, "0:00"),
        (None, "–"),
    ],
)
def test_duration(seconds, expected):
    assert format_duration(seconds) == expected


@pytest.mark.parametrize(
    ("metres", "seconds", "expected"),
    [
        (1000, 371, "6:11 /km"),
        (8000, 2700, "5:38 /km"),
        (5000, 1500, "5:00 /km"),
        (9, 4, "–"),  # a 9 m leftover lap has no meaningful pace
        (99, 30, "–"),
        (100, 30, "5:00 /km"),
        (None, 100, "–"),
        (1000, None, "–"),
        (1000, 0, "–"),
    ],
)
def test_pace(metres, seconds, expected):
    assert format_pace(metres, seconds) == expected


def test_date():
    assert format_date("2026-11-21") == "Sat 21 Nov 2026"
    assert format_date("2026-01-05") == "Mon 5 Jan 2026"


def test_type():
    assert format_type("trail_running") == "Trail running"
    assert format_type("running") == "Running"


def test_number():
    assert format_number(None) == "–"
    assert format_number(151.4) == "151"
    assert format_number(3.14159, 1) == "3.1"


# ---------------------------------------------------------------- when something happened


def test_a_utc_stamp_is_shown_in_the_given_time_zone():
    from zoneinfo import ZoneInfo

    assert format_when("2026-11-22T14:05:00Z", ZoneInfo("UTC")) == "Sun 22 Nov, 14:05"
    assert (
        format_when("2026-07-04T23:30:00Z", ZoneInfo("Europe/London")) == "Sun 5 Jul, 00:30"
    )  # BST
    assert format_when("2026-01-09T08:00:00Z", ZoneInfo("America/New_York")) == "Fri 9 Jan, 03:00"


def test_with_no_zone_given_it_uses_this_computers_time():
    from datetime import UTC, datetime

    moment = datetime(2026, 11, 22, 14, 5, tzinfo=UTC).astimezone()
    assert (
        format_when("2026-11-22T14:05:00Z")
        == f"{moment:%a} {moment.day} {moment:%b}, {moment:%H:%M}"
    )


def test_a_short_date_has_the_weekday_the_day_and_the_month():
    assert format_short_date("2026-11-28") == "Sat 28 Nov"
    assert format_short_date("2026-12-01") == "Tue 1 Dec"


def test_a_long_date_is_written_out_and_the_year_follows_unless_it_is_this_one():
    today = date(2026, 12, 2)
    assert format_long_date("2026-12-01", today) == "Tuesday 1 December"
    assert format_long_date("2025-12-01", today) == "Monday 1 December 2025"
    assert format_long_date("2026-12-01") == "Tuesday 1 December 2026"  # with no "today": always
