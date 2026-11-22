from datetime import date

import pytest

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


def test_the_weeks_table_has_twelve_weeks_newest_first(conn):
    add_run(conn, 1, "2026-11-16")
    rows = dashboard.build(conn, WEDNESDAY).weeks.rows
    assert len(rows) == 12
    assert [row.label for row in rows[:3]] == ["16–22 Nov", "9–15 Nov", "2–8 Nov"]
    assert rows[-1].label == "31 Aug – 6 Sep"  # a week over a month end names both months


def test_the_weeks_and_months_tables_always_have_the_same_number_of_rows_so_they_line_up(conn):
    for today in (WEDNESDAY, date(2026, 1, 1), date(2028, 2, 29)):
        built = dashboard.build(conn, today)  # even with no runs at all
        assert len(built.weeks.rows) == len(built.months.rows) == 12
        assert len(built.zone2_weeks.rows) == len(built.zone2_months.rows) == 12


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


# ---------------------------------------------------------------- zone 2 and climb: the other four tiles

ZONES = dict(zone1_s=130.0, zone2_s=860.0, zone3_s=1205.0, zone4_s=510.0, zone5_s=45.0)


def metrics(conn, today=WEDNESDAY):
    return {tile.title: tile for tile in dashboard.build(conn, today).metric_tiles}


def test_there_are_eight_tiles_in_all_and_the_second_four_are_zone_2_and_climb(conn):
    add_run(conn, 1, "2026-11-16")
    built = dashboard.build(conn, WEDNESDAY)
    assert [name for name, _ in built.tiles] == [
        "This week",
        "Last week",
        "This month",
        "Last month",
    ]
    assert [tile.title for tile in built.metric_tiles] == [
        "Zone 2, this month",
        "Zone 2, last month",
        "Climb, this month",
        "Climb, last month",
    ]
    assert len(built.tiles) + len(built.metric_tiles) == 8


def test_zone_2_time_is_shown_as_a_time_for_this_month_and_last_month(conn):
    add_run(conn, 1, "2026-11-12", duration=2830.0, **ZONES)  # 14:20 in zone 2
    add_run(conn, 2, "2026-10-20", duration=4000.0, **{**ZONES, "zone2_s": 3725.0})  # 1:02:05
    found = metrics(conn)
    this, last = found["Zone 2, this month"], found["Zone 2, last month"]
    assert (this.value, this.detail) == ("14:20", "30% of run time")  # 860 of 2830
    assert (last.value, last.detail) == ("1:02:05", "93% of run time")  # 3725 of 4000


def test_zone_2_is_added_up_over_every_run_of_the_month(conn):
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-09", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    add_run(conn, 3, "2026-11-16", duration=2000.0, **{**ZONES, "zone2_s": 140.0})
    assert metrics(conn)["Zone 2, this month"].value == "33:20"  # 860 + 1000 + 140 = 2000 s


def test_runs_without_zone_times_are_left_out_and_the_tile_says_how_many(conn):
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-09")  # no zone times: not counted as no zone 2, just not counted
    tile = metrics(conn)["Zone 2, this month"]
    assert tile.value == "14:20"
    assert tile.detail == "30% of run time · 1 of 2 runs"  # the share is of the run that has zones


def test_a_month_with_no_zone_times_or_no_runs_shows_a_dash_and_says_why(conn):
    add_run(conn, 1, "2026-11-09")  # a run, but no zone times
    found = metrics(conn)
    assert (found["Zone 2, this month"].value, found["Zone 2, this month"].detail) == (
        "–",
        "no zone times",
    )
    assert (found["Zone 2, last month"].value, found["Zone 2, last month"].detail) == (
        "–",
        "no runs",
    )


def test_a_run_that_never_entered_zone_2_is_a_real_zero_not_a_dash(conn):
    add_run(conn, 1, "2026-11-09", duration=1000.0, zone1_s=900.0, zone2_s=0.0, zone3_s=0.0,
            zone4_s=0.0, zone5_s=0.0)  # fmt: skip
    tile = metrics(conn)["Zone 2, this month"]
    assert (tile.value, tile.detail) == ("0:00", "0% of run time")


def test_climb_is_shown_in_metres_for_this_month_and_last_month(conn):
    add_run(conn, 1, "2026-11-02", distance=8000.0, elev_gain_m=52.4)
    add_run(conn, 2, "2026-11-09", distance=4000.0, elev_gain_m=30.0)
    add_run(conn, 3, "2026-10-20", distance=21000.0, elev_gain_m=401.6)
    found = metrics(conn)
    assert (found["Climb, this month"].value, found["Climb, this month"].detail) == (
        "82 m",
        "over 12.0 km",
    )
    assert (found["Climb, last month"].value, found["Climb, last month"].detail) == (
        "402 m",
        "over 21.0 km",
    )


def test_a_month_with_no_climb_or_no_runs_shows_a_dash(conn):
    add_run(conn, 1, "2026-11-09")  # no elevation recorded
    found = metrics(conn)
    assert (found["Climb, this month"].value, found["Climb, this month"].detail) == (
        "–",
        "no climb recorded",
    )
    assert (found["Climb, last month"].value, found["Climb, last month"].detail) == (
        "–",
        "no runs",
    )


def test_the_month_still_going_says_so_on_its_tiles(conn):
    add_run(conn, 1, "2026-11-09", **ZONES)
    found = metrics(conn)
    assert found["Zone 2, this month"].note == found["Climb, this month"].note == "so far"
    assert found["Zone 2, last month"].note == found["Climb, last month"].note == ""


def test_other_activities_are_in_neither_zone_2_nor_climb(conn):
    add_run(conn, 1, "2026-11-09", type_key="indoor_cycling", is_run=0, elev_gain_m=900.0,
            **ZONES)  # fmt: skip
    add_run(conn, 2, "2026-11-10", duration=2830.0, elev_gain_m=10.0, **ZONES)
    found = metrics(conn)
    assert found["Zone 2, this month"].value == "14:20"  # the run's, not doubled by the cycling
    assert found["Climb, this month"].value == "10 m"


# ---------------------------------------------------------------- the zone 2 weeks and months tables


def zone2_weeks(conn, today=WEDNESDAY):
    return dashboard.build(conn, today).zone2_weeks


def zone2_months(conn, today=WEDNESDAY):
    return dashboard.build(conn, today).zone2_months


def test_the_zone_2_tables_cover_the_last_twelve_weeks_and_the_last_twelve_months(conn):
    add_run(conn, 1, "2026-11-16")
    weeks, months = zone2_weeks(conn), zone2_months(conn)
    assert (weeks.title, weeks.first_column) == ("Zone 2, last 12 weeks", "Week")
    assert (months.title, months.first_column) == ("Zone 2, last 12 months", "Month")
    assert [row.label for row in weeks.rows[:3]] == ["16–22 Nov", "9–15 Nov", "2–8 Nov"]
    assert weeks.rows[-1].label == "31 Aug – 6 Sep"  # newest first, twelve in all
    assert [row.label for row in months.rows[:2]] == ["November 2026", "October 2026"]
    assert months.rows[-1].label == "December 2025"


def test_a_week_shows_time_in_zone_2_total_time_and_the_share(conn):
    add_run(conn, 1, "2026-11-16", duration=2830.0, **ZONES)  # 14:20 of 47:10 in zone 2
    add_run(conn, 2, "2026-11-17", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    week = zone2_weeks(conn).rows[0]
    assert (week.zone2, week.total) == ("31:00", "1:37:10")  # 860 + 1000 s, and 2830 + 3000 s
    assert week.share == "32%"  # 1860 of 5830 s
    assert week.percent == pytest.approx(1860 / 5830 * 100)
    assert week.coverage == ""  # every run has zone times, so nothing to say


def test_the_month_row_adds_up_the_months_runs(conn):
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-09", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    add_run(conn, 3, "2026-10-20", duration=4000.0, **{**ZONES, "zone2_s": 3725.0})
    this, last = zone2_months(conn).rows[:2]
    assert (this.zone2, this.total, this.share) == ("31:00", "1:37:10", "32%")
    assert (last.zone2, last.total, last.share) == ("1:02:05", "1:06:40", "93%")


def test_the_share_is_of_the_runs_that_have_zone_times_and_the_row_says_how_many(conn):
    add_run(conn, 1, "2026-11-16", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-17", duration=3000.0)  # no zone times
    week = zone2_weeks(conn).rows[0]
    assert week.total == "1:37:10"  # all the running, as in the other tables
    assert week.zone2 == "14:20"
    assert week.share == "30%"  # 860 of 2830 s: the run without zones isn't counted against it
    assert week.coverage == "1 of 2 runs"


def test_a_week_with_runs_but_no_zone_times_says_so_and_a_week_with_no_runs_is_blank(conn):
    add_run(conn, 1, "2026-11-17", duration=3000.0)  # no zone times
    rows = zone2_weeks(conn).rows
    quiet = rows[0]
    assert (quiet.zone2, quiet.total, quiet.share, quiet.percent, quiet.coverage) == (
        "–",
        "50:00",
        "–",
        0.0,
        "no zone times",
    )
    empty = rows[1]  # last week: no runs
    assert (empty.zone2, empty.total, empty.share, empty.percent, empty.coverage) == (
        "–",
        "–",
        "–",
        0.0,
        "",
    )


def test_a_week_with_only_zero_zone_2_time_shows_a_real_zero_not_a_dash(conn):
    add_run(conn, 1, "2026-11-17", duration=1000.0, zone1_s=900.0, zone2_s=0.0, zone3_s=0.0,
            zone4_s=0.0, zone5_s=0.0)  # fmt: skip
    week = zone2_weeks(conn).rows[0]
    assert (week.zone2, week.share, week.percent) == ("0:00", "0%", 0.0)


def test_the_period_still_going_says_so(conn):
    add_run(conn, 1, "2026-11-17", **ZONES)
    assert zone2_weeks(conn).rows[0].note == "so far" and zone2_weeks(conn).rows[1].note == ""
    assert zone2_months(conn).rows[0].note == "so far" and zone2_months(conn).rows[1].note == ""


def test_cross_training_is_in_neither_the_zone_2_time_nor_the_total(conn):
    add_run(conn, 1, "2026-11-17", type_key="indoor_cycling", is_run=0, duration=3600.0, **ZONES)
    add_run(conn, 2, "2026-11-17", duration=2830.0, **ZONES)
    week = zone2_weeks(conn).rows[0]
    assert (week.zone2, week.total) == ("14:20", "47:10")


def test_every_zone_2_row_agrees_with_the_other_tables_and_the_tiles(conn):
    add_run(conn, 1, "2026-11-17", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-10-20", duration=4000.0, **{**ZONES, "zone2_s": 3725.0})
    built = dashboard.build(conn, WEDNESDAY)
    for plain, zone2 in zip(built.weeks.rows, built.zone2_weeks.rows, strict=True):
        assert (plain.label, plain.time) == (
            zone2.label,
            zone2.total if zone2.total != "–" else "–",
        )
    for plain, zone2 in zip(built.months.rows, built.zone2_months.rows, strict=True):
        assert (plain.label, plain.time) == (zone2.label, zone2.total)
    tiles = {tile.title: tile for tile in built.metric_tiles}
    assert tiles["Zone 2, this month"].value == built.zone2_months.rows[0].zone2
    assert tiles["Zone 2, last month"].value == built.zone2_months.rows[1].zone2
