"""How far back a sync looks, and the activities Garmin stops listing (plan M7, decision D16)."""

from datetime import UTC, date, datetime, timedelta

import pytest

from runlog.garmin import GarminHttpError
from runlog.sync import runner
from runlog.sync.runner import (
    MAX_SYNC_DAYS,
    MAX_WELLNESS_DAYS,
    SyncOutcome,
    describe,
    last_good_sync_at,
    last_good_sync_day,
    run_sync,
    sync_window,
    update_missing,
)
from sync_helpers import add_sync, source_with, summary

TODAY = date(2026, 11, 22)


def midday(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)


def missing_flags(conn):
    return {
        row["garmin_activity_id"]: row["missing_from_garmin_at"]
        for row in conn.execute("SELECT garmin_activity_id, missing_from_garmin_at FROM activities")
    }


# ---------------------------------------------------------------- the window


def test_with_no_earlier_sync_it_asks_for_fourteen_days_and_seven_of_wellness():
    window = sync_window(None, TODAY)
    assert (window.days, window.wellness_days, window.away_days, window.capped) == (14, 7, 0, False)


def test_after_a_sync_yesterday_it_starts_fourteen_days_before_that_sync():
    window = sync_window(TODAY - timedelta(days=1), TODAY)
    # Yesterday minus 14 days is 15 days back, so the window holds 16 days, today included.
    assert window.days == 16 and window.away_days == 1
    assert TODAY - timedelta(days=window.days - 1) == TODAY - timedelta(days=15)
    assert window.wellness_days == 7  # never less than a week


def test_after_a_sync_today_it_is_still_fourteen_days_before_it():
    window = sync_window(TODAY, TODAY)
    assert (window.days, window.away_days) == (15, 0)


def test_after_ten_days_with_the_computer_off_it_reaches_back_far_enough_to_catch_up():
    window = sync_window(TODAY - timedelta(days=10), TODAY)
    assert (window.days, window.away_days, window.capped) == (25, 10, False)  # 10 + 14, and today
    # Wellness starts the day before the last good sync: 11 days back, 12 days with today.
    assert window.wellness_days == 12


def test_a_gap_longer_than_ninety_days_is_cut_short_and_says_so():
    window = sync_window(TODAY - timedelta(days=200), TODAY)
    assert (window.days, window.capped, window.away_days) == (MAX_SYNC_DAYS, True, 200)
    assert window.wellness_days == MAX_WELLNESS_DAYS  # Garmin takes at most 30 days of sleep


def test_a_gap_that_just_fits_is_not_capped():
    window = sync_window(TODAY - timedelta(days=76), TODAY)  # 76 + 14 + 1 = 91 days: one too many
    assert window.capped and window.days == MAX_SYNC_DAYS
    window = sync_window(TODAY - timedelta(days=75), TODAY)  # 90 days exactly
    assert not window.capped and window.days == 90


def test_a_last_sync_dated_in_the_future_changes_nothing():
    """A clock set wrong must not shrink or stretch the window."""
    window = sync_window(TODAY + timedelta(days=3), TODAY)
    assert (window.days, window.wellness_days, window.away_days) == (14, 7, 0)


# ---------------------------------------------------------------- the last good sync


def test_the_last_good_sync_is_the_newest_ok_sync_or_backfill(conn, utc):
    assert last_good_sync_at(conn) is None and last_good_sync_day(conn) is None
    add_sync(conn, midday(date(2026, 11, 10)), "ok")
    add_sync(conn, midday(date(2026, 11, 15)), "failed", message="Garmin refused the key.")
    add_sync(conn, midday(date(2026, 11, 12)), "ok", kind="backfill")
    assert last_good_sync_at(conn) == midday(
        date(2026, 11, 12)
    )  # a backfill counts, a failure doesn't
    assert last_good_sync_day(conn) == date(2026, 11, 12)


def test_a_sync_that_is_still_running_is_not_a_good_one(conn, utc):
    conn.execute(
        "INSERT INTO sync_runs (kind, started_at, status) VALUES ('sync', '2026-11-21T12:00:00Z', 'running')"
    )
    conn.commit()
    assert last_good_sync_at(conn) is None


# ---------------------------------------------------------------- run_sync uses the window


def test_a_sync_after_a_week_away_asks_for_the_longer_window_and_says_it_caught_up(
    conn, keyed, garmin, utc
):
    add_sync(conn, midday(TODAY - timedelta(days=7)), "ok")
    source = source_with(summary(11))
    garmin(source)
    outcome = run_sync(keyed, today=TODAY)
    assert source.listed_window == (TODAY - timedelta(days=21), TODAY)  # 7 + 14 days back
    assert source.wellness_window == (TODAY - timedelta(days=8), TODAY)
    assert outcome.message == "1 new run, caught up after 7 days away, wellness up to date"
    assert (outcome.days, outcome.away_days) == (22, 7)


def test_a_daily_sync_does_not_mention_catching_up(conn, keyed, garmin, utc):
    add_sync(conn, midday(TODAY - timedelta(days=1)), "ok")
    garmin(source_with(summary(11)))
    outcome = run_sync(keyed, today=TODAY)
    assert "caught up" not in outcome.message


def test_after_a_failed_sync_the_window_does_not_move(conn, keyed, garmin, utc):
    add_sync(conn, midday(TODAY - timedelta(days=9)), "ok")
    add_sync(conn, midday(TODAY - timedelta(days=1)), "failed", message="Garmin refused the key.")
    source = source_with(summary(11))
    garmin(source)
    run_sync(keyed, today=TODAY)
    assert source.listed_window == (
        TODAY - timedelta(days=23),
        TODAY,
    )  # 9 + 14, from the last GOOD one


def test_a_backfill_counts_as_the_last_good_sync(conn, keyed, garmin, utc):
    add_sync(conn, midday(TODAY - timedelta(days=1)), "ok", kind="backfill")
    source = source_with(summary(11))
    garmin(source)
    run_sync(keyed, today=TODAY)
    assert source.listed_window == (TODAY - timedelta(days=15), TODAY)


def test_a_very_long_gap_is_cut_short_with_a_pointer_to_backfill(conn, keyed, garmin, utc):
    add_sync(conn, midday(TODAY - timedelta(days=200)), "ok")
    source = source_with(summary(11))
    garmin(source)
    outcome = run_sync(keyed, today=TODAY)
    assert source.listed_window == (TODAY - timedelta(days=89), TODAY)
    assert outcome.capped and "only the last 90 days were fetched" in outcome.message
    assert "runlog backfill" in outcome.message


def test_the_window_is_the_one_the_new_and_updated_counts_are_taken_over(conn, keyed, garmin, utc):
    """A run from 20 days ago is only counted as new when this sync's window reaches it."""
    add_sync(conn, midday(TODAY - timedelta(days=10)), "ok")
    garmin(source_with(summary(11, day=TODAY - timedelta(days=20))))
    assert run_sync(keyed, today=TODAY).new_runs == 1


# ---------------------------------------------------------------- activities Garmin stops listing


def test_an_activity_garmin_stops_listing_is_flagged_and_kept_with_its_notes(conn, keyed, garmin):
    source = source_with(summary(11, day=TODAY - timedelta(days=3)), summary(22, day=TODAY))
    garmin(source)
    run_sync(keyed, today=TODAY)
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (11, 1, 'mine')"
    )
    conn.commit()
    notes = [tuple(r) for r in conn.execute("SELECT * FROM enrichments")]
    laps = [tuple(r) for r in conn.execute("SELECT * FROM laps WHERE activity_id = 11")]

    source.activities = [summary(22, day=TODAY)]  # deleted in Garmin Connect
    outcome = run_sync(keyed, today=TODAY)

    flags = missing_flags(conn)
    assert flags[11] is not None and flags[22] is None
    assert outcome.missing == 1 and "1 no longer on Garmin (kept)" in outcome.message
    assert [tuple(r) for r in conn.execute("SELECT * FROM enrichments")] == notes  # untouched
    assert [tuple(r) for r in conn.execute("SELECT * FROM laps WHERE activity_id = 11")] == laps
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2  # nothing deleted


def test_a_flagged_activity_keeps_its_first_date_while_it_stays_missing(conn, keyed, garmin):
    source = source_with(summary(11, day=TODAY - timedelta(days=3)), summary(22, day=TODAY))
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = [summary(22, day=TODAY)]
    run_sync(keyed, today=TODAY)
    first = missing_flags(conn)[11]
    second = run_sync(keyed, today=TODAY)
    assert missing_flags(conn)[11] == first  # noticed once, not again
    assert second.missing == 0 and "no longer on Garmin" not in second.message


def test_an_activity_that_comes_back_loses_its_flag(conn, keyed, garmin):
    source = source_with(summary(11, day=TODAY - timedelta(days=3)), summary(22, day=TODAY))
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = [summary(22, day=TODAY)]
    run_sync(keyed, today=TODAY)
    assert missing_flags(conn)[11] is not None
    source.activities = [summary(11, day=TODAY - timedelta(days=3)), summary(22, day=TODAY)]
    outcome = run_sync(keyed, today=TODAY)
    assert missing_flags(conn)[11] is None
    assert outcome.restored == 1 and "1 back on Garmin" in outcome.message


def test_parsing_again_does_not_clear_the_flag(conn, keyed, garmin):
    from runlog.raw_store import RawStore
    from runlog.sync.parse import parse_all

    source = source_with(summary(11, day=TODAY - timedelta(days=3)), summary(22, day=TODAY))
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = [summary(22, day=TODAY)]
    run_sync(keyed, today=TODAY)
    flagged = missing_flags(conn)[11]
    parse_all(conn, RawStore(keyed.raw_dir))  # the raw files are still there: a full re-parse
    assert missing_flags(conn)[11] == flagged


def test_an_other_activity_that_vanishes_is_flagged_too(conn, keyed, garmin):
    source = source_with(
        summary(11, day=TODAY - timedelta(days=2), type_key="indoor_cycling"),
        summary(22, day=TODAY),
    )
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = [summary(22, day=TODAY)]
    run_sync(keyed, today=TODAY)
    assert missing_flags(conn)[11] is not None


def test_activities_outside_the_window_are_not_judged(conn, keyed, garmin):
    """Garmin was only asked about the window, so an older activity not listed isn't missing."""
    garmin(source_with(summary(22, day=TODAY)))
    run_sync(keyed, today=TODAY)
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
        " VALUES (99, '2026-01-05T07:00:00Z', '2026-01-05', 'running', 1)"
    )
    conn.commit()
    run_sync(keyed, today=TODAY)
    assert missing_flags(conn)[99] is None


def test_the_first_day_of_the_window_is_never_judged(conn):
    """What Garmin lists at the very edge of the window it was asked about isn't worth a doubt."""
    for number, day in enumerate((TODAY - timedelta(days=13), TODAY - timedelta(days=12)), 1):
        conn.execute(
            "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
            " VALUES (?, ?, ?, 'running', 1)",
            (number, f"{day}T07:00:00Z", day.isoformat()),
        )
    conn.commit()
    result = update_missing(conn, TODAY - timedelta(days=12), TODAY, seen_ids=[999])
    # Activity 1 is on the first day of a 14-day window (looked away from), activity 2 is not,
    # and with only two absent of two they are believed.
    assert (
        result.flagged == 1
        and missing_flags(conn)[1] is None
        and missing_flags(conn)[2] is not None
    )


def test_a_list_that_comes_back_empty_does_not_flag_the_fortnight(conn, keyed, garmin):
    """A Garmin hiccup that returns nothing must not mark every recent run as gone."""
    runs = [summary(n, day=TODAY - timedelta(days=n)) for n in range(1, 7)]
    source = source_with(*runs)
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = []  # the list came back empty
    outcome = run_sync(keyed, today=TODAY)
    assert set(missing_flags(conn).values()) == {None}
    assert outcome.suppressed == 6 and outcome.missing == 0
    assert "too many to believe" in outcome.message and outcome.ok


@pytest.mark.parametrize(
    ("held", "absent", "flagged"),
    [
        (5, 2, 2),  # two are always believed
        (5, 3, 0),  # three of five is more than half and more than two: not believed
        (8, 4, 4),  # exactly half is believed
        (8, 5, 0),
        (2, 2, 2),  # a small history: two missing are believed even if that is all of it
        (1, 1, 1),
    ],
)
def test_how_many_missing_at_once_are_believed(conn, held, absent, flagged):
    for number in range(1, held + 1):
        day = TODAY - timedelta(days=number)
        conn.execute(
            "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
            " VALUES (?, ?, ?, 'running', 1)",
            (number, f"{day}T07:00:00Z", day.isoformat()),
        )
    conn.commit()
    listed = range(absent + 1, held + 1)
    result = update_missing(conn, TODAY - timedelta(days=13), TODAY, seen_ids=listed)
    assert result.flagged == flagged
    assert sum(1 for value in missing_flags(conn).values() if value) == flagged
    assert result.suppressed == (absent if flagged == 0 else 0)


def test_a_failed_pull_flags_nothing(conn, keyed, garmin):
    source = source_with(summary(11, day=TODAY - timedelta(days=3)), summary(22, day=TODAY))
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.list_error = GarminHttpError("down", 503)
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.status == "failed"
    assert set(missing_flags(conn).values()) == {None}


def test_the_flag_is_set_to_the_time_it_was_noticed(conn):
    day = TODAY - timedelta(days=3)
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
        " VALUES (11, ?, ?, 'running', 1)",
        (f"{day}T07:00:00Z", day.isoformat()),
    )
    conn.commit()
    update_missing(
        conn, TODAY - timedelta(days=13), TODAY, [], now=datetime(2026, 11, 22, 9, 30, tzinfo=UTC)
    )
    assert missing_flags(conn)[11] == "2026-11-22T09:30:00Z"


def test_it_copes_with_a_long_list_of_listed_ids(conn):
    """SQLite allows a limited number of ? marks in one statement, so a long list is done in parts."""
    day = TODAY - timedelta(days=3)
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run,"
        " missing_from_garmin_at) VALUES (11, ?, ?, 'running', 1, '2026-11-01T00:00:00Z')",
        (f"{day}T07:00:00Z", day.isoformat()),
    )
    conn.commit()
    result = update_missing(
        conn, TODAY - timedelta(days=13), TODAY, seen_ids=[*range(1000, 3000), 11]
    )
    assert result.restored == 1 and missing_flags(conn)[11] is None


# ---------------------------------------------------------------- the words


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({"missing": 1}, "No new runs, 1 no longer on Garmin (kept), wellness up to date"),
        ({"missing": 3}, "No new runs, 3 no longer on Garmin (kept), wellness up to date"),
        ({"restored": 2}, "No new runs, 2 back on Garmin, wellness up to date"),
        ({"away_days": 2}, "No new runs, wellness up to date"),  # two days is not worth a mention
        ({"away_days": 3}, "No new runs, caught up after 3 days away, wellness up to date"),
        (
            {"suppressed": 5},
            "No new runs, Garmin lists 5 fewer activities than you have, which is too many to "
            "believe, so none was flagged, wellness up to date",
        ),
        (
            {"capped": True},
            "No new runs, wellness up to date. It has been longer than 90 days, so only the last "
            "90 days were fetched: run `runlog backfill` for the rest.",
        ),
    ],
)
def test_the_result_in_plain_words_with_the_new_parts(fields, text):
    assert describe(SyncOutcome("ok", "", **fields), []) == text


def test_a_cut_short_window_is_said_even_when_something_failed():
    outcome = SyncOutcome("failed", "", capped=True)
    text = describe(outcome, ["wellness data: down"])
    assert "could not be downloaded or read" in text and "runlog backfill" in text
    assert (
        "(wellness data: down). It has been longer than 90 days" in text
    )  # one full stop, no more


def test_the_runner_still_exposes_what_the_scheduler_needs():
    assert runner.from_stamp("2026-11-22T14:05:00Z") == datetime(2026, 11, 22, 14, 5, tzinfo=UTC)


def test_a_sync_never_judges_the_first_day_of_its_window(conn, keyed, garmin):
    """Through the sync itself: what Garmin lists at the very edge of the window isn't worth a doubt."""
    edge = TODAY - timedelta(days=13)  # the first day of a 14-day window
    source = source_with(
        summary(11, day=edge),
        summary(33, day=edge + timedelta(days=1)),
        summary(44, day=TODAY - timedelta(days=1)),
        summary(22, day=TODAY),
    )
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = [summary(44, day=TODAY - timedelta(days=1)), summary(22, day=TODAY)]
    run_sync(keyed, today=TODAY)
    flags = missing_flags(conn)
    assert flags[11] is None  # on the first day: left alone
    assert flags[33] is not None  # the next day: judged, and gone
    assert flags[44] is None and flags[22] is None
