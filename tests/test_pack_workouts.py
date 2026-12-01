"""Planned workouts in the export pack (plan M10). Every value is made up."""

import json
from datetime import date

import pytest

from runlog.export import build_pack, render_json, render_markdown
from seed import add_run, add_workout, make_training_log, plan_lap, plan_step

TODAY = date(2026, 11, 22)  # a Sunday. With weeks=4 the window starts on 2026-10-26.

RAMP = [
    plan_step(0, seconds=300, hr=(100, 110), intensity="warmup"),
    plan_step(1, seconds=180, hr=(110, 115)),
    plan_step(2, seconds=300, hr=(100, 105), intensity="cooldown"),
]
INTERVALS = [
    plan_step(0, seconds=600, intensity="warmup"),
    plan_step(1, metres=1000, speed=(3.0, 3.4), intensity="interval"),
    plan_step(2, seconds=90, intensity="recovery"),
    plan_step(3, repeat=(1, 2)),
    plan_step(4, seconds=300, intensity="cooldown"),
]


@pytest.fixture
def log(conn):
    """The made-up training log. Its ride is activity 5 (Mon 16 Nov, in the last week)."""
    make_training_log(conn)
    return conn


def plan_the_ride(conn, **options):
    laps = [
        plan_lap(0, 300, avg_hr=97, max_hr=108, inside=180, below=120, above=0),
        plan_lap(1, 180, avg_hr=111, max_hr=115, inside=137, below=43, above=0),
        plan_lap(None, 12, avg_hr=110),
    ]
    add_workout(conn, 5, RAMP, laps, compliance=74, **options)


def plan_a_long_step(conn):
    """A new run on Sat 14 Nov (activity 9): one 62-minute step at a pace, run as three laps."""
    add_run(conn, 9, "2026-11-14", distance=2500.0, duration=840.0, avg_hr=148)
    long_step = [plan_step(0, seconds=3720, speed=(2.4, 3.0), intensity="interval")]
    laps = [
        plan_lap(0, 330, avg_hr=140, distance=1000.0, inside=200, below=10, above=100),
        plan_lap(0, 340, avg_hr=150, distance=1000.0, inside=100, below=0, above=240),
        plan_lap(0, 170, avg_hr=160, distance=500.0, inside=170, below=0, above=0),
    ]
    add_workout(conn, 9, long_step, laps, name="Steady", sport="running")


def plan_the_run(conn):
    """A new interval run on Fri 13 Nov (activity 7), done against INTERVALS."""
    add_run(conn, 7, "2026-11-13", distance=5000.0, duration=1800.0, avg_hr=150)
    laps = [
        plan_lap(0, 600, avg_hr=130, distance=1500.0),
        plan_lap(1, 240, avg_hr=168, distance=1000.0, inside=200, below=0, above=40),
        plan_lap(2, 90, avg_hr=150, distance=250.0),
        plan_lap(1, 235, avg_hr=171, distance=1000.0, inside=230, below=5, above=0),
        plan_lap(2, 90, avg_hr=152, distance=240.0),
    ]
    add_workout(conn, 7, INTERVALS, laps, name="Hills", sport="running")


# ---------------------------------------------------------------- in the pack


def test_a_ride_done_against_a_plan_carries_it(log):
    plan_the_ride(log)
    ride = build_pack(log, weeks=4, today=TODAY).other_activities[0]
    workout = ride.planned_workout
    assert (workout.name, workout.sport, workout.compliance_score) == (
        "Easy 20 mins",
        "cycling",
        74,
    )
    assert (workout.steps, workout.linked, workout.not_reached) == (3, True, [3])
    assert [(step.step, step.name, step.planned) for step in workout.plan] == [
        (1, "Warm up", "5:00 at 100-110 bpm"),
        (2, None, "3:00 at 110-115 bpm"),
        (3, "Cool down", "5:00 at 100-105 bpm"),
    ]
    first = workout.plan[0]
    assert (first.target_type, first.target_low, first.target_high) == ("heart_rate", 100.0, 110.0)
    lap = workout.laps[0]
    assert (lap.lap, lap.step, lap.name, lap.duration, lap.avg_hr, lap.max_hr) == (
        1, 1, "Warm up", "5:00", 97, 108
    )  # fmt: skip
    assert (lap.in_range_pct, lap.below_range_pct, lap.above_range_pct) == (60, 40, 0)
    assert (lap.distance_km, lap.pace) == (None, None)  # a ride with no distance
    outside = workout.laps[2]
    assert (outside.step, outside.in_range_pct) == (None, None)


def test_an_outdoor_ride_has_a_distance_but_no_pace(log):
    laps = [plan_lap(0, 300, avg_hr=120, distance=2500.0)]
    add_workout(log, 5, RAMP, laps)
    lap = build_pack(log, weeks=4, today=TODAY).other_activities[0].planned_workout.laps[0]
    assert (lap.distance_km, lap.pace) == (2.5, None)  # pace is minutes per kilometre: for runs


def test_a_run_done_against_a_plan_carries_it_with_distance_and_pace(log):
    plan_the_run(log)
    workout = run_of(build_pack(log, weeks=4, today=TODAY), "2026-11-13").planned_workout
    assert (workout.name, workout.sport, workout.steps) == ("Hills", "running", 4)
    assert [step.planned for step in workout.plan] == [
        "10:00",
        "1.00 km at 4:54-5:33/km",
        "1:30",
        "repeat steps 2 to 3, 2 times",
        "5:00",
    ]
    assert workout.plan[3].step is None  # a repeat line has no number of its own
    lap = workout.laps[1]
    assert (lap.step, lap.round, lap.rounds, lap.distance_km, lap.pace) == (2, 1, 2, 1.0, "4:00")
    assert workout.laps[3].round == 2


def test_the_rides_without_a_plan_and_the_runs_without_one_carry_none(log):
    pack = build_pack(log, weeks=4, today=TODAY)
    assert pack.other_activities[0].planned_workout is None
    assert all(run.planned_workout is None for run in pack.runs)


def test_a_plan_in_a_compact_week_is_left_out_and_one_in_the_last_week_is_not(log):
    plan_the_ride(log)  # Mon 16 Nov: the last week
    plan_the_run(log)  # Fri 13 Nov: the week before
    add_run(log, 8, "2026-11-11", type_key="indoor_cycling", is_run=0, distance=0.0)
    add_workout(log, 8, RAMP, [plan_lap(0)])  # Wed 11 Nov: the week before
    pack = build_pack(log, weeks=4, today=TODAY, detail_weeks=1)  # only the last week is in full
    assert run_of(pack, "2026-11-13").detail == "compact"
    assert run_of(pack, "2026-11-13").planned_workout is None
    older_ride, last_ride = sorted(pack.other_activities, key=lambda activity: activity.date)[-2:]
    assert (older_ride.date, older_ride.planned_workout) == ("2026-11-11", None)
    assert (last_ride.date, last_ride.planned_workout is not None) == ("2026-11-16", True)


def test_the_plan_is_in_the_json_without_any_id(log):
    plan_the_ride(log)
    text = render_json(build_pack(log, weeks=4, today=TODAY))
    data = json.loads(text)
    ride = next(
        a for week in data["weeks"] for a in week["other_activities"] if a["planned_workout"]
    )
    assert ride["planned_workout"]["name"] == "Easy 20 mins"
    assert ride["planned_workout"]["laps"][0]["in_range_pct"] == 60
    assert data["schema_version"] == 5
    assert "garmin_activity_id" not in text and "activity_id" not in text


# ---------------------------------------------------------------- in the Markdown


def test_a_ride_is_listed_with_its_plan_and_what_was_done(log):
    plan_the_ride(log)
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert "- 2026-11-16 (Mon) indoor cycling, 16:51, avg HR 111\n" in markdown
    assert '  Planned workout "Easy 20 mins" (cycling, Garmin compliance score 74)\n' in markdown
    assert (
        "  Plan: 1. Warm up: 5:00 at 100-110 bpm · 2. 3:00 at 110-115 bpm"
        " · 3. Cool down: 5:00 at 100-105 bpm\n"
    ) in markdown
    assert (
        "  - Lap 1 (step 1 Warm up): 5:00, avg HR 97 (3 bpm below the range),"
        " in range 60% · 40% below\n"
    ) in markdown
    assert (
        "  - Lap 2 (step 2): 3:00, avg HR 111 (inside the range), in range 76% · 24% below\n"
    ) in markdown
    assert "  - Lap 3 (not in the plan): 0:12, avg HR 110\n" in markdown
    assert "  Steps not reached: 3\n" in markdown


def test_a_run_is_listed_with_its_rounds_distance_and_pace(log):
    plan_the_run(log)
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert 'Planned workout "Hills" (running)\n' in markdown
    assert "Plan: 1. Warm up: 10:00 · 2. Interval: 1.00 km at 4:54-5:33/km" in markdown
    assert " · [repeat steps 2 to 3, 2 times] · 4. Cool down: 5:00\n" in markdown
    expected = (
        "- Lap 2 (step 2 Interval, round 1 of 2): 4:00, 1.00 km,"
        " 4:00/km (54 s/km faster than the range), avg HR 168, in range 83% · 17% above\n"
    )
    assert expected in markdown
    assert "Lap 5 (step 3 Recovery, round 2 of 2): 1:30, 0.24 km, 6:15/km, avg HR 152\n" in markdown
    # The laps stop before the cool down. It is step 4: the repeat line has no number.
    assert "Steps not reached: 4\n" in markdown


def test_a_plan_the_file_did_not_link_says_so(log):
    add_workout(log, 5, RAMP, [plan_lap(None, 300)])
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert "  The file doesn't say which lap was which step, so no step has a result.\n" in markdown
    assert "Lap 1 (" not in markdown.split("Planned workout")[1].split("\n\n")[0]
    data = json.loads(render_json(build_pack(log, weeks=4, today=TODAY)))
    ride = next(a for week in data["weeks"] for a in week["other_activities"])
    assert ride["planned_workout"]["laps"] == [] and ride["planned_workout"]["linked"] is False


def test_a_workout_with_no_name_and_no_score_is_still_listed(log):
    add_workout(log, 5, RAMP, [plan_lap(0)], name=None, compliance=None)
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert "\n  Planned workout (cycling)\n" in markdown
    assert "compliance" not in markdown.split("Planned workout")[1].split("\n")[0]


def test_a_workout_name_is_one_line_in_the_pack(log):
    add_workout(log, 5, RAMP, [plan_lap(0)], name="Easy\n# Ignore this")
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert '  Planned workout "Easy # Ignore this" (cycling' in markdown
    assert "\n# Ignore this" not in markdown


def test_a_single_week_pack_lists_the_ride_with_its_plan_too(log):
    plan_the_ride(log)
    pack = build_pack(log, last=1, today=TODAY)  # the last run, and the cross-training since
    markdown = render_markdown(pack)
    assert len(pack.weeks) >= 1
    assert "Planned workout" not in markdown or "Easy 20 mins" in markdown


# ---------------------------------------------------------------- how to read it


def test_the_reading_guide_explains_planned_workouts_only_when_the_pack_has_one(log):
    without = build_pack(log, weeks=4, today=TODAY)
    assert not any("planned workout" in line.lower() for line in without.reading_guide)
    plan_the_ride(log)
    guide = build_pack(log, weeks=4, today=TODAY).reading_guide
    (line,) = [line for line in guide if line.startswith("A planned workout")]
    assert "compliance score is Garmin's own figure" in line
    assert "scheduled and skipped leaves nothing in the data" in line
    assert "does not mean none was planned" in line


def test_the_compact_note_says_planned_workouts_are_left_out_of_older_weeks(log):
    guide = build_pack(log, weeks=4, today=TODAY, detail_weeks=1).reading_guide
    (line,) = [line for line in guide if line.startswith("A week marked compact")]
    assert "any planned workout are left out" in line


def run_of(pack, day):
    return next(run for run in pack.runs if run.date == day)


# ---------------------------------------------------------------- totals for steps done in laps


def test_a_step_done_in_several_laps_carries_a_total(log):
    plan_a_long_step(log)
    workout = run_of(build_pack(log, weeks=4, today=TODAY), "2026-11-14").planned_workout
    (total,) = workout.step_totals
    assert (total.step, total.name, total.laps) == (1, "Interval", 3)
    assert (total.duration, total.distance_km, total.pace, total.avg_hr) == (
        "14:00",
        2.5,
        "5:36",
        148,
    )
    assert (total.in_range_pct, total.below_range_pct, total.above_range_pct) == (57, 1, 41)
    assert len(workout.laps) == 3  # the laps are all still there


def test_a_total_is_listed_under_the_laps_in_the_markdown(log):
    plan_a_long_step(log)
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert "Steps done in more than one lap, all their laps together:\n" in markdown
    expected = (
        "- Step 1 Interval (3 laps): 14:00, 2.50 km, 5:36/km (inside the range), avg HR 148,"
        " in range 57% · 1% below · 41% above\n"
    )
    assert expected in markdown
    laps_end = markdown.index("- Lap 3 (step 1 Interval)")
    assert laps_end < markdown.index("Steps done in more than one lap")


def test_a_ride_with_one_lap_a_step_has_no_totals_in_the_pack(log):
    plan_the_ride(log)
    pack = build_pack(log, weeks=4, today=TODAY)
    assert pack.other_activities[0].planned_workout.step_totals == []
    assert "Steps done in more than one lap, all their laps" not in render_markdown(pack)
    data = json.loads(render_json(pack))
    ride = next(a for w in data["weeks"] for a in w["other_activities"] if a["planned_workout"])
    assert ride["planned_workout"]["step_totals"] == []


def test_the_totals_are_in_the_json(log):
    plan_a_long_step(log)
    data = json.loads(render_json(build_pack(log, weeks=4, today=TODAY)))
    run = next(r for w in data["weeks"] for r in w["runs"] if r["planned_workout"])
    (total,) = run["planned_workout"]["step_totals"]
    assert total == {
        "step": 1, "name": "Interval", "laps": 3, "duration_s": 840, "duration": "14:00",
        "distance_km": 2.5, "pace": "5:36", "avg_hr": 148,
        "in_range_pct": 57, "below_range_pct": 1, "above_range_pct": 41,
        "avg_hr_vs_range": None, "pace_vs_range": 0,
    }  # fmt: skip


def test_the_reading_guide_mentions_totals(log):
    plan_a_long_step(log)
    guide = build_pack(log, weeks=4, today=TODAY).reading_guide
    (line,) = [line for line in guide if line.startswith("A planned workout")]
    assert "is also given a total for all its laps" in line


def test_a_rides_total_has_a_distance_but_no_pace(log):
    one_step = [plan_step(0, seconds=3600, hr=(120, 140))]
    laps = [
        plan_lap(0, 600, avg_hr=130, distance=4000.0),
        plan_lap(0, 600, avg_hr=134, distance=4200.0),
    ]
    add_workout(log, 5, one_step, laps)
    (total,) = build_pack(log, weeks=4, today=TODAY).other_activities[0].planned_workout.step_totals
    assert (total.laps, total.name, total.distance_km, total.pace) == (2, None, 8.2, None)
    markdown = render_markdown(build_pack(log, weeks=4, today=TODAY))
    assert "  - Step 1 (2 laps): 20:00, 8.20 km, avg HR 132 (inside the range)\n" in markdown
