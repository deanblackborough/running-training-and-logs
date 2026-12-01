import json
import re
from datetime import date

import pytest

from runlog.export import (
    PromptError,
    available_prompts,
    build_pack,
    load_prompt,
    render_json,
    render_markdown,
)
from runlog.export.render import _lap_text
from seed import add_laps, add_run, make_training_log, save, set_profile

TODAY = date(2026, 11, 22)


@pytest.fixture
def pack(conn):
    make_training_log(conn)
    set_profile(conn, max_hr="177", lthr="156", resting_hr="46", hr_zone1_floor="98",
                hr_zone2_floor="123", hr_zone_method="HR_RESERVE")  # fmt: skip
    return build_pack(conn, weeks=4, today=TODAY)


@pytest.fixture
def markdown(pack):
    return render_markdown(pack)


# ---------------------------------------------------------------- the whole document


def test_the_sections_come_in_a_sensible_order(markdown):
    headings = [
        line
        for line in markdown.splitlines()
        if line.startswith("#") and not line.startswith("###")
    ]
    assert headings == [
        "# Training pack: 2026-10-26 to 2026-11-22 (last 4 weeks)",
        "## How to read this pack",
        "## Data notes",
        "## What is missing from the data",
        "## Athlete",
        "## What each note and rating means",
        "## Rolling totals",
        "## Day by day",
        "## Totals",
        "## Week of Mon 2026-10-26",
        "## Week of Mon 2026-11-02",
        "## Week of Mon 2026-11-09",
        "## Week of Mon 2026-11-16",
    ]


def test_a_pack_within_one_week_has_no_week_headings(conn):
    make_training_log(conn)
    text = render_markdown(build_pack(conn, since=date(2026, 11, 16), today=TODAY))  # one week
    headings = [line for line in text.splitlines() if line.startswith("## ")]
    assert headings[-3:] == ["## Totals", "## Runs, oldest first", "## Other activities"]
    assert "## Week of" not in text


def test_the_reading_guide_explains_not_recorded_and_the_leftover_lap(markdown):
    assert 'A missing value means "not recorded". It never means zero.' in markdown
    assert "A lap marked + is the shorter leftover at the end of the run" in markdown
    assert "Garmin's own names for the runs, places, coordinates and ids are left out" in markdown
    assert (
        "The text the runner typed (About the runner, Training phase, Data notes, titles"
        in markdown
    )


def test_the_athlete_section(markdown):
    assert (
        "- max heart rate 177 bpm · lactate threshold heart rate 156 bpm · resting heart rate 46 bpm"
        in markdown
    )
    assert "- Heart rate zones today (bpm): Z1 from 98 · Z2 from 123 (HR_RESERVE)" in markdown


def test_there_is_no_athlete_section_when_nothing_is_set(conn):
    add_run(conn, 1, "2026-11-20")
    assert "## Athlete" not in render_markdown(build_pack(conn, weeks=4, today=TODAY))


def test_the_legend(markdown):
    assert "- feel: How it felt, whole number 1 to 5 (1 = bad, 5 = great)" in markdown
    assert (
        "- achilles: Achilles, whole number 0 to 10 (0 = no pain, 10 = unable to run)" in markdown
    )
    assert "- notes: Notes, free text" in markdown
    assert "- title:" not in markdown  # the title is in each run's heading


def test_the_legend_says_feel_and_effort_come_from_the_watch_and_are_not_notes(markdown):
    assert (
        "- feel: How it felt, whole number 1 to 5 (1 = bad, 5 = great) [asked by the watch"
        in markdown
    )
    assert (
        "- rpe:" in markdown and markdown.count("[asked by the watch, not counted as notes]") == 2
    )
    back = next(line for line in markdown.splitlines() if line.startswith("- back:"))
    assert "watch" not in back  # back is a note the runner adds


def test_the_pack_never_uses_the_old_ambiguous_wording(markdown):
    """Plan D25: the word notes always says what it covers. These are the old vague phrases."""
    lowered = markdown.lower()
    assert "ratings and notes" not in lowered
    assert not re.search(r"\bnotes on \d", lowered)  # a count must say which notes: notes (...) on
    assert "ratings or notes" not in lowered
    # and the reading guide opens by pointing at the explanation
    assert "what counts as notes is explained below" in markdown
    assert "The Data notes section is something else" in markdown


def test_a_type_added_later_is_named_wherever_the_pack_says_notes(conn):
    from runlog.enrichment import create_type

    create_type(conn, {"key": "hamstring", "label": "Hamstring", "value_kind": "scale",
                       "scale_min": "0", "scale_max": "10"})  # fmt: skip
    add_run(conn, 1, "2026-11-20")
    set_profile(conn, enrichment_start_date="2026-11-01")
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    covers = "(title, notes, back, achilles, hamstring)"
    assert f"notes {covers} on 0 of 1 run" in text  # the totals line
    assert f"Notes {covers}: not recorded" in text  # the run's line
    assert (
        "Notes means everything the runner adds themselves: title, notes, back, achilles, hamstring."
        in text
    )
    assert f"recording notes {covers} on 2026-11-01" in text  # the data note


def test_the_legend_words_for_other_kinds_of_value(conn):
    from runlog.enrichment import create_type

    create_type(conn, {"key": "temp", "label": "Temperature", "value_kind": "number"})
    create_type(
        conn,
        {
            "key": "race_day",
            "label": "Race day",
            "value_kind": "bool",
            "scale_hint": "a parkrun or race",
        },
    )
    add_run(conn, 1, "2026-11-20")
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "- temp: Temperature, a number" in text
    assert "- race_day: Race day, yes or no (a parkrun or race)" in text


def test_the_totals_line(markdown):
    assert (
        "4 runs · 30.2 km · 2:57:35 · 5:53/km · climb 55 m · avg HR 143"
        " · notes (title, notes, back, achilles) on 1 of 4 runs (ratings on 1, text on 1)\n"
        "Highlights: longest run 10.00 km (Sun 2026-11-01, 1:00:00)\n"
        "Ratings: feel avg 3, max 3 (2 of 4 runs, 1 from the watch)"
        " · rpe avg 5, max 6 (2 of 4 runs, 1 from the watch)"
        " · back avg 4, max 4 (1 of 4 runs) · achilles avg 0, max 0 (1 of 4 runs)\n"
        "Other activities: 1, 16:51 in total\n"
    ) in markdown


def test_the_totals_line_for_a_single_run_and_no_other_activities(conn):
    add_run(conn, 1, "2026-11-20")
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert (
        "1 run · 8.0 km · 45:00 · 5:38/km · avg HR 150"
        " · notes (title, notes, back, achilles) on 0 of 1 run (ratings on 0, text on 0)\n"
    ) in text
    assert "\nOther activities:" not in text and "## Other activities" not in text


# ---------------------------------------------------------------- a run


def test_a_run_with_everything(markdown):
    assert (
        '### 2026-11-15 "Hill reps by the canal" (Sun, 8.20 km, 47:10, 5:45/km, avg HR 151, max HR 170)\n'
        "notes: stiff after sitting all day · feel 3 · rpe 6 · back 4 (from km 5) · achilles 0\n"
        "Laps (pace per km; in brackets average HR and climb): 6:00 (140) · 5:40 (150) · 5:50 (155) · +0.70 km in 4:05 = 5:50/km (150)\n"
        "Also: cadence 160 spm · climb 55 m · training effect 3.1 aerobic, 0.4 anaerobic · load 120\n"
    ) in markdown


def test_a_run_with_only_the_watchs_answers(markdown):
    assert (
        "### 2026-11-20 (Fri, 6.99 km, 45:25, 6:30/km, avg HR 138, max HR 170)\n"
        "feel 3 (watch) · rpe 4 (watch)\n"
        "Notes (title, notes, back, achilles): not recorded\n"
    ) in markdown


def test_a_run_after_the_start_date_with_no_notes_says_so(markdown):
    assert (
        "### 2026-11-12 (Thu, 5.00 km, 25:00, 5:00/km, avg HR 145, max HR 170)\n"
        "Notes (title, notes, back, achilles): not recorded\n"
    ) in markdown


def test_a_run_with_feel_and_effort_saved_by_the_runner_still_says_its_notes_are_missing(conn):
    """Plan D25: feel and effort come from the watch, so they are not the runner's notes."""
    set_profile(conn, enrichment_start_date="2026-11-01")
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "feel", num=4)
    save(conn, 1, "rpe", num=5)
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "feel 4 · rpe 5\nNotes (title, notes, back, achilles): not recorded\n" in text


def test_a_run_with_one_note_does_not_say_its_notes_are_missing(conn):
    set_profile(conn, enrichment_start_date="2026-11-01")
    for number, key in enumerate(("title", "notes", "back"), start=1):
        add_run(conn, number, f"2026-11-{19 + number}")
        if key == "back":
            save(conn, number, "back", num=0)  # a recorded 0 is a real answer
        else:
            save(conn, number, key, text="something")
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "not recorded\n" not in text.split("## Week of Mon 2026-11-16")[1]


def test_a_run_from_before_notes_started_has_no_ratings_line_at_all(markdown):
    assert (
        "### 2026-11-01 (Sun, 10.00 km, 1:00:00, 6:00/km, avg HR 140, max HR 170)\n\n## Week of Mon 2026-11-02"
    ) in markdown


def test_runs_are_oldest_first(markdown):
    positions = [
        markdown.index(f"### {day}")
        for day in ("2026-11-01", "2026-11-12", "2026-11-15", "2026-11-20")
    ]
    assert positions == sorted(positions)


def test_line_breaks_in_notes_become_single_lines(conn):
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "notes", text="line one\n\n  line two")
    save(conn, 1, "back", num=2, note="felt it\nfrom km 5")
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "notes: line one line two · back 2 (felt it from km 5)" in text


def test_a_run_with_no_distance_or_heart_rate_still_reads_sensibly(conn):
    add_run(conn, 1, "2026-11-20", distance=0.0, duration=600.0, avg_hr=None, max_hr=None)
    assert "### 2026-11-20 (Fri, 10:00)" in render_markdown(build_pack(conn, weeks=4, today=TODAY))


def test_a_bool_value_reads_yes_or_no(conn):
    from runlog.enrichment import create_type

    create_type(conn, {"key": "race_day", "label": "Race day", "value_kind": "bool"})
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "race_day", num=1)
    add_run(conn, 2, "2026-11-21")
    save(conn, 2, "race_day", num=0)
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "race_day yes" in text and "race_day no" in text


# ---------------------------------------------------------------- laps


def test_a_lap_close_to_a_kilometre_shows_its_pace_alone(conn):
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (960.0, 360.0, 140, False), (1040.0, 360.0, 141, False))
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "Laps (pace per km; in brackets average HR and climb): 6:15 (140) · 5:46 (141)" in text


def test_intervals_show_their_distance_and_time(conn):
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (400.0, 92.0, 170, False), (200.0, 70.0, None, False))
    assert "0.40 km in 1:32 = 3:50/km (170) · 0.20 km in 1:10 = 5:50/km" in render_markdown(
        build_pack(conn, weeks=4, today=TODAY)
    )


def laps_line(conn):
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    return next(line for line in text.splitlines() if line.startswith("Laps"))


def test_a_leftover_lap_shows_its_own_pace_not_just_its_time(conn):
    """The reported problem: '+0.46 km 2:58' read like a pace. Its real pace is 6:27/km."""
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (1000.0, 371.0, 140, False), (460.0, 178.0, 138, True, 10.0))
    assert laps_line(conn).endswith("6:11 (140) · +0.46 km in 2:58 = 6:27/km (138, ↑10 m)")
    assert "+0.46 km 2:58" not in laps_line(conn)


def test_a_leftover_of_nearly_a_kilometre_is_an_ordinary_lap_not_a_marked_stub(conn):
    """22 Nov: the 0.99 km at the end, with 37 m of climb, was flagged as a cool-down stub."""
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (1000.0, 371.0, 140, False), (990.0, 475.0, 134, True, 37.0))
    assert laps_line(conn).endswith("6:11 (140) · 8:00 (134, ↑37 m)")
    assert "+" not in laps_line(conn)


@pytest.mark.parametrize(
    ("metres", "marked"),
    [(100.0, True), (460.0, True), (749.0, True), (750.0, False), (800.0, False)],
)
def test_the_leftover_is_marked_only_under_three_quarters_of_a_kilometre(conn, metres, marked):
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (1000.0, 371.0, 140, False), (metres, metres * 0.4, 135, True))
    leftover = laps_line(conn).split(" · ")[-1]
    assert leftover.startswith("+") is marked
    assert f"{metres / 1000:.2f} km in" in leftover  # a lap that is not a kilometre says so


def test_a_stub_under_the_floor_is_still_left_out_altogether(conn):
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (1000.0, 371.0, 140, False), (9.0, 4.0, 135, True))
    assert laps_line(conn).endswith("6:11 (140)")


def test_every_kind_of_lap_token(conn):
    add_run(conn, 1, "2026-11-20")
    add_laps(
        conn, 1,
        (1000.0, 371.0, 140, False, 12.0),   # a full kilometre: pace alone
        (400.0, 92.0, 170, False, 0.0),      # an interval: distance, time, pace
        (60.0, 20.0, 150, False),            # too short for a pace: distance and time only
        (320.0, 130.0, 120, True, 3.0),      # the leftover
    )  # fmt: skip
    laps = [
        line
        for line in render_markdown(build_pack(conn, weeks=4, today=TODAY)).splitlines()
        if line.startswith("Laps")
    ][0]
    assert laps.endswith(
        ": 6:11 (140, ↑12 m) · 0.40 km in 1:32 = 3:50/km (170, ↑0 m) · 0.06 km in 0:20 (150)"
        " · +0.32 km in 2:10 = 6:46/km (120, ↑3 m)"
    )  # fmt: skip


def test_lap_text_without_a_heart_rate_or_distance():
    from runlog.export.pack import LapLine

    bare = LapLine(
        number=1,
        distance_km=None,
        duration_s=60.0,
        duration="1:00",
        pace=None,
        avg_hr=None,
        climb_m=None,
        partial=False,
    )
    assert _lap_text(bare) == "1:00"


# ---------------------------------------------------------------- zones, running and walking, weeks

THURSDAY = date(2026, 11, 19)


@pytest.fixture
def busy_week(conn):
    """Two runs and a strength session in the week of 16 November, with the new details."""
    add_run(conn, 1, "2026-11-17", distance=8200.0, duration=2830.0, avg_hr=151, elev_gain_m=55.2,
            run_s=2480.0, walk_s=350.0, stand_s=3.0, run_distance_m=7800.0, walk_distance_m=400.0,
            zone1_s=130.0, zone2_s=860.0, zone3_s=1205.0, zone4_s=510.0, zone5_s=45.0,
            zone1_low_bpm=98, zone2_low_bpm=123, zone3_low_bpm=139, zone4_low_bpm=151,
            zone5_low_bpm=165, zone5_high_bpm=177)  # fmt: skip
    add_laps(conn, 1, (1000.0, 360.0, 140, False, 4.0), (1000.0, 340.0, 150, False, 12.0),
             (700.0, 245.0, 150, True, 0.0))  # fmt: skip
    add_run(conn, 2, "2026-11-18", distance=6400.0, duration=2035.0, avg_hr=145, run_s=1870.0,
            walk_s=165.0, stand_s=0.0, run_distance_m=6100.0, walk_distance_m=300.0,
            zone1_s=240.0, zone2_s=1020.0, zone3_s=520.0, zone4_s=220.0, zone5_s=20.0)  # fmt: skip
    add_run(conn, 3, "2026-11-18", type_key="strength_training", is_run=0, distance=0.0,
            duration=2400.0, avg_hr=None)  # fmt: skip
    return render_markdown(build_pack(conn, since=date(2026, 11, 13), today=THURSDAY))


def test_a_week_starts_with_its_heading_and_totals(busy_week):
    assert (
        "## Week of Mon 2026-11-16 (so far)\n\n"
        "Week total: 2 runs · 14.6 km · 1:21:05 (running 1:12:30, walking 8:35) · 5:33/km"
        " · climb 55 m · avg HR 148\n"
        "Zones: Z1 6:10 · Z2 31:20 · Z3 28:45 · Z4 12:10 · Z5 1:05\n"
        "Mix: easy 39:05 (48%) · zone 3 36% · zones 4-5 16%\n"
        "Highlights: longest run 8.20 km (Tue 2026-11-17, 47:10) · no quality sessions\n"
        "Other activities: 1, 40:00 in total\n"
    ) in busy_week


def test_a_run_shows_running_and_walking_time_and_the_pace_without_the_walking(busy_week):
    assert "Running 41:20 (5:18/km) · walking 5:50\n" in busy_week


def test_a_run_shows_its_time_in_each_zone_and_its_ranges_once_above_it(busy_week):
    assert (
        "Zone ranges (bpm): Z1 98-122 · Z2 123-138 · Z3 139-150 · Z4 151-164 · Z5 165-177"
        " · below Z1 under 98\n"
        "Zones: Z1 2:10 · Z2 14:20 · Z3 20:05 · Z4 8:30 · Z5 0:45 (1:20 below Z1)\n"
        "Easy: 17:50 (38%)\n"
    ) in busy_week


def test_a_run_with_no_saved_ranges_says_so_and_is_never_given_todays(busy_week):
    """Plan D22: the second run has none, and is never given today's zones in their place."""
    assert (
        "Zone ranges: not saved for this run\n"
        "Zones: Z1 4:00 · Z2 17:00 · Z3 8:40 · Z4 3:40 · Z5 0:20 (0:15 below Z1)\n"
    ) in busy_week


def test_the_weeks_total_adds_up_time_only_so_it_has_no_ranges(busy_week):
    totals = [line for line in busy_week.splitlines() if line.startswith("Zones: Z1 6:10")]
    assert totals  # the pack's totals and the week's total
    assert set(totals) == {"Zones: Z1 6:10 · Z2 31:20 · Z3 28:45 · Z4 12:10 · Z5 1:05"}


def test_laps_show_their_climb_after_the_heart_rate(busy_week):
    assert (
        "6:00 (140, ↑4 m) · 5:40 (150, ↑12 m) · +0.70 km in 4:05 = 5:50/km (150, ↑0 m)" in busy_week
    )


def test_the_other_activities_of_a_week_are_listed_under_it(busy_week):
    week = busy_week.split("## Week of Mon 2026-11-16")[1]
    assert "Other activities:\n- 2026-11-18 (Wed) strength training, 40:00\n" in week
    assert "## Other activities" not in busy_week  # there is no separate section in a long pack


def test_the_reading_guide_explains_zones_walking_weeks_and_climb(busy_week):
    assert "(for example 5:41 (149, ↑12 m))" in busy_week
    assert "(for example 0.40 km in 1:30 = 3:45/km)" in busy_week
    assert "given in a line starting Zone ranges" in busy_week
    assert '("Zone ranges: same as 2026-11-03")' in busy_week
    assert "The watch sets them for each run's day" in busy_week
    assert "The zone boundaries under Athlete are today's" in busy_week
    assert "leaves the walking out" in busy_week
    assert "Below Z1 is the time under the lowest heart rate of zone 1" in busy_week
    assert "Time with no heart rate reading at all" in busy_week
    assert "Weeks run Monday to Sunday" in busy_week


def test_standing_is_only_mentioned_when_it_is_long_enough_to_matter(conn):
    add_run(conn, 1, "2026-11-17", run_s=2400.0, walk_s=100.0, stand_s=14.0, run_distance_m=7000.0)
    add_run(conn, 2, "2026-11-18", run_s=2400.0, walk_s=100.0, stand_s=15.0, run_distance_m=7000.0)
    text = render_markdown(build_pack(conn, since=date(2026, 11, 16), today=THURSDAY))
    assert "Running 40:00 (5:43/km) · walking 1:40\n" in text  # 14 s: left out
    assert "Running 40:00 (5:43/km) · walking 1:40 · standing 0:15\n" in text


def test_runs_without_zones_or_a_split_have_no_such_lines(conn):
    add_run(conn, 1, "2026-11-17")
    text = render_markdown(build_pack(conn, since=date(2026, 11, 16), today=THURSDAY))
    body = text.split("### 2026-11-17")[1]
    assert "Zones:" not in body and "walking" not in body


def test_a_week_total_covering_only_some_runs_says_so(conn):
    add_run(conn, 1, "2026-11-17", run_s=2400.0, walk_s=300.0, stand_s=0.0, run_distance_m=7000.0,
            zone1_s=1.0, zone2_s=2.0, zone3_s=3.0, zone4_s=4.0, zone5_s=5.0)  # fmt: skip
    add_run(conn, 2, "2026-11-18")  # no split and no zones
    text = render_markdown(build_pack(conn, since=date(2026, 11, 16), today=THURSDAY))
    assert "(running 40:00, walking 5:00, for 1 of 2 runs)" in text
    assert "Z5 0:05 (for 1 of 2 runs)" in text


def test_a_pack_that_starts_midweek_labels_the_first_week(conn):
    add_run(conn, 1, "2026-11-13")
    text = render_markdown(build_pack(conn, weeks=1, today=THURSDAY))  # 13 to 19 November
    assert "## Week of Mon 2026-11-09 (from Fri 2026-11-13)" in text
    assert "## Week of Mon 2026-11-16 (so far)" in text


def test_a_single_week_pack_gets_the_same_totals_lines_in_its_totals_section(conn):
    add_run(conn, 1, "2026-11-17", run_s=2400.0, walk_s=300.0, stand_s=0.0, run_distance_m=7000.0,
            zone1_s=1.0, zone2_s=2.0, zone3_s=3.0, zone4_s=4.0, zone5_s=5.0)  # fmt: skip
    text = render_markdown(build_pack(conn, since=date(2026, 11, 16), today=THURSDAY))
    assert "## Week of" not in text
    assert "(running 40:00, walking 5:00)" in text.split("## Totals")[1].split("## Runs")[0]


def test_json_nests_runs_under_their_week_with_the_new_details(conn, busy_week):
    data = json.loads(render_json(build_pack(conn, since=date(2026, 11, 13), today=THURSDAY)))
    week = data["weeks"][1]
    assert (week["week_start"], week["partial"]) == ("2026-11-16", "so far")
    assert week["totals"]["zones"][0] == {"zone": 1, "seconds": 370, "time": "6:10"}
    first = week["runs"][0]
    assert first["zones"][1] == {"zone": 2, "seconds": 860, "time": "14:20"}
    # The ranges are kept once, in the pack's zone sets, and the run says which set it had.
    assert first["zone_set"] == 1
    assert data["zone_sets"] == [
        {
            "number": 1,
            "first_date": "2026-11-17",
            "last_date": "2026-11-17",
            "below_zone1_under_bpm": 98,
            "zones": [
                {"zone": 1, "low_bpm": 98, "high_bpm": 122},
                {"zone": 2, "low_bpm": 123, "high_bpm": 138},
                {"zone": 3, "low_bpm": 139, "high_bpm": 150},
                {"zone": 4, "low_bpm": 151, "high_bpm": 164},
                {"zone": 5, "low_bpm": 165, "high_bpm": 177},
            ],
        }
    ]
    assert week["runs"][1]["zone_set"] is None  # no saved ranges: none made up
    assert first["run_walk"]["running_pace"] == "5:18"
    assert first["below_zone1"] == "1:20"
    assert [lap["climb_m"] for lap in first["laps"]] == [4, 12, 0]
    assert data["selection"] == {"kind": "since", "label": "since 2026-11-13"}


def test_the_header_says_what_was_asked_for(conn):
    add_run(conn, 1, "2026-11-17")
    assert "(last run)" in render_markdown(build_pack(conn, last=1, today=THURSDAY)).splitlines()[0]
    assert (
        "(since 2026-11-10)"
        in render_markdown(build_pack(conn, since=date(2026, 11, 10), today=THURSDAY)).splitlines()[
            0
        ]
    )


# ---------------------------------------------------------------- other activities


def test_other_activities(conn):
    add_run(
        conn,
        1,
        "2026-11-08",
        type_key="walking",
        is_run=0,
        distance=3500.0,
        duration=2320.0,
        avg_hr=97,
    )
    add_run(
        conn,
        2,
        "2026-11-16",
        type_key="indoor_cycling",
        is_run=0,
        distance=0.0,
        duration=1011.0,
        avg_hr=111,
    )
    add_run(
        conn,
        3,
        "2026-11-17",
        type_key="strength_training",
        is_run=0,
        distance=0.0,
        duration=1800.0,
        avg_hr=None,
    )
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "- 2026-11-08 (Sun) walking, 38:40, 3.50 km, avg HR 97" in text
    assert "- 2026-11-16 (Mon) indoor cycling, 16:51, avg HR 111" in text
    assert "- 2026-11-17 (Tue) strength training, 30:00\n" in text


def test_no_other_activities_means_no_section(conn):
    add_run(conn, 1, "2026-11-20")
    assert "## Other activities" not in render_markdown(build_pack(conn, weeks=4, today=TODAY))


def test_an_empty_period_says_so(conn):
    assert "No runs in this period." in render_markdown(build_pack(conn, last=1, today=TODAY))


def test_an_empty_week_in_a_longer_pack_says_so_and_is_still_listed(conn):
    text = render_markdown(build_pack(conn, weeks=2, today=TODAY))
    assert text.count("No runs this week.") == 2
    assert "Week total: 0 runs\n" in text


# ---------------------------------------------------------------- the request in front of the pack


def test_a_prompt_goes_in_front_with_a_separator(pack):
    text = render_markdown(pack, "REQUEST FOR CLAUDE\n")
    assert text.startswith("REQUEST FOR CLAUDE\n\n---\n\n# Training pack:")
    assert render_markdown(pack).startswith("# Training pack:")


def test_the_analysis_prompt_is_a_generic_template_that_points_at_the_pack():
    """Plan D26: the runner's own background lives in the database, not in a file in git."""
    assert "analysis" in available_prompts()
    text = load_prompt("analysis")
    section = text.split("## About me and my goals")[1].split("## How to read the pack")[0]
    assert 'under "About the runner" and "Training phase"' in section
    assert "The phase I'm in right now matters when you plan" in section
    assert "Limits the runner has set" in section and "Fixed points to plan around" in section
    assert len(section.split()) < 120  # two short paragraphs, not the runner's own story
    assert '"Not recorded" means I didn\'t enter a value' in text
    assert "Data notes" in text
    assert "[Replace this" not in text and not re.search(r"\[[^\]]{20,}\]", text)


def test_the_analysis_prompt_holds_none_of_the_runners_own_details():
    """A guard, not a list of the runner's words: it looks for the shape of personal details.

    The repository could one day be public, so the prompt must stay a template. If this fails,
    something personal (a race date, a distance, a health matter) has crept back into the file.
    """
    text = load_prompt("analysis")
    months = "January|February|March|April|May|June|July|August|September|October|November|December"
    assert not re.search(rf"\b({months})\b", text), "a month name: a date?"
    assert not re.search(r"\b\d+\s?(km|k|miles?|m)\b", text, re.I), "a distance"
    assert not re.search(r"\b(19|20)\d\d\b", text), "a year"
    for word in ("physio", "therapist", "injur", "ultra", "marathon", "race"):
        assert word not in text.lower(), word
    assert not re.search(r"\bI have\b", text) and "my history" not in text.lower()


@pytest.mark.parametrize("bad", ["nope", "", "../analysis", "analysis.md", "ANALYSIS", "a/b"])
def test_an_unknown_or_unsafe_prompt_name_is_refused(bad):
    with pytest.raises(PromptError, match="no prompt called"):
        load_prompt(bad)


# ---------------------------------------------------------------- JSON


def runs_in(data):
    """Every run in the JSON, oldest first. They are nested under their week."""
    return [run for week in data["weeks"] for run in week["runs"]]


def test_json_is_valid_and_has_a_version(pack):
    data = json.loads(render_json(pack))
    assert data["schema_version"] == 5
    assert [run["date"] for run in runs_in(data)] == [
        "2026-11-01",
        "2026-11-12",
        "2026-11-15",
        "2026-11-20",
    ]
    assert data["totals"]["runs"] == 4


def test_json_carries_the_same_facts_as_markdown_with_the_structure_kept(pack):
    run = next(r for r in runs_in(json.loads(render_json(pack))) if r["date"] == "2026-11-15")
    assert run["title"] == "Hill reps by the canal" and run["notes_status"] == "recorded"
    assert {"key": "back", "kind": "scale", "value": 4, "note": "from km 5"} in run["entries"]
    assert {"key": "achilles", "kind": "scale", "value": 0, "note": None} in run["entries"]
    assert run["laps"][3]["partial"] is True
    watch = next(r for r in runs_in(json.loads(render_json(pack))) if r["date"] == "2026-11-20")
    assert watch["watch_suggestions"] == {"feel": 3, "rpe": 4}
    assert (
        next(r for r in runs_in(json.loads(render_json(pack))) if r["date"] == "2026-11-12")[
            "notes_status"
        ]
        == "not_recorded"
    )


def test_json_keeps_accented_text_readable(conn):
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "notes", text="Café stop at Saint-Étienne")
    assert "Café stop at Saint-Étienne" in render_json(build_pack(conn, weeks=4, today=TODAY))


# ---------------------------------------------------------------- about the runner and the training phase


def with_about(conn, **values):
    """The pack for the made-up log, with the runner's own background saved in the profile."""
    set_profile(conn, **values)
    return build_pack(conn, weeks=4, today=TODAY)


def test_without_any_background_the_pack_says_nothing_about_the_runner_or_a_phase(conn):
    make_training_log(conn)
    pack = build_pack(conn, weeks=4, today=TODAY)
    assert pack.about_runner == [] and pack.training_phase is None
    text = render_markdown(pack)
    assert "## About the runner" not in text and "## Training phase" not in text
    assert "Right now the runner" not in text


def test_the_runners_background_comes_first_then_the_phase_then_how_to_read_the_pack(conn):
    make_training_log(conn)
    pack = with_about(conn, about_me="Aiming to finish a 30 km trail event.\nNo health issues to report.",
                      phase_base="Four easy runs a week.", phase_block="One speed session a week.",
                      current_phase="block")  # fmt: skip
    text = render_markdown(pack)
    headings = [line for line in text.splitlines() if line.startswith("## ")][:4]
    assert headings == ["## About the runner", "## Training phase", "## How to read this pack",
                        "## Data notes"]  # fmt: skip
    assert text.index("## Training phase") < text.index("## Totals")  # well before the numbers


def test_about_the_runner_is_the_text_as_typed_one_bullet_per_line(conn):
    make_training_log(conn)
    pack = with_about(
        conn,
        about_me="Aiming to finish a 30 km trail event in May.\n\n  Prefers   flat routes,\tmostly mornings.\n# not a heading",
    )
    text = render_markdown(pack)
    assert pack.about_runner == ["Aiming to finish a 30 km trail event in May.",
                                 "Prefers flat routes, mostly mornings.", "# not a heading"]  # fmt: skip
    assert ("## About the runner\n- Aiming to finish a 30 km trail event in May.\n"
            "- Prefers flat routes, mostly mornings.\n- # not a heading\n") in text  # fmt: skip
    assert "\n# not a heading" not in text  # a line starting with # can't become a heading


@pytest.mark.parametrize(("phase", "sentence"), [
    ("block", "Right now the runner is in a training block."),
    ("base", "Right now the runner is in base building."),
])  # fmt: skip
def test_the_training_phase_states_which_phase_the_runner_is_in(conn, phase, sentence):
    make_training_log(conn)
    pack = with_about(conn, current_phase=phase)
    assert pack.training_phase.current == phase and pack.training_phase.statement == sentence
    assert f"## Training phase\n{sentence}\n" in render_markdown(pack)


def test_both_phase_descriptions_are_given_in_the_runners_words(conn):
    make_training_log(conn)
    pack = with_about(conn, current_phase="base", phase_base="Four easy runs.\nNo speed work.",
                      phase_block="Speed session.\nLong run.")  # fmt: skip
    text = render_markdown(pack)
    assert ("Base building, in the runner's words:\n- Four easy runs.\n- No speed work.\n\n"
            "A training block, in the runner's words:\n- Speed session.\n- Long run.\n") in text  # fmt: skip
    assert "- No speed work.\nA training block" not in text  # a blank line keeps them apart
    assert pack.training_phase.base_building == ["Four easy runs.", "No speed work."]
    assert pack.training_phase.training_block == ["Speed session.", "Long run."]


def test_a_phase_with_one_description_says_so_for_the_other(conn):
    make_training_log(conn)
    text = render_markdown(with_about(conn, current_phase="block", phase_block="Speed session."))
    assert "Base building: the runner has not described it." in text
    assert "A training block, in the runner's words:\n- Speed session." in text


def test_a_phase_with_no_descriptions_says_so_for_both_rather_than_leaving_claude_to_guess(conn):
    make_training_log(conn)
    text = render_markdown(with_about(conn, current_phase="base"))
    assert "Right now the runner is in base building." in text
    assert "Base building: the runner has not described it." in text
    assert "A training block: the runner has not described it." in text


def test_descriptions_without_a_phase_say_nothing_about_a_phase(conn):
    """Until the form has been saved there is no phase, so none is guessed."""
    make_training_log(conn)
    pack = with_about(conn, about_me="Some goals.", phase_base="Easy.", phase_block="Hard.")
    assert pack.training_phase is None
    text = render_markdown(pack)
    assert "## About the runner" in text and "## Training phase" not in text
    assert "Right now" not in text and "Easy." not in text


def test_a_phase_value_that_is_not_base_or_block_is_ignored(conn):
    make_training_log(conn)
    assert with_about(conn, current_phase="tapering").training_phase is None


def test_the_json_carries_the_background_and_the_phase(conn):
    make_training_log(conn)
    pack = with_about(conn, about_me="Goals.\nMore goals.", current_phase="block",
                      phase_base="Easy.", phase_block="Hard.")  # fmt: skip
    data = json.loads(render_json(pack))
    assert data["about_runner"] == ["Goals.", "More goals."]
    assert data["training_phase"] == {
        "current": "block",
        "statement": "Right now the runner is in a training block.",
        "base_building": ["Easy."],
        "training_block": ["Hard."],
    }
    assert data["schema_version"] == 5


def test_the_json_has_empty_values_not_missing_keys_when_nothing_is_set(conn):
    make_training_log(conn)
    data = json.loads(render_json(build_pack(conn, weeks=4, today=TODAY)))
    assert data["about_runner"] == [] and data["training_phase"] is None


def test_the_background_is_in_the_pack_with_or_without_the_analysis_request(conn):
    make_training_log(conn)
    pack = with_about(conn, about_me="Goals.", current_phase="base")
    plain_text = render_markdown(pack)
    with_request = render_markdown(pack, load_prompt("analysis"))
    for text in (plain_text, with_request):
        assert (
            "## About the runner\n- Goals." in text
            and "Right now the runner is in base building." in text
        )
    assert with_request.count("## About the runner") == 1  # once, in the pack, not in the request


def test_the_runners_text_never_pulls_garmins_names_into_the_pack(conn):
    from seed import GARMIN_NAME

    make_training_log(conn)
    text = render_markdown(with_about(conn, about_me="Hello.", current_phase="base"))
    assert GARMIN_NAME not in text


def test_a_dropout_is_listed_apart_from_the_time_below_zone_1(conn):
    from seed import add_run as seeded_run

    seeded_run(conn, 1, "2026-11-19", duration=2830.0, below_zone1_s=20.0, zone1_s=130.0,
               zone2_s=860.0, zone3_s=1205.0, zone4_s=510.0, zone5_s=45.0)  # fmt: skip
    pack = build_pack(conn, weeks=2, today=THURSDAY)
    text = render_markdown(pack)
    assert "(0:20 below Z1)" in text and "(1:00 with no heart rate reading)" in text
    data = json.loads(render_json(pack))
    run = data["weeks"][-1]["runs"][0]
    assert (run["below_zone1_s"], run["no_reading_s"], run["no_reading"]) == (20, 60, "1:00")


# ---------------------------------------------------------------- the two requests (M8)


def test_there_is_a_request_for_a_plan_as_well_as_one_for_an_analysis():
    assert available_prompts() == ["analysis", "plan"]


@pytest.mark.parametrize("name", ["analysis", "plan"])
def test_neither_request_holds_any_of_the_runners_own_details(name):
    """The same guard as for the analysis (D26): a request is a template, never a life story."""
    text = load_prompt(name)
    months = "January|February|March|April|May|June|July|August|September|October|November|December"
    assert not re.search(rf"\b({months})\b", text), "a month name: a date?"
    assert not re.search(r"\b\d+\s?(km|k|miles?|m)\b", text, re.I), "a distance"
    assert not re.search(r"\b(19|20)\d\d\b", text), "a year"
    for word in ("physio", "therapist", "injur", "ultra", "marathon", "race"):
        assert word not in text.lower(), word
    assert not re.search(r"\bI have\b", text) and "my history" not in text.lower()


def test_the_plan_request_asks_for_a_plan_and_points_at_the_pack():
    text = load_prompt("plan")
    assert text.startswith("I'm sharing a data pack from my own running log, below.")
    assert 'under "About the runner" and "Training phase"' in text
    for heading in ("## About me and my goals", "## How to read the pack", "## What I'd like"):
        assert heading in text
    assert "The plan, week by week" in text and "What to record" in text
    assert '"Not recorded" means I didn\'t enter a value' in text


def test_the_plan_request_has_short_placeholders_to_fill_in_and_says_which_to_delete():
    text = load_prompt("plan")
    placeholders = re.findall(r"\[[^\]]+\]", text)
    assert "[number of weeks]" in placeholders
    assert any("Delete this line if there is nothing" in found for found in placeholders)


@pytest.mark.parametrize("name", ["analysis", "plan"])
def test_both_requests_say_easy_is_not_a_target_and_explain_the_new_lines(name):
    text = load_prompt(name)
    assert "It isn't a target" in text and "zone 3 is useful base work too" in text
    assert "compact" in text and "Earlier history" in text
    assert "What is missing from the data" in text


def test_the_analysis_request_is_still_free_of_placeholders():
    assert "[Replace this" not in load_prompt("analysis")
    assert not re.search(r"\[[^\]]{20,}\]", load_prompt("analysis"))
