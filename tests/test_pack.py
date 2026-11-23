import json
from dataclasses import asdict
from datetime import date, timedelta

import pytest

from runlog.enrichment import create_type
from runlog.export import build_pack, render_json, render_markdown
from seed import GARMIN_NAME, add_laps, add_run, make_training_log, save, set_profile

TODAY = date(2026, 11, 22)  # a Sunday. With weeks=4 the window starts on 2026-10-26.


@pytest.fixture
def pack(conn):
    make_training_log(conn)
    return build_pack(conn, weeks=4, today=TODAY)


@pytest.fixture
def pack_conn(conn):
    """The made-up training log, ready for a test to build its own pack from."""
    make_training_log(conn)
    return conn


def run_on(pack, day):
    return next(run for run in pack.runs if run.date == day)


# ---------------------------------------------------------------- the window


def test_the_window_covers_whole_weeks_ending_today(conn):
    pack = build_pack(conn, weeks=8, today=TODAY)
    assert (pack.window_start, pack.window_end) == ("2026-09-28", "2026-11-22")
    assert (pack.selection.kind, pack.selection.label) == ("weeks", "last 8 weeks")
    assert len(pack.weeks) == 8  # a window of whole weeks, ending on a Sunday
    assert pack.generated_on == "2026-11-22"


def test_only_runs_inside_the_window_are_listed_oldest_first(pack):
    assert [run.date for run in pack.runs] == [
        "2026-11-01",
        "2026-11-12",
        "2026-11-15",
        "2026-11-20",
    ]


def test_the_first_and_last_days_of_the_window_are_included(conn):
    add_run(conn, 1, "2026-10-26")  # the first day
    add_run(conn, 2, "2026-10-25")  # the day before
    add_run(conn, 3, "2026-11-22")  # today
    add_run(conn, 4, "2026-11-23")  # tomorrow
    assert [r.date for r in build_pack(conn, weeks=4, today=TODAY).runs] == [
        "2026-10-26",
        "2026-11-22",
    ]


@pytest.mark.parametrize("weeks", [0, -1, 105])
def test_a_silly_number_of_weeks_is_refused(conn, weeks):
    with pytest.raises(ValueError, match="weeks"):
        build_pack(conn, weeks=weeks, today=TODAY)


def test_an_empty_log_gives_an_empty_pack(conn):
    pack = build_pack(conn, weeks=8, today=TODAY)
    assert pack.runs == [] and pack.other_activities == []
    assert (pack.totals.runs, pack.totals.distance_km, pack.totals.duration) == (0, 0, "0:00")


# ---------------------------------------------------------------- a run's numbers


def test_a_runs_numbers_are_rounded_for_reading(pack):
    run = run_on(pack, "2026-11-15")
    assert (run.weekday, run.distance_km, run.duration, run.pace) == ("Sun", 8.2, "47:10", "5:45")
    assert (run.avg_hr, run.max_hr) == (151, 170)
    assert (run.cadence_spm, run.elevation_gain_m, run.training_load) == (160, 55, 120)
    assert (run.aerobic_training_effect, run.anaerobic_training_effect) == (3.1, 0.4)


def test_missing_numbers_stay_missing_not_zero(conn):
    add_run(conn, 1, "2026-11-20", distance=0.0, duration=None, avg_hr=None, max_hr=None)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.distance_km is None and run.pace is None and run.duration == ""
    assert (run.avg_hr, run.cadence_spm, run.training_load) == (None, None, None)


def test_there_is_no_pace_for_a_very_short_distance(conn):
    add_run(conn, 1, "2026-11-20", distance=60.0, duration=30.0)
    assert build_pack(conn, weeks=4, today=TODAY).runs[0].pace is None


# ---------------------------------------------------------------- ratings and notes


def test_ratings_come_in_type_order_and_the_title_is_kept_apart(pack):
    run = run_on(pack, "2026-11-15")
    assert run.title == "Hill reps by the canal"
    assert [entry.key for entry in run.entries] == ["notes", "feel", "rpe", "back", "achilles"]


def test_a_rating_of_zero_is_kept_because_it_is_a_real_answer(pack):
    entries = {entry.key: entry for entry in run_on(pack, "2026-11-15").entries}
    assert entries["achilles"].value == 0 and entries["achilles"].kind == "scale"
    assert entries["back"].value == 4 and entries["back"].note == "from km 5"
    assert isinstance(entries["feel"].value, int)  # 3, not 3.0


def test_every_kind_of_value_is_carried_across(conn):
    create_type(conn, {"key": "temp", "label": "Temp", "value_kind": "number"})
    create_type(conn, {"key": "race_day", "label": "Race day", "value_kind": "bool"})
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "temp", num=-3.5)
    save(conn, 1, "race_day", num=0)
    save(conn, 1, "notes", text="legs heavy")
    entries = {
        e.key: (e.kind, e.value) for e in build_pack(conn, weeks=4, today=TODAY).runs[0].entries
    }
    assert entries == {
        "notes": ("text", "legs heavy"),
        "temp": ("number", -3.5),
        "race_day": ("bool", False),
    }


def test_a_run_has_one_of_three_note_states(pack):
    assert run_on(pack, "2026-11-01").notes_status == "before_notes_started"
    assert run_on(pack, "2026-11-12").notes_status == "not_recorded"
    assert run_on(pack, "2026-11-15").notes_status == "recorded"


def test_a_run_with_only_a_title_counts_as_having_notes(conn):
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 1, "2026-11-12")
    save(conn, 1, "title", text="Just a title")
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.notes_status == "recorded" and run.entries == []


def test_feel_and_effort_do_not_count_as_notes(conn):
    """Plan D25: they come from the watch, so a run with only those has not been given notes."""
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 1, "2026-11-12")
    save(conn, 1, "feel", num=4)
    save(conn, 1, "rpe", num=5)
    pack = build_pack(conn, weeks=4, today=TODAY)
    assert pack.runs[0].notes_status == "not_recorded"
    assert [e.key for e in pack.runs[0].entries] == ["feel", "rpe"]  # still shown
    assert pack.totals.runs_with_notes == 0


@pytest.mark.parametrize("key, kind", [("title", "text"), ("notes", "text"), ("back", "num"),
                                       ("achilles", "num")])  # fmt: skip
def test_every_other_saved_value_counts_as_a_note(conn, key, kind):
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 1, "2026-11-12")
    save(conn, 1, key, **({"text": "x"} if kind == "text" else {"num": 0}))
    pack = build_pack(conn, weeks=4, today=TODAY)
    assert pack.runs[0].notes_status == "recorded" and pack.totals.runs_with_notes == 1


def test_a_type_added_later_counts_as_a_note_and_is_named(conn):
    create_type(conn, {"key": "hamstring", "label": "Hamstring", "value_kind": "scale",
                       "scale_min": "0", "scale_max": "10"})  # fmt: skip
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 1, "2026-11-12")
    save(conn, 1, "hamstring", num=3)
    pack = build_pack(conn, weeks=4, today=TODAY)
    assert pack.runs[0].notes_status == "recorded"
    assert pack.notes_types == ["title", "notes", "back", "achilles", "hamstring"]


def test_retired_types_are_not_named_as_notes(conn):
    conn.execute("UPDATE enrichment_types SET active = 0 WHERE key = 'achilles'")
    conn.commit()
    assert build_pack(conn, weeks=4, today=TODAY).notes_types == ["title", "notes", "back"]


def test_the_legend_marks_where_each_type_comes_from(conn):
    add_run(conn, 1, "2026-11-12")
    sources = {item.key: item.source for item in build_pack(conn, weeks=4, today=TODAY).legend}
    assert sources == {"notes": "runner", "feel": "watch", "rpe": "watch", "back": "runner",
                       "achilles": "runner"}  # fmt: skip


def test_before_any_notes_are_recorded_no_run_is_flagged_as_missing_them(conn):
    add_run(conn, 1, "2026-11-12")
    assert build_pack(conn, weeks=4, today=TODAY).runs[0].notes_status == "before_notes_started"


# ---------------------------------------------------------------- the watch's own answers


def test_the_watchs_answers_are_offered_where_nothing_is_saved(pack):
    assert run_on(pack, "2026-11-20").watch_suggestions == {"feel": 3, "rpe": 4}


def test_a_saved_value_replaces_the_watchs_answer_for_that_rating_only(conn):
    add_run(conn, 1, "2026-11-20", watch_feel=50, watch_rpe=40)
    save(conn, 1, "feel", num=5)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.watch_suggestions == {
        "rpe": 4
    }  # the saved feel wins; the effort is still the watch's


def test_no_watch_answer_means_no_suggestion(pack):
    assert run_on(pack, "2026-11-15").watch_suggestions == {}
    assert run_on(pack, "2026-11-12").watch_suggestions == {}


# ---------------------------------------------------------------- laps


def test_laps_carry_their_own_pace_and_heart_rate(pack):
    laps = run_on(pack, "2026-11-15").laps
    assert [(lap.number, lap.pace, lap.avg_hr, lap.partial) for lap in laps] == [
        (1, "6:00", 140, False),
        (2, "5:40", 150, False),
        (3, "5:50", 155, False),
        (4, "5:50", 150, True),
    ]
    assert laps[3].distance_km == 0.7 and laps[3].duration == "4:05"


def test_a_leftover_lap_of_a_few_metres_is_left_out_but_a_real_one_is_kept(conn):
    add_run(conn, 1, "2026-11-19")
    add_laps(conn, 1, (1000.0, 360.0, 140, False), (9.0, 4.0, 150, True))
    add_run(conn, 2, "2026-11-20")
    add_laps(conn, 2, (1000.0, 360.0, 140, False), (99.0, 40.0, 150, True))
    add_run(conn, 3, "2026-11-21")
    add_laps(conn, 3, (1000.0, 360.0, 140, False), (100.0, 40.0, 150, True))
    laps = {run.date: run.laps for run in build_pack(conn, weeks=4, today=TODAY).runs}
    assert len(laps["2026-11-19"]) == 1  # 9 m: dropped
    assert len(laps["2026-11-20"]) == 1  # 99 m: dropped
    assert len(laps["2026-11-21"]) == 2  # 100 m: kept


def test_a_run_without_laps_has_an_empty_list(pack):
    assert run_on(pack, "2026-11-12").laps == []


def test_each_lap_carries_its_climb(conn):
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (1000.0, 360.0, 140, False, 12.4), (1000.0, 350.0, 150, False, 0.0),
             (1000.0, 350.0, 150, False))  # fmt: skip
    laps = build_pack(conn, weeks=4, today=TODAY).runs[0].laps
    assert [lap.climb_m for lap in laps] == [12, 0, None]  # none recorded is not zero


# ---------------------------------------------------------------- time in zones


ZONES = dict(zone1_s=130.0, zone2_s=860.0, zone3_s=1205.0, zone4_s=510.0, zone5_s=45.0)


def test_a_run_has_its_time_in_each_zone_and_the_rest_below_zone_1(conn):
    add_run(conn, 1, "2026-11-20", duration=2830.0, **ZONES)  # zones add up to 2750 s
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert [(z.zone, z.seconds, z.time) for z in run.zones] == [
        (1, 130, "2:10"),
        (2, 860, "14:20"),
        (3, 1205, "20:05"),
        (4, 510, "8:30"),
        (5, 45, "0:45"),
    ]
    assert (run.below_zone1_s, run.below_zone1) == (80, "1:20")


def test_a_run_whose_zones_fill_it_exactly_has_nothing_below_zone_1(conn):
    add_run(conn, 1, "2026-11-20", duration=2750.0, **ZONES)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert (run.below_zone1_s, run.below_zone1) == (None, None)


def test_with_the_exact_time_below_zone_1_the_pack_says_so_and_lists_the_dropout_apart(conn):
    # 2750 s in the five zones and 20 s exactly below zone 1: the other 60 s had no reading.
    add_run(conn, 1, "2026-11-20", duration=2830.0, below_zone1_s=20.0, **ZONES)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert (run.below_zone1_s, run.below_zone1) == (20, "0:20")
    assert (run.no_reading_s, run.no_reading) == (60, "1:00")


def test_without_the_exact_figure_nothing_is_said_about_a_dropout(conn):
    add_run(conn, 1, "2026-11-20", duration=2830.0, **ZONES)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert (run.below_zone1_s, run.no_reading_s, run.no_reading) == (80, None, None)


def test_a_run_with_no_zone_times_has_none_not_five_zeros(conn):
    add_run(conn, 1, "2026-11-20")
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.zones == [] and run.below_zone1 is None


# ---------------------------------------------------------------- running and walking


def test_a_run_has_its_running_walking_and_standing_time(conn):
    add_run(conn, 1, "2026-11-20", duration=2830.0, run_s=2480.0, walk_s=350.0, stand_s=3.0,
            run_distance_m=7800.0, walk_distance_m=400.0)  # fmt: skip
    split = build_pack(conn, weeks=4, today=TODAY).runs[0].run_walk
    assert (split.running, split.walking, split.standing) == ("41:20", "5:50", "0:03")
    assert (split.running_km, split.walking_km) == (7.8, 0.4)
    assert split.running_pace == "5:18"  # the pace with the walking left out


def test_a_run_with_no_walking_at_all_has_zero_walking_time(conn):
    add_run(conn, 1, "2026-11-20", run_s=2700.0, walk_s=0.0, stand_s=0.0, run_distance_m=8000.0,
            walk_distance_m=0.0)  # fmt: skip
    split = build_pack(conn, weeks=4, today=TODAY).runs[0].run_walk
    assert (split.walking, split.walking_s, split.walking_km) == ("0:00", 0, None)


def test_a_run_with_no_split_has_none_rather_than_all_running(conn):
    add_run(conn, 1, "2026-11-20")
    assert build_pack(conn, weeks=4, today=TODAY).runs[0].run_walk is None


# ---------------------------------------------------------------- choosing what to export


def test_the_last_run_is_just_the_most_recent_run(pack_conn):
    conn = pack_conn
    pack = build_pack(conn, last=1, today=TODAY)
    assert [run.date for run in pack.runs] == ["2026-11-20"]
    assert (pack.selection.kind, pack.selection.label) == ("last_runs", "last run")
    assert (pack.window_start, pack.window_end) == ("2026-11-20", "2026-11-22")


def test_the_last_few_runs_start_from_the_oldest_of_them(pack_conn):
    pack = build_pack(pack_conn, last=2, today=TODAY)
    assert [run.date for run in pack.runs] == ["2026-11-15", "2026-11-20"]
    assert pack.selection.label == "last 2 runs"
    assert pack.window_start == "2026-11-15"


def test_cross_training_since_the_oldest_of_the_last_runs_is_included(pack_conn):
    pack = build_pack(pack_conn, last=2, today=TODAY)
    assert [a.date for a in pack.other_activities] == ["2026-11-16"]  # the indoor cycling
    pack = build_pack(pack_conn, last=1, today=TODAY)
    assert pack.other_activities == []  # it was before the last run


def test_asking_for_more_runs_than_there_are_gives_all_of_them_and_says_how_many(pack_conn):
    pack = build_pack(pack_conn, last=50, today=TODAY)
    assert len(pack.runs) == 5  # the six activities include one that isn't a run
    assert pack.selection.label == "last 5 runs"
    assert pack.window_start == "2026-01-01"


def test_runs_after_today_are_not_the_last_runs(pack_conn):
    add_run(pack_conn, 77, "2026-11-25")
    assert [r.date for r in build_pack(pack_conn, last=1, today=TODAY).runs] == ["2026-11-20"]


def test_two_runs_on_one_day_are_told_apart_when_asking_for_the_last_one(conn):
    add_run(conn, 1, "2026-11-20", hour=7, distance=5000.0)
    add_run(conn, 2, "2026-11-20", hour=18, distance=10000.0)
    pack = build_pack(conn, last=1, today=TODAY)
    assert [run.distance_km for run in pack.runs] == [10.0]  # only the evening run
    assert pack.totals.runs == 1 and pack.weeks[0].totals.runs == 1  # and the totals agree


def test_the_last_run_with_no_runs_at_all_is_an_empty_pack(conn):
    pack = build_pack(conn, last=1, today=TODAY)
    assert pack.runs == [] and pack.totals.runs == 0
    assert pack.selection.label == "last 0 runs"


def test_everything_since_a_date_includes_that_day(conn):
    add_run(conn, 1, "2026-11-09")
    add_run(conn, 2, "2026-11-08")
    pack = build_pack(conn, since=date(2026, 11, 9), today=TODAY)
    assert [run.date for run in pack.runs] == ["2026-11-09"]
    assert (pack.window_start, pack.window_end) == ("2026-11-09", "2026-11-22")
    assert (pack.selection.kind, pack.selection.label) == ("since", "since 2026-11-09")


def test_since_today_is_just_today(conn):
    add_run(conn, 1, "2026-11-22")
    add_run(conn, 2, "2026-11-21")
    assert [r.date for r in build_pack(conn, since=TODAY, today=TODAY).runs] == ["2026-11-22"]


@pytest.mark.parametrize(
    ("choice", "message"),
    [
        ({"since": date(2026, 11, 23)}, "future"),
        ({"since": date(2024, 11, 1)}, "104 weeks"),
        ({"last": 0}, "last"),
        ({"last": 501}, "last"),
        ({}, "exactly one"),
        ({"weeks": 4, "last": 2}, "exactly one"),
        ({"last": 2, "since": date(2026, 11, 1)}, "exactly one"),
    ],
)
def test_a_bad_or_ambiguous_choice_is_refused(conn, choice, message):
    with pytest.raises(ValueError, match=message):
        build_pack(conn, today=TODAY, **choice)


def test_since_can_reach_back_as_far_as_the_longest_weeks_choice(conn):
    oldest = TODAY - timedelta(days=104 * 7 - 1)
    assert build_pack(conn, since=oldest, today=TODAY).window_start == oldest.isoformat()
    with pytest.raises(ValueError, match="104 weeks"):
        build_pack(conn, since=oldest - timedelta(days=1), today=TODAY)


# ---------------------------------------------------------------- weeks and their totals


def test_runs_are_grouped_into_monday_to_sunday_weeks_with_their_own_totals(pack):
    assert [(w.week_start, w.week_end, w.totals.runs) for w in pack.weeks] == [
        ("2026-10-26", "2026-11-01", 1),
        ("2026-11-02", "2026-11-08", 0),
        ("2026-11-09", "2026-11-15", 2),
        ("2026-11-16", "2026-11-22", 1),
    ]
    assert [r.date for r in pack.weeks[2].runs] == ["2026-11-12", "2026-11-15"]


def test_a_weeks_totals_add_up_its_runs(pack):
    week = pack.weeks[2]  # 5 km and 8.2 km
    assert (week.totals.distance_km, week.totals.duration) == (13.2, "1:12:10")
    assert week.totals.avg_pace == "5:28"
    assert week.totals.climb_m == 55
    assert week.totals.runs_with_notes == 1


def test_a_weeks_other_activities_sit_under_that_week(pack):
    assert [len(w.other_activities) for w in pack.weeks] == [0, 0, 0, 1]
    assert (pack.weeks[3].totals.other_activities, pack.weeks[3].totals.other_duration) == (
        1,
        "16:51",
    )


def test_the_packs_totals_are_the_weeks_added_together(pack):
    assert pack.totals.runs == sum(w.totals.runs for w in pack.weeks) == 4
    assert pack.totals.duration_s == sum(w.totals.duration_s for w in pack.weeks)


def test_a_week_totals_zones_and_split_add_up_the_runs_that_have_them(conn):
    add_run(conn, 1, "2026-11-17", duration=2750.0, run_s=2400.0, walk_s=350.0, stand_s=0.0,
            run_distance_m=7000.0, walk_distance_m=500.0, **ZONES)  # fmt: skip
    add_run(conn, 2, "2026-11-19", duration=1500.0, run_s=1500.0, walk_s=0.0, stand_s=0.0,
            run_distance_m=4000.0, walk_distance_m=0.0, **ZONES)  # fmt: skip
    add_run(conn, 3, "2026-11-20")  # no zones and no split
    week = build_pack(conn, weeks=1, today=TODAY).weeks[0]
    assert week.totals.runs == 3
    assert (week.totals.run_walk_runs, week.totals.zones_runs) == (2, 2)
    split = week.totals.run_walk
    assert (split.running, split.walking, split.running_km) == ("1:05:00", "5:50", 11.0)
    assert [z.seconds for z in week.totals.zones] == [260, 1720, 2410, 1020, 90]


def test_a_week_with_no_zone_or_split_data_has_none_of_it(pack):
    totals = pack.weeks[2].totals
    assert totals.run_walk is None and totals.zones == []


def test_a_week_cut_short_at_the_start_or_end_is_labelled(conn):
    midweek = build_pack(conn, since=date(2026, 11, 12), today=date(2026, 11, 19))
    first, second = midweek.weeks
    assert first.partial == "from Thu 2026-11-12"
    assert (first.counted_from, first.counted_to) == ("2026-11-12", "2026-11-15")
    assert second.partial == "so far"
    assert (second.week_start, second.counted_to) == ("2026-11-16", "2026-11-19")


def test_a_whole_week_is_not_labelled(pack):
    assert [w.partial for w in pack.weeks] == [None, None, None, None]


def test_a_single_cut_short_week_is_labelled_with_both_ends(conn):
    pack = build_pack(conn, since=date(2026, 11, 18), today=date(2026, 11, 19))
    assert pack.weeks[0].partial == "Wed 2026-11-18 to Thu 2026-11-19"


def test_only_the_days_inside_the_window_count_towards_a_cut_week(conn):
    add_run(conn, 1, "2026-11-10")  # before the window, in the same week
    add_run(conn, 2, "2026-11-13", distance=5000.0)
    pack = build_pack(conn, since=date(2026, 11, 12), today=TODAY)
    assert pack.weeks[0].totals.runs == 1 and pack.weeks[0].totals.distance_km == 5.0


def test_the_packs_week_totals_are_the_main_pages_week_totals(conn):
    from runlog import rollups

    make_training_log(conn)
    pack = build_pack(conn, weeks=4, today=TODAY)
    rows = rollups.load_activities(conn, date(2026, 10, 26), TODAY)
    for week, period in zip(
        pack.weeks, rollups.weeks(rows, date(2026, 10, 26), TODAY), strict=True
    ):
        assert week.totals.runs == period.runs
        assert week.totals.distance_km == round(period.distance_m / 1000, 1)
        assert week.totals.duration_s == period.duration_s


# ---------------------------------------------------------------- other activities and totals


def test_other_activities_get_one_short_entry_each(pack):
    [other] = pack.other_activities
    assert (other.date, other.weekday, other.type) == ("2026-11-16", "Mon", "indoor_cycling")
    assert (other.duration, other.avg_hr, other.distance_km) == ("16:51", 111, None)


def test_totals(pack):
    totals = pack.totals
    assert totals.runs == 4 and totals.other_activities == 1
    assert totals.distance_km == 30.2  # 10 + 5 + 8.2 + 6.99
    assert totals.duration_s == 3600 + 1500 + 2830 + 2725 and totals.duration == "2:57:35"
    assert totals.runs_with_notes == 1


# ---------------------------------------------------------------- the legend


def test_the_legend_explains_each_rating_but_not_the_title(pack):
    legend = {item.key: item for item in pack.legend}
    assert list(legend) == ["notes", "feel", "rpe", "back", "achilles"]
    assert (legend["feel"].scale_min, legend["feel"].scale_max) == (1, 5)
    assert legend["achilles"].hint == "0 = no pain, 10 = unable to run"
    assert legend["notes"].kind == "text" and not legend["notes"].retired


def test_a_retired_type_is_explained_only_if_it_appears_in_the_pack(conn):
    from runlog.enrichment import update_type

    make_training_log(conn)
    back_id = conn.execute("SELECT id FROM enrichment_types WHERE key = 'back'").fetchone()[0]
    update_type(conn, back_id, {"label": "Back", "scale_min": "0", "scale_max": "10"})  # retire it
    legend = {item.key: item for item in build_pack(conn, weeks=4, today=TODAY).legend}
    assert legend["back"].retired  # run 3 still has a back value

    only_old = build_pack(conn, weeks=1, today=TODAY)  # a window without run 3
    assert "back" not in {item.key for item in only_old.legend}


# ---------------------------------------------------------------- athlete and data notes


def test_the_athlete_section_has_only_what_is_set(conn):
    assert build_pack(conn, weeks=4, today=TODAY).athlete == {}
    set_profile(
        conn,
        max_hr="177",
        lthr="156",
        hr_zone1_floor="98",
        hr_zone2_floor="123",
        hr_zone_method="HR_RESERVE",
    )
    assert build_pack(conn, weeks=4, today=TODAY).athlete == {
        "max_hr_bpm": 177,
        "lactate_threshold_hr_bpm": 156,
        "heart_rate_zones": [{"zone": 1, "starts_at_bpm": 98}, {"zone": 2, "starts_at_bpm": 123}],
        "heart_rate_zone_method": "HR_RESERVE",
    }


def test_data_notes_say_when_notes_started_and_add_the_runners_own(conn):
    set_profile(
        conn,
        enrichment_start_date="2026-11-22",
        data_notes="From 2026-11-22 my watch records 3D distance.\n\n  And   I changed shoes ",
    )
    notes = build_pack(conn, weeks=4, today=TODAY).data_notes
    assert (
        "started recording notes (title, notes, back, achilles) on 2026-11-22" in notes[0]
        and "not zero" in notes[0]
    )
    assert notes[1:] == ["From 2026-11-22 my watch records 3D distance.", "And I changed shoes"]


def test_data_notes_say_so_when_nothing_has_been_recorded_yet(conn):
    assert (
        "has not recorded any notes (title, notes, back, achilles) for any run yet"
        in build_pack(conn, weeks=4, today=TODAY).data_notes[0]
    )


# ---------------------------------------------------------------- privacy


def test_garmins_own_names_never_reach_the_pack_in_either_format(conn):
    make_training_log(conn)
    pack = build_pack(conn, weeks=4, today=TODAY)
    for text in (render_markdown(pack), render_json(pack)):
        assert GARMIN_NAME not in text and "Sandwell" not in text


def field_names(value):
    """Every key used anywhere in a nested JSON structure."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from field_names(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from field_names(inner)


def test_no_id_location_or_name_fields_exist_anywhere_in_the_json(conn):
    make_training_log(conn)
    names = set(field_names(json.loads(render_json(build_pack(conn, weeks=4, today=TODAY)))))
    exact = {"id", "activity_id", "garmin_activity_id", "name", "garmin_name", "activity_name"}
    assert not names & exact, names & exact
    for word in (
        "garmin",
        "latitude",
        "longitude",
        "gps",
        "position",
        "owner",
        "image",
        "serial",
        "url",
    ):
        assert not [name for name in names if word in name.lower()], word


def test_garmins_activity_ids_never_appear(conn):
    add_run(conn, 987654321, "2026-11-20")
    add_laps(conn, 987654321, (1000.0, 360.0, 140, False))
    pack = build_pack(conn, weeks=4, today=TODAY)
    assert len(pack.runs) == 1  # the run is there...
    for text in (render_markdown(pack), render_json(pack)):
        assert "987654321" not in text  # ...but its id is not


def test_a_title_the_runner_typed_does_appear_because_it_is_their_own_words(conn):
    make_training_log(conn)
    assert "Hill reps by the canal" in render_markdown(build_pack(conn, weeks=4, today=TODAY))


def test_the_pack_is_one_object_both_formats_agree(conn):
    make_training_log(conn)
    pack = build_pack(conn, weeks=4, today=TODAY)
    data = json.loads(render_json(pack))
    assert data == json.loads(json.dumps(asdict(pack)))
    markdown = render_markdown(pack)
    for run in [run for week in data["weeks"] for run in week["runs"]]:
        assert run["date"] in markdown
        if run["distance_km"]:
            assert f"{run['distance_km']:.2f} km" in markdown
        if run["pace"]:
            assert f"{run['pace']}/km" in markdown
