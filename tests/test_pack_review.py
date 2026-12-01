"""What the pack gained after an outside reader went through it (M11).

The reader could not tell a day off from a missing export, read "notes on 4 of 5 runs" as four
runs with text, had no "What is missing from the data" section, could not tell which zone ranges a
run had, read the first minute of a step down as a failed step, and was not told what load is.
Every value here is made up.
"""

import json
from datetime import date

import pytest

from runlog import workouts
from runlog.enrichment import create_type
from runlog.export import build_pack, render_json, render_markdown
from seed import (
    ZONES_A,
    ZONES_B,
    add_laps,
    add_run,
    add_workout,
    in_zones,
    plan_lap,
    plan_step,
    save,
    set_profile,
)

TODAY = date(2026, 11, 22)  # a Sunday


def pack_of(conn, **choice):
    return build_pack(conn, today=TODAY, **({"weeks": 4} | choice))


def markdown_of(conn, **choice):
    return render_markdown(pack_of(conn, **choice))


def section(text, heading):
    """The lines under a `## heading`, up to the blank line that ends them."""
    return text.split(f"## {heading}\n")[1].split("\n\n")[0].splitlines()


# ---------------------------------------------------------------- what is missing from the data


def complete_log(conn):
    """One run with everything the checks look for, and wellness for each day of the week."""
    add_run(conn, 1, "2026-11-20", run_s=2400.0, walk_s=300.0, stand_s=0.0,
            run_distance_m=7500.0, walk_distance_m=500.0,
            **in_zones(300, 1500, 800, 100, 0, **ZONES_A))  # fmt: skip
    add_laps(conn, 1, (1000.0, 330.0, 150, False, 5.0))
    for day in range(16, 23):
        conn.execute(
            "INSERT INTO wellness_daily (date, resting_hr) VALUES (?, 50)", (f"2026-11-{day}",)
        )
    conn.commit()


def test_the_missing_section_is_always_there_and_says_when_it_found_no_gap(conn):
    complete_log(conn)
    lines = section(markdown_of(conn, weeks=1), "What is missing from the data")
    assert len(lines) == 2  # no gap was found in what it checks, and what it never records
    assert lines[0].startswith("- No gaps found in what the app holds for these runs")
    assert lines[1].startswith("- Not recorded, or not in this pack")


def test_it_comes_after_the_data_notes_and_before_the_athlete(conn):
    set_profile(conn, max_hr="177")
    add_run(conn, 1, "2026-11-20")
    headings = [line for line in markdown_of(conn).splitlines() if line.startswith("## ")]
    assert headings.index("## What is missing from the data") == headings.index("## Data notes") + 1
    assert headings.index("## Athlete") == headings.index("## What is missing from the data") + 1


def test_what_the_app_never_records_is_named(conn):
    complete_log(conn)
    line = section(markdown_of(conn, weeks=1), "What is missing from the data")[1]
    for item in (
        "shoes",
        "the route",
        "fuel and drink",
        "the weather and temperature",
        "stretching, mobility and strength work",
        "time spent sitting or driving",
        "all-day measures other than steps",
    ):
        assert item in line
    assert "coordinates are left out on purpose" in line


def test_a_gap_that_is_found_is_still_listed_before_the_never_recorded_line(conn):
    add_run(conn, 1, "2026-11-20")  # no zone times, no run and walk split, no laps
    lines = section(markdown_of(conn), "What is missing from the data")
    assert lines[0].startswith("- Zone times are missing for 1 of 1 runs")
    assert lines[-1].startswith("- Not recorded, or not in this pack")
    assert not any("No gaps found" in line for line in lines)


def test_a_type_for_something_on_the_list_takes_it_off_the_list(conn):
    create_type(conn, {"key": "weather", "label": "Weather", "value_kind": "text"})
    add_run(conn, 1, "2026-11-20")
    pack = pack_of(conn)
    assert not any("weather" in item for item in pack.not_recorded)
    assert any("shoes" in item for item in pack.not_recorded)  # the rest stay


def test_a_retired_type_does_not_count_as_recording_it(conn):
    type_id = create_type(conn, {"key": "weather", "label": "Weather", "value_kind": "text"})
    conn.execute("UPDATE enrichment_types SET active = 0 WHERE id = ?", (type_id,))
    conn.commit()
    add_run(conn, 1, "2026-11-20")
    assert any("weather" in item for item in pack_of(conn).not_recorded)


def test_the_json_carries_both_lists(conn):
    add_run(conn, 1, "2026-11-20")
    data = json.loads(render_json(pack_of(conn)))
    assert isinstance(data["missing_data"], list) and isinstance(data["not_recorded"], list)
    assert "shoes" in data["not_recorded"]


# ---------------------------------------------------------------- ratings and text


def counts(conn, **choice):
    totals = pack_of(conn, **choice).totals
    return totals.runs_with_notes, totals.runs_with_ratings, totals.runs_with_text


def test_back_and_achilles_scores_are_ratings_not_text(conn):
    """The reported case: notes on 4 of 5 runs, and no text on any."""
    for number in range(1, 6):
        add_run(conn, number, f"2026-11-{15 + number:02d}")
    for number in range(1, 5):
        save(conn, number, "back", num=0)
        save(conn, number, "achilles", num=1)
    assert counts(conn) == (4, 4, 0)
    text = markdown_of(conn)
    assert "on 4 of 5 runs (ratings on 4, text on 0)" in text


def test_a_title_or_notes_is_text(conn):
    add_run(conn, 1, "2026-11-16")
    add_run(conn, 2, "2026-11-17")
    save(conn, 1, "title", text="Hills")
    save(conn, 2, "notes", text="windy")
    assert counts(conn) == (2, 0, 2)


def test_a_run_with_both_is_in_both_counts_and_in_the_total_once(conn):
    add_run(conn, 1, "2026-11-16")
    save(conn, 1, "title", text="Hills")
    save(conn, 1, "back", num=3)
    assert counts(conn) == (1, 1, 1)


def test_the_watchs_questions_are_neither_ratings_nor_text_of_the_runner(conn):
    add_run(conn, 1, "2026-11-16", watch_feel=50)
    add_run(conn, 2, "2026-11-17")
    save(conn, 2, "feel", num=4)  # the runner confirmed feel: still not a note (D25)
    assert counts(conn) == (0, 0, 0)


def test_a_new_number_type_counts_as_ratings_and_a_new_text_type_as_text(conn):
    create_type(conn, {"key": "temp", "label": "Temperature", "value_kind": "number"})
    create_type(conn, {"key": "route", "label": "Route", "value_kind": "text"})
    add_run(conn, 1, "2026-11-16")
    add_run(conn, 2, "2026-11-17")
    save(conn, 1, "temp", num=4)
    save(conn, 2, "route", text="canal")
    assert counts(conn) == (2, 1, 1)


def test_a_week_and_a_month_of_history_count_the_same_way(conn):
    add_run(conn, 1, "2026-10-10")  # before the window: in the history
    save(conn, 1, "title", text="Old one")
    save(conn, 1, "back", num=2)
    add_run(conn, 2, "2026-11-17")
    save(conn, 2, "back", num=1)
    pack = pack_of(conn, history_months=2)
    (october,) = [m for m in pack.history if m.month == "2026-10"]
    assert (october.totals.runs_with_notes, october.totals.runs_with_ratings,
            october.totals.runs_with_text) == (1, 1, 1)  # fmt: skip
    week = next(w for w in pack.weeks if w.runs)
    assert (week.totals.runs_with_notes, week.totals.runs_with_ratings,
            week.totals.runs_with_text) == (1, 1, 0)  # fmt: skip


def test_the_guide_says_what_ratings_and_text_are(conn):
    add_run(conn, 1, "2026-11-20")
    guide = " ".join(pack_of(conn).reading_guide)
    assert "ratings are the numbers among them" in guide and "text is the words" in guide


# ---------------------------------------------------------------- how many ratings are the watch's


def ratings_line(conn):
    return next(line for line in markdown_of(conn).splitlines() if line.startswith("Ratings:"))


def test_a_rating_says_how_many_of_its_values_are_the_watchs(conn):
    for number in (1, 2, 3):
        add_run(conn, number, f"2026-11-{15 + number:02d}", watch_feel=75 if number == 3 else None)
    save(conn, 1, "feel", num=3)
    save(conn, 2, "feel", num=4)
    stat = next(s for s in pack_of(conn).totals.ratings if s.key == "feel")
    assert (stat.runs, stat.from_watch, stat.average) == (3, 1, 3.7)  # 3, 4 and the watch's 4
    assert "feel avg 3.7, max 4 (1 from the watch)" in ratings_line(conn)


def test_a_figure_made_only_of_the_watchs_answers_says_so(conn):
    add_run(conn, 1, "2026-11-16", watch_rpe=40)
    add_run(conn, 2, "2026-11-17", watch_rpe=30)
    assert "rpe avg 3.5, max 4 (all from the watch)" in ratings_line(conn)


def test_the_basis_lists_how_many_runs_then_how_many_from_the_watch(conn):
    add_run(conn, 1, "2026-11-16", watch_rpe=40)
    add_run(conn, 2, "2026-11-17", watch_rpe=30)
    add_run(conn, 3, "2026-11-18")
    assert "rpe avg 3.5, max 4 (2 of 3 runs, all from the watch)" in ratings_line(conn)


def test_a_saved_value_is_not_counted_as_the_watchs_even_when_the_watch_has_one(conn):
    add_run(conn, 1, "2026-11-16", watch_rpe=40)
    add_run(conn, 2, "2026-11-17")
    save(conn, 1, "rpe", num=7)
    save(conn, 2, "rpe", num=5)
    stat = next(s for s in pack_of(conn).totals.ratings if s.key == "rpe")
    assert (stat.average, stat.from_watch) == (6.0, 0)
    assert "from the watch" not in ratings_line(conn)


def test_a_rating_with_nothing_from_the_watch_has_no_remark(conn):
    add_run(conn, 1, "2026-11-16")
    add_run(conn, 2, "2026-11-17")
    save(conn, 1, "back", num=1)
    save(conn, 2, "back", num=3)
    assert "back avg 2, max 3" in ratings_line(conn)
    assert "from the watch" not in ratings_line(conn)


def test_the_count_is_in_the_json_and_covers_only_the_runs_of_that_week(conn):
    add_run(conn, 1, "2026-10-28", watch_feel=50)  # an earlier week in the window
    add_run(conn, 2, "2026-11-17")
    save(conn, 2, "feel", num=2)
    data = json.loads(render_json(pack_of(conn)))
    whole = next(s for s in data["totals"]["ratings"] if s["key"] == "feel")
    assert (whole["runs"], whole["from_watch"]) == (2, 1)
    later = next(w for w in data["weeks"] if w["week_start"] == "2026-11-16")
    assert all(s["from_watch"] == 0 for s in later["totals"]["ratings"])


# ---------------------------------------------------------------- the zone ranges a run had


def zone_run(conn, number, day, **ranges):
    add_run(conn, number, day, **in_zones(300, 1500, 800, 100, 0, **ranges))


def range_lines(conn, **choice):
    return [
        line for line in markdown_of(conn, **choice).splitlines() if line.startswith("Zone ranges")
    ]


def test_a_run_with_the_same_ranges_names_the_run_that_gave_them(conn):
    zone_run(conn, 1, "2026-11-17", **ZONES_A)
    zone_run(conn, 2, "2026-11-18", **ZONES_A)
    lines = range_lines(conn)
    assert lines[0].startswith("Zone ranges (bpm): Z1 98-122")
    assert lines[1:] == ["Zone ranges: same as 2026-11-17"]


def test_a_later_run_still_points_at_the_run_that_printed_them(conn):
    for number, day in enumerate(("2026-11-17", "2026-11-18", "2026-11-19"), start=1):
        zone_run(conn, number, day, **ZONES_A)
    assert range_lines(conn)[1:] == ["Zone ranges: same as 2026-11-17"] * 2


def test_it_points_across_weeks(conn):
    zone_run(conn, 1, "2026-11-10", **ZONES_A)
    zone_run(conn, 2, "2026-11-19", **ZONES_A)
    assert range_lines(conn)[1:] == ["Zone ranges: same as 2026-11-10"]


def test_new_ranges_are_printed_in_full_and_the_next_run_points_at_them(conn):
    """22 Nov printed its ranges, 28 Nov had new ones, 1 Dec had the same as 28 Nov."""
    zone_run(conn, 1, "2026-11-16", **ZONES_A)
    zone_run(conn, 2, "2026-11-18", **ZONES_A)
    zone_run(conn, 3, "2026-11-19", **ZONES_B)
    zone_run(conn, 4, "2026-11-20", **ZONES_B)
    lines = range_lines(conn)
    assert [line.split(":")[0] for line in lines] == [
        "Zone ranges (bpm)",
        "Zone ranges",
        "Zone ranges (bpm)",
        "Zone ranges",
    ]
    assert lines[1] == "Zone ranges: same as 2026-11-16"
    assert lines[2].startswith("Zone ranges (bpm): Z1 103-127")
    assert lines[3] == "Zone ranges: same as 2026-11-19"


def test_a_run_with_zone_times_but_no_saved_ranges_says_none_were_saved(conn):
    zone_run(conn, 1, "2026-11-17", **ZONES_A)
    zone_run(conn, 2, "2026-11-18")
    zone_run(conn, 3, "2026-11-19", **ZONES_A)
    lines = range_lines(conn)
    assert lines[1] == "Zone ranges: not saved for this run"
    assert lines[2].startswith("Zone ranges (bpm)")  # and the one after it prints them again


def test_a_run_with_no_zone_times_says_nothing_about_ranges(conn):
    add_run(conn, 1, "2026-11-17")
    assert range_lines(conn) == []


def test_the_guide_describes_the_new_wording(conn):
    zone_run(conn, 1, "2026-11-17", **ZONES_A)
    guide = " ".join(pack_of(conn).reading_guide)
    assert "A later run with the same ranges says so" in guide
    assert "a run with none saved says that" in guide
    assert "given once" not in guide  # the old wording


# ---------------------------------------------------------------- where easy ends


def athlete_lines(conn, **profile):
    set_profile(conn, **profile)
    add_run(conn, 1, "2026-11-20")
    return section(markdown_of(conn), "Athlete")


def test_easy_has_a_number_in_the_athlete_section(conn):
    lines = athlete_lines(conn, hr_zone1_floor="98", hr_zone2_floor="123", hr_zone3_floor="138")
    assert (
        "- Easy is up to 137 bpm today, the top of zone 2 (the limits move a few beats over time)"
        in lines
    )


def test_the_top_of_zone_2_is_one_beat_below_where_zone_3_starts(conn):
    for floor, ceiling in (("139", 138), ("138", 137), ("144", 143)):
        set_profile(conn, hr_zone3_floor=floor)
        assert pack_of(conn).athlete["easy_ceiling_bpm"] == ceiling


def test_there_is_no_ceiling_without_zone_3(conn):
    set_profile(conn, max_hr="177", hr_zone2_floor="123")
    add_run(conn, 1, "2026-11-20")
    pack = pack_of(conn)
    assert "easy_ceiling_bpm" not in pack.athlete
    assert "Easy is up to" not in render_markdown(pack)


def test_the_guide_points_at_the_figure_only_when_there_is_one(conn):
    add_run(conn, 1, "2026-11-20")
    assert "today's top of zone 2 is under Athlete" not in " ".join(pack_of(conn).reading_guide)
    set_profile(conn, hr_zone3_floor="138")
    easy = next(g for g in pack_of(conn).reading_guide if g.startswith("Easy means"))
    assert easy.startswith(
        "Easy means everything below the top of zone 2: below zone 1, zone 1 and zone 2"
        " (today's top of zone 2 is under Athlete). Mix gives"
    )


# ---------------------------------------------------------------- what training effect and load are


def test_the_guide_defines_training_effect_and_load(conn):
    add_run(conn, 1, "2026-11-20", training_load=113.0, aerobic_training_effect=3.4)
    guide = " ".join(pack_of(conn).reading_guide)
    assert "Training effect (aerobic and anaerobic, 0 to 5) and load" in guide
    assert "Load says how much it taxed the body: higher is harder" in guide
    assert "Garmin does not publish how either is worked out" in guide
    assert "compare them with the runner's other runs" in guide


# ---------------------------------------------------------------- a planned step against its range


def plan_run_with_steps(conn, steps, laps, sport="running"):
    add_run(conn, 7, "2026-11-19", distance=5000.0, duration=1800.0, avg_hr=150)
    add_workout(conn, 7, steps, laps, name="Test", sport=sport)


def lap_lines(conn):
    return [line for line in markdown_of(conn).splitlines() if line.startswith("- Lap ")]


@pytest.mark.parametrize(
    ("average", "said"),
    [
        (115, "avg HR 115 (10 bpm above the range)"),
        (106, "avg HR 106 (1 bpm above the range)"),
        (105, "avg HR 105 (inside the range)"),  # the top of the range is inside it
        (100, "avg HR 100 (inside the range)"),  # and so is the bottom
        (99, "avg HR 99 (1 bpm below the range)"),
        (87, "avg HR 87 (13 bpm below the range)"),
    ],
)
def test_a_laps_average_heart_rate_is_given_against_its_range(conn, average, said):
    plan_run_with_steps(
        conn, [plan_step(0, seconds=300, hr=(100, 105))], [plan_lap(0, 300, avg_hr=average)]
    )
    assert said in lap_lines(conn)[0]


def test_after_a_step_down_the_average_is_above_the_range_not_a_failure_of_the_session(conn):
    """25 Nov: 5:00 at 100-105 after a step at 125-130 averaged 109, with 24% of it in range."""
    steps = [plan_step(0, seconds=120, hr=(125, 130)), plan_step(1, seconds=300, hr=(100, 105))]
    laps = [
        plan_lap(0, 120, avg_hr=125, inside=66, below=54, above=0),
        plan_lap(1, 300, avg_hr=109, inside=72, below=0, above=228),
    ]
    plan_run_with_steps(conn, steps, laps, sport="cycling")
    first, second = lap_lines(conn)
    assert "avg HR 125 (inside the range), in range 55% · 45% below" in first
    assert "avg HR 109 (4 bpm above the range), in range 24% · 76% above" in second


def test_the_json_has_the_distance_from_the_range_as_a_number(conn):
    plan_run_with_steps(
        conn,
        [plan_step(0, seconds=300, hr=(100, 105)), plan_step(1, seconds=300, hr=(110, 120))],
        [plan_lap(0, 300, avg_hr=115), plan_lap(1, 300, avg_hr=105)],
    )
    data = json.loads(render_json(pack_of(conn)))
    laps = next(r for w in data["weeks"] for r in w["runs"])["planned_workout"]["laps"]
    assert [lap["avg_hr_vs_range"] for lap in laps] == [10, -5]
    assert [lap["pace_vs_range"] for lap in laps] == [None, None]


def test_a_step_with_no_range_has_no_remark(conn):
    steps = [plan_step(0, seconds=300), plan_step(1, seconds=300, cadence=(80, 90))]
    plan_run_with_steps(conn, steps, [plan_lap(0, 300, avg_hr=140), plan_lap(1, 300, avg_hr=141)])
    assert all("range)" not in line.split("in range")[0] for line in lap_lines(conn))
    assert lap_lines(conn)[0].endswith("avg HR 140")


def test_a_zone_target_has_no_numbers_to_compare_with_so_no_remark(conn):
    plan_run_with_steps(conn, [plan_step(0, seconds=300, zone=2)], [plan_lap(0, 300, avg_hr=140)])
    assert lap_lines(conn)[0].endswith("avg HR 140")


def test_a_lap_outside_the_plan_has_no_remark(conn):
    plan_run_with_steps(
        conn,
        [plan_step(0, seconds=300, hr=(100, 105))],
        [plan_lap(0, 300, avg_hr=102), plan_lap(None, 7, avg_hr=103)],
    )
    assert "avg HR 103" in lap_lines(conn)[1] and "range)" not in lap_lines(conn)[1]


def test_a_running_laps_pace_is_given_against_a_pace_range(conn):
    """The range is 4:54 to 5:33 a kilometre (3.4 to 3.0 metres a second)."""
    steps = [plan_step(0, metres=1000, speed=(3.0, 3.4))]
    for pace_seconds, said in (
        (240, "4:00/km (54 s/km faster than the range)"),
        (294, "4:54/km (inside the range)"),
        (310, "5:10/km (inside the range)"),
        (333, "5:33/km (inside the range)"),
        (340, "5:40/km (7 s/km slower than the range)"),
    ):
        conn.execute("DELETE FROM laps")
        conn.execute("DELETE FROM workout_steps")
        conn.execute("DELETE FROM workouts")
        conn.execute("DELETE FROM activities")
        plan_run_with_steps(conn, steps, [plan_lap(0, pace_seconds, avg_hr=150, distance=1000.0)])
        assert said in lap_lines(conn)[0], said


def test_a_ride_has_no_pace_remark(conn):
    steps = [plan_step(0, seconds=600, speed=(6.0, 7.0))]
    plan_run_with_steps(conn, steps, [plan_lap(0, 600, avg_hr=120, distance=4000.0)], "cycling")
    assert "s/km" not in lap_lines(conn)[0]


def test_a_step_total_is_given_against_the_range_too(conn):
    steps = [plan_step(0, seconds=1200, hr=(100, 110))]
    laps = [plan_lap(0, 600, avg_hr=116), plan_lap(0, 600, avg_hr=120)]
    plan_run_with_steps(conn, steps, laps)
    (total,) = [line for line in markdown_of(conn).splitlines() if "(2 laps)" in line]
    assert "avg HR 118 (8 bpm above the range)" in total


def test_the_guide_says_the_lag_works_both_ways(conn):
    plan_run_with_steps(
        conn, [plan_step(0, seconds=300, hr=(100, 105))], [plan_lap(0, 300, avg_hr=102)]
    )
    (line,) = [g for g in pack_of(conn).reading_guide if g.startswith("A planned workout")]
    assert "Heart rate trails effort in both directions" in line
    assert "after a step down it reads above it" in line
    assert "can take several minutes to settle" in line
    assert (
        "how far the lap's average was from the range (for example 10 bpm above the range)" in line
    )
    assert "the start of a step often reads below its range" not in line  # the one-way wording


# ---------------------------------------------------------------- the helpers themselves


def step_of(**kwargs):
    defaults = dict(
        index=0, number=1, name=None, intensity=None, duration_type="time", duration_s=300.0,
        duration_m=None, repeat_from=None, repeat_times=None, target_type="heart_rate",
        target_zone=None, target_low=100.0, target_high=105.0,
    )  # fmt: skip
    return workouts.Step(**(defaults | kwargs))


def test_a_range_is_compared_as_it_is_shown_in_whole_beats():
    step = step_of(target_low=99.6, target_high=105.4)  # shown as 100-105
    assert workouts.hr_vs_range(step, 105) == 0
    assert workouts.hr_vs_range(step, 106) == 1
    assert workouts.hr_vs_range(step, 99) == -1


def test_no_remark_without_a_step_an_average_or_a_range():
    assert workouts.hr_vs_range(None, 120) is None
    assert workouts.hr_vs_range(step_of(), None) is None
    assert workouts.hr_vs_range(step_of(target_low=None, target_high=None), 120) is None
    assert workouts.hr_vs_range(step_of(target_zone=2), 120) is None
    assert workouts.hr_vs_range(step_of(target_type="cadence"), 120) is None
    assert workouts.hr_vs_range(step_of(target_type="speed"), 120) is None


def test_a_pace_needs_a_run_a_pace_range_and_a_distance_and_a_time():
    pace = step_of(target_type="speed", target_low=3.0, target_high=3.4)
    assert workouts.pace_vs_range(pace, "running", 1000.0, 320.0) == 0
    assert workouts.pace_vs_range(pace, "cycling", 1000.0, 320.0) is None
    assert workouts.pace_vs_range(None, "running", 1000.0, 320.0) is None
    assert workouts.pace_vs_range(pace, "running", None, 320.0) is None
    assert workouts.pace_vs_range(pace, "running", 1000.0, 0) is None
    assert workouts.pace_vs_range(step_of(), "running", 1000.0, 320.0) is None  # a heart rate step
    assert (
        workouts.pace_vs_range(
            step_of(target_type="speed", target_zone=3), "running", 1000.0, 320.0
        )
        is None
    )


@pytest.mark.parametrize(
    ("amount", "pace", "text"),
    [
        (0, False, "inside the range"),
        (0, True, "inside the range"),
        (10, False, "10 bpm above the range"),
        (-3, False, "3 bpm below the range"),
        (12, True, "12 s/km slower than the range"),
        (-8, True, "8 s/km faster than the range"),
    ],
)
def test_the_words_for_a_distance_from_the_range(amount, pace, text):
    assert workouts.vs_range_text(amount, pace=pace) == text
