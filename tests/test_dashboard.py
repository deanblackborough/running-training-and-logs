from datetime import date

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
    anchor(conn)
    add_run(conn, 1, "2026-11-12", duration=2830.0, **ZONES)  # 14:20 in zone 2
    mostly_zone_2 = dict(zone1_s=100.0, zone2_s=3725.0, zone3_s=100.0, zone4_s=50.0, zone5_s=0.0)
    add_run(conn, 2, "2026-10-20", duration=4000.0, **mostly_zone_2)  # 1:02:05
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
    anchor(conn)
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


def test_a_week_shows_runs_distance_run_time_zone_2_and_the_whole_mix(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-16", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-17", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    week = zone2_weeks(conn).rows[0]
    assert (week.runs, week.distance, week.run_time) == ("2", "16.0 km", "1:37:10")
    # Zone 2: 860 + 1000 s. Of the 5830 s of running: easy (zones 1 and 2) 36%, zone 3 41%,
    # zones 4 and up 19%. They don't add up to 100%: the rest is time below zone 1.
    assert (week.zone2, week.zone2_share) == ("31:00", "32%")
    assert (week.easy, week.zone3, week.zone4_up) == ("36%", "41%", "19%")
    assert [tone for _, tone in week.segments] == ["zone-1", "zone-2", "zone-3", "zone-4"]
    assert [round(share, 1) for share, _ in week.segments] == [4.5, 31.9, 41.3, 19.0]
    assert sum(share for share, _ in week.segments) <= 100
    assert week.bar_label == "Easy 36% (zone 2 32%), zone 3 41%, zones 4 and 5 19%"
    assert (week.coverage, week.series_break) == ("", "")


def test_easy_is_zones_1_and_2_together_and_zone_4_and_up_adds_zone_5(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-16", duration=1000.0, zone1_s=100.0, zone2_s=200.0, zone3_s=300.0,
            zone4_s=250.0, zone5_s=150.0)  # fmt: skip
    week = zone2_weeks(conn).rows[0]
    assert (week.easy, week.zone2_share, week.zone3, week.zone4_up) == ("30%", "20%", "30%", "40%")


def test_the_month_row_adds_up_the_months_runs(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-02", duration=2830.0, **ZONES)
    add_run(conn, 2, "2026-11-09", duration=3000.0, **{**ZONES, "zone2_s": 1000.0})
    mostly_zone_2 = dict(zone1_s=100.0, zone2_s=3725.0, zone3_s=100.0, zone4_s=50.0, zone5_s=0.0)
    add_run(conn, 3, "2026-10-20", duration=4000.0, **mostly_zone_2)
    this, last = zone2_months(conn).rows[:2]
    assert (this.runs, this.run_time, this.zone2, this.zone2_share) == (
        "2",
        "1:37:10",
        "31:00",
        "32%",
    )
    assert (last.runs, last.run_time, last.zone2, last.zone2_share) == (
        "1",
        "1:06:40",
        "1:02:05",
        "93%",
    )
    assert (last.easy, last.zone3, last.zone4_up) == ("96%", "2%", "1%")


def test_a_month_is_built_from_the_dates_of_its_runs_not_by_adding_up_weeks(conn):
    """26 Oct to 1 Nov is one week but two months: Saturday's run is October's, Sunday's is November's."""
    anchor(conn)
    add_run(conn, 1, "2026-10-31", distance=10000.0, duration=3600.0, **ZONES)  # a Saturday
    add_run(conn, 2, "2026-11-01", distance=6000.0, duration=2000.0, **ZONES)  # the Sunday after
    built = dashboard.build(conn, WEDNESDAY)
    straddling = next(row for row in built.zone2_weeks.rows if row.label == "26 Oct – 1 Nov")
    october = next(row for row in built.zone2_months.rows if row.label == "October 2026")
    november = next(row for row in built.zone2_months.rows if row.label == "November 2026")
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
    week = zone2_weeks(conn).rows[0]
    assert week.run_time == "1:37:10"  # all the running, as in the other tables
    assert (week.zone2, week.zone2_share) == ("14:20", "30%")  # the run without zones isn't counted
    assert week.coverage == "1 of 2 runs"


def test_a_week_with_runs_but_no_zone_times_says_so(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", duration=3000.0)
    week = zone2_weeks(conn).rows[0]
    assert (week.runs, week.run_time, week.coverage) == ("1", "50:00", "no zone times")
    assert (week.zone2, week.zone2_share, week.easy, week.zone3, week.zone4_up) == ("–",) * 5
    assert week.segments == [] and week.no_data is False


def test_a_week_with_only_zero_zone_2_time_shows_a_real_zero_not_a_dash(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", duration=1000.0, zone1_s=900.0, zone2_s=0.0, zone3_s=0.0,
            zone4_s=0.0, zone5_s=0.0)  # fmt: skip
    week = zone2_weeks(conn).rows[0]
    assert (week.zone2, week.zone2_share, week.easy) == ("0:00", "0%", "90%")


def test_the_period_still_going_says_so(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", **ZONES)
    assert zone2_weeks(conn).rows[0].note == "so far" and zone2_weeks(conn).rows[1].note == ""
    assert zone2_months(conn).rows[0].note == "so far" and zone2_months(conn).rows[1].note == ""


def test_cycling_is_in_neither_the_run_time_nor_the_zone_mix(conn):
    """Cross-training sits in zone 1 and would dilute the shares, so it is left out of every total."""
    anchor(conn)
    add_run(conn, 1, "2026-11-17", type_key="indoor_cycling", is_run=0, duration=3600.0,
            distance=30000.0, zone1_s=3500.0, zone2_s=100.0, zone3_s=0.0, zone4_s=0.0,
            zone5_s=0.0)  # fmt: skip
    add_run(conn, 2, "2026-11-17", duration=2830.0, **ZONES)
    week = zone2_weeks(conn).rows[0]
    assert (week.runs, week.distance, week.run_time) == ("1", "8.0 km", "47:10")
    assert (week.zone2, week.zone2_share, week.easy) == (
        "14:20",
        "30%",
        "35%",
    )  # not 3600 s of easy
    month = zone2_months(conn).rows[0]
    assert (month.runs, month.run_time, month.easy) == ("1", "47:10", "35%")


# ---------------------------------------------------------------- "no data" is not "no runs"


def first_activity_on(conn, day, **extra):
    add_run(conn, 1, day, **extra)


def test_weeks_before_the_first_activity_are_no_data_and_a_quiet_week_after_it_is_no_runs(conn):
    first_activity_on(conn, "2026-09-27")  # all the history we hold starts here
    rows = {row.label: row for row in zone2_weeks(conn).rows}
    for label in ("31 Aug – 6 Sep", "7–13 Sep", "14–20 Sep"):
        row = rows[label]
        assert row.no_data and row.note == "no data"
        assert (row.runs, row.distance, row.run_time, row.zone2, row.easy) == ("–",) * 5
    # 21 to 27 Sep holds the first activity, so only its last day is covered.
    partial = rows["21–27 Sep"]
    assert partial.no_data is False and partial.note == "from 27 Sep" and partial.runs == "1"
    # 28 Sep to 4 Oct is inside the data and nothing was run: a real, empty week.
    quiet = rows["28 Sep – 4 Oct"]
    assert quiet.no_data is False and quiet.note == ""
    assert (quiet.runs, quiet.distance) == ("0", "0.0 km")
    assert (quiet.run_time, quiet.zone2, quiet.easy) == ("–", "–", "–")


def test_months_before_the_first_activity_are_no_data_too(conn):
    first_activity_on(conn, "2026-09-27")
    rows = {row.label: row for row in zone2_months(conn).rows}
    assert rows["August 2026"].no_data and rows["August 2026"].note == "no data"
    assert rows["September 2026"].note == "from 27 Sep" and not rows["September 2026"].no_data
    assert rows["October 2026"].no_data is False and rows["October 2026"].runs == "0"  # no runs


def test_any_activity_counts_as_the_start_of_the_data_not_just_a_run(conn):
    add_run(conn, 1, "2026-10-05", type_key="indoor_cycling", is_run=0)
    add_run(conn, 2, "2026-11-10")
    rows = {row.label: row for row in zone2_weeks(conn).rows}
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
    assert (tile["Zone 2, last month"].value, tile["Zone 2, last month"].detail) == ("–", "no data")
    assert (tile["Climb, last month"].value, tile["Climb, last month"].detail) == ("–", "no data")


def test_nothing_is_marked_no_data_when_there_are_no_activities_at_all(conn):
    built = dashboard.build(conn, WEDNESDAY)
    assert not any(row.no_data for row in built.weeks.rows + built.zone2_weeks.rows)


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
    weeks = {row.label: row for row in zone2_weeks(conn).rows}
    assert weeks["9–15 Nov"].series_break == (
        "Zones changed 10 Nov: zone 2 was 123–138 bpm, now 130–145 bpm. "
        "Shares either side of this line use different zones."
    )
    assert [row.label for row in zone2_weeks(conn).rows if row.series_break] == ["9–15 Nov"]
    months = {row.label: row for row in zone2_months(conn).rows}
    assert months["November 2026"].series_break.startswith("Zones changed 10 Nov")
    assert months["October 2026"].series_break == ""


def test_a_retest_on_the_first_or_last_day_of_a_week_or_month_is_still_marked(conn):
    """The edges of a period belong to it: Monday and Sunday of a week, the 1st and the last of a month."""
    anchor(conn)
    add_run(conn, 1, "2026-10-01", **ZONES, **OLD_ZONES)
    add_run(
        conn, 2, "2026-11-09", **ZONES, **RETEST_ZONES
    )  # a Monday, and in the middle of a month
    weeks = {row.label: row for row in zone2_weeks(conn).rows}
    assert weeks["9–15 Nov"].series_break  # the first day of its week
    assert not weeks["2–8 Nov"].series_break

    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 2")
    add_run(conn, 3, "2026-11-01", **ZONES, **RETEST_ZONES)  # the 1st of the month, a Sunday
    assert zone2_months(conn).rows[0].series_break  # November, on its first day
    assert not zone2_months(conn).rows[1].series_break  # not October
    assert {row.label: row for row in zone2_weeks(conn).rows}[
        "26 Oct – 1 Nov"
    ].series_break  # Sunday

    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 3")
    add_run(conn, 4, "2026-10-31", **ZONES, **RETEST_ZONES)  # the last day of October
    assert zone2_months(conn).rows[1].series_break  # October
    assert not zone2_months(conn).rows[0].series_break


def test_the_small_drift_between_runs_is_not_a_break(conn):
    """The real runs drift by up to 3 beats as Garmin's maximum heart rate changes."""
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    drifted = {**OLD_ZONES, "zone3_low_bpm": 137, "zone4_low_bpm": 148, "zone5_low_bpm": 162,
               "zone5_high_bpm": 174}  # fmt: skip
    add_run(conn, 2, "2026-11-10", **ZONES, **drifted)  # the biggest move is 3 beats
    assert not any(row.series_break for row in zone2_weeks(conn).rows + zone2_months(conn).rows)


def test_a_move_of_four_beats_is_a_break(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-10", **ZONES, **{**OLD_ZONES, "zone5_high_bpm": 181})
    assert any(row.series_break for row in zone2_weeks(conn).rows)


def test_a_break_from_before_the_tables_start_is_not_shown(conn):
    anchor(conn)
    add_run(conn, 1, "2025-06-01", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2025-07-01", **ZONES, **RETEST_ZONES)  # more than a year ago
    add_run(conn, 3, "2026-11-10", **ZONES, **RETEST_ZONES)
    assert not any(row.series_break for row in zone2_weeks(conn).rows + zone2_months(conn).rows)


def test_runs_without_boundaries_say_nothing_about_the_zones(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-03", **ZONES)  # no boundaries saved: neither a break nor a new series
    add_run(conn, 3, "2026-11-10", **ZONES, **OLD_ZONES)
    assert not any(row.series_break for row in zone2_weeks(conn).rows)


def test_the_marker_needs_a_run_so_a_retest_week_with_cycling_only_is_not_marked(conn):
    anchor(conn)
    add_run(conn, 1, "2026-10-20", **ZONES, **OLD_ZONES)
    add_run(conn, 2, "2026-11-10", type_key="indoor_cycling", is_run=0, **RETEST_ZONES)
    assert not any(row.series_break for row in zone2_weeks(conn).rows)


# ---------------------------------------------------------------- the tables agree with each other


def test_every_zone_2_row_agrees_with_the_other_tables_and_the_tiles(conn):
    anchor(conn)
    add_run(conn, 1, "2026-11-17", duration=2830.0, **ZONES)
    mostly_zone_2 = dict(zone1_s=100.0, zone2_s=3725.0, zone3_s=100.0, zone4_s=50.0, zone5_s=0.0)
    add_run(conn, 2, "2026-10-20", duration=4000.0, **mostly_zone_2)
    built = dashboard.build(conn, WEDNESDAY)
    for plain, zone2 in zip(built.weeks.rows, built.zone2_weeks.rows, strict=True):
        assert (plain.label, plain.runs, plain.distance, plain.time) == (
            zone2.label, zone2.runs, zone2.distance, zone2.run_time)  # fmt: skip
        assert plain.no_data == zone2.no_data
    for plain, zone2 in zip(built.months.rows, built.zone2_months.rows, strict=True):
        assert (plain.label, plain.runs, plain.distance, plain.time) == (
            zone2.label, zone2.runs, zone2.distance, zone2.run_time)  # fmt: skip
    tiles_by_title = {tile.title: tile for tile in built.metric_tiles}
    assert tiles_by_title["Zone 2, this month"].value == built.zone2_months.rows[0].zone2
    assert tiles_by_title["Zone 2, last month"].value == built.zone2_months.rows[1].zone2
