"""The heart rate and pace charts (plan: charts). Every value is made up."""

import math

import pytest

from runlog import charts
from runlog.garmin.fit import Band, Recording

ZONES = (98, 123, 139, 151, 165, 177)  # zone 1 is 98-122, zone 2 123-138, zone 3 139-150 ...


def recording(heart_rate=None, speed=None, bands=(), seconds=None, zones=None) -> Recording:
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
        zone_boundaries=zones,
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
    ("low", "high", "steps", "expected"),
    [
        (66, 151, charts.HEART_RATE_STEPS, (60, 160, 20)),
        (100, 150, charts.HEART_RATE_STEPS, (90, 160, 10)),
        (100, 160, charts.HEART_RATE_STEPS, (90, 170, 10)),  # data on a line still has one beyond
        (318, 731, charts.PACE_STEPS_S, (300, 780, 60)),  # 5:00 to 13:00, a gap of a minute
        (284, 886, charts.PACE_STEPS_S, (240, 960, 120)),  # too wide for minutes: every two
    ],
)
def test_an_axis_has_a_labelled_line_beyond_the_highest_and_the_lowest(low, high, steps, expected):
    assert charts._axis(low, high, steps, minimum_range=0) == expected


def test_an_axis_is_never_zoomed_in_closer_than_the_minimum_range():
    bottom, top, _ = charts._axis(333.3, 333.3, charts.PACE_STEPS_S, minimum_range=30)
    assert top - bottom >= 30 and bottom < 333.3 < top


def test_an_axis_that_cannot_fit_its_steps_uses_the_largest():
    assert charts._axis(0, 10_000, (5, 10), minimum_range=0)[2] == 10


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
    assert pace.alt == "Pace against time over 1:39, between 4:10 and 6:40 per kilometre."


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


def drawn(line: list[float]) -> list[float]:
    return [value for value in line if not math.isnan(value)]


# Run, walk, run, walk: a heart rate that goes up and down, and a pace that does the same.
RUN_WALK = recording(
    heart_rate=[130.0 + number % 41 for number in range(400)],
    speed=[3.1 if (number // 50) % 2 == 0 else 1.2 for number in range(400)],
)


def test_the_highest_and_lowest_heart_rate_have_a_labelled_line_beyond_them():
    """The first version stopped the axis just past the peak, so the peak had nothing to read against."""
    series = charts._heart_rate_series(RUN_WALK)
    line = drawn(series.y)
    assert series.bottom < min(line) and max(line) < series.top
    assert series.top % series.step == 0 and series.bottom % series.step == 0


def test_the_fastest_and_slowest_pace_have_a_labelled_line_beyond_them():
    series = charts._pace_series(RUN_WALK)
    line = drawn(series.y)
    assert series.top < min(line) and max(line) < series.bottom  # faster is up
    assert series.top % series.step == 0 and series.bottom % series.step == 0


def test_a_short_slow_stretch_is_on_the_chart_not_cut_off_the_bottom():
    """The first version showed only the middle 96% of paces, which cut off short walking breaks.

    Long enough that 2% of the readings (30) is more than the break and the readings it drags
    down with it (24): a shorter run would have kept them by accident.
    """
    breaks = recording(heart_rate=[130.0] * 1500, speed=[3.0] * 700 + [1.0] * 10 + [3.0] * 790)
    series = charts._pace_series(breaks)
    assert max(drawn(series.y)) > 500  # the break really is slow
    assert max(drawn(series.y)) < series.bottom


@pytest.mark.parametrize("kind", ["heart_rate", "pace"])
def test_the_drawn_axis_is_labelled_at_both_ends_and_at_every_step_between(kind):
    series = (charts._heart_rate_series if kind == "heart_rate" else charts._pace_series)(RUN_WALK)
    axes = charts._figure(series, charts.THEMES["light"]).axes[0]
    low, high = sorted((series.bottom, series.top))
    labelled = [tick for tick in axes.get_yticks() if low <= tick <= high]
    assert labelled == [low + series.step * number for number in range(len(labelled))]
    assert labelled[0] == low and labelled[-1] == high
    assert sorted(axes.get_ylim()) == [low, high]


def test_an_axis_that_is_a_line_of_data_still_has_room_either_side():
    series = charts._heart_rate_series(recording(heart_rate=[120.0] * 60))
    assert series.bottom < 120 < series.top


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


# ---------------------------------------------------------------- the zone lines


def spent(*stretches: tuple[float, int]) -> Recording:
    """A recording that spends these (heart rate, seconds) in turn, a reading a second, with zones."""
    rates = [rate for rate, seconds in stretches for _ in range(seconds)]
    return recording(heart_rate=rates, zones=ZONES)


def test_a_zone_the_activity_was_in_has_a_line_at_its_top():
    assert charts._zone_lines(spent((130.0, 100))) == [(2, 138)]  # zone 2 is 123 to 138


def test_every_zone_it_spent_time_in_has_one_lowest_first():
    lines = charts._zone_lines(spent((110.0, 40), (130.0, 40), (145.0, 20)))
    assert lines == [(1, 122), (2, 138), (3, 150)]


def test_a_brief_touch_of_a_zone_does_not_add_a_line():
    """The user's own run: a minute in zone 4 of 46 minutes."""
    assert charts._zone_lines(spent((130.0, 96), (155.0, 4))) == [(2, 138)]
    assert charts._zone_lines(spent((130.0, 94), (155.0, 6))) != [(2, 138)]  # 6% is enough


def test_the_zones_between_the_lowest_and_highest_are_drawn_even_if_it_missed_them():
    lines = charts._zone_lines(spent((130.0, 94), (155.0, 6)))  # zone 2, then zone 4: not zone 3
    assert [zone for zone, _ in lines] == [2, 3, 4]


def test_time_below_zone_1_counts_towards_the_total_but_has_no_line():
    assert charts._zone_lines(spent((80.0, 100))) == []
    assert charts._zone_lines(spent((80.0, 50), (130.0, 50))) == [(2, 138)]
    assert charts._zone_lines(spent((80.0, 96), (130.0, 4))) == []  # 4% of everything


def test_above_zone_5_counts_as_zone_5():
    assert charts._zone_lines(spent((200.0, 100))) == [(5, 177)]


def test_a_zone_boundary_belongs_to_the_zone_it_starts():
    assert charts._zone_lines(spent((123.0, 100))) == [(2, 138)]
    assert charts._zone_lines(spent((122.0, 100))) == [(1, 122)]


def test_readings_with_no_heart_rate_are_not_time_in_any_zone_or_in_the_total():
    rates = [None] * 80 + [130.0] * 20
    assert charts._zone_lines(recording(heart_rate=rates, zones=ZONES)) == [(2, 138)]


def test_a_reading_followed_by_a_long_gap_counts_for_ten_seconds_at_most():
    """200 seconds in zone 2, then a zone 4 reading and a pause: 10 s of 209 is under 5%."""
    seconds = [float(number) for number in range(201)] + [5000.0]
    rates = [130.0] * 200 + [155.0, 155.0]
    lines = charts._zone_lines(recording(heart_rate=rates, seconds=seconds, zones=ZONES))
    assert lines == [(2, 138)]


def test_an_activity_with_no_zones_has_no_lines():
    assert charts._zone_lines(recording(heart_rate=[130.0] * 100)) == []


def test_zones_that_do_not_make_sense_give_no_lines():
    jumbled = recording(heart_rate=[130.0] * 100, zones=(98, 139, 123, 151, 165, 177))
    assert charts._zone_lines(jumbled) == []


def test_the_axis_stretches_to_hold_the_top_of_the_highest_zone():
    """An easy run in zone 2 at 125-135: without this its ceiling, 138, would be off the chart."""
    series = charts._heart_rate_series(recording(heart_rate=[125.0, 135.0] * 50, zones=ZONES))
    assert series.zone_lines == [(2, 138)]
    assert series.bottom < 125 and 138 < series.top


def test_every_line_is_inside_the_axis_with_room_beyond_it():
    for stretches in (
        [(130.0, 100)],
        [(110.0, 40), (130.0, 40), (145.0, 20)],
        [(100.0, 30), (160.0, 70)],
        [(200.0, 100)],
    ):
        series = charts._heart_rate_series(spent(*stretches))
        assert series.zone_lines
        assert all(series.bottom < bpm < series.top for _, bpm in series.zone_lines)


def test_pace_has_no_zone_lines():
    both = recording(heart_rate=[130.0] * 100, speed=3.0, zones=ZONES)
    assert charts._pace_series(both).zone_lines == []


def test_the_note_names_the_zones_drawn_and_their_colours():
    heart, _ = charts.charts_for(
        recording(heart_rate=[110.0] * 50 + [130.0] * 50, speed=3.0, zones=ZONES), is_run=True
    )
    assert "top of each heart rate zone this activity spent time in" in heart.note
    assert "as your watch had the zones set that day (Z1 grey, Z2 blue)" in heart.note


def test_the_note_has_the_bands_and_the_zones_when_there_are_both():
    planned = recording(
        heart_rate=[130.0] * 100,
        bands=[Band(0, 50, "heart_rate", 120, 140)],
        zones=ZONES,
    )
    (heart,) = charts.charts_for(planned, is_run=False)
    assert heart.note.startswith("The green bands are the heart rate each step")
    assert "faint dashed lines" in heart.note


def test_no_zones_means_no_zone_sentence():
    (heart, _) = charts.charts_for(STEADY, is_run=True)
    assert heart.note is None


def test_each_zone_is_drawn_in_its_own_colour_and_only_when_it_has_a_line():
    for theme in ("light", "dark"):
        palette = charts.THEMES[theme]["zones"]
        drawn = charts.draw(spent((130.0, 50), (145.0, 50)), charts.HEART_RATE, theme)
        assert palette[2].encode() in drawn  # zone 3's green
        assert palette[3].encode() not in drawn  # zone 4's amber: not a zone it was in
        plain = charts.draw(
            recording(heart_rate=[130.0] * 100, zones=None), charts.HEART_RATE, theme
        )
        assert palette[2].encode() not in plain


def test_the_pace_chart_never_shows_the_zone_colours():
    both = recording(heart_rate=[145.0] * 100, speed=3.0, zones=ZONES)
    drawn = charts.draw(both, charts.PACE, "light")
    assert charts.THEMES["light"]["zones"][2].encode() not in drawn


def test_each_line_is_named_in_the_margin_in_its_colour():
    series = charts._heart_rate_series(spent((130.0, 50), (145.0, 50)))
    colours = charts.THEMES["dark"]
    margin = charts._figure(series, colours).axes[0].child_axes[0]
    assert [label.get_text() for label in margin.get_yticklabels()] == ["Z2", "Z3"]
    assert [label.get_color() for label in margin.get_yticklabels()] == list(colours["zones"][1:3])
    assert [int(tick) for tick in margin.get_yticks()] == [138, 150]


def test_a_chart_with_no_zone_lines_has_no_margin_labels():
    series = charts._heart_rate_series(recording(heart_rate=[130.0] * 100))
    assert charts._figure(series, charts.THEMES["light"]).axes[0].child_axes == []


def test_each_line_is_faint_in_its_zones_colour_at_its_height():
    series = charts._heart_rate_series(spent((110.0, 40), (130.0, 40), (145.0, 20)))
    colours = charts.THEMES["light"]
    axes = charts._figure(series, colours).axes[0]
    faint = [line for line in axes.lines if line.get_alpha() is not None]  # not the heart rate line
    assert [(line.get_color(), line.get_ydata()[0]) for line in faint] == [
        (colours["zones"][zone - 1], bpm) for zone, bpm in series.zone_lines
    ]
    assert all(0 < line.get_alpha() < 1 for line in faint)


def test_the_heart_rate_line_is_drawn_over_the_zone_lines():
    series = charts._heart_rate_series(spent((130.0, 100)))
    axes = charts._figure(series, charts.THEMES["light"]).axes[0]
    data = max(axes.lines, key=lambda line: len(line.get_xdata()))
    zone_line = min(axes.lines, key=lambda line: len(line.get_xdata()))
    assert data.get_zorder() > zone_line.get_zorder()


# ---------------------------------------------------------------- the Easy bracket


def margin_words(figure) -> list[str]:
    """The words standing in the margins to the right of the chart, nearest first."""
    return [
        label.get_text()
        for margin in figure.axes[0].child_axes
        for label in margin.get_yticklabels()
    ]


def bracket_of(figure):
    """The bracket's line: the one outside the chart's edge, which is not clipped to the chart."""
    return next(line for line in figure.axes[0].get_lines() if not line.get_clip_on())


def test_the_top_of_zone_2_is_where_easy_ends():
    assert charts._heart_rate_series(spent((130.0, 50), (145.0, 50))).easy_top == 138
    assert charts._heart_rate_series(STEADY).easy_top is None  # no zones in the file: no bracket


def test_the_bracket_is_zone_2s_blue_from_the_bottom_of_the_chart_to_the_top_of_zone_2():
    series = charts._heart_rate_series(spent((110.0, 40), (130.0, 40), (145.0, 20)))
    for theme in ("light", "dark"):
        colours = charts.THEMES[theme]
        figure = charts._figure(series, colours)
        line = bracket_of(figure)
        assert line.get_color() == colours["zones"][1]  # easy is zone 2 and below
        heights = sorted(set(line.get_ydata()))
        assert heights == [series.bottom, 138]
        assert "Easy" in margin_words(figure)


def test_the_bracket_stands_clear_of_the_zone_names():
    series = charts._heart_rate_series(spent((130.0, 50), (145.0, 50)))
    figure = charts._figure(series, charts.THEMES["dark"])
    assert margin_words(figure) == ["Z2", "Z3", "Easy"]  # the zones first, then the bracket's word
    assert min(bracket_of(figure).get_xdata()) > 1.0 + 0.05  # beyond where the names stand


def test_a_run_that_stayed_below_the_top_of_zone_2_is_bracketed_to_the_top_of_the_chart():
    series = charts._heart_rate_series(spent((110.0, 60), (120.0, 60)))
    assert series.top < series.easy_top  # all of what is drawn is easy
    heights = sorted(set(bracket_of(charts._figure(series, charts.THEMES["light"])).get_ydata()))
    assert heights == [series.bottom, series.top]


def test_a_run_that_never_got_down_to_easy_has_no_bracket():
    series = charts._heart_rate_series(spent((160.0, 100)))
    assert series.bottom > series.easy_top
    figure = charts._figure(series, charts.THEMES["light"])
    assert "Easy" not in margin_words(figure)
    assert not [line for line in figure.axes[0].get_lines() if not line.get_clip_on()]


def test_the_note_explains_the_bracket_only_when_there_is_one():
    (with_zones,) = charts.charts_for(spent((130.0, 50), (145.0, 50)), is_run=True)
    assert (
        "The bracket on the right is easy: everything below the top of zone 2." in with_zones.note
    )
    without, _ = charts.charts_for(STEADY, is_run=True)
    assert without.note is None


def test_the_pace_chart_has_no_bracket():
    both = recording(heart_rate=[130.0] * 100, speed=3.0, zones=ZONES)
    figure = charts._figure(charts._series(both, charts.PACE), charts.THEMES["light"])
    assert "Easy" not in margin_words(figure)


def test_the_zone_colours_are_named_for_the_set_that_was_checked():
    assert charts.ZONE_COLOUR_NAMES == {
        1: "grey",
        2: "blue",
        3: "green",
        4: "amber",
        5: "raspberry",
    }


# ---------------------------------------------------------------- the numbers behind the hover


def svg_ticks(svg: bytes):
    """(width, height, x of each tick mark, y of each tick mark), in the picture's own units."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(svg)
    width, height = (float(root.get(name).removesuffix("pt")) for name in ("width", "height"))
    namespace = "{http://www.w3.org/2000/svg}"
    found: dict[str, list[float]] = {"x": [], "y": []}
    for group in root.iter(f"{namespace}g"):
        kind = (group.get("id") or "")[:5]
        if kind in ("xtick", "ytick"):
            for mark in group.iter(f"{namespace}use"):
                if mark.get(kind[0]) is not None:
                    found[kind[0]].append(float(mark.get(kind[0])))
                    break
    return width, height, found["x"], found["y"]


def test_the_hover_plot_is_where_the_picture_really_puts_it():
    """The page draws a cursor from these shares of the picture, so they must be the picture's own."""
    run = recording(
        heart_rate=[110.0 + number % 40 for number in range(900)], speed=3.0, zones=ZONES
    )
    for kind in (charts.HEART_RATE, charts.PACE):
        data = charts.hover_data(run, kind)
        width, height, xs, ys = svg_ticks(charts.draw(run, kind, "light"))
        plot = data["plot"]
        assert min(xs) / width == pytest.approx(plot["left"], abs=1e-4)  # minute 0 is the left edge
        assert max(xs) / width <= plot["right"] + 1e-4
        # Both ends of the up-and-down axis are labelled lines, so they are the plot's two edges.
        assert 1 - max(ys) / height == pytest.approx(plot["bottom"], abs=1e-4)
        assert 1 - min(ys) / height == pytest.approx(plot["top"], abs=1e-4)


def test_the_hover_data_has_the_axes_the_line_the_zones_and_a_bounded_number_of_points():
    run = recording(heart_rate=[110.0 + number % 40 for number in range(20000)], zones=ZONES)
    data = charts.hover_data(run, charts.HEART_RATE)
    assert data["kind"] == "heart-rate" and data["zones"] == [98, 123, 139, 151, 165]
    assert data["minutes"] == pytest.approx(19999 / 60)
    assert 0 < len(data["points"]) <= charts.MAX_HOVER_POINTS
    assert data["points"][0][0] == 0 and data["points"][-1][0] > data["minutes"] - 1
    assert data["axis"]["bottom"] < min(point[1] for point in data["points"])
    assert data["axis"]["top"] > max(point[1] for point in data["points"])
    plot = data["plot"]
    assert 0 < plot["left"] < plot["right"] < 1 and 0 < plot["bottom"] < plot["top"] < 1


def test_a_gap_in_the_line_is_not_a_point_and_pace_has_no_zones():
    run = recording(heart_rate=[120.0, None, 125.0, 126.0], speed=[3.0, 3.0, 3.0, 3.0], zones=ZONES)
    heart = charts.hover_data(run, charts.HEART_RATE)
    assert all(point[1] > 0 for point in heart["points"]) and len(heart["points"]) == 3
    assert charts.hover_data(run, charts.PACE)["zones"] == []


def test_there_is_no_hover_data_without_the_readings_or_for_an_unknown_chart():
    assert charts.hover_data(None, charts.HEART_RATE) is None
    assert charts.hover_data(STEADY, "cadence") is None
    assert (
        charts.hover_data(recording(heart_rate=[None] * 50, speed=None), charts.HEART_RATE) is None
    )
