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
    # Run 3 is left out. Run 1 is 2700 s long and 150 s are in zones, so 2550 s are the rest of the
    # run; run 2 has 10 s in zones and 2690 s of rest. With no exact figure from the watch's file,
    # the rest counts as below zone 1.
    assert week.zone_below_s == 2550.0 + 2690.0
    assert week.zone_no_reading_s == 0.0
    assert week.zone_measured_s == 5400.0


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


# ---------------------------------------------------------------- years, and the exact time below zone 1 (M6b)


def test_years_are_calendar_years_and_empty_ones_are_listed():
    rows = []
    found = rollups.years(rows, date(2024, 6, 15), date(2026, 11, 22))
    assert [(y.first_day, y.last_day) for y in found] == [
        (date(2024, 1, 1), date(2024, 12, 31)),
        (date(2025, 1, 1), date(2025, 12, 31)),
        (date(2026, 1, 1), date(2026, 12, 31)),
    ]
    assert all(y.runs == 0 for y in found)  # a year with nothing in it is still a row
    assert rollups.year_bounds(date(2028, 2, 29)) == (date(2028, 1, 1), date(2028, 12, 31))


def test_a_year_is_added_up_from_the_dates_of_its_runs(conn):
    run(conn, 1, "2025-12-31", distance=10000.0, duration=3000.0, elev_gain_m=50.0)
    run(conn, 2, "2026-01-01", distance=5000.0, duration=1500.0, elev_gain_m=20.0)
    run(conn, 3, "2026-11-20", distance=8000.0, duration=2400.0, elev_gain_m=30.0)
    run(conn, 4, "2026-06-01", type_key="indoor_cycling", is_run=0, distance=40000.0)
    rows = rollups.load_activities(conn, date(2025, 1, 1), date(2026, 11, 22))
    last, this = rollups.years(rows, date(2025, 1, 1), date(2026, 11, 22))
    assert (last.runs, last.distance_m, last.climb_m) == (1, 10000.0, 50.0)
    assert (this.runs, this.distance_m, this.climb_m) == (2, 13000.0, 50.0)
    assert this.other_activities == 1  # the cycling is kept apart, never in the distance
    # The year still going counts only the days up to today, and says so.
    assert (this.cut_end, last.cut_end) == (True, False)
    assert this.counted_to == date(2026, 11, 22)


def test_a_year_agrees_with_the_months_and_the_weeks_that_make_it_up(conn):
    for number, day in enumerate(("2026-01-05", "2026-03-31", "2026-04-01", "2026-11-20"), 1):
        run(conn, number, day, distance=1000.0 * number, duration=300.0 * number)
    rows = rollups.load_activities(conn, date(2026, 1, 1), date(2026, 12, 31))
    (year,) = rollups.years(rows, date(2026, 1, 1), date(2026, 12, 31))
    months = rollups.months(rows, date(2026, 1, 1), date(2026, 12, 31))
    assert year.distance_m == sum(m.distance_m for m in months) == 10000.0
    assert year.runs == sum(m.runs for m in months) == 4


def test_totals_over_a_range_equal_the_period_row_it_was_opened_from(conn):
    """A list of runs behind a month adds up to the month's own row (the very same rollup)."""
    run(conn, 1, "2026-10-31", distance=10000.0, duration=3000.0)
    run(conn, 2, "2026-11-01", distance=5000.0, duration=1500.0)
    run(conn, 3, "2026-11-30", distance=8000.0, duration=2400.0)
    rows = rollups.load_activities(conn, date(2026, 10, 1), date(2026, 12, 31))
    (october, november, _december) = rollups.months(rows, date(2026, 10, 1), date(2026, 12, 31))
    inside = rollups.load_activities(conn, date(2026, 11, 1), date(2026, 11, 30))
    assert rollups.totals(inside, date(2026, 11, 1), date(2026, 11, 30)) == november
    assert november.runs == 2 and october.runs == 1


def test_the_exact_time_below_zone_1_is_added_up_and_a_dropout_is_in_no_share(conn):
    zones = dict(zone1_s=100.0, zone2_s=200.0, zone3_s=300.0, zone4_s=100.0, zone5_s=0.0)
    run(
        conn, 1, "2026-11-17", duration=1000.0, below_zone1_s=50.0, **zones
    )  # 250 s with no reading
    run(conn, 2, "2026-11-18", duration=800.0, **zones)  # no exact figure: 100 s below zone 1
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert week.zone_runs == 2
    assert week.zone_below_s == 50.0 + 100.0
    assert week.zone_no_reading_s == 250.0  # only a run with the exact figure can have a dropout
    assert week.zone_measured_s == 150.0 + 2 * 700.0
    assert week.easy_s == 150.0 + 2 * 300.0  # below zone 1, zone 1 and zone 2 of both runs
    assert week.zone_percent(week.easy_s) == pytest.approx(750 / 1550 * 100)
    # Easy, zone 3 and zones 4 and up add up to the whole.
    parts = week.easy_s + week.zone_s[2] + week.zone_s[3] + week.zone_s[4]
    assert parts == week.zone_measured_s


def test_a_period_with_no_zone_times_has_no_percentages(conn):
    run(conn, 1, "2026-11-17")
    (week,) = week_of(conn, date(2026, 11, 16), date(2026, 11, 22))
    assert week.zone_percent(100.0) is None and week.zone_measured_s == 0.0
