from datetime import date

from runlog import dashboard
from seed import add_run

WEDNESDAY = date(2026, 11, 18)


def tiles(conn, today=WEDNESDAY):
    return dict(dashboard.build(conn, today).tiles)


def test_this_week_last_week_this_month_and_last_month(conn):
    add_run(conn, 1, "2026-11-16", distance=8000.0, duration=2700.0)  # this week (a Monday)
    add_run(conn, 2, "2026-11-10", distance=5000.0, duration=1500.0)  # last week
    add_run(conn, 3, "2026-10-20", distance=10000.0, duration=3300.0)  # last month
    found = tiles(conn)
    assert (found["This week"].runs, found["This week"].distance) == ("1", "8.0 km")
    assert (found["Last week"].runs, found["Last week"].distance) == ("1", "5.0 km")
    assert (found["This month"].runs, found["This month"].distance) == ("2", "13.0 km")
    assert (found["Last month"].runs, found["Last month"].distance) == ("1", "10.0 km")


def test_a_period_still_going_says_so_and_a_finished_one_does_not(conn):
    add_run(conn, 1, "2026-11-16")
    found = tiles(conn)
    assert (found["This week"].note, found["This month"].note) == ("so far", "so far")
    assert (found["Last week"].note, found["Last month"].note) == ("", "")


def test_a_week_that_ends_today_is_not_still_going(conn):
    add_run(conn, 1, "2026-11-16")
    sunday = tiles(conn, today=date(2026, 11, 22))
    assert sunday["This week"].note == ""
    assert sunday["This month"].note == "so far"  # the month has eight days to go


def test_time_pace_and_climb_are_shown_and_a_missing_climb_is_a_dash(conn):
    add_run(conn, 1, "2026-11-16", distance=8000.0, duration=2700.0, elev_gain_m=52.4)
    add_run(conn, 2, "2026-11-17", distance=4000.0, duration=1500.0)
    week = tiles(conn)["This week"]
    assert (week.time, week.pace, week.climb) == ("1:10:00", "5:50 /km", "52 m")
    assert tiles(conn)["Last week"].climb == "–"


def test_a_week_with_no_runs_shows_dashes_not_zero_pace(conn):
    add_run(conn, 1, "2026-11-02")
    last = tiles(conn)["Last week"]
    assert (last.runs, last.distance, last.time, last.pace, last.climb) == (
        "0",
        "0.0 km",
        "–",
        "–",
        "–",
    )


def test_other_activities_are_a_separate_figure_and_not_in_the_distance(conn):
    add_run(conn, 1, "2026-11-16", distance=8000.0, duration=2700.0)
    add_run(conn, 2, "2026-11-17", type_key="indoor_cycling", is_run=0, distance=30000.0,
            duration=1800.0)  # fmt: skip
    week = tiles(conn)["This week"]
    assert (week.runs, week.distance, week.other) == ("1", "8.0 km", "1 other · 30:00")
    assert tiles(conn)["Last week"].other == ""


def test_the_weeks_table_has_eight_weeks_newest_first(conn):
    add_run(conn, 1, "2026-11-16")
    rows = dashboard.build(conn, WEDNESDAY).weeks.rows
    assert len(rows) == 8
    assert [row.label for row in rows[:3]] == ["16–22 Nov", "9–15 Nov", "2–8 Nov"]
    assert rows[-1].label == "28 Sep – 4 Oct"  # a week over a month end names both months


def test_the_months_table_has_twelve_months_newest_first(conn):
    add_run(conn, 1, "2026-11-16")
    rows = dashboard.build(conn, WEDNESDAY).months.rows
    assert len(rows) == 12
    assert [row.label for row in rows[:2]] == ["November 2026", "October 2026"]
    assert rows[-1].label == "December 2025"


def test_the_months_table_crosses_a_year(conn):
    add_run(conn, 1, "2026-01-05", distance=6000.0)
    add_run(conn, 2, "2025-12-31", distance=7000.0)
    rows = {row.label: row for row in dashboard.build(conn, date(2026, 1, 20)).months.rows}
    assert rows["January 2026"].distance == "6.0 km" and rows["December 2025"].distance == "7.0 km"


def test_the_bars_are_scaled_to_the_longest_week(conn):
    add_run(conn, 1, "2026-11-16", distance=20000.0)
    add_run(conn, 2, "2026-11-10", distance=5000.0)
    table = dashboard.build(conn, WEDNESDAY).weeks
    assert table.longest_km == 20.0
    assert [row.kilometres for row in table.rows[:2]] == [20.0, 5.0]


def test_the_bar_scale_is_never_zero(conn):
    assert dashboard.build(conn, WEDNESDAY).weeks.longest_km == 1.0


def test_there_is_nothing_to_show_until_there_is_a_run(conn):
    assert dashboard.build(conn, WEDNESDAY).has_runs is False
    add_run(conn, 1, "2026-11-16", type_key="walking", is_run=0)  # a walk is not a run
    assert dashboard.build(conn, WEDNESDAY).has_runs is False
    add_run(conn, 2, "2026-11-16")
    assert dashboard.build(conn, WEDNESDAY).has_runs is True


def test_a_run_from_more_than_a_year_ago_is_not_in_the_tables(conn):
    add_run(conn, 1, "2025-10-01")
    assert dashboard.build(conn, WEDNESDAY).has_runs is False
