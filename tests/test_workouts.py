"""Reading planned workouts back for the pages and the export (plan M10). All made up."""

import pytest

from runlog import workouts
from runlog.workouts import (
    NOT_DONE,
    Done,
    Step,
    get_workout,
    kind_of,
    label_of,
    page_view,
    plan_text,
    range_shares,
    range_text,
    repeat_text,
    shares_text,
    step_label,
    step_totals,
    target_text,
    view_of,
)
from seed import add_run, add_workout, plan_lap, plan_step

DAY = "2026-11-10"

# A ride like the real ones: a warm up, three ramping steps, a cool down.
RAMP = [
    plan_step(0, seconds=300, hr=(100, 110), intensity="warmup"),
    plan_step(1, seconds=180, hr=(110, 115)),
    plan_step(2, seconds=180, hr=(115, 120)),
    plan_step(3, seconds=300, hr=(100, 105), intensity="cooldown"),
]

# An interval run: warm up, then (hard, easy) three times, then a cool down.
INTERVALS = [
    plan_step(0, seconds=600, intensity="warmup"),
    plan_step(1, metres=1000, speed=(3.0, 3.4), intensity="interval"),
    plan_step(2, seconds=90, intensity="recovery"),
    plan_step(3, repeat=(1, 3)),
    plan_step(4, seconds=300, intensity="cooldown"),
]


@pytest.fixture
def ride(conn):
    add_run(conn, 1, DAY, type_key="indoor_cycling", is_run=0, distance=0.0, duration=960.0)
    return 1


def step_of(**kwargs) -> Step:
    values = dict(
        index=0, number=1, name=None, intensity="active", duration_type="time", duration_s=300.0,
        duration_m=None, repeat_from=None, repeat_times=None, target_type="open",
        target_zone=None, target_low=None, target_high=None,
    )  # fmt: skip
    return Step(**{**values, **kwargs})


def done_of(**kwargs) -> Done:
    values = dict(
        lap_number=1, step=None, round=None, rounds=None, duration_s=300.0, distance_m=None,
        avg_hr=None, max_hr=None, in_range_s=None, below_range_s=None, above_range_s=None,
    )  # fmt: skip
    return Done(**{**values, **kwargs})


# ---------------------------------------------------------------- reading it back


def test_an_activity_with_no_workout_has_none(conn, ride):
    assert get_workout(conn, ride) is None
    assert view_of(conn, ride) is None
    assert get_workout(conn, 999) is None


def test_a_workout_comes_back_with_its_steps_and_laps(conn, ride):
    laps = [
        plan_lap(0, 300, avg_hr=97, inside=180, below=120, above=0),
        plan_lap(1, 180, avg_hr=111),
    ]
    add_workout(conn, ride, RAMP, laps, compliance=74)
    workout = get_workout(conn, ride)
    assert (workout.name, workout.sport, workout.compliance) == ("Easy 20 mins", "cycling", 74)
    assert [step.number for step in workout.steps] == [1, 2, 3, 4]
    assert workout.steps[0].intensity == "warmup" and workout.steps[0].target_low == 100.0
    assert [(done.lap_number, done.step.number) for done in workout.laps] == [(1, 1), (2, 2)]
    assert workout.laps[0].in_range_s == 180.0 and workout.laps[1].in_range_s is None
    assert workout.linked is True


def test_steps_not_reached_are_those_no_lap_was_done_against(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(0), plan_lap(1)])
    assert [step.number for step in get_workout(conn, ride).not_reached] == [3, 4]


def test_a_lap_outside_the_plan_has_no_step_and_the_plan_is_still_linked(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(0), plan_lap(None, 12)])
    workout = get_workout(conn, ride)
    assert workout.laps[1].step is None and workout.linked is True


def test_a_file_that_did_not_say_which_lap_was_which_step_is_not_linked(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(None), plan_lap(None)])
    workout = get_workout(conn, ride)
    assert workout.linked is False
    assert workout.not_reached == []  # nothing can be called "not reached" without the links


def test_a_plan_with_no_laps_at_all_is_not_linked(conn, ride):
    add_workout(conn, ride, RAMP, [])
    workout = get_workout(conn, ride)
    assert (workout.linked, workout.not_reached) == (False, [])
    assert [step.number for step in workout.planned_steps] == [1, 2, 3, 4]


def test_repeat_markers_are_not_numbered_and_are_not_planned_steps(conn):
    add_run(conn, 2, DAY)
    add_workout(conn, 2, INTERVALS, [plan_lap(0)], sport="running")
    workout = get_workout(conn, 2)
    assert [step.number for step in workout.steps] == [1, 2, 3, None, 4]
    assert [step.number for step in workout.planned_steps] == [1, 2, 3, 4]


def test_each_lap_of_a_repeat_says_which_round_it_was(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(0), *[plan_lap(step) for step in (1, 2) * 3], plan_lap(4)]
    add_workout(conn, 2, INTERVALS, laps, sport="running")
    workout = get_workout(conn, 2)
    assert [(done.step.number, done.round, done.rounds) for done in workout.laps] == [
        (1, None, None),
        (2, 1, 3), (3, 1, 3), (2, 2, 3), (3, 2, 3), (2, 3, 3), (3, 3, 3),
        (4, None, None),
    ]  # fmt: skip
    assert workout.not_reached == []


def test_a_lap_beyond_the_last_round_is_not_called_a_round(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(step) for step in (0, 1, 2, 1, 2, 1, 2, 1)]  # one more hard lap than planned
    add_workout(conn, 2, INTERVALS, laps, sport="running")
    last = get_workout(conn, 2).laps[-1]
    assert (last.step.number, last.round, last.rounds) == (2, None, None)


def test_a_workout_that_stopped_part_way_through_a_repeat_names_what_it_missed(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(step) for step in (0, 1, 2, 1)]  # stopped in round 2, before the recovery
    add_workout(conn, 2, INTERVALS, laps, sport="running")
    # Step 3 (the recovery) was done once, so it counts as reached: the plan can't say more.
    assert [step.number for step in get_workout(conn, 2).not_reached] == [4]


def test_the_inner_repeat_wins_when_repeats_are_inside_one_another(conn):
    add_run(conn, 2, DAY)
    plan = [
        plan_step(0, seconds=60),
        plan_step(1, seconds=60),
        plan_step(2, repeat=(1, 3)),  # the inner repeat: step 1, three rounds
        plan_step(3, repeat=(0, 2)),  # the outer repeat: steps 0 and 1, two rounds
    ]
    add_workout(conn, 2, plan, [plan_lap(0), plan_lap(1)], sport="running")
    rounds = {done.step.number: done.rounds for done in get_workout(conn, 2).laps}
    # Step 0 is only in the outer repeat. Step 1 is in both, and the one that starts later wins.
    assert rounds == {1: 2, 2: 3}


# ---------------------------------------------------------------- the words


def test_a_step_is_labelled_with_its_number_and_what_it_is():
    assert step_label(step_of(number=1, intensity="warmup"), None, None) == "1 Warm up"
    assert step_label(step_of(number=3, name="Magic mile", intensity="interval"), 2, 4) == (
        "3 Magic mile, round 2 of 4"
    )
    assert step_label(step_of(number=5, intensity=None), None, None) == "5"
    assert step_label(None, None, None) == "Not in the plan"
    assert label_of(2, "Rest", None, 3) == "2 Rest"  # a round needs both numbers
    assert kind_of(step_of(intensity="cooldown")) == "Cool down"
    assert kind_of(step_of(intensity=None)) is None
    assert kind_of(step_of(intensity="active")) is None  # the plain default says nothing


@pytest.mark.parametrize(
    ("step", "text"),
    [
        (step_of(duration_s=300.0), "5:00"),
        (step_of(duration_s=3725.0), "1:02:05"),
        (step_of(duration_type="distance", duration_s=None, duration_m=1500.0), "1.50 km"),
        (step_of(duration_type="open", duration_s=None), "until the lap button"),
        (step_of(duration_type="other", duration_s=None), "a length the app can't read"),
    ],
)
def test_how_long_a_step_lasts(step, text):
    assert workouts.duration_text(step) == text


@pytest.mark.parametrize(
    ("step", "sport", "text"),
    [
        (step_of(), "cycling", None),
        (
            step_of(target_type="heart_rate", target_low=100.0, target_high=110.0),
            "cycling",
            "100-110 bpm",
        ),
        (step_of(target_type="heart_rate", target_zone=3), "running", "heart rate zone 3"),
        # A pace range reads faster end first: 3.4 m/s is 4:54/km and 3.0 m/s is 5:33/km.
        (step_of(target_type="speed", target_low=3.0, target_high=3.4), "running", "4:54-5:33/km"),
        (step_of(target_type="speed", target_low=7.0, target_high=8.5), "cycling", "25-31 km/h"),
        (step_of(target_type="speed", target_zone=2), "running", "pace zone 2"),
        (step_of(target_type="speed", target_zone=2), "cycling", "speed zone 2"),
        (
            step_of(target_type="cadence", target_low=150.0, target_high=170.0),
            "running",
            "150-170 steps/min",
        ),
        (step_of(target_type="cadence", target_low=80.0, target_high=90.0), "cycling", "80-90 rpm"),
        (step_of(target_type="heart_rate"), "cycling", "a heart_rate target"),
        (step_of(target_type="other"), "cycling", "a target the app can't read"),
    ],
)
def test_what_a_step_asks_for(step, sport, text):
    assert target_text(step, sport) == text


def test_the_plan_for_a_step_joins_its_length_and_its_target():
    hard = step_of(target_type="heart_rate", target_low=100.0, target_high=110.0)
    assert plan_text(hard, "cycling") == "5:00 at 100-110 bpm"
    assert plan_text(step_of(), "cycling") == "5:00"
    assert (
        plan_text(step_of(duration_type="open", duration_s=None), "cycling")
        == "until the lap button"
    )


def test_a_repeat_marker_says_which_steps_it_repeats(conn):
    add_run(conn, 2, DAY)
    add_workout(conn, 2, INTERVALS, [plan_lap(1)], sport="running")
    workout = get_workout(conn, 2)
    assert repeat_text(workout, workout.steps[3]) == "repeat steps 2 to 3, 3 times"
    # A repeat of one step says "step", and one that names nothing we have says so.
    single = [plan_step(0, seconds=60), plan_step(1, repeat=(0, 5))]
    add_run(conn, 3, DAY)
    add_workout(conn, 3, single, [plan_lap(0)], sport="running")
    workout = get_workout(conn, 3)
    assert repeat_text(workout, workout.steps[1]) == "repeat step 1, 5 times"
    lost = [plan_step(0, seconds=60), plan_step(1, repeat=(7, 2))]
    add_run(conn, 4, DAY)
    add_workout(conn, 4, lost, [plan_lap(0)], sport="running")
    workout = get_workout(conn, 4)
    assert repeat_text(workout, workout.steps[1]) == "repeat the steps before, 2 times"


def test_the_shares_of_a_lap_in_and_out_of_range():
    done = done_of(in_range_s=180.0, below_range_s=60.0, above_range_s=60.0)
    assert range_shares(done) == (60, 20, 20)
    assert range_text(done) == "60% · 20% below · 20% above"
    assert range_text(done_of(in_range_s=300.0, below_range_s=0.0, above_range_s=0.0)) == "100%"
    assert range_text(done_of(in_range_s=150.0, below_range_s=0.0, above_range_s=150.0)) == (
        "50% · 50% above"
    )
    assert shares_text(75, 25, 0) == "75% · 25% below"


def test_a_lap_with_no_range_or_no_readings_has_no_shares():
    assert range_shares(done_of()) is None
    assert range_text(done_of()) == "–"
    assert range_shares(done_of(in_range_s=0.0, below_range_s=0.0, above_range_s=0.0)) is None
    assert range_shares(done_of(in_range_s=5.0, below_range_s=None, above_range_s=1.0)) is None


# ---------------------------------------------------------------- the run page's table


def test_the_page_view_puts_each_lap_beside_its_step_and_then_the_steps_not_done(conn, ride):
    laps = [
        plan_lap(0, 300, avg_hr=97, inside=180, below=120, above=0),
        plan_lap(1, 180, avg_hr=111, inside=137, below=43, above=0),
        plan_lap(None, 12, avg_hr=110),
    ]
    add_workout(conn, ride, RAMP, laps, compliance=74)
    view = view_of(conn, ride)
    assert (view.title, view.sport, view.compliance, view.linked) == (
        "Easy 20 mins", "Cycling", 74, True
    )  # fmt: skip
    rows = [(r.step, r.planned, r.done, r.avg_hr, r.in_range, r.not_done) for r in view.rows]
    assert rows == [
        ("1 Warm up", "5:00 at 100-110 bpm", "5:00", "97", "60% · 40% below", False),
        ("2", "3:00 at 110-115 bpm", "3:00", "111", "76% · 24% below", False),
        ("Not in the plan", "–", "0:12", "110", "–", False),
        ("3", "3:00 at 115-120 bpm", NOT_DONE, "–", "–", True),
        ("4 Cool down", "5:00 at 100-105 bpm", NOT_DONE, "–", "–", True),
    ]


def test_a_runs_row_has_its_distance_and_pace(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(1, 240, avg_hr=170, distance=1000.0, inside=200, below=0, above=40)]
    add_workout(conn, 2, INTERVALS, laps, sport="running")
    view = view_of(conn, 2)
    assert view.sport == "Running"
    row = view.rows[0]
    assert (row.step, row.done, row.in_range) == (
        "2 Interval, round 1 of 3", "4:00 · 1.00 km · 4:00 /km", "83% · 17% above"
    )  # fmt: skip
    assert row.planned == "1.00 km at 4:54-5:33/km"


def test_a_ride_with_a_distance_does_not_show_a_pace(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(0, 300, distance=2500.0)])
    assert view_of(conn, ride).rows[0].done == "5:00"


def test_an_unlinked_plan_shows_the_plan_alone(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(None, 300, avg_hr=100)])
    view = view_of(conn, ride)
    assert view.linked is False
    assert [(r.step, r.done, r.not_done) for r in view.rows][:2] == [
        ("1 Warm up", "–", False), ("2", "–", False)
    ]  # fmt: skip
    assert len(view.rows) == 4  # every planned step, and none of them "not done"


def test_a_workout_with_no_name_has_no_title(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(0)], name=None)
    assert page_view(get_workout(conn, ride)).title is None


# ---------------------------------------------------------------- a step done in several laps

# One long step at a pace, run as kilometre laps (the real shape of "1:02:00 at 5:30-6:54/km").
LONG_STEP = [plan_step(0, seconds=3720, speed=(2.4, 3.0), intensity="interval")]


def km_laps():
    return [
        plan_lap(0, 330, avg_hr=140, distance=1000.0, inside=200, below=10, above=100),
        plan_lap(0, 340, avg_hr=150, distance=1000.0, inside=100, below=0, above=240),
        plan_lap(0, 170, avg_hr=160, distance=500.0, inside=170, below=0, above=0),
    ]


def test_a_step_done_in_several_laps_gets_a_total(conn):
    add_run(conn, 2, DAY)
    add_workout(conn, 2, LONG_STEP, km_laps(), sport="running")
    (total,) = step_totals(get_workout(conn, 2))
    assert (total.step.number, total.laps, total.duration_s, total.distance_m) == (
        1,
        3,
        840.0,
        2500.0,
    )
    # The shares are over the seconds of every lap together: 470 in, 10 below, 340 above.
    assert (total.in_range_s, total.below_range_s, total.above_range_s) == (470.0, 10.0, 340.0)
    assert workouts.total_shares(total) == (57, 1, 41)


def test_the_average_heart_rate_counts_each_lap_for_the_time_it_lasted(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(0, 100, avg_hr=100), plan_lap(0, 300, avg_hr=120)]
    add_workout(conn, 2, LONG_STEP, laps, sport="running")
    assert step_totals(get_workout(conn, 2))[0].avg_hr == 115  # not the plain 110 of the two laps


def test_laps_with_no_heart_rate_do_not_count_towards_the_average(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(0, 100, avg_hr=100), plan_lap(0, 900, avg_hr=None)]
    add_workout(conn, 2, LONG_STEP, laps, sport="running")
    total = step_totals(get_workout(conn, 2))[0]
    assert (total.avg_hr, total.duration_s) == (100, 1000.0)  # the time still counts
    add_run(conn, 3, DAY)
    add_workout(conn, 3, LONG_STEP, [plan_lap(0, 100), plan_lap(0, 100)], sport="running")
    assert step_totals(get_workout(conn, 3))[0].avg_hr is None


def test_laps_with_no_readings_are_left_out_of_the_shares_but_not_of_the_time(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(0, 100, inside=60, below=40, above=0), plan_lap(0, 500, avg_hr=120)]
    add_workout(conn, 2, LONG_STEP, laps, sport="running")
    total = step_totals(get_workout(conn, 2))[0]
    assert total.duration_s == 600.0
    assert workouts.total_shares(total) == (60, 40, 0)  # only the first lap had readings
    add_run(conn, 3, DAY)
    add_workout(conn, 3, LONG_STEP, [plan_lap(0, 100), plan_lap(0, 100)], sport="running")
    unread = step_totals(get_workout(conn, 3))[0]
    assert (unread.in_range_s, workouts.total_shares(unread)) == (None, None)


def test_a_total_has_no_distance_when_no_lap_has_one(conn, ride):
    add_workout(conn, ride, LONG_STEP, [plan_lap(0, 100), plan_lap(0, 100)])
    assert step_totals(get_workout(conn, ride))[0].distance_m is None


def test_a_step_done_in_one_lap_has_no_total(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(0), plan_lap(1), plan_lap(2)])
    assert step_totals(get_workout(conn, ride)) == []


def test_a_repeated_step_is_totalled_over_its_rounds_and_the_totals_follow_the_plan(conn):
    add_run(conn, 2, DAY)
    laps = [plan_lap(step, 60 + 10 * step) for step in (0, 1, 2, 1, 2, 1, 2, 4)]
    add_workout(conn, 2, INTERVALS, laps, sport="running")
    totals = step_totals(get_workout(conn, 2))
    assert [(t.step.number, t.laps, t.duration_s) for t in totals] == [(2, 3, 210.0), (3, 3, 240.0)]


def test_a_plan_the_file_did_not_link_has_no_totals(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(None), plan_lap(None)])
    assert step_totals(get_workout(conn, ride)) == []
    assert page_view(get_workout(conn, ride)).totals == []


def test_the_page_view_puts_a_total_row_for_each_step_done_in_several_laps(conn):
    add_run(conn, 2, DAY)
    add_workout(conn, 2, LONG_STEP, km_laps(), sport="running")
    view = view_of(conn, 2)
    (row,) = view.totals
    assert (row.step, row.laps, row.avg_hr, row.in_range) == (
        "1 Interval", 3, "148", "57% · 1% below · 41% above"
    )  # fmt: skip
    assert row.planned == "1:02:00 at 5:33-6:57/km"
    assert row.done == "14:00 · 2.50 km · 5:36 /km"


def test_the_page_view_has_no_totals_for_a_ride_done_one_lap_a_step(conn, ride):
    add_workout(conn, ride, RAMP, [plan_lap(0), plan_lap(1)])
    assert view_of(conn, ride).totals == []
