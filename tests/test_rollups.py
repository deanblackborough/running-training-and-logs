from datetime import date

import pytest

from runlog import rollups
from seed import add_run


def run(conn, activity_id, day, **extra):
    add_run(conn, activity_id, day, **extra)


def week_of(conn, start, end):
    """The totals for every week from start to end, as a list."""
    return rollups.weeks(rollups.load_activities(conn, start, end), start, end)


# ---------------------------------------------------------------- the calendar


def test_weeks_start_on_monday_and_end_on_sunday():
    assert rollups.week_bounds(date(2026, 11, 22)) == (date(2026, 11, 16), date(2026, 11, 22))
    assert rollups.week_bounds(date(2026, 11, 16)) == (date(2026, 11, 16), date(2026, 11, 22))
    assert rollups.monday_of(date(2026, 11, 18)) == date(2026, 11, 16)


@pytest.mark.parametrize(
    ("day", "first", "last"),
    [
        (date(2026, 11, 22), date(2026, 11, 1), date(2026, 11, 30)),
        (date(2026, 12, 31), date(2026, 12, 1), date(2026, 12, 31)),
        (date(2028, 2, 10), date(2028, 2, 1), date(2028, 2, 29)),  # a leap year
        (date(2027, 2, 10), date(2027, 2, 1), date(2027, 2, 28)),
    ],
)
def test_months_are_calendar_months(day, first, last):
    assert rollups.month_bounds(day) == (first, last)


# ---------------------------------------------------------------- which weeks, which activities


def test_every_week_in_the_range_is_listed_oldest_first_empty_ones_too(conn):
    run(conn, 1, "2026-11-02")
    run(conn, 2, "2026-11-20")  # nothing in the week of 9 November
    result = week_of(conn, date(2026, 11, 2), date(2026, 11, 22))
    assert [(w.first_day, w.last_day, w.runs) for w in result] == [
        (date(2026, 11, 2), date(2026, 11, 8), 1),
        (date(2026, 11, 9), date(2026, 11, 15), 0),
        (date(2026, 11, 16), date(2026, 11, 22), 1),
    ]


def test_sunday_belongs_to_the_week_it_ends_and_monday_to_the_next(conn):
    run(conn, 1, "2026-11-15")  # a Sunday
    run(conn, 2, "2026-11-16")  # the Monday after
    first, second = week_of(conn, date(2026, 11, 9), date(2026, 11, 22))
    assert (first.runs, second.runs) == (1, 1)


def test_a_range_that_starts_midweek_marks_the_first_week_as_cut(conn):
    result = week_of(conn, date(2026, 11, 12), date(2026, 11, 22))  # Thursday to Sunday
    first, last = result
    assert first.cut_start and not first.cut_end
    assert (first.counted_from, first.counted_to) == (date(2026, 11, 12), date(2026, 11, 15))
    assert not last.cut_start and not last.cut_end  # ends on a Sunday: a whole week


def test_a_week_still_in_progress_is_marked_as_cut_at_the_end(conn):
    (this_week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 19))  # Monday to Thursday
    assert this_week.cut_end and not this_week.cut_start
    assert this_week.counted_to == date(2026, 11, 19)


def test_only_the_days_in_the_range_are_counted(conn):
    run(conn, 1, "2026-11-10")  # before the range, in the same week
    run(conn, 2, "2026-11-12")
    run(conn, 3, "2026-11-14")  # after the range, in the same week
    (week,) = week_of(conn, date(2026, 11, 11), date(2026, 11, 13))
    assert week.runs == 1


def test_one_day_is_a_range(conn):
    run(conn, 1, "2026-11-12")
    (week,) = week_of(conn, date(2026, 11, 12), date(2026, 11, 12))
    assert (week.runs, week.cut_start, week.cut_end) == (1, True, True)


def test_months_count_by_calendar_month_and_can_cross_a_year(conn):
    run(conn, 1, "2026-12-31")
    run(conn, 2, "2027-01-01")
    run(conn, 3, "2027-01-20")
    start, end = date(2026, 12, 15), date(2027, 1, 31)
    result = rollups.months(rollups.load_activities(conn, start, end), start, end)
    assert [(m.first_day, m.runs, m.cut_start, m.cut_end) for m in result] == [
        (date(2026, 12, 1), 1, True, False),
        (date(2027, 1, 1), 2, False, False),
    ]


def test_a_week_over_a_month_end_is_counted_whole_by_the_week_and_split_by_the_months(conn):
    run(conn, 1, "2026-10-30")
    run(conn, 2, "2026-11-02")
    start, end = date(2026, 10, 26), date(2026, 11, 8)  # Monday to Sunday, two weeks
    rows = rollups.load_activities(conn, start, end)
    assert [w.runs for w in rollups.weeks(rows, start, end)] == [1, 1]
    assert [m.runs for m in rollups.months(rows, start, end)] == [1, 1]


def test_one_total_for_the_whole_range(conn):
    run(conn, 1, "2026-11-02", distance=5000.0, duration=1500.0)
    run(conn, 2, "2026-11-20", distance=10000.0, duration=3000.0)
    start, end = date(2026, 11, 2), date(2026, 11, 22)
    whole = rollups.totals(rollups.load_activities(conn, start, end), start, end)
    assert (whole.runs, whole.distance_m, whole.duration_s) == (2, 15000.0, 4500.0)


def test_loading_is_inclusive_of_both_ends_and_oldest_first(conn):
    run(conn, 1, "2026-11-12", hour=9)
    run(conn, 2, "2026-11-12", hour=6)
    run(conn, 3, "2026-11-11")
    run(conn, 4, "2026-11-14")
    rows = rollups.load_activities(conn, date(2026, 11, 12), date(2026, 11, 13))
    assert [row["garmin_activity_id"] for row in rows] == [2, 1]


# ---------------------------------------------------------------- adding things up


def test_runs_and_other_activities_are_added_up_separately(conn):
    run(conn, 1, "2026-11-17", distance=8000.0, duration=2700.0, elev_gain_m=50.0)
    run(conn, 2, "2026-11-19", distance=5000.0, duration=1500.0, elev_gain_m=30.0)
    run(conn, 3, "2026-11-18", type_key="indoor_cycling", is_run=0, distance=0.0, duration=1800.0)
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert (week.runs, week.distance_m, week.duration_s, week.climb_m) == (2, 13000.0, 4200.0, 80.0)
    assert (week.other_activities, week.other_duration_s) == (1, 1800.0)


def test_a_missing_climb_or_distance_is_skipped_not_counted_as_zero_or_a_crash(conn):
    run(conn, 1, "2026-11-17", distance=None, duration=None)
    run(conn, 2, "2026-11-18", elev_gain_m=40.0)
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert (week.runs, week.distance_m, week.climb_m) == (2, 8000.0, 40.0)


def test_an_empty_week_is_all_zeros_with_no_average_heart_rate(conn):
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert (week.runs, week.distance_m, week.duration_s, week.climb_m) == (0, 0, 0, 0)
    assert week.avg_hr is None and not week.has_split and not week.has_zones
    assert week.zone_s == (0, 0, 0, 0, 0)


def test_the_average_heart_rate_counts_each_run_for_as_long_as_it_lasted(conn):
    run(conn, 1, "2026-11-17", duration=1000.0, avg_hr=160)
    run(conn, 2, "2026-11-18", duration=3000.0, avg_hr=140)
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert week.avg_hr == 145  # not the plain average of 150


def test_a_run_without_a_heart_rate_does_not_drag_the_average_down(conn):
    run(conn, 1, "2026-11-17", duration=1000.0, avg_hr=150)
    run(conn, 2, "2026-11-18", duration=3000.0, avg_hr=None)
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert week.avg_hr == 150


def test_other_activities_do_not_count_towards_the_runs_heart_rate(conn):
    run(conn, 1, "2026-11-17", duration=1000.0, avg_hr=150)
    run(conn, 2, "2026-11-18", type_key="indoor_cycling", is_run=0, duration=9000.0, avg_hr=90)
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert week.avg_hr == 150


def test_the_run_walk_split_is_added_up_only_over_runs_that_have_it(conn):
    run(conn, 1, "2026-11-17", duration=2700.0, run_s=2400.0, walk_s=290.0, stand_s=10.0,
        run_distance_m=7000.0, walk_distance_m=400.0)  # fmt: skip
    run(conn, 2, "2026-11-18", duration=1500.0, run_s=1500.0, walk_s=0.0, stand_s=0.0,
        run_distance_m=4000.0, walk_distance_m=0.0)  # fmt: skip
    run(conn, 3, "2026-11-19", duration=3000.0)  # no split recorded: not counted as 0 walking
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert (week.runs, week.split_runs) == (3, 2)
    assert (week.run_s, week.walk_s, week.stand_s) == (3900.0, 290.0, 10.0)
    assert (week.run_distance_m, week.walk_distance_m) == (11000.0, 400.0)
    assert week.has_split


def test_time_in_zones_is_added_up_only_over_runs_that_have_it(conn):
    run(conn, 1, "2026-11-17", zone1_s=10.0, zone2_s=20.0, zone3_s=30.0, zone4_s=40.0, zone5_s=50.0)
    run(conn, 2, "2026-11-18", zone1_s=1.0, zone2_s=2.0, zone3_s=3.0, zone4_s=4.0, zone5_s=0.0)
    run(conn, 3, "2026-11-19")  # no zones recorded
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert (week.runs, week.zone_runs) == (3, 2)
    assert week.zone_s == (11.0, 22.0, 33.0, 44.0, 50.0)
    assert week.has_zones
    # The time of the runs that have zones: run 1 is 2700 s, run 2 is 2700 s, run 3 is left out.
    assert week.zone_run_s == 5400.0


def test_totals_can_be_worked_out_from_plain_dicts_without_a_database():
    rows = [
        {
            "garmin_activity_id": 1, "local_date": "2026-11-17", "is_run": 1,
            "distance_m": 1000.0, "duration_s": 300.0, "elev_gain_m": None, "avg_hr": None,
            "zone1_s": None, "zone2_s": None, "zone3_s": None, "zone4_s": None, "zone5_s": None,
            "run_s": None, "walk_s": None, "stand_s": None,
            "run_distance_m": None, "walk_distance_m": None,
        }
    ]  # fmt: skip
    (week,) = rollups.weeks(rows, date(2026, 11, 16), date(2026, 11, 22))
    assert (week.runs, week.distance_m, week.climb_m, week.avg_hr) == (1, 1000.0, 0, None)
