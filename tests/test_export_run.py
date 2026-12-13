"""One run on its own (`build_run`), the lookups around it, and the pack's section sizes.

Every value is made up. The log is the same made-up one the golden files use (see seed.py).
"""

import json
from datetime import date

import pytest

import seed
from runlog import shoes
from runlog.export import (
    available_prompts,
    build_pack,
    build_run,
    describe_prompt,
    describe_sections,
    find_run,
    recent_runs,
    render_json,
    render_markdown,
    render_run_json,
    render_run_markdown,
)
from runlog.export.render import RUNS_TITLE, SECTION_PURPOSE

TODAY = date(2026, 11, 22)  # a Sunday


@pytest.fixture
def log(conn):
    seed.make_long_log(conn)
    return conn


def run_on(conn, day, today=TODAY):
    return build_run(conn, today=today, activity_id=find_run(conn, day, today=today))


# ---------------------------------------------------------------- the run


def test_a_single_run_is_the_packs_own_block_for_it(log):
    """Whatever the pack says about the run, the single run says the same, and nothing else."""
    single = render_run_markdown(run_on(log, "2026-11-22"))
    pack = render_markdown(build_pack(log, today=TODAY, last=1))
    block = pack.split("## Runs, oldest first\n\n", 1)[1].rstrip("\n")
    assert single.rstrip("\n") == block.replace("### ", "# ", 1)


def test_a_single_run_has_the_laps_ratings_and_zone_ranges_it_had(log):
    text = render_run_markdown(run_on(log, "2026-11-10"))
    assert "Laps (pace per km" in text and "+0.50 km in 2:30 = 5:00/km" in text
    assert "Zone ranges (bpm): Z1 103-127" in text  # said in full: no earlier run to point to
    assert "same as" not in text
    titled = render_run_markdown(run_on(log, "2026-11-21"))
    assert titled.startswith('# 2026-11-21 "Long one by the river"')
    assert "notes: felt strong last 3 km easy" in titled
    assert "Zone ranges (bpm): Z1 98-122" in titled  # this run's own ranges, not today's


def test_a_single_run_with_no_saved_zone_ranges_says_so(conn):
    seed.add_run(conn, 1, "2026-11-20", zone1_s=600, zone2_s=600, zone3_s=0, zone4_s=0, zone5_s=0)
    export = build_run(conn, today=TODAY, activity_id=1)
    assert export.zone_set is None
    assert "Zone ranges: not saved for this run" in render_run_markdown(export)


def test_a_single_run_leaves_out_everything_around_it(log):
    text = render_run_markdown(run_on(log, "2026-11-22"))
    assert [line for line in text.splitlines() if line.startswith("#")] == [text.splitlines()[0]]
    for left_out in (
        "About the runner",
        "How to read",
        "Rolling totals",
        "Day by day",
        "Other activities",
        "Generated on",
        "What is missing",
    ):
        assert left_out not in text
    assert seed.GARMIN_NAME not in text and "Sandwell" not in text
    assert len(text) < 1_000


def test_a_single_run_in_json_is_the_same_run(log):
    export = run_on(log, "2026-11-21")
    data = json.loads(render_run_json(export))
    assert list(data) == ["kind", "schema_version", "generated_on", "run", "zone_set"]
    assert data["kind"] == "single_run" and data["generated_on"] == "2026-11-22"
    assert data["run"]["date"] == "2026-11-21" and data["run"]["title"] == "Long one by the river"
    assert data["run"]["zone_set"] == data["zone_set"]["number"] == 1
    assert data["zone_set"]["zones"][0] == {"zone": 1, "low_bpm": 98, "high_bpm": 122}
    pack = json.loads(render_json(build_pack(log, today=TODAY, since=date(2026, 11, 21))))
    in_the_pack = next(run for run in pack["weeks"][-1]["runs"] if run["date"] == "2026-11-21")
    assert data["run"] == in_the_pack


def test_a_single_run_carries_the_workout_it_was_done_against(conn):
    seed.add_run(conn, 7, "2026-11-13", distance=5000.0, duration=1800.0, avg_hr=150)
    steps = [
        seed.plan_step(0, seconds=600, intensity="warmup"),
        seed.plan_step(1, metres=1000, speed=(3.0, 3.4), intensity="interval"),
    ]
    laps = [
        seed.plan_lap(0, 600, avg_hr=130, distance=1500.0),
        seed.plan_lap(1, 240, avg_hr=168, distance=1000.0, inside=200, below=0, above=40),
    ]
    seed.add_workout(conn, 7, steps, laps, name="Made-up intervals", sport="running")
    text = render_run_markdown(build_run(conn, today=TODAY, activity_id=7))
    assert "Made-up intervals" in text
    pack = render_markdown(build_pack(conn, today=TODAY, last=1))
    assert text.rstrip("\n").split("\n", 1)[1] in pack  # the same planned lines as the pack's


def test_only_a_run_can_be_exported_on_its_own(conn):
    seed.add_run(conn, 3, "2026-11-20", type_key="cycling", is_run=0)
    with pytest.raises(ValueError, match="There is no run with the id 3"):
        build_run(conn, today=TODAY, activity_id=3)


# ---------------------------------------------------------------- finding it


def test_latest_is_the_newest_run_up_to_today(log):
    seed.add_run(log, 900, "2026-11-25")  # after the day the export is made
    assert find_run(log, "latest", today=TODAY) == find_run(log, "2026-11-22", today=TODAY)
    assert find_run(log, " LATEST ", today=TODAY) == find_run(log, "2026-11-22", today=TODAY)
    assert find_run(log, "latest", today=date(2026, 11, 25)) == 900


def test_a_run_can_be_found_by_its_date_or_its_id(conn):
    seed.add_run(conn, 41, "2026-11-20")
    assert find_run(conn, "2026-11-20", today=TODAY) == 41
    assert find_run(conn, "41", today=TODAY) == 41


def test_a_date_with_two_runs_asks_for_an_id(conn):
    seed.add_run(conn, 41, "2026-11-20", hour=7, distance=5000.0)
    seed.add_run(conn, 42, "2026-11-20", hour=17, distance=3000.0)
    with pytest.raises(ValueError) as problem:
        find_run(conn, "2026-11-20", today=TODAY)
    message = str(problem.value)
    assert "2 runs on 2026-11-20" in message and "5.0 km is 41" in message
    assert "3.0 km is 42" in message and "Choose one by its id" in message


@pytest.mark.parametrize(
    ("which", "message"),
    [
        ("2026-11-19", "There is no run on 2026-11-19"),
        ("7", "There is no run with the id 7"),
        ("nonsense", "Say which run"),
        ("2026-13-45", "Say which run"),
        ("", "Say which run"),
        ("9" * 30, "Say which run"),  # more digits than an id, or SQLite, can hold
    ],
)
def test_a_run_that_is_not_there_says_so(conn, which, message):
    seed.add_run(conn, 41, "2026-11-20")
    with pytest.raises(ValueError, match=message):
        find_run(conn, which, today=TODAY)


def test_an_activity_that_is_not_a_run_is_not_found_by_id_or_date(conn):
    seed.add_run(conn, 3, "2026-11-20", type_key="cycling", is_run=0)
    with pytest.raises(ValueError, match="There is no run with the id 3"):
        find_run(conn, "3", today=TODAY)
    with pytest.raises(ValueError, match="There is no run on 2026-11-20"):
        find_run(conn, "2026-11-20", today=TODAY)
    with pytest.raises(ValueError, match="There are no runs yet"):
        find_run(conn, "latest", today=TODAY)


def test_the_runs_to_pick_from_are_the_newest_first(conn):
    for number in range(1, 6):
        seed.add_run(conn, number, f"2026-11-{10 + number}", distance=1000.0 * number)
    seed.add_run(conn, 9, "2026-11-19", type_key="cycling", is_run=0)  # not a run
    choices = recent_runs(conn, today=TODAY, limit=3)
    assert [choice.id for choice in choices] == [5, 4, 3]
    assert choices[0].date == "2026-11-15" and choices[0].weekday == "Sun"
    assert choices[0].distance_km == 5.0 and choices[0].duration == "45:00"


def test_an_older_run_that_was_asked_for_is_in_the_list_too(conn):
    for number in range(1, 6):
        seed.add_run(conn, number, f"2026-11-{10 + number}")
    assert [c.id for c in recent_runs(conn, today=TODAY, limit=2, include=1)] == [5, 4, 1]
    assert [c.id for c in recent_runs(conn, today=TODAY, limit=2, include=5)] == [5, 4]
    assert [c.id for c in recent_runs(conn, today=TODAY, limit=2, include=999)] == [5, 4]


# ---------------------------------------------------------------- what is in a pack


def test_the_parts_of_a_pack_add_up_to_the_pack(log):
    text = render_markdown(build_pack(log, today=TODAY, weeks=4, history_months=2, detail_weeks=2))
    parts = describe_sections(text)
    preamble = text.index("\n## ") + 1  # the title and the line under it
    assert sum(part.characters for part in parts) == len(text) - preamble
    titles = [part.title for part in parts]
    assert titles.count(RUNS_TITLE) == 1 and len(set(titles)) == len(titles)  # weeks are one part
    assert titles[-1] == RUNS_TITLE  # the runs come last


def test_every_part_a_pack_can_have_is_explained(log):
    """A heading added to the pack later must be given a reason on the Export page."""
    seed.set_profile(
        log,
        about_me="A made-up background.",
        current_phase="base",
        phase_base="Easy.",
        phase_block="Hard.",
        limits="A made-up limit.",
        fixed_points="A made-up routine",
        max_hr="182", lthr="160", resting_hr="48",
        hr_zone1_floor="103", hr_zone2_floor="128", hr_zone3_floor="144",
        hr_zone4_floor="156", hr_zone5_floor="170",
    )  # fmt: skip
    shoes.create_shoe(
        log, {"name": "Made-up shoe", "start_km": "100", "as_of_date": "2026-10-01"}, today=TODAY
    )
    seen = set()
    for options in ({"weeks": 4, "history_months": 2}, {"last": 1}):
        text = render_markdown(build_pack(log, today=TODAY, **options))
        parts = describe_sections(text)
        assert all(part.purpose for part in parts), [p.title for p in parts if not p.purpose]
        seen |= {part.title for part in parts}
    assert seen == set(SECTION_PURPOSE)  # and no explanation is left for a part that is gone


def test_the_guide_is_the_biggest_part_of_a_short_pack(log):
    """Why the single run exists: the page and the docs say so, so check that it is true."""
    text = render_markdown(build_pack(log, today=TODAY, last=1))
    sizes = {part.title: part.characters for part in describe_sections(text)}
    assert sizes["How to read this pack"] == max(sizes.values())
    assert sizes["How to read this pack"] > len(text) / 2
    assert 8_000 < len(text) < 15_000  # "around 10,000 characters even for one run"
    assert len(render_run_markdown(run_on(log, "2026-11-22"))) < 1_000  # "a few hundred"


# ---------------------------------------------------------------- the requests


def test_every_request_that_ships_has_a_description():
    assert available_prompts() == ["analysis", "plan"]
    assert all(describe_prompt(name) for name in available_prompts())


def test_a_request_with_no_description_is_just_its_name():
    assert describe_prompt("one-of-your-own") == ""
