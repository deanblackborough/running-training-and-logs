"""The figures a pack gives for a week, a month or the whole of it besides plain totals (M8)."""

import json
from datetime import date

import pytest

from runlog import dashboard, rollups
from runlog.export import build_pack, periods, render_json, render_markdown
from seed import ZONES_A, add_run, add_wellness, in_zones, make_long_log, save

TODAY = date(2026, 11, 22)  # a Sunday


def pack_of(conn, **choice):
    return build_pack(conn, today=TODAY, **({"weeks": 4} | choice))


def rows_of(conn, first, last):
    return rollups.load_activities(conn, first, last)


# ---------------------------------------------------------------- quality sessions


def run_with_zones(conn, z1, z2, z3, z4, z5, below=0, *, activity_id=1):
    """A run on 2026-11-20 with these seconds in the zones. Its duration is their sum."""
    total = z1 + z2 + z3 + z4 + z5 + below
    add_run(conn, activity_id, "2026-11-20", duration=float(total),
            **in_zones(z1, z2, z3, z4, z5, below=below))  # fmt: skip
    return conn.execute(
        "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()


@pytest.mark.parametrize(
    ("zones", "expected"),
    [
        ((0, 1200, 0, 600, 0), True),  # exactly 10 minutes and exactly a third
        ((0, 1200, 0, 599, 0), False),  # a second short of 10 minutes
        ((0, 1200, 0, 300, 300), True),  # zones 4 and 5 add together
        ((0, 3000, 0, 600, 0), False),  # 10 minutes, but only a sixth of the run
        ((0, 0, 0, 599, 0), False),  # all of it hard, but a second short of 10 minutes
        ((0, 0, 0, 300, 0), False),  # all of it hard, but only 5 minutes
        ((0, 0, 0, 3000, 0), True),
        ((600, 600, 600, 300, 0), False),
    ],
)
def test_a_quality_session_has_ten_minutes_and_a_third_in_zones_4_and_5(conn, zones, expected):
    assert periods.is_quality_session(run_with_zones(conn, *zones)) is expected


def test_time_with_no_heart_rate_reading_does_not_count_towards_the_share(conn):
    # 20 minutes of zone 4 in a run of 60 minutes, of which 25 minutes had no reading: the share
    # is of the 35 minutes measured, so 20 of 35 is more than a third.
    add_run(conn, 1, "2026-11-20", duration=3600.0,
            **in_zones(0, 600, 0, 1200, 0, below=0))  # fmt: skip
    row = conn.execute("SELECT * FROM activities").fetchone()
    assert periods.is_quality_session(row)


def test_a_run_without_zone_times_is_never_a_quality_session(conn):
    add_run(conn, 1, "2026-11-20")
    assert not periods.is_quality_session(conn.execute("SELECT * FROM activities").fetchone())


# ---------------------------------------------------------------- the longest run


def test_the_longest_run_is_the_greatest_distance(conn):
    add_run(conn, 1, "2026-11-16", distance=8000.0)
    add_run(conn, 2, "2026-11-18", distance=16200.0, duration=5400.0)
    add_run(conn, 3, "2026-11-20", distance=10000.0)
    longest = pack_of(conn).totals.longest_run
    assert (longest.date, longest.weekday, longest.distance_km, longest.duration) == (
        "2026-11-18",
        "Wed",
        16.2,
        "1:30:00",
    )


def test_with_a_tie_for_the_longest_run_the_earlier_one_is_named(conn):
    add_run(conn, 1, "2026-11-16", distance=10000.0)
    add_run(conn, 2, "2026-11-20", distance=10000.0)
    assert pack_of(conn).totals.longest_run.date == "2026-11-16"


def test_cross_training_is_never_the_longest_run(conn):
    add_run(conn, 1, "2026-11-16", distance=5000.0)
    add_run(conn, 2, "2026-11-18", type_key="hiking", is_run=0, distance=30000.0)
    assert pack_of(conn).totals.longest_run.distance_km == 5.0


def test_a_period_with_no_runs_has_no_longest_run(conn):
    assert pack_of(conn).totals.longest_run is None


# ---------------------------------------------------------------- the mix of easy and harder running


def test_the_mix_adds_up_to_a_hundred_and_matches_the_main_page(conn):
    run_with_zones(conn, 300, 1500, 900, 400, 100, below=200, activity_id=1)
    run_with_zones(conn, 100, 500, 1800, 700, 0, below=0, activity_id=2)
    mix = pack_of(conn).totals.easy_mix
    assert mix.easy_pct + mix.zone3_pct + mix.zone4_up_pct == pytest.approx(100, abs=0.2)
    period = rollups.totals(rows_of(conn, date(2026, 10, 26), TODAY), date(2026, 10, 26), TODAY)
    assert mix.easy_s == round(period.easy_s)
    assert mix.easy_pct == round(period.zone_percent(period.easy_s), 1)
    # and it is the number the Easy table of the dashboard shows for the same period
    assert f"{mix.easy_pct:.0f}%" == dashboard._easy_row(period, "x", None, []).easy_share


def test_easy_is_everything_below_the_top_of_zone_2(conn):
    run_with_zones(conn, 600, 1200, 600, 600, 0, below=300)
    mix = pack_of(conn).totals.easy_mix
    assert mix.easy_s == 300 + 600 + 1200  # below zone 1, zone 1 and zone 2
    assert mix.easy == "35:00"


def test_runs_without_zone_times_are_left_out_of_the_mix_not_counted_as_none(conn):
    run_with_zones(conn, 0, 1800, 0, 0, 0, activity_id=1)
    add_run(conn, 2, "2026-11-21", duration=3600.0)  # no zone times at all
    totals = pack_of(conn).totals
    assert totals.easy_mix.easy_pct == 100.0
    assert (totals.runs, totals.zones_runs) == (2, 1)


def test_no_zone_times_means_no_mix(conn):
    add_run(conn, 1, "2026-11-20")
    assert pack_of(conn).totals.easy_mix is None


def test_each_run_has_its_own_easy_share(conn):
    run_with_zones(conn, 300, 1500, 900, 300, 0, below=0)
    run = pack_of(conn).runs[0]
    assert (run.easy, run.easy_s, run.easy_pct) == ("30:00", 1800, 60.0)


# ---------------------------------------------------------------- ratings


def test_a_ratings_average_and_highest_are_over_the_runs_that_have_it(conn):
    for number, back in enumerate((2, 4, 3), start=1):
        add_run(conn, number, f"2026-11-{15 + number:02d}")
        save(conn, number, "back", num=back)
    add_run(conn, 4, "2026-11-20")  # no back rating at all: not a zero
    stat = next(s for s in pack_of(conn).totals.ratings if s.key == "back")
    assert (stat.runs, stat.average, stat.maximum) == (3, 3.0, 4)


def test_ratings_come_in_the_runners_order_and_unused_ones_are_left_out(conn):
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "achilles", num=1)
    save(conn, 1, "feel", num=4)
    assert [s.key for s in pack_of(conn).totals.ratings] == ["feel", "achilles"]


def test_a_rating_of_zero_counts_as_an_answer(conn):
    add_run(conn, 1, "2026-11-19")
    add_run(conn, 2, "2026-11-20")
    save(conn, 1, "achilles", num=0)
    save(conn, 2, "achilles", num=2)
    stat = pack_of(conn).totals.ratings[0]
    assert (stat.runs, stat.average, stat.maximum) == (2, 1.0, 2)


def test_the_watchs_answers_are_used_where_nothing_was_saved_but_never_over_a_saved_one(conn):
    add_run(conn, 1, "2026-11-19", watch_feel=100, watch_rpe=30)  # feel 5, effort 3
    add_run(conn, 2, "2026-11-20", watch_feel=100)  # feel 5 from the watch, but 2 saved
    save(conn, 2, "feel", num=2)
    stats = {s.key: s for s in pack_of(conn).totals.ratings}
    assert (stats["feel"].runs, stats["feel"].average, stats["feel"].maximum) == (2, 3.5, 5)
    assert (stats["rpe"].runs, stats["rpe"].average) == (1, 3.0)


def test_text_and_yes_no_values_have_no_average(conn):
    from runlog.enrichment import create_type

    create_type(conn, {"key": "race_day", "label": "Race day", "value_kind": "bool"})
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "race_day", num=1)
    save(conn, 1, "notes", text="felt good")
    assert pack_of(conn).totals.ratings == []


def test_a_number_type_is_averaged_too(conn):
    from runlog.enrichment import create_type

    create_type(conn, {"key": "temp", "label": "Temp", "value_kind": "number"})
    for number, degrees in enumerate((4, 9), start=1):
        add_run(conn, number, f"2026-11-{18 + number:02d}")
        save(conn, number, "temp", num=degrees)
    stat = pack_of(conn).totals.ratings[0]
    assert (stat.key, stat.average, stat.maximum) == ("temp", 6.5, 9)


def test_a_rating_of_a_run_outside_the_pack_is_not_counted(conn):
    """The last N runs can start part-way through a day: runs left out must stay out."""
    add_run(conn, 1, "2026-11-20", hour=6)
    add_run(conn, 2, "2026-11-20", hour=18)
    save(conn, 1, "back", num=9)
    save(conn, 2, "back", num=1)
    stat = build_pack(conn, last=1, today=TODAY).totals.ratings[0]
    assert (stat.runs, stat.maximum) == (1, 1)


# ---------------------------------------------------------------- wellness


def test_wellness_is_averaged_over_the_days_that_have_it(conn):
    add_run(conn, 1, "2026-11-20")
    add_wellness(conn, "2026-11-16", resting_hr=48, hrv=60, sleep_s=25200, sleep_score=70)
    add_wellness(conn, "2026-11-17", resting_hr=52, hrv=66, sleep_s=27000, sleep_score=80)
    week = pack_of(conn).weeks[-1].totals.wellness
    assert (week.resting_hr, week.hrv_ms, week.sleep_score) == (50, 63, 75)
    assert (week.sleep_s, week.sleep) == (26100, "7h15")
    assert (week.days, week.days_in_period) == (2, 7)


def test_a_day_with_only_some_figures_still_counts_for_those_it_has(conn):
    add_wellness(conn, "2026-11-16", resting_hr=48)
    conn.execute("UPDATE wellness_daily SET hrv_last_night = NULL, sleep_duration_s = NULL, "
                 "sleep_score = NULL")  # fmt: skip
    wellness = pack_of(conn).weeks[-1].totals.wellness
    assert (wellness.resting_hr, wellness.hrv_ms, wellness.sleep, wellness.sleep_score) == (
        48,
        None,
        None,
        None,
    )


def test_a_week_with_no_wellness_has_none_not_zeros(conn):
    add_run(conn, 1, "2026-11-20")
    assert pack_of(conn).weeks[-1].totals.wellness is None


def test_a_weeks_wellness_only_covers_the_days_of_the_week(conn):
    add_wellness(conn, "2026-11-15", resting_hr=70)  # the Sunday before
    add_wellness(conn, "2026-11-16", resting_hr=50)
    assert pack_of(conn).weeks[-1].totals.wellness.resting_hr == 50


def test_the_pack_total_covers_the_whole_window(conn):
    for day, bpm in (("2026-10-28", 44), ("2026-11-20", 52)):
        add_wellness(conn, day, resting_hr=bpm)
    wellness = pack_of(conn).totals.wellness
    assert (wellness.resting_hr, wellness.days, wellness.days_in_period) == (48, 2, 28)


# ---------------------------------------------------------------- a week and the whole pack


def test_a_weeks_figures_come_from_its_own_runs_and_the_total_from_all(conn):
    make_long_log(conn)
    pack = pack_of(conn, history_months=0)
    by_start = {week.week_start: week.totals for week in pack.weeks}
    assert by_start["2026-11-09"].quality_sessions == ["2026-11-10"]
    assert by_start["2026-11-09"].longest_run.date == "2026-11-14"
    assert by_start["2026-11-16"].longest_run.date == "2026-11-21"
    assert pack.totals.quality_sessions == ["2026-11-10"]
    assert pack.totals.longest_run.date == "2026-11-21"


def test_a_cross_training_only_week_has_no_run_figures(conn):
    add_run(conn, 1, "2026-11-18", type_key="indoor_cycling", is_run=0, distance=0.0)
    totals = pack_of(conn).weeks[-1].totals
    assert (totals.runs, totals.longest_run, totals.easy_mix, totals.ratings) == (0, None, None, [])
    assert totals.quality_sessions == []


def test_the_new_figures_are_in_the_json(conn):
    make_long_log(conn)
    data = json.loads(render_json(pack_of(conn)))
    totals = data["weeks"][2]["totals"]
    assert set(totals) >= {"easy_mix", "longest_run", "quality_sessions", "ratings", "wellness"}
    assert totals["easy_mix"].keys() == {
        "easy_s", "easy", "easy_pct", "zone3_pct", "zone4_up_pct",
    }  # fmt: skip
    assert totals["ratings"][0].keys() == {"key", "runs", "average", "maximum", "from_watch"}
    assert totals["wellness"].keys() >= {"days", "days_in_period", "resting_hr", "hrv_ms", "sleep"}


# ---------------------------------------------------------------- how they read in Markdown


def test_a_single_run_gets_no_highlights_or_rating_lines_but_the_mix_and_wellness(conn):
    run_with_zones(conn, 300, 1500, 900, 300, 0)
    save(conn, 1, "back", num=3)
    add_wellness(conn, "2026-11-20")
    text = render_markdown(pack_of(conn, weeks=1))
    totals = text.split("## Totals")[1].split("## Runs")[0]
    assert "Highlights:" not in totals and "Ratings:" not in totals
    assert "Mix: easy 30:00 (60%) · zone 3 30% · zones 4-5 10%" in totals
    assert "Wellness (daily averages): resting HR 50 · HRV 60 ms · sleep 7h13, score 75" in totals


def test_two_runs_get_the_highlights_and_the_ratings(conn):
    run_with_zones(conn, 0, 1200, 0, 600, 0, activity_id=1)
    run_with_zones(conn, 300, 1500, 900, 300, 0, activity_id=2)
    save(conn, 1, "back", num=3)
    save(conn, 2, "back", num=5)
    text = render_markdown(pack_of(conn, weeks=1))
    totals = text.split("## Totals")[1].split("## Runs")[0]
    assert "Highlights: longest run 8.00 km (Fri 2026-11-20, 30:00) · 1 quality session" in totals
    assert "(2026-11-20)" in totals
    assert "Ratings: back avg 4, max 5\n" in totals


def test_a_rating_given_for_only_some_runs_says_how_many(conn):
    run_with_zones(conn, 300, 1500, 900, 300, 0, activity_id=1)
    run_with_zones(conn, 300, 1500, 900, 300, 0, activity_id=2)
    save(conn, 1, "back", num=3)
    assert "back avg 3, max 3 (1 of 2 runs)" in render_markdown(pack_of(conn, weeks=1))


def test_many_quality_sessions_are_counted_not_listed(conn):
    for number in range(1, 9):
        add_run(conn, number, f"2026-11-{10 + number:02d}", duration=1800.0,
                **in_zones(0, 0, 0, 1800, 0, **ZONES_A))  # fmt: skip
    text = render_markdown(pack_of(conn, weeks=2))
    assert "8 quality sessions\n" in text and "8 quality sessions (" not in text
    assert [len(week.totals.quality_sessions) for week in pack_of(conn, weeks=2).weeks] == [5, 3]


def test_no_quality_sessions_is_said_so_when_zone_times_exist(conn):
    for number in (1, 2):
        run_with_zones(conn, 0, 1800, 0, 0, 0, activity_id=number)
    assert "no quality sessions" in render_markdown(pack_of(conn, weeks=1))


def test_quality_is_left_out_when_no_run_has_zone_times(conn):
    add_run(conn, 1, "2026-11-19")
    add_run(conn, 2, "2026-11-20")
    assert "quality" not in render_markdown(pack_of(conn, weeks=1)).split("## Totals")[1]


def test_quality_says_when_only_some_runs_could_be_judged(conn):
    run_with_zones(conn, 0, 0, 0, 1800, 0, activity_id=1)
    add_run(conn, 2, "2026-11-21")
    assert "1 quality session (2026-11-20) among the 1 runs with zone times" in render_markdown(
        pack_of(conn, weeks=1)
    )
