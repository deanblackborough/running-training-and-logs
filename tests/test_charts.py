"""The heart rate and pace charts (plan: charts). Every value is made up."""

import math

import pytest

from runlog import charts
from runlog.garmin.fit import Band, Recording


def recording(heart_rate=None, speed=None, bands=(), seconds=None) -> Recording:
    """A recording with a reading a second. Give either series, or both, as a list or a number."""
    length = max(len(series) for series in (heart_rate, speed) if isinstance(series, list))
    seconds = seconds if seconds is not None else [float(number) for number in range(length)]

    def full(series):
        return series if isinstance(series, list) else [series] * length

    return Recording(
        seconds=seconds,
        heart_rate=full(heart_rate),
        speed=full(speed),
        bands=list(bands),
    )


STEADY = recording(heart_rate=[120.0 + number % 7 for number in range(300)], speed=3.0)


# ---------------------------------------------------------------- the numbers behind a chart


def test_smoothing_averages_the_readings_within_half_the_window_either_side():
    seconds = [0.0, 1.0, 2.0, 3.0, 4.0]
    assert charts.smoothed(seconds, [1.0, 2.0, 3.0, 4.0, 5.0], window=2) == [
        1.5,
        2.0,
        3.0,
        4.0,
        4.5,
    ]


def test_smoothing_keeps_a_missing_reading_missing_and_does_not_count_it_for_its_neighbours():
    seconds = [0.0, 1.0, 2.0]
    assert charts.smoothed(seconds, [4.0, None, 2.0], window=2) == [4.0, None, 2.0]


def test_smoothing_follows_the_clock_not_the_number_of_readings():
    # Readings 10 seconds apart are too far apart to share a 4 second window.
    assert charts.smoothed([0.0, 10.0, 20.0], [1.0, 5.0, 9.0], window=4) == [1.0, 5.0, 9.0]


def test_a_missing_reading_breaks_the_line_and_the_time_is_in_minutes():
    x, y = charts._line([0.0, 1.0, 2.0, 3.0], [100.0, None, 110.0, 111.0])
    assert x == [0.0, 1 / 60, 2 / 60, 3 / 60]
    assert y[0] == 100.0 and math.isnan(y[1]) and y[2:] == [110.0, 111.0]


def test_a_long_gap_between_readings_breaks_the_line_but_a_short_one_does_not():
    short = charts._line([0.0, 20.0], [100.0, 101.0])
    assert not any(math.isnan(value) for value in short[1])
    long = charts._line([0.0, 120.0], [100.0, 101.0])
    assert [math.isnan(value) for value in long[1]] == [False, True, False]


def test_a_line_never_starts_with_a_break_and_never_has_two_in_a_row():
    _, y = charts._line([0.0, 1.0, 2.0, 3.0, 4.0], [None, None, 100.0, None, None])
    assert y[0] == 100.0 and len(y) == 2 and math.isnan(y[1])


def test_bands_of_one_range_that_touch_are_joined_and_cut_to_the_recording():
    bands = [
        Band(0, 60, "heart_rate", 100, 110),
        Band(60, 120, "heart_rate", 100, 110),
        Band(120, 180, "heart_rate", 110, 120),
        Band(180, 9999, "heart_rate", 110, 120),
    ]
    assert charts._merged(bands, 240) == [(0.0, 2.0, 100, 110), (2.0, 4.0, 110, 120)]


def test_bands_with_a_gap_between_them_stay_apart():
    bands = [Band(0, 60, "heart_rate", 100, 110), Band(90, 150, "heart_rate", 100, 110)]
    assert len(charts._merged(bands, 300)) == 2


def test_a_band_that_lies_beyond_the_recording_is_dropped():
    assert charts._merged([Band(500, 600, "heart_rate", 100, 110)], 300) == []


@pytest.mark.parametrize(
    ("span", "step"),
    [(20, 5), (50, 10), (80, 15), (150, 30), (300, 60), (600, 120), (1500, 300), (99999, 300)],
)
def test_the_pace_axis_is_labelled_at_times_you_would_say_aloud(span, step):
    assert charts._pace_step(span) == step


def test_pace_labels_are_minutes_and_seconds():
    assert charts._pace_label(333.4) == "5:33"
    assert charts._pace_label(599.6) == "10:00"


# ---------------------------------------------------------------- which charts there are


def test_no_recording_has_no_charts():
    assert charts.charts_for(None, is_run=True) == []
    assert charts.draw(None, charts.HEART_RATE, "light") is None


def test_a_run_has_a_heart_rate_chart_and_then_a_pace_chart():
    assert [chart.kind for chart in charts.charts_for(STEADY, is_run=True)] == [
        "heart-rate",
        "pace",
    ]


def test_a_ride_has_no_pace_chart_whatever_its_speed():
    assert [chart.kind for chart in charts.charts_for(STEADY, is_run=False)] == ["heart-rate"]


def test_an_activity_with_no_heart_rate_still_has_its_pace():
    no_heart = recording(heart_rate=[None] * 60, speed=3.0)
    assert [chart.kind for chart in charts.charts_for(no_heart, is_run=True)] == ["pace"]
    assert charts.draw(no_heart, charts.HEART_RATE, "light") is None


def test_an_indoor_session_with_no_speed_has_no_pace_chart():
    indoor = recording(heart_rate=[120.0] * 60, speed=None)
    assert [chart.kind for chart in charts.charts_for(indoor, is_run=True)] == ["heart-rate"]


def test_standing_still_is_not_a_pace():
    standing = recording(heart_rate=[90.0] * 60, speed=charts.MIN_SPEED - 0.1)
    assert [chart.kind for chart in charts.charts_for(standing, is_run=True)] == ["heart-rate"]


def test_a_single_reading_is_not_a_chart():
    assert charts.charts_for(recording(heart_rate=[120.0], speed=3.0), is_run=True) == []


def test_the_alt_text_says_what_the_picture_shows():
    heart, pace = charts.charts_for(STEADY, is_run=True)
    assert heart.alt == "Heart rate against time over 4:59, from 120 to 126 beats per minute."
    assert pace.alt == "Pace against time over 4:59, about 5:33 per kilometre."


def test_a_pace_that_varied_is_described_as_a_range():
    seconds = [float(number) for number in range(100)]
    varied = recording(heart_rate=[120.0] * 100, speed=[2.5] * 50 + [4.0] * 50, seconds=seconds)
    (_, pace) = charts.charts_for(varied, is_run=True)
    assert pace.alt == "Pace against time over 1:39, mostly between 4:10 and 6:40 per kilometre."


def test_the_notes_explain_the_bands_only_when_there_are_some():
    plain = charts.charts_for(STEADY, is_run=True)
    assert plain[0].note is None and "green" not in plain[1].note
    planned = recording(
        heart_rate=[120.0] * 100,
        speed=3.0,
        bands=[Band(0, 50, "heart_rate", 110, 130), Band(50, 100, "speed", 2.8, 3.2)],
    )
    heart, pace = charts.charts_for(planned, is_run=True)
    assert "green bands are the heart rate" in heart.note
    assert "green bands are the pace" in pace.note


def test_a_heart_rate_chart_does_not_draw_the_pace_bands_nor_the_other_way_round():
    only_speed = recording(
        heart_rate=[120.0] * 100, speed=3.0, bands=[Band(0, 50, "speed", 2.8, 3.2)]
    )
    assert charts._heart_rate_series(only_speed).bands == []
    assert len(charts._pace_series(only_speed).bands) == 1


def test_the_pace_axis_has_faster_at_the_top_and_holds_the_whole_range():
    series = charts._pace_series(STEADY)
    assert series.bottom > series.top  # the slower pace is at the bottom
    assert series.top < 1000 / 3.0 < series.bottom


def test_a_pace_band_is_drawn_between_the_pace_of_its_two_speeds():
    planned = recording(heart_rate=[120.0] * 100, speed=3.0, bands=[Band(0, 60, "speed", 2.5, 4.0)])
    (band,) = charts._pace_series(planned).bands
    assert band == (0.0, 1.0, 250.0, 400.0)  # 1000 / 4.0 m/s, 1000 / 2.5 m/s


def test_the_heart_rate_axis_holds_the_bands_even_when_the_line_is_elsewhere():
    planned = recording(heart_rate=[100.0] * 60, bands=[Band(0, 60, "heart_rate", 140, 150)])
    series = charts._heart_rate_series(planned)
    assert series.bottom < 100 and series.top > 150


# ---------------------------------------------------------------- the picture


def test_a_chart_is_an_svg_with_no_script_in_it():
    picture = charts.draw(STEADY, charts.HEART_RATE, "light")
    assert picture.startswith(b"<?xml") and b"<svg" in picture
    assert b"<script" not in picture.lower() and b"javascript" not in picture.lower()


def test_each_theme_draws_in_its_own_colours():
    light = charts.draw(STEADY, charts.PACE, "light")
    dark = charts.draw(STEADY, charts.PACE, "dark")
    assert charts.THEMES["light"]["line"].encode() in light
    assert charts.THEMES["dark"]["line"].encode() in dark
    assert charts.THEMES["dark"]["line"].encode() not in light


def test_an_unknown_theme_is_drawn_as_light():
    assert charts.draw(STEADY, charts.HEART_RATE, "sepia") == charts.draw(
        STEADY, charts.HEART_RATE, "light"
    )


def test_an_unknown_chart_is_nothing():
    assert charts.draw(STEADY, "cadence", "light") is None


def test_the_same_readings_draw_the_same_bytes():
    assert charts.draw(STEADY, charts.PACE, "dark") == charts.draw(STEADY, charts.PACE, "dark")


def test_the_bands_are_drawn_in_the_band_colour():
    planned = recording(heart_rate=[120.0] * 100, bands=[Band(0, 50, "heart_rate", 110, 130)])
    drawn = charts.draw(planned, charts.HEART_RATE, "light")
    assert charts.THEMES["light"]["band"].encode() in drawn
    assert charts.THEMES["light"]["band"].encode() not in charts.draw(
        recording(heart_rate=[120.0] * 100), charts.HEART_RATE, "light"
    )


def test_a_run_with_a_pause_in_it_still_draws():
    seconds = [float(number) for number in range(60)] + [
        float(number) for number in range(600, 660)
    ]
    paused = recording(heart_rate=[130.0] * 120, speed=3.0, seconds=seconds)
    assert charts.draw(paused, charts.PACE, "light").startswith(b"<?xml")
