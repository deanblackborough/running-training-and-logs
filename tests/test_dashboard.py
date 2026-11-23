from datetime import date

import pytest

from runlog import dashboard
from seed import add_run

WEDNESDAY = date(2026, 11, 18)


def tiles(conn, today=WEDNESDAY):
    return dict(dashboard.build(conn, today).tiles)


def anchor(conn):
    """An old activity, so that every week and month shown counts as having data.

    Before the first activity we hold, a period is "no data". This one is from before the oldest
    month shown, and is not a run, so it is in none of the totals.
    """
    add_run(conn, 9000, "2025-11-30", type_key="walking", is_run=0)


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
    anchor(conn)
    add_run(conn, 1, "2026-11-16")
    found = tiles(conn)
    assert (found["This week"].note, found["This month"].note) == ("so far", "so far")
    assert (found["Last week"].note, found["Last month"].note) == ("", "")


def test_a_week_that_ends_today_is_not_still_going(conn):
    anchor(conn)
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
    add_run(conn, 1, "2026-11-02")  # the first activity, so last week (9 to 15 Nov) is a real gap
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
        assert len(built.easy_weeks.rows) == len(built.easy_months.rows) == 12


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


def test_a_run_from_more_than_a_year_ago_is_in_the_years_table_and_nowhere_else(conn):
    add_run(conn, 1, "2024-10-01")
    built = dashboard.build(conn, WEDNESDAY)
    assert all(row.runs in ("0", "–") for row in [*built.weeks.rows, *built.months.rows])
    assert [(row.label, row.runs) for row in built.easy_years.rows] == [
        ("2026", "0"),
        ("2025", "0"),
        ("2024", "1"),
    ]
    assert built.has_runs is True  # the years table has something to show


# ---------------------------------------------------------------- easy and climb: the other four tiles

ZONES = dict(zone1_s=130.0, zone2_s=860.0, zone3_s=1205.0, zone4_s=510.0, zone5_s=45.0)


def metrics(conn, today=WEDNESDAY):
    return {tile.title: tile for tile in dashboard.build(conn, today).metric_tiles}


def test_there_are_ten_tiles_in_all_six_of_distance_and_four_of_easy_and_climb(conn):
    add_run(conn, 1, "2026-11-16")
    built = dashboard.build(conn, WEDNESDAY)
    assert [name for name, _ in built.tiles] == [
        "This week",
        "Last week",
        "This month",
        "Last month",
        "This year",
        "Last year",
    ]
    assert [tile.title for tile in built.metric_tiles] == [
        "Easy, this month",
        "Easy, last month",
        "Climb, this month",
        "Climb, last month",
    ]
    assert len(built.tiles) + len(built.metric_tiles) == 10


def test_time_easy_is_shown_as_a_time_for_this_month_and_last_month(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-12", duration=2830.0, **ZONES)
    mostly_easy = dict(zone1_s=100.0, zone2_s=3725.0, zone3_s=100.0, zone4_s=50.0, zone5_s=0.0)
    add_run(conn, 2, "2026-10-20", duration=4000.0, **mostly_easy)
    found = metrics(conn)
    this, last = found["Easy, this month"], found["Easy, last month"]
    # 80 s below zone 1, 130 s in zone 1 and 860 s in zone 2 is 17:50, 38% of the 2830 s.
    assert (this.value, this.detail) == ("17:50", "38% of run time")
    # 25 + 100 + 3725 = 3850 s, 1:04:10, 96% of the 4000 s.
    assert (last.value, last.detail) == ("1:04:10", "96% of run time")


def test_time_easy_is_added_up_over_every_run_of_the_month(conn):
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)  # 80 + 130 + 860 = 1070 s easy
    add_run(
        conn, 2, "2026-11-09", duration=3000.0, **{**ZONES, "zone2_s": 1000.0}
    )  # 110 + 130 + 1000
    add_run(conn, 3, "2026-11-16", duration=2000.0, **{**ZONES, "zone2_s": 140.0})  # 0 + 130 + 140
    assert metrics(conn)["Easy, this month"].value == "43:00"  # 1070 + 1240 + 270 = 2580 s


def test_runs_without_zone_times_are_left_out_and_the_tile_says_how_many(conn):
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)
    add_run(
        conn, 2, "2026-11-09"
    )  # no zone times: not counted as no easy running, just not counted
    tile = metrics(conn)["Easy, this month"]
    assert tile.value == "17:50"
    assert tile.detail == "38% of run time · 1 of 2 runs"  # the share is of the run that has zones


def test_a_month_with_no_zone_times_or_no_runs_shows_a_dash_and_says_why(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-09")  # a run, but no zone times
    found = metrics(conn)
    assert (found["Easy, this month"].value, found["Easy, this month"].detail) == (
        "–",
        "no zone times",
    )
    assert (found["Easy, last month"].value, found["Easy, last month"].detail) == (
        "–",
        "no runs",
    )


def test_a_run_with_no_easy_running_is_a_real_zero_not_a_dash(conn):
    add_run(conn, 1, "2026-11-09", duration=1000.0, zone1_s=0.0, zone2_s=0.0, zone3_s=1000.0,
            zone4_s=0.0, zone5_s=0.0)  # fmt: skip
    tile = metrics(conn)["Easy, this month"]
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
    anchor(conn)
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
    anchor(conn)
    add_run(conn, 1, "2026-11-09", **ZONES)
    found = metrics(conn)
    assert found["Easy, this month"].note == found["Climb, this month"].note == "so far"
    assert found["Easy, last month"].note == found["Climb, last month"].note == ""


def test_other_activities_are_in_neither_easy_nor_climb(conn):
    add_run(conn, 1, "2026-11-09", type_key="indoor_cycling", is_run=0, elev_gain_m=900.0,
            **ZONES)  # fmt: skip
    add_run(conn, 2, "2026-11-10", duration=2830.0, elev_gain_m=10.0, **ZONES)
    found = metrics(conn)
    assert found["Easy, this month"].value == "17:50"  # the run's, not doubled by the cycling
    assert found["Climb, this month"].value == "10 m"


# ---------------------------------------------------------------- the easy weeks, months and years tables


def easy_weeks(conn, today=WEDNESDAY):
    return dashboard.build(conn, today).easy_weeks


def easy_months(conn, today=WEDNESDAY):
    return dashboard.build(conn, today).easy_months


def easy_years(conn, today=WEDNESDAY):
    return dashboard.build(conn, today).easy_years


def test_the_easy_tables_cover_the_last_twelve_weeks_the_last_twelve_months_and_every_year(conn):
    add_run(conn, 1, "2024-11-16")
    weeks, months, years = easy_weeks(conn), easy_months(conn), easy_years(conn)
    assert (weeks.title, weeks.first_column) == ("Easy, last 12 weeks", "Week")
    assert (months.title, months.first_column) == ("Easy, last 12 months", "Month")
    assert (years.title, years.first_column) == ("Easy, by year", "Year")
    assert [row.label for row in weeks.rows[:3]] == ["16–22 Nov", "9–15 Nov", "2–8 Nov"]
    assert weeks.rows[-1].label == "31 Aug – 6 Sep"  # newest first, twelve in all
    assert [row.label for row in months.rows[:2]] == ["November 2026", "October 2026"]
    assert months.rows[-1].label == "December 2025"
    assert [row.label for row in years.rows] == [
        "2026",
        "2025",
        "2024",
    ]  # from the first run's year


def test_a_week_shows_runs_distance_run_time_time_easy_and_the_whole_mix(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-16", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-17", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    week = easy_weeks(conn).rows[0]
    assert (week.runs, week.distance, week.run_time) == ("2", "16.0 km", "1:37:10")
    # Of the 5830 s of running, easy is everything below the top of zone 2: 190 s below zone 1,
    # 260 s in zone 1 and 1860 s in zone 2, 2310 s or 38:30. That is 40%, then zone 3 41% and
    # zones 4 and up 19%, which add up to 100%.
    assert (week.easy, week.easy_share) == ("38:30", "40%")
    assert (week.zone3, week.zone4_up) == ("41%", "19%")
    assert [tone for _, tone in week.segments] == ["zone-1", "zone-2", "zone-3", "zone-4"]
    # The grey part is below zone 1 and zone 1: easy is the grey and the blue together.
    assert [round(share, 1) for share, _ in week.segments] == [7.7, 31.9, 41.3, 19.0]
    assert 99.9 <= sum(share for share, _ in week.segments) <= 100.01
    assert week.bar_label == "Easy 40%, zone 3 41%, zones 4 and 5 19%"
    assert "zone 2" not in week.bar_label.lower()  # it says easy, not zone 2
    assert (week.coverage, week.series_break) == ("", "")


def test_zone_4_and_up_adds_zone_5_and_the_zones_add_up_to_the_whole_run(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-16", duration=1000.0, zone1_s=100.0, zone2_s=200.0, zone3_s=300.0,
            zone4_s=250.0, zone5_s=150.0)  # fmt: skip
    week = easy_weeks(conn).rows[0]
    assert (week.easy, week.easy_share, week.zone3, week.zone4_up) == ("5:00", "30%", "30%", "40%")


def test_the_month_row_adds_up_the_months_runs(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-09", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    mostly_easy = dict(zone1_s=100.0, zone2_s=3725.0, zone3_s=100.0, zone4_s=50.0, zone5_s=0.0)
    add_run(conn, 3, "2026-10-20", duration=4000.0, **mostly_easy)
    this, last = easy_months(conn).rows[:2]
    assert (this.runs, this.run_time, this.easy, this.easy_share) == (
        "2",
        "1:37:10",
        "38:30",
        "40%",
    )
    # 25 s below zone 1, 100 s in zone 1 and 3725 s in zone 2: 3850 s of the 4000 s.
    assert (last.runs, last.run_time, last.easy, last.easy_share) == (
        "1",
        "1:06:40",
        "1:04:10",
        "96%",
    )
    assert (last.zone3, last.zone4_up) == ("2%", "1%")


def test_a_month_is_built_from_the_dates_of_its_runs_not_by_adding_up_weeks(conn):
    """26 Oct to 1 Nov is one week but two months: Saturday's run is October's, Sunday's is November's."""
    anchor(conn)
    add_run(conn, 1, "2026-10-31", distance=10000.0, duration=3600.0, **ZONES)  # a Saturday
    add_run(conn, 2, "2026-11-01", distance=6000.0, duration=2000.0, **ZONES)  # the Sunday after
    built = dashboard.build(conn, WEDNESDAY)
    straddling = next(row for row in built.easy_weeks.rows if row.label == "26 Oct – 1 Nov")
    october = next(row for row in built.easy_months.rows if row.label == "October 2026")
    november = next(row for row in built.easy_months.rows if row.label == "November 2026")
    assert (straddling.runs, straddling.distance) == ("2", "16.0 km")  # the week has both
    assert (october.runs, october.distance) == ("1", "10.0 km")  # October has Saturday's
    assert (november.runs, november.distance) == ("1", "6.0 km")  # November has Sunday's
    assert (october.run_time, november.run_time) == ("1:00:00", "33:20")
    # The plain tables agree, because they use the same grouping.
    plain = {row.label: row for row in built.months.rows}
    assert (plain["October 2026"].distance, plain["November 2026"].distance) == (
        "10.0 km",
        "6.0 km",
    )


def test_the_share_is_of_the_runs_that_have_zone_times_and_the_row_says_how_many(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-16", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-17", duration=3000.0)  # no zone times
    week = easy_weeks(conn).rows[0]
    assert week.run_time == "1:37:10"  # all the running, as in the other tables
    # The run without zone times isn't counted, in the time or in the share.
    assert (week.easy, week.easy_share) == ("17:50", "38%")
    assert week.coverage == "1 of 2 runs"


def test_a_week_with_runs_but_no_zone_times_says_so(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", duration=3000.0)
    week = easy_weeks(conn).rows[0]
    assert (week.runs, week.run_time, week.coverage) == ("1", "50:00", "no zone times")
    assert (week.easy, week.easy_share, week.zone3, week.zone4_up) == ("–",) * 4
    assert week.segments == [] and week.no_data is False


def test_a_week_with_no_easy_running_shows_a_real_zero_not_a_dash(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", duration=1000.0, zone1_s=0.0, zone2_s=0.0, zone3_s=1000.0,
            zone4_s=0.0, zone5_s=0.0)  # fmt: skip
    week = easy_weeks(conn).rows[0]
    assert (week.easy, week.easy_share, week.zone3) == ("0:00", "0%", "100%")


def test_the_period_still_going_says_so(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", **ZONES)
    assert easy_weeks(conn).rows[0].note == "so far" and easy_weeks(conn).rows[1].note == ""
    assert easy_months(conn).rows[0].note == "so far" and easy_months(conn).rows[1].note == ""


def test_cycling_is_in_neither_the_run_time_nor_the_zone_mix(conn):
    """Cross-training sits in zone 1 and would dilute the shares, so it is left out of every total."""
    anchor(conn)
    add_run(conn, 1, "2026-11-17", type_key="indoor_cycling", is_run=0, duration=3600.0,
            distance=30000.0, zone1_s=3500.0, zone2_s=100.0, zone3_s=0.0, zone4_s=0.0,
            zone5_s=0.0)  # fmt: skip
    add_run(conn, 2, "2026-11-17", duration=2830.0, **ZONES)
    week = easy_weeks(conn).rows[0]
    assert (week.runs, week.distance, week.run_time) == ("1", "8.0 km", "47:10")
    # 80 s below zone 1, 130 s in zone 1 and 860 s in zone 2: not 3600 s of cycling.
    assert (week.easy, week.easy_share) == ("17:50", "38%")
    month = easy_months(conn).rows[0]
    assert (month.runs, month.run_time, month.easy, month.easy_share) == (
        "1",
        "47:10",
        "17:50",
        "38%",
    )


# ---------------------------------------------------------------- "no data" is not "no runs"


def first_activity_on(conn, day, **extra):
    add_run(conn, 1, day, **extra)


def test_weeks_before_the_first_activity_are_no_data_and_a_quiet_week_after_it_is_no_runs(conn):
    first_activity_on(conn, "2026-09-27")  # all the history we hold starts here
    rows = {row.label: row for row in easy_weeks(conn).rows}
    for label in ("31 Aug – 6 Sep", "7–13 Sep", "14–20 Sep"):
        row = rows[label]
        assert row.no_data and row.note == "no data"
        assert (row.runs, row.distance, row.run_time, row.easy, row.easy_share) == ("–",) * 5
    # 21 to 27 Sep holds the first activity, so only its last day is covered.
    partial = rows["21–27 Sep"]
    assert partial.no_data is False and partial.note == "from 27 Sep" and partial.runs == "1"
    # 28 Sep to 4 Oct is inside the data and nothing was run: a real, empty week.
    quiet = rows["28 Sep – 4 Oct"]
    assert quiet.no_data is False and quiet.note == ""
    assert (quiet.runs, quiet.distance) == ("0", "0.0 km")
    assert (quiet.run_time, quiet.easy, quiet.easy_share) == ("–", "–", "–")


def test_months_before_the_first_activity_are_no_data_too(conn):
    first_activity_on(conn, "2026-09-27")
    rows = {row.label: row for row in easy_months(conn).rows}
    assert rows["August 2026"].no_data and rows["August 2026"].note == "no data"
    assert rows["September 2026"].note == "from 27 Sep" and not rows["September 2026"].no_data
    assert rows["October 2026"].no_data is False and rows["October 2026"].runs == "0"  # no runs


def test_any_activity_counts_as_the_start_of_the_data_not_just_a_run(conn):
    add_run(conn, 1, "2026-10-05", type_key="indoor_cycling", is_run=0)
    add_run(conn, 2, "2026-11-10")
    rows = {row.label: row for row in easy_weeks(conn).rows}
    assert rows["28 Sep – 4 Oct"].no_data  # before the cycling session
    assert rows["5–11 Oct"].no_data is False and rows["5–11 Oct"].runs == "0"


def test_the_plain_tables_and_the_tiles_say_no_data_too(conn):
    first_activity_on(conn, "2026-11-10")  # so last month (October) is before all of it
    built = dashboard.build(conn, WEDNESDAY)
    october = next(row for row in built.months.rows if row.label == "October 2026")
    assert october.no_data and (october.runs, october.distance, october.time) == ("–", "–", "–")
    assert october.note == "no data" and october.kilometres == 0.0
    november = next(row for row in built.months.rows if row.label == "November 2026")
    assert november.no_data is False and november.note == "from 10 Nov, so far"
    assert dict(built.tiles)["Last month"].no_data
    tile = {t.title: t for t in built.metric_tiles}
    assert (tile["Easy, last month"].value, tile["Easy, last month"].detail) == ("–", "no data")
    assert (tile["Climb, last month"].value, tile["Climb, last month"].detail) == ("–", "no data")


def test_nothing_is_marked_no_data_when_there_are_no_activities_at_all(conn):
    built = dashboard.build(conn, WEDNESDAY)
    assert not any(row.no_data for row in built.weeks.rows + built.easy_weeks.rows)


# ---------------------------------------------------------------- a series break when the zones move

OLD_ZONES = dict(zone1_low_bpm=98, zone2_low_bpm=123, zone3_low_bpm=139, zone4_low_bpm=151,
                 zone5_low_bpm=165, zone5_high_bpm=177)  # fmt: skip
RETEST_ZONES = dict(zone1_low_bpm=104, zone2_low_bpm=130, zone3_low_bpm=146, zone4_low_bpm=158,
                    zone5_low_bpm=172, zone5_high_bpm=184)  # fmt: skip


def test_a_retest_is_marked_where_the_new_zones_start(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-03", **ZONES, **OLD_ZONES)
    add_run(conn, 3, "2026-11-10", **ZONES, **RETEST_ZONES)  # the first run on the new zones
    add_run(conn, 4, "2026-11-17", **ZONES, **RETEST_ZONES)
    weeks = {row.label: row for row in easy_weeks(conn).rows}
    assert weeks["9–15 Nov"].series_break == (
        "Zones changed 10 Nov: easy ran up to 138 bpm, now up to 145 bpm. "
        "Shares either side of this line use different zones."
    )
    assert [row.label for row in easy_weeks(conn).rows if row.series_break] == ["9–15 Nov"]
    months = {row.label: row for row in easy_months(conn).rows}
    assert months["November 2026"].series_break.startswith("Zones changed 10 Nov")
    assert months["October 2026"].series_break == ""


def test_a_retest_on_the_first_or_last_day_of_a_week_or_month_is_still_marked(conn):
    """The edges of a period belong to it: Monday and Sunday of a week, the 1st and the last of a month."""
    anchor(conn)
    add_run(conn, 1, "2026-10-01", **ZONES, **OLD_ZONES)
    add_run(
        conn, 2, "2026-11-09", **ZONES, **RETEST_ZONES
    )  # a Monday, and in the middle of a month
    weeks = {row.label: row for row in easy_weeks(conn).rows}
    assert weeks["9–15 Nov"].series_break  # the first day of its week
    assert not weeks["2–8 Nov"].series_break

    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 2")
    add_run(conn, 3, "2026-11-01", **ZONES, **RETEST_ZONES)  # the 1st of the month, a Sunday
    assert easy_months(conn).rows[0].series_break  # November, on its first day
    assert not easy_months(conn).rows[1].series_break  # not October
    assert {row.label: row for row in easy_weeks(conn).rows}[
        "26 Oct – 1 Nov"
    ].series_break  # Sunday

    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 3")
    add_run(conn, 4, "2026-10-31", **ZONES, **RETEST_ZONES)  # the last day of October
    assert easy_months(conn).rows[1].series_break  # October
    assert not easy_months(conn).rows[0].series_break


def test_the_small_drift_between_runs_is_not_a_break(conn):
    """The real runs drift by up to 3 beats as Garmin's maximum heart rate changes."""
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    drifted = {**OLD_ZONES, "zone3_low_bpm": 137, "zone4_low_bpm": 148, "zone5_low_bpm": 162,
               "zone5_high_bpm": 174}  # fmt: skip
    add_run(conn, 2, "2026-11-10", **ZONES, **drifted)  # the biggest move is 3 beats
    assert not any(row.series_break for row in easy_weeks(conn).rows + easy_months(conn).rows)


def test_a_move_of_four_beats_is_a_break(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-10", **ZONES, **{**OLD_ZONES, "zone5_high_bpm": 181})
    assert any(row.series_break for row in easy_weeks(conn).rows)


def test_a_break_from_before_the_tables_start_is_not_shown(conn):
    anchor(conn)
    add_run(conn, 1, "2025-06-01", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2025-07-01", **ZONES, **RETEST_ZONES)  # more than a year ago
    add_run(conn, 3, "2026-11-10", **ZONES, **RETEST_ZONES)
    assert not any(row.series_break for row in easy_weeks(conn).rows + easy_months(conn).rows)


def test_runs_without_boundaries_say_nothing_about_the_zones(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-03", **ZONES)  # no boundaries saved: neither a break nor a new series
    add_run(conn, 3, "2026-11-10", **ZONES, **OLD_ZONES)
    assert not any(row.series_break for row in easy_weeks(conn).rows)


def test_the_marker_needs_a_run_so_a_retest_week_with_cycling_only_is_not_marked(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-10", type_key="indoor_cycling", is_run=0, **RETEST_ZONES)
    assert not any(row.series_break for row in easy_weeks(conn).rows)


# ---------------------------------------------------------------- the tables agree with each other


def test_every_easy_row_agrees_with_the_other_tables_and_the_tiles(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", duration=2830.0, **ZONES)
    mostly_easy = dict(zone1_s=100.0, zone2_s=3725.0, zone3_s=100.0, zone4_s=50.0, zone5_s=0.0)
    add_run(conn, 2, "2026-10-20", duration=4000.0, **mostly_easy)
    built = dashboard.build(conn, WEDNESDAY)
    for plain, easy in zip(built.weeks.rows, built.easy_weeks.rows, strict=True):
        assert (plain.label, plain.runs, plain.distance, plain.time) == (
            easy.label, easy.runs, easy.distance, easy.run_time)  # fmt: skip
        assert plain.no_data == easy.no_data
    for plain, easy in zip(built.months.rows, built.easy_months.rows, strict=True):
        assert (plain.label, plain.runs, plain.distance, plain.time) == (
            easy.label, easy.runs, easy.distance, easy.run_time)  # fmt: skip
    tiles_by_title = {tile.title: tile for tile in built.metric_tiles}
    assert tiles_by_title["Easy, this month"].value == built.easy_months.rows[0].easy
    assert tiles_by_title["Easy, last month"].value == built.easy_months.rows[1].easy


# ---------------------------------------------------------------- the easy by year table and the year boxes (M6b)


def years(conn, today=WEDNESDAY):
    return dashboard.build(conn, today).easy_years


def test_the_years_table_has_one_row_per_year_from_the_first_activity_newest_first(conn):
    add_run(conn, 1, "2024-05-01", distance=10000.0, duration=3000.0, elev_gain_m=100.0)
    add_run(conn, 2, "2026-11-16", distance=8000.0, duration=2700.0)
    add_run(conn, 3, "2026-02-03", distance=5000.0, duration=1500.0)
    table = years(conn)
    assert (table.title, table.first_column) == ("Easy, by year", "Year")
    assert [row.label for row in table.rows] == ["2026", "2025", "2024"]
    this, empty, first = table.rows
    assert (this.runs, this.distance, this.run_time, this.note) == (
        "2",
        "13.0 km",
        "1:10:00",
        "so far",
    )
    assert (first.runs, first.distance, first.run_time) == ("1", "10.0 km", "50:00")


def test_a_year_inside_the_data_with_no_runs_is_a_real_zero_not_no_data(conn):
    add_run(conn, 1, "2022-05-01")
    add_run(conn, 2, "2026-11-16")
    rows = {row.label: row for row in years(conn).rows}
    for gap in ("2023", "2024", "2025"):
        assert (rows[gap].runs, rows[gap].distance) == ("0", "0.0 km"), gap
        assert rows[gap].no_data is False and rows[gap].note == "" and rows[gap].link == ""


def test_the_first_year_says_where_the_data_starts(conn):
    add_run(conn, 1, "2024-03-25")
    add_run(conn, 2, "2026-11-16")
    rows = {row.label: row for row in years(conn).rows}
    assert rows["2024"].note == "from 25 Mar"
    assert rows["2025"].note == ""


def test_the_years_table_counts_runs_only_and_keeps_cross_training_apart(conn):
    add_run(conn, 1, "2026-03-01", distance=8000.0, duration=2700.0)
    add_run(conn, 2, "2026-03-02", type_key="indoor_cycling", is_run=0, distance=30000.0,
            duration=3600.0)  # fmt: skip
    (row,) = years(conn).rows
    assert (row.runs, row.distance, row.run_time) == ("1", "8.0 km", "45:00")


def test_a_year_has_the_easy_time_and_the_mix_like_a_month(conn):
    anchor(conn)
    add_run(conn, 1, "2025-03-01", duration=2830.0, **ZONES)
    add_run(conn, 2, "2025-04-01", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    add_run(conn, 3, "2026-03-01", duration=2830.0)  # no zone times
    this, last = years(conn).rows[:2]
    assert (last.label, last.runs, last.run_time) == ("2025", "2", "1:37:10")
    assert (last.easy, last.easy_share, last.zone3, last.zone4_up) == ("38:30", "40%", "41%", "19%")
    assert [tone for _, tone in last.segments] == ["zone-1", "zone-2", "zone-3", "zone-4"]
    assert round(sum(share for share, _ in last.segments), 1) == 100.0
    assert (this.runs, this.coverage, this.easy) == ("1", "no zone times", "–")


def test_there_are_no_years_before_there_is_any_data(conn):
    assert years(conn).rows == []


def test_this_year_and_last_year_are_boxes_with_the_same_figures_as_the_year_rows(conn):
    add_run(conn, 1, "2025-12-31", distance=10000.0, duration=3000.0, elev_gain_m=40.0)
    add_run(conn, 2, "2026-01-01", distance=5000.0, duration=1500.0)
    add_run(conn, 3, "2026-11-16", distance=8000.0, duration=2700.0, elev_gain_m=60.0)
    built = dashboard.build(conn, WEDNESDAY)
    found = dict(built.tiles)
    this, last = found["This year"], found["Last year"]
    assert (this.runs, this.distance, this.time, this.climb) == ("2", "13.0 km", "1:10:00", "60 m")
    assert (last.runs, last.distance, last.time, last.climb) == ("1", "10.0 km", "50:00", "40 m")
    # Our data starts on 31 December, so last year says where it starts (D27).
    assert (this.note, last.note) == ("so far", "from 31 Dec")
    table = {row.label: row for row in built.easy_years.rows}
    for tile, row in ((this, table["2026"]), (last, table["2025"])):
        assert (tile.runs, tile.distance, tile.time) == (row.runs, row.distance, row.run_time)


def test_last_year_is_no_data_when_the_first_activity_is_this_year(conn):
    add_run(conn, 1, "2026-03-01")
    last = dict(dashboard.build(conn, WEDNESDAY).tiles)["Last year"]
    assert last.no_data and last.distance == "–" and last.note == "no data"


def test_last_year_is_a_real_zero_when_the_data_is_older(conn):
    add_run(conn, 1, "2024-03-01")
    last = dict(dashboard.build(conn, WEDNESDAY).tiles)["Last year"]
    assert last.no_data is False and (last.runs, last.distance) == ("0", "0.0 km")


def test_the_new_year_has_a_this_year_box_with_nothing_in_it_yet(conn):
    add_run(conn, 1, "2026-12-20", distance=10000.0)
    found = dict(dashboard.build(conn, date(2027, 1, 3)).tiles)
    assert (found["This year"].runs, found["This year"].distance) == ("0", "0.0 km")
    assert (found["Last year"].runs, found["Last year"].distance) == ("1", "10.0 km")


# ---------------------------------------------------------------- the list of runs behind each figure (M6b)


def test_every_row_and_box_with_runs_links_to_the_runs_it_adds_up(conn):
    add_run(conn, 1, "2026-11-16")  # this week (a Monday), this month, this year
    add_run(conn, 2, "2026-11-10")  # last week
    add_run(conn, 3, "2026-10-20")  # last month
    add_run(conn, 4, "2025-06-01")  # last year
    built = dashboard.build(conn, WEDNESDAY)
    found = dict(built.tiles)
    # A period still going ends today, so the list holds just what the figure was added up from.
    assert found["This week"].link == "/runs?from=2026-11-16&to=2026-11-18"
    assert found["Last week"].link == "/runs?from=2026-11-09&to=2026-11-15"
    assert found["This month"].link == "/runs?from=2026-11-01&to=2026-11-18"
    assert found["Last month"].link == "/runs?from=2026-10-01&to=2026-10-31"
    assert found["This year"].link == "/runs?from=2026-01-01&to=2026-11-18"
    assert found["Last year"].link == "/runs?from=2025-01-01&to=2025-12-31"
    months = {row.label: row for row in built.months.rows}
    assert months["October 2026"].link == found["Last month"].link
    weeks = {row.label: row for row in built.weeks.rows}
    assert weeks["9–15 Nov"].link == found["Last week"].link
    assert {row.label: row.link for row in built.easy_years.rows}["2025"] == found["Last year"].link


def test_a_row_with_no_runs_or_no_data_is_not_a_link(conn):
    add_run(conn, 1, "2026-11-10")
    add_run(conn, 2, "2026-09-27", type_key="walking", is_run=0)  # the data starts here
    built = dashboard.build(conn, WEDNESDAY)
    weeks = {row.label: row for row in built.weeks.rows}
    assert weeks["16–22 Nov"].runs == "0" and weeks["16–22 Nov"].link == ""  # nothing run yet
    assert weeks["31 Aug – 6 Sep"].no_data and weeks["31 Aug – 6 Sep"].link == ""
    assert weeks["9–15 Nov"].link != ""
    # A week with only cross-training has runs "0": an empty list helps nobody.
    assert weeks["21–27 Sep"].link == ""


def test_the_easy_tables_and_boxes_link_the_same_way(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-16", **ZONES)
    add_run(conn, 2, "2026-10-20", **ZONES)
    built = dashboard.build(conn, WEDNESDAY)
    assert built.easy_weeks.rows[0].link == "/runs?from=2026-11-16&to=2026-11-18"
    assert built.easy_weeks.rows[1].link == ""  # last week had no runs
    assert built.easy_months.rows[0].link == "/runs?from=2026-11-01&to=2026-11-18"
    assert built.easy_months.rows[1].link == "/runs?from=2026-10-01&to=2026-10-31"
    assert built.easy_years.rows[0].link == "/runs?from=2026-01-01&to=2026-11-18"
    found = {tile.title: tile for tile in built.metric_tiles}
    # The easy and climb boxes lead to their month.
    assert found["Easy, this month"].link == found["Climb, this month"].link
    assert found["Easy, last month"].link == "/runs?from=2026-10-01&to=2026-10-31"
    assert dashboard.build(conn, date(2027, 6, 1)).metric_tiles[0].link == ""  # nothing that month


@pytest.mark.parametrize(
    ("first", "last", "name"),
    [
        (date(2026, 10, 1), date(2026, 10, 31), "October 2026"),
        (date(2026, 11, 1), date(2026, 11, 18), "November 2026 (so far)"),
        (date(2026, 1, 1), date(2026, 12, 31), "2026"),
        (date(2026, 1, 1), date(2026, 11, 18), "2026 (so far)"),
        (date(2026, 11, 9), date(2026, 11, 15), "9–15 Nov 2026"),
        (date(2026, 10, 26), date(2026, 11, 1), "26 Oct – 1 Nov 2026"),
        (date(2026, 11, 16), date(2026, 11, 18), "16–22 Nov 2026 (so far)"),
        (date(2026, 11, 3), date(2026, 11, 3), "3 Nov 2026"),
        (date(2026, 10, 3), date(2026, 10, 18), "3 Oct 2026 to 18 Oct 2026"),
        (date(2025, 11, 1), date(2026, 3, 31), "1 Nov 2025 to 31 Mar 2026"),
    ],
)
def test_a_range_is_named_as_a_month_a_year_a_week_or_by_its_dates(first, last, name):
    assert dashboard.describe_range(first, last, WEDNESDAY) == name


def test_the_heading_of_a_list_of_runs():
    heading = dashboard.range_heading
    assert heading(date(2026, 10, 1), date(2026, 10, 31), WEDNESDAY) == "Runs in October 2026"
    assert heading(date(2026, 11, 3), date(2026, 11, 3), WEDNESDAY) == "Runs on 3 Nov 2026"
    assert heading(date(2026, 10, 3), date(2026, 10, 18), WEDNESDAY) == (
        "Runs from 3 Oct 2026 to 18 Oct 2026"
    )


def test_the_totals_of_a_list_are_the_very_figures_of_the_row_it_was_opened_from(conn):
    """The list's total line and the table cell come from one function, for every kind of row."""
    add_run(conn, 1, "2026-10-31", distance=10000.0, duration=3000.0, elev_gain_m=50.0)
    add_run(conn, 2, "2026-11-01", distance=5000.0, duration=1500.0, elev_gain_m=20.0)
    add_run(conn, 3, "2026-11-16", distance=8000.0, duration=2700.0, elev_gain_m=30.0)
    add_run(conn, 4, "2026-11-17", type_key="indoor_cycling", is_run=0, distance=40000.0)
    built = dashboard.build(conn, WEDNESDAY)

    def listed(link):
        first, last = (date.fromisoformat(part[-10:]) for part in link.split("&"))
        return dashboard.range_row(conn, first, last, WEDNESDAY)

    checked = 0
    for row in [*built.weeks.rows, *built.months.rows, *(r for _, r in built.tiles)]:
        if row.link:
            figures = ("runs", "distance", "time", "pace", "climb", "other")
            found = listed(row.link)
            assert [getattr(found, f) for f in figures] == [getattr(row, f) for f in figures], (
                row.label
            )
            checked += 1
    for row in [*built.easy_weeks.rows, *built.easy_months.rows, *built.easy_years.rows]:
        if row.link:
            found = listed(row.link)
            assert (found.runs, found.distance, found.time) == (
                row.runs,
                row.distance,
                row.run_time,
            )
            checked += 1
    # Two weeks, two months and four boxes have runs, and so do two easy weeks, two easy months and
    # the one year: every one of the thirteen went through the same check.
    assert checked == 13


# ---------------------------------------------------------------- easy is everything below the top of zone 2 (D31)


def test_with_the_exact_time_below_zone_1_a_dropout_is_not_counted_as_easy(conn):
    anchor(conn)
    # 3000 s run. 2800 s in the zones and 50 s below zone 1: 150 s had no heart rate reading.
    steady = dict(zone1_s=100.0, zone2_s=900.0, zone3_s=1200.0, zone4_s=500.0, zone5_s=100.0)
    add_run(conn, 1, "2026-11-16", duration=3000.0, below_zone1_s=50.0, **steady)
    week = easy_weeks(conn).rows[0]
    # Measured time is 2850 s. Easy: 50 + 100 + 900 = 1050 s, zone 3 1200 s, zones 4 and up 600 s.
    assert (week.easy, week.easy_share) == ("17:30", "37%")
    assert (week.zone3, week.zone4_up) == ("42%", "21%")
    # The grey and blue parts are the easy share, and the whole bar is the measured time.
    assert round(sum(share for share, _ in week.segments), 1) == 100.0
    assert round(sum(share for share, _ in week.segments[:2]), 1) == pytest.approx(36.8, abs=0.1)


def test_without_the_exact_figure_the_rest_of_the_run_is_below_zone_1_and_so_easy(conn):
    anchor(conn)
    steady = dict(zone1_s=100.0, zone2_s=900.0, zone3_s=1200.0, zone4_s=500.0, zone5_s=100.0)
    add_run(conn, 1, "2026-11-16", duration=3000.0, **steady)  # 200 s left over
    week = easy_weeks(conn).rows[0]
    # 200 + 100 + 900 = 1200 s easy of 3000.
    assert (week.easy, week.easy_share, week.zone3, week.zone4_up) == ("20:00", "40%", "40%", "20%")


def test_easy_zone_3_and_zones_4_and_up_never_add_up_to_more_than_100(conn):
    anchor(conn)
    for number, below in enumerate((None, 10.0, 400.0), start=1):
        add_run(conn, number, f"2026-11-{15 + number}", duration=3000.0, below_zone1_s=below,
                zone1_s=300.0, zone2_s=900.0, zone3_s=1000.0, zone4_s=400.0, zone5_s=100.0)  # fmt: skip
    segments = easy_weeks(conn).rows[0].segments
    assert round(sum(share for share, _ in segments), 1) == 100.0
    month = easy_months(conn).rows[0]
    assert sum(int(x.rstrip("%")) for x in (month.easy_share, month.zone3, month.zone4_up)) in (
        99,
        100,
        101,
    )


def test_a_few_moves_of_the_zones_are_told_in_full_and_many_are_summed_up(conn):
    anchor(conn)
    for number, shift in enumerate((0, 5, 10, 15), start=1):  # three moves of 5 beats
        bounds = dict(zone1_low_bpm=98 + shift, zone2_low_bpm=123 + shift, zone3_low_bpm=139 + shift,
                      zone4_low_bpm=151 + shift, zone5_low_bpm=165 + shift,
                      zone5_high_bpm=177 + shift)  # fmt: skip
        add_run(conn, number, f"2026-11-0{number}", **ZONES, **bounds)
    month = easy_months(conn).rows[0]
    # Three moves in one month: summed up, with where easy ended before and after them all.
    assert month.series_break == (
        "Zones changed 3 times: easy ran up to between 138 and 153 bpm. "
        "Shares either side of a change use different zones."
    )
    year = easy_years(conn).rows[0]
    assert year.series_break == month.series_break  # the year holds the same three
    assert "Zones changed 2 Nov" not in month.series_break  # not listed one by one


def test_two_moves_in_a_period_are_still_each_told_in_full(conn):
    anchor(conn)
    for number, shift in enumerate((0, 5, 10), start=1):  # two moves of 5 beats
        bounds = dict(zone1_low_bpm=98 + shift, zone2_low_bpm=123 + shift, zone3_low_bpm=139 + shift,
                      zone4_low_bpm=151 + shift, zone5_low_bpm=165 + shift,
                      zone5_high_bpm=177 + shift)  # fmt: skip
        add_run(conn, number, f"2026-11-0{number}", **ZONES, **bounds)
    note = easy_months(conn).rows[0].series_break
    assert note.count("Zones changed") == 2 and "; " in note
    assert "easy ran up to 138 bpm, now up to 143 bpm" in note
    assert "easy ran up to 143 bpm, now up to 148 bpm" in note


def test_the_by_year_table_starts_with_the_year_of_the_first_run_not_the_first_activity(conn):
    add_run(conn, 1, "2018-03-25", type_key="cycling", is_run=0)
    add_run(conn, 2, "2019-04-17", type_key="walking", is_run=0)
    add_run(conn, 3, "2022-02-02", type_key="trail_running")
    built = dashboard.build(conn, WEDNESDAY)
    assert [row.label for row in built.easy_years.rows] == ["2026", "2025", "2024", "2023", "2022"]
    # The years in between are still real zeros: there was a run before them.
    assert {row.label: row.runs for row in built.easy_years.rows}["2024"] == "0"
    assert built.easy_years.rows[-1].runs == "1"


def test_with_only_cross_training_there_are_no_years_and_nothing_to_show(conn):
    add_run(conn, 1, "2018-03-25", type_key="cycling", is_run=0)
    built = dashboard.build(conn, WEDNESDAY)
    assert built.easy_years.rows == [] and built.has_runs is False


def test_the_year_boxes_still_count_last_years_cross_training_when_the_first_run_is_this_year(conn):
    add_run(conn, 1, "2025-06-01", type_key="cycling", is_run=0, duration=3600.0)
    add_run(conn, 2, "2026-03-01")  # the first run
    last = dict(dashboard.build(conn, WEDNESDAY).tiles)["Last year"]
    assert (last.runs, last.other) == ("0", "1 other · 1:00:00")
    assert [row.label for row in dashboard.build(conn, WEDNESDAY).easy_years.rows] == ["2026"]


def test_the_first_run_day_is_the_first_run_whatever_else_came_earlier(conn):
    assert dashboard.first_run_day(conn) is None
    add_run(conn, 1, "2018-03-25", type_key="cycling", is_run=0)
    assert dashboard.first_run_day(conn) is None
    add_run(conn, 2, "2022-02-02")
    add_run(conn, 3, "2023-01-01")
    assert dashboard.first_run_day(conn) == date(2022, 2, 2)
    assert dashboard.first_activity_day(conn) == date(2018, 3, 25)
