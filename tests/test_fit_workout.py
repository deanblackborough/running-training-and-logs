"""Reading a planned workout out of a FIT file (plan M10). Every file here is made up."""

import pytest

from fit_factory import START, lap, make_fit, readings, repeat, step
from runlog.garmin.fit import MAX_READING_GAP_S, _Readings, parse_laps, read_fit


def workout_of(steps, laps=None, sport="cycling", name="Easy 20 mins", **file_fields):
    """Read a file holding this plan, with one lap (done against step 0) unless laps are given."""
    laps = laps if laps is not None else [lap(seconds=300.0, wkt_step_index=0)]
    fit = make_fit(
        laps, sport=sport, workout={"sport": sport, "wkt_name": name}, steps=steps, **file_fields
    )
    return read_fit(fit)


# ---------------------------------------------------------------- the plan


def test_a_heart_rate_plan_is_read_with_plain_beats_per_minute():
    summary = workout_of([step(0, seconds=300, hr=(100, 110)), step(1, seconds=180, hr=(110, 115))])
    workout = summary.workout
    assert workout is not None and (workout.name, workout.sport) == ("Easy 20 mins", "cycling")
    first, second = workout.steps
    assert (first.step_index, first.duration_type, first.duration_s) == (0, "time", 300.0)
    # The file's raw 100 and 110 are the beats per minute. (The SDK reads a raw 100 as the word
    # "bpm_offset": that is why the raw number is used, and why the 100 here must survive.)
    assert (first.target_type, first.target_low, first.target_high) == ("heart_rate", 100.0, 110.0)
    assert (second.target_low, second.target_high) == (110.0, 115.0)
    assert first.intensity == "active" and first.target_zone is None


def test_a_distance_step_and_a_step_until_the_lap_button():
    summary = workout_of([step(0, metres=1500, intensity="warmup"), step(1, intensity="rest")])
    first, second = summary.workout.steps
    assert (first.duration_type, first.duration_m, first.duration_s) == ("distance", 1500.0, None)
    assert first.intensity == "warmup"
    assert (second.duration_type, second.duration_s, second.duration_m) == ("open", None, None)
    assert second.target_type == "open"


def test_a_pace_target_is_metres_per_second():
    summary = workout_of([step(0, metres=1000, speed=(2.4, 3.0))], sport="running")
    target = summary.workout.steps[0]
    assert target.target_type == "speed"
    assert (target.target_low, target.target_high) == (2.4, 3.0)


def test_a_running_cadence_target_is_doubled_to_steps_per_minute():
    running = workout_of([step(0, seconds=30, cadence=(75, 100))], sport="running")
    assert (running.workout.steps[0].target_low, running.workout.steps[0].target_high) == (150, 200)
    riding = workout_of([step(0, seconds=30, cadence=(75, 100))], sport="cycling")
    assert (riding.workout.steps[0].target_low, riding.workout.steps[0].target_high) == (75, 100)


def test_a_zone_target_keeps_the_zone_and_no_range():
    summary = workout_of([step(0, seconds=600, zone=3, zone_of="heart_rate")])
    target = summary.workout.steps[0]
    assert (target.target_type, target.target_zone) == ("heart_rate", 3)
    assert (target.target_low, target.target_high) == (None, None)


def test_a_repeat_step_says_where_it_goes_back_to_and_how_many_rounds():
    plan = [step(0, seconds=60), step(1, seconds=240, hr=(150, 160)), step(2, seconds=90),
            repeat(3, back_to=1, times=4)]  # fmt: skip
    marker = workout_of(plan).workout.steps[3]
    assert (marker.duration_type, marker.repeat_from, marker.repeat_times) == ("repeat", 1, 4)
    assert (marker.target_type, marker.duration_s) == ("open", None)


@pytest.mark.parametrize(
    "target",
    [
        {"hr": (110, 100)},  # the low end above the high end
        {"hr": (10, 20)},  # not a heart rate
        {"hr": (100, 400)},
    ],
)
def test_a_heart_rate_range_that_makes_no_sense_is_not_kept(target):
    summary = workout_of([step(0, seconds=300, **target)])
    kept = summary.workout.steps[0]
    assert kept.target_type == "heart_rate"  # the step still asks for a heart rate...
    assert (kept.target_low, kept.target_high) == (None, None)  # ...but we don't invent a range


def test_a_target_we_do_not_read_is_kept_as_other():
    summary = workout_of([step(0, seconds=300, target_type="power", custom_target_value_low=150)])
    kept = summary.workout.steps[0]
    assert (kept.target_type, kept.target_low, kept.target_zone) == ("other", None, None)


def test_an_unusable_duration_is_kept_as_other():
    summary = workout_of([step(0, seconds=300), step(1, duration_type="calories")])
    assert summary.workout.steps[1].duration_type == "other"


@pytest.mark.parametrize(
    "bad",
    [
        {"seconds": 0},  # no time at all
        {"seconds": 100_000},  # more than a day
        {"metres": 0},
        {"metres": 2_000_000},  # two thousand kilometres
    ],
)
def test_a_length_that_makes_no_sense_is_not_kept(bad):
    summary = workout_of([step(0, seconds=60), step(1, **bad)])
    kept = summary.workout.steps[1]
    assert (kept.duration_type, kept.duration_s, kept.duration_m) == ("other", None, None)


def test_a_pace_that_is_no_pace_is_not_kept():
    fast = workout_of([step(0, metres=1000, speed=(2.0, 60.0))], sport="running")
    assert (fast.workout.steps[0].target_low, fast.workout.steps[0].target_high) == (None, None)


def test_an_intensity_we_do_not_keep_is_left_out():
    # "other" is a real intensity in the file format, but says nothing about the step.
    summary = workout_of([step(0, seconds=60, intensity="other"), step(1, seconds=60)])
    assert summary.workout.steps[0].intensity is None
    assert summary.workout.steps[1].intensity == "active"


def test_names_are_made_safe_to_show():
    messy = "Tempo\x01  run\n\x0f" + "x" * 200
    summary = workout_of([step(0, seconds=60, wkt_step_name="Hard\x02\tpart")], name=messy)
    assert summary.workout.name.startswith("Tempo run x")
    assert len(summary.workout.name) <= 80
    assert summary.workout.steps[0].name == "Hard part"


def test_a_workout_with_no_name_has_none():
    assert workout_of([step(0, seconds=60)], name=None).workout.name is None


# ---------------------------------------------------------------- what counts as a plan


def test_the_watchs_placeholder_with_one_open_step_is_not_a_plan():
    assert workout_of([step(0)], sport="running").workout is None


def test_a_step_until_the_lap_button_among_real_steps_does_not_stop_the_plan_being_kept():
    # Real plans have such a step: "go until you press lap". It is only a placeholder alone.
    plan = [step(0, seconds=300), step(1), step(2, seconds=180, hr=(120, 130))]
    summary = workout_of(plan)
    assert summary.workout is not None and len(summary.workout.steps) == 3


def test_the_flags_in_a_steps_number_are_not_part_of_the_number():
    flagged = step(1, seconds=60, message_index=0x8001)  # the top bit means "selected"
    steps = workout_of([step(0, seconds=60), flagged]).workout.steps
    assert [one.step_index for one in steps] == [0, 1]


def test_one_step_with_only_a_target_is_a_plan():
    assert workout_of([step(0, hr=(130, 140))]).workout is not None


def test_one_step_with_only_a_distance_is_a_plan():
    assert workout_of([step(0, metres=10000)], sport="running").workout is not None


@pytest.mark.parametrize("sport", ["training", "walking", "swimming"])
def test_a_workout_of_another_sport_is_not_kept(sport):
    fit = make_fit(
        [lap()], sport=sport, workout={"sport": sport}, steps=[step(0, seconds=60, hr=(100, 120))]
    )
    assert read_fit(fit).workout is None


def test_a_file_whose_steps_share_a_number_is_not_trusted():
    assert workout_of([step(0, seconds=60), step(0, seconds=120)]).workout is None


def test_a_file_without_a_workout_has_none():
    assert read_fit(make_fit([lap()])).workout is None


def test_a_workout_with_no_steps_has_none():
    fit = make_fit([lap()], workout={"sport": "running"}, steps=[])
    assert read_fit(fit).workout is None


# ---------------------------------------------------------------- laps and their steps


def test_each_lap_names_the_step_it_was_done_against():
    plan = [step(0, seconds=300, hr=(100, 110)), step(1, seconds=180, hr=(110, 115))]
    laps = [lap(seconds=300.0, wkt_step_index=0), lap(seconds=180.0, wkt_step_index=1),
            lap(seconds=12.0)]  # fmt: skip
    summary = workout_of(plan, laps=laps)
    assert [one.planned_step for one in summary.laps] == [0, 1, None]


def test_laps_of_a_repeat_name_the_same_step_once_per_round():
    plan = [step(0, seconds=60), step(1, seconds=240), step(2, seconds=90),
            repeat(3, back_to=1, times=2)]  # fmt: skip
    laps = [lap(wkt_step_index=index) for index in (0, 1, 2, 1, 2)]
    assert [one.planned_step for one in workout_of(plan, laps=laps).laps] == [0, 1, 2, 1, 2]


def test_a_lap_pointing_at_a_repeat_marker_or_a_missing_step_is_not_linked():
    plan = [step(0, seconds=60), repeat(1, back_to=0, times=2)]
    laps = [lap(wkt_step_index=1), lap(wkt_step_index=7), lap(wkt_step_index=0)]
    assert [one.planned_step for one in workout_of(plan, laps=laps).laps] == [None, None, 0]


def test_laps_of_a_file_without_a_plan_name_no_step_even_if_the_file_says_so():
    # A lap with a step number, but a workout that isn't kept (a placeholder): no link.
    summary = workout_of([step(0)], sport="running", laps=[lap(wkt_step_index=0)])
    assert summary.workout is None and summary.laps[0].planned_step is None


def test_parse_laps_also_links_the_steps():
    fit = make_fit(
        [lap(wkt_step_index=0)], workout={"sport": "running"}, steps=[step(0, seconds=60)]
    )
    assert parse_laps(fit)[0].planned_step == 0


def test_a_rides_cadence_is_not_doubled_into_steps_per_minute():
    ride = make_fit([lap(sport="cycling", avg_cadence=85)], sport="cycling")
    assert parse_laps(ride)[0].avg_cadence is None
    run = make_fit([lap(avg_cadence=80, avg_fractional_cadence=0.5)])
    assert parse_laps(run)[0].avg_cadence == 161.0


# ---------------------------------------------------------------- time in range


def test_the_time_inside_below_and_above_the_range_is_counted_second_by_second():
    # 100 s below the range, 150 s inside it and 50 s above it, in a 300 s lap.
    rates = [95] * 100 + [105] * 150 + [115] * 50
    summary = workout_of([step(0, seconds=300, hr=(100, 110))], records=readings(rates))
    assert (summary.laps[0].in_range_s, summary.laps[0].below_range_s) == (150.0, 100.0)
    assert summary.laps[0].above_range_s == 50.0


def test_the_ends_of_the_range_count_as_inside():
    summary = workout_of(
        [step(0, seconds=300, hr=(100, 110))], records=readings([100] * 100 + [110] * 200)
    )
    assert summary.laps[0].in_range_s == 300.0


def test_only_the_laps_own_readings_are_counted():
    plan = [step(0, seconds=300, hr=(100, 110)), step(1, seconds=300, hr=(120, 130))]
    laps = [lap(seconds=300.0, total_elapsed_time=300.0, wkt_step_index=0),
            lap(seconds=300.0, total_elapsed_time=300.0, wkt_step_index=1)]  # fmt: skip
    # The second lap starts six minutes in (the factory spaces laps that way): 300 to 360 is no
    # lap's, and the readings from 360 on belong to lap two.
    records = readings([105] * 300) + readings([125] * 300, start_second=360)
    summary = workout_of(plan, laps=laps, records=records)
    assert (summary.laps[0].in_range_s, summary.laps[0].below_range_s) == (300.0, 0.0)
    assert (summary.laps[1].in_range_s, summary.laps[1].above_range_s) == (300.0, 0.0)


def test_a_reading_counts_only_until_the_next_one_but_never_longer_than_the_gap_limit():
    # Two readings a minute apart: each counts for the limit and no more.
    records = [{"second": 0, "heart_rate": 105}, {"second": 60, "heart_rate": 105}]
    summary = workout_of([step(0, seconds=300, hr=(100, 110))], records=records)
    assert summary.laps[0].in_range_s == 2 * MAX_READING_GAP_S


def test_a_reading_of_zero_or_a_missing_one_counts_for_nothing():
    rates = [0] * 50 + [None] * 50 + [105] * 200
    summary = workout_of([step(0, seconds=300, hr=(100, 110))], records=readings(rates))
    assert summary.laps[0].in_range_s == 200.0
    assert (summary.laps[0].below_range_s, summary.laps[0].above_range_s) == (0.0, 0.0)


def test_a_pace_range_is_judged_by_the_speed_readings():
    plan = [step(0, metres=1000, speed=(2.4, 3.0))]
    inside = workout_of(plan, sport="running", records=readings([150] * 300, speed=2.7))
    assert inside.laps[0].in_range_s == 300.0
    slow = workout_of(plan, sport="running", records=readings([150] * 300, speed=2.0))
    assert (slow.laps[0].below_range_s, slow.laps[0].in_range_s) == (300.0, 0.0)


def test_a_lap_with_no_readings_has_no_time_in_range():
    summary = workout_of([step(0, seconds=300, hr=(100, 110))])  # no records at all
    lap_ = summary.laps[0]
    assert (lap_.in_range_s, lap_.below_range_s, lap_.above_range_s) == (None, None, None)
    assert lap_.planned_step == 0  # it is still linked to its step


def test_a_step_with_no_range_has_no_time_in_range():
    plan = [step(0, seconds=300), step(1, seconds=300, zone=2)]
    laps = [lap(seconds=300.0, wkt_step_index=0), lap(seconds=300.0, wkt_step_index=1)]
    summary = workout_of(plan, laps=laps, records=readings([105] * 700))
    assert [one.in_range_s for one in summary.laps] == [None, None]


def test_a_lap_with_no_start_time_or_no_length_has_no_time_in_range():
    # The file writer always gives a lap a start, so this asks the reader directly.
    summary = workout_of([step(0, seconds=300, hr=(100, 110))], records=readings([105] * 300))
    target = summary.workout.steps[0]
    records = _Readings({"record_mesgs": [{"timestamp": START, "heart_rate": 105}]})
    whole_lap = {"start_time": START, "total_elapsed_time": 300.0}
    assert records.seconds_in_range(whole_lap, target) is not None
    assert records.seconds_in_range({"total_elapsed_time": 300.0}, target) is None
    assert records.seconds_in_range({"start_time": START}, target) is None
    assert records.seconds_in_range({**whole_lap, "total_elapsed_time": 0}, target) is None


def test_a_last_reading_before_the_end_of_the_lap_counts_for_the_gap_limit_only():
    records = readings([105] * 200)  # the records stop 100 seconds before the lap does
    summary = workout_of([step(0, seconds=300, hr=(100, 110))], records=records)
    assert summary.laps[0].in_range_s == 199.0 + MAX_READING_GAP_S
