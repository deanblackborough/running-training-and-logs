import json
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
        "# Training pack: 2026-10-26 to 2026-11-22 (4 weeks)",
        "## How to read this pack",
        "## Data notes",
        "## Athlete",
        "## Ratings and notes: what each one means",
        "## Totals",
        "## Runs, oldest first",
        "## Other activities",
    ]


def test_the_reading_guide_explains_not_recorded_and_the_leftover_lap(markdown):
    assert 'A missing value means "not recorded". It never means zero.' in markdown
    assert "A lap marked + is the shorter leftover at the end of the run" in markdown
    assert "Names and places are deliberately left out" in markdown


def test_the_athlete_section(markdown):
    assert (
        "- max heart rate 177 bpm · lactate threshold heart rate 156 bpm · resting heart rate 46 bpm"
        in markdown
    )
    assert "- Heart rate zones (bpm): Z1 from 98 · Z2 from 123 (HR_RESERVE)" in markdown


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
        "4 runs · 30.2 km · 2:57:35 running time · 1 other activity · notes on 1 of 4" in markdown
    )


def test_the_totals_line_for_a_single_run_and_no_other_activities(conn):
    add_run(conn, 1, "2026-11-20")
    assert (
        "1 run · 8.0 km · 45:00 running time · 0 other activities · notes on 0 of 1"
        in render_markdown(build_pack(conn, weeks=4, today=TODAY))
    )


# ---------------------------------------------------------------- a run


def test_a_run_with_everything(markdown):
    assert (
        '### 2026-11-15 "Hill reps by the canal" (Sun, 8.20 km, 47:10, 5:45/km, avg HR 151, max HR 170)\n'
        "notes: stiff after sitting all day · feel 3 · rpe 6 · back 4 (from km 5) · achilles 0\n"
        "Laps (pace per km, average HR in brackets): 6:00 (140) · 5:40 (150) · 5:50 (155) · +0.70 km 4:05 (150)\n"
        "Also: cadence 160 spm · climb 55 m · training effect 3.1 aerobic, 0.4 anaerobic · load 120\n"
    ) in markdown


def test_a_run_with_only_the_watchs_answers(markdown):
    assert (
        "### 2026-11-20 (Fri, 6.99 km, 45:25, 6:30/km, avg HR 138, max HR 170)\n"
        "feel 3 (watch) · rpe 4 (watch)\n"
    ) in markdown


def test_a_run_after_the_start_date_with_no_notes_says_so(markdown):
    assert (
        "### 2026-11-12 (Thu, 5.00 km, 25:00, 5:00/km, avg HR 145, max HR 170)\n"
        "Ratings and notes: not recorded\n"
    ) in markdown


def test_a_run_from_before_notes_started_has_no_ratings_line_at_all(markdown):
    assert (
        "### 2026-11-01 (Sun, 10.00 km, 1:00:00, 6:00/km, avg HR 140, max HR 170)\n\n### 2026-11-12"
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
    assert "Laps (pace per km, average HR in brackets): 6:15 (140) · 5:46 (141)" in text


def test_intervals_show_their_distance_and_time(conn):
    add_run(conn, 1, "2026-11-20")
    add_laps(conn, 1, (400.0, 92.0, 170, False), (200.0, 70.0, None, False))
    assert "0.40 km 1:32 (170) · 0.20 km 1:10" in render_markdown(
        build_pack(conn, weeks=4, today=TODAY)
    )


def test_lap_text_without_a_heart_rate_or_distance():
    from runlog.export.pack import LapLine

    bare = LapLine(
        number=1,
        distance_km=None,
        duration_s=60.0,
        duration="1:00",
        pace=None,
        avg_hr=None,
        partial=False,
    )
    assert _lap_text(bare) == "1:00"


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
    text = render_markdown(build_pack(conn, weeks=4, today=TODAY))
    assert "No runs in this period." in text


# ---------------------------------------------------------------- the request in front of the pack


def test_a_prompt_goes_in_front_with_a_separator(pack):
    text = render_markdown(pack, "REQUEST FOR CLAUDE\n")
    assert text.startswith("REQUEST FOR CLAUDE\n\n---\n\n# Training pack:")
    assert render_markdown(pack).startswith("# Training pack:")


def test_the_analysis_prompt_exists_and_tells_the_runner_what_to_fill_in():
    assert "analysis" in available_prompts()
    text = load_prompt("analysis")
    assert "[Replace this with your races" in text
    assert '"Not recorded" means I didn\'t enter a value' in text
    assert "Data notes" in text


@pytest.mark.parametrize("bad", ["nope", "", "../analysis", "analysis.md", "ANALYSIS", "a/b"])
def test_an_unknown_or_unsafe_prompt_name_is_refused(bad):
    with pytest.raises(PromptError, match="no prompt called"):
        load_prompt(bad)


# ---------------------------------------------------------------- JSON


def test_json_is_valid_and_has_a_version(pack):
    data = json.loads(render_json(pack))
    assert data["schema_version"] == 1
    assert [run["date"] for run in data["runs"]] == [
        "2026-11-01",
        "2026-11-12",
        "2026-11-15",
        "2026-11-20",
    ]
    assert data["totals"]["runs"] == 4


def test_json_carries_the_same_facts_as_markdown_with_the_structure_kept(pack):
    run = next(r for r in json.loads(render_json(pack))["runs"] if r["date"] == "2026-11-15")
    assert run["title"] == "Hill reps by the canal" and run["notes_status"] == "recorded"
    assert {"key": "back", "kind": "scale", "value": 4, "note": "from km 5"} in run["entries"]
    assert {"key": "achilles", "kind": "scale", "value": 0, "note": None} in run["entries"]
    assert run["laps"][3]["partial"] is True
    watch = next(r for r in json.loads(render_json(pack))["runs"] if r["date"] == "2026-11-20")
    assert watch["watch_suggestions"] == {"feel": 3, "rpe": 4}
    assert (
        next(r for r in json.loads(render_json(pack))["runs"] if r["date"] == "2026-11-12")[
            "notes_status"
        ]
        == "not_recorded"
    )


def test_json_keeps_accented_text_readable(conn):
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "notes", text="Café stop at Saint-Étienne")
    assert "Café stop at Saint-Étienne" in render_json(build_pack(conn, weeks=4, today=TODAY))
