"""Reading the second-by-second readings of a FIT file, for the charts. Every file here is made up."""

from fit_factory import lap, make_fit, readings, repeat, step, time_in_zone
from runlog.garmin.fit import Band, read_recording

PLAN = [
    step(0, seconds=300, hr=(100, 110)),
    step(1, seconds=300),  # no target: nothing to draw
    step(2, seconds=180, speed=(2.4, 3.0)),
    repeat(3, back_to=0, times=2),
]


def planned(laps, records=None, sport="running"):
    return make_fit(
        laps,
        sport=sport,
        workout={"sport": sport, "wkt_name": "Made up"},
        steps=PLAN,
        records=records if records is not None else readings([120] * 10),
    )


def test_readings_are_counted_in_seconds_from_the_first_one():
    records = readings([100, 101, 102], start_second=40)
    recording = read_recording(make_fit([lap()], records=records))
    assert recording.seconds == [0.0, 1.0, 2.0]
    assert recording.heart_rate == [100.0, 101.0, 102.0]


def test_a_reading_the_watch_did_not_take_is_none_never_zero():
    records = readings([100, None, 0, 103], speed=2.5)
    records[3].pop("enhanced_speed")  # a speed with no signal
    recording = read_recording(make_fit([lap()], records=records))
    assert recording.heart_rate == [100.0, None, None, 103.0]
    assert recording.speed == [2.5, 2.5, 2.5, None]


def test_the_older_speed_field_is_read_when_there_is_no_enhanced_one():
    records = readings([100, 101])
    for record in records:
        record["speed"] = 3.0
    assert read_recording(make_fit([lap()], records=records)).speed == [3.0, 3.0]


def test_a_file_with_no_readings_gives_an_empty_recording():
    recording = read_recording(make_fit([lap()]))
    assert recording.seconds == [] and recording.heart_rate == []
    assert recording.speed == [] and recording.bands == []


def test_without_a_plan_there_are_no_bands():
    assert read_recording(make_fit([lap()], records=readings([100] * 5))).bands == []


def test_each_lap_done_against_a_step_with_a_range_makes_a_band():
    # The laps of a made-up file start six minutes apart (see fit_factory.make_fit).
    laps = [
        lap(seconds=300, wkt_step_index=0),
        lap(seconds=300, wkt_step_index=1),
        lap(seconds=180, wkt_step_index=2),
    ]
    assert read_recording(planned(laps)).bands == [
        Band(start_s=0.0, end_s=300.0, kind="heart_rate", low=100.0, high=110.0),
        Band(start_s=720.0, end_s=900.0, kind="speed", low=2.4, high=3.0),
    ]


def test_a_lap_outside_the_plan_or_at_a_repeat_marker_makes_no_band():
    laps = [
        lap(seconds=300),
        lap(seconds=300, wkt_step_index=3),
        lap(seconds=300, wkt_step_index=9),
    ]
    assert read_recording(planned(laps)).bands == []


def test_a_band_is_placed_by_its_lap_not_by_the_plan():
    """A step ended early with the lap button is as long as the lap was, not as long as planned."""
    bands = read_recording(planned([lap(seconds=200, wkt_step_index=0)])).bands
    assert (bands[0].start_s, bands[0].end_s) == (0.0, 200.0)


def test_a_lap_that_began_before_the_first_reading_starts_its_band_at_zero():
    records = readings([120] * 10, start_second=30)
    bands = read_recording(planned([lap(seconds=300, wkt_step_index=0)], records)).bands
    assert (bands[0].start_s, bands[0].end_s) == (0.0, 270.0)


# ---------------------------------------------------------------- the zones on the day


def test_the_zones_on_the_day_are_read_from_the_files_session_record():
    fit = make_fit([lap()], records=readings([120] * 5), zone_records=[time_in_zone()])
    assert read_recording(fit).zone_boundaries == (98, 123, 139, 151, 165, 177)


def test_a_ride_has_its_zones_too_not_only_a_run():
    """Only a run's are saved in the database, but any file has them: the chart reads the file."""
    fit = make_fit(
        [lap()], sport="cycling", records=readings([120] * 5), zone_records=[time_in_zone()]
    )
    assert read_recording(fit).zone_boundaries == (98, 123, 139, 151, 165, 177)


def test_the_zones_of_a_lap_or_a_split_are_not_the_zones_of_the_day():
    laps_zones = time_in_zone(boundaries=(90, 100, 110, 120, 130, 140), reference="lap")
    fit = make_fit([lap()], records=readings([120] * 5), zone_records=[laps_zones])
    assert read_recording(fit).zone_boundaries is None


def test_a_file_with_no_zone_record_has_no_zones():
    assert read_recording(make_fit([lap()], records=readings([120] * 5))).zone_boundaries is None


def test_a_file_with_no_readings_still_says_nothing_about_zones():
    assert read_recording(make_fit([lap()], zone_records=[time_in_zone()])).zone_boundaries is None


def test_zones_that_are_not_believable_heart_rates_are_not_used():
    absurd = time_in_zone(boundaries=(10, 20, 30, 40, 50, 60))
    fit = make_fit([lap()], records=readings([120] * 5), zone_records=[absurd])
    assert read_recording(fit).zone_boundaries is None


def test_zones_that_do_not_rise_are_not_used():
    jumbled = time_in_zone(boundaries=(98, 139, 123, 151, 165, 177))
    fit = make_fit([lap()], records=readings([120] * 5), zone_records=[jumbled])
    assert read_recording(fit).zone_boundaries is None
