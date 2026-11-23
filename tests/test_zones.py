from datetime import date

import pytest

from runlog.zones import (
    BOUNDARY_COLUMNS,
    SERIES_BREAK_BPM,
    SeriesBreak,
    boundary_shift,
    find_series_breaks,
    ranges_from_boundaries,
    ranges_of,
    run_zone_times,
)


def test_a_zone_ends_one_beat_before_the_next_starts():
    ranges = ranges_from_boundaries([98, 123, 139, 151, 165, 177])
    assert [(z.zone, z.low_bpm, z.high_bpm) for z in ranges.zones] == [
        (1, 98, 122),
        (2, 123, 138),
        (3, 139, 150),
        (4, 151, 164),
        (5, 165, 177),  # the top of zone 5 is the stored maximum itself
    ]
    assert ranges.below_zone1_under_bpm == 98
    assert ranges.of(3).low_bpm == 139


@pytest.mark.parametrize(
    "boundaries",
    [
        [None] * 6,
        [98, 123, 139, 151, 165, None],  # one missing: all or nothing
        [98, 123, 139, 151, 165],  # too few
        [98, 123, 139, 151, 165, 177, 190],  # too many
        [98, 123, 123, 151, 165, 177],  # equal neighbours
        [177, 165, 151, 139, 123, 98],  # backwards
    ],
)
def test_boundaries_that_are_missing_or_make_no_sense_give_no_ranges(boundaries):
    assert ranges_from_boundaries(boundaries) is None


def test_ranges_are_read_from_an_activity_row(conn):
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run,"
        f" {', '.join(BOUNDARY_COLUMNS)}) VALUES (1, '2026-11-01T07:00:00Z', '2026-11-01',"
        " 'running', 1, 98, 123, 139, 151, 165, 177)"
    )
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
        " VALUES (2, '2026-11-02T07:00:00Z', '2026-11-02', 'running', 1)"
    )

    def row(activity_id):
        return conn.execute(
            "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
        ).fetchone()

    assert ranges_of(row(1)).of(2).high_bpm == 138
    assert ranges_of(row(2)) is None  # never filled in from anywhere else


# ---------------------------------------------------------------- when the zones move


def zones(*boundaries):
    return ranges_from_boundaries(boundaries)


BASE = zones(98, 123, 139, 151, 165, 177)


def test_the_break_is_four_beats():
    assert SERIES_BREAK_BPM == 4


def test_the_shift_is_the_biggest_move_of_any_boundary():
    assert boundary_shift(BASE, BASE) == 0
    assert boundary_shift(BASE, zones(97, 123, 137, 148, 162, 174)) == 3  # the real drift
    assert boundary_shift(BASE, zones(104, 130, 146, 158, 172, 184)) == 7
    assert boundary_shift(zones(104, 130, 146, 158, 172, 184), BASE) == 7  # either way round
    assert boundary_shift(BASE, zones(98, 123, 139, 151, 165, 181)) == 4  # only the top moved


def test_no_runs_or_one_run_cannot_be_a_break():
    assert find_series_breaks([]) == []
    assert find_series_breaks([(date(2026, 1, 1), BASE)]) == []


def test_a_retest_is_a_break_at_the_first_run_on_the_new_zones():
    new = zones(104, 130, 146, 158, 172, 184)
    runs = [(date(2026, 12, 20), BASE), (date(2026, 12, 28), BASE), (date(2027, 1, 12), new),
            (date(2027, 1, 19), new)]  # fmt: skip
    (found,) = find_series_breaks(runs)
    assert found.day == date(2027, 1, 12)
    assert (found.zone2_before.low_bpm, found.zone2_before.high_bpm) == (123, 138)
    assert (found.zone2_after.low_bpm, found.zone2_after.high_bpm) == (130, 145)


def test_the_drift_the_real_runs_show_is_not_a_break():
    drift = [BASE, zones(98, 123, 138, 149, 163, 175), zones(97, 123, 137, 148, 162, 174),
             zones(97, 122, 137, 148, 162, 174)]  # fmt: skip
    runs = [(date(2026, 10, 1 + i), ranges) for i, ranges in enumerate(drift)]
    assert find_series_breaks(runs) == []


def test_a_slow_drift_is_caught_once_it_adds_up():
    """Two steps of two beats: neither is a break on its own, but together they are four."""
    runs = [
        (date(2026, 10, 1), BASE),
        (date(2026, 10, 8), zones(98, 123, 141, 153, 167, 179)),  # +2 from the start
        (date(2026, 10, 15), zones(98, 123, 143, 155, 169, 181)),
    ]  # +4 from the start
    assert [found.day for found in find_series_breaks(runs)] == [date(2026, 10, 15)]


def test_after_a_break_the_new_zones_are_the_reference_for_the_next_one():
    new = zones(104, 130, 146, 158, 172, 184)
    newer = zones(110, 137, 153, 165, 179, 191)
    runs = [(date(2026, 1, 1), BASE), (date(2026, 2, 1), new), (date(2026, 3, 1), new),
            (date(2026, 4, 1), newer)]  # fmt: skip
    assert [found.day for found in find_series_breaks(runs)] == [date(2026, 2, 1), date(2026, 4, 1)]
    assert isinstance(find_series_breaks(runs)[0], SeriesBreak)


# ---------------------------------------------------------------- time in the zones, and "easy" (D31)

FIVE = (224.0, 900.0, 1545.0, 46.0, 0.0)


def test_easy_is_everything_below_the_top_of_zone_2():
    times = run_zone_times(2750.0, FIVE, 9.0)
    assert times is not None
    assert times.easy_s == 9.0 + 224.0 + 900.0  # below zone 1, zone 1 and zone 2, not zone 3


def test_with_the_exact_figure_the_rest_of_the_run_is_time_with_no_reading():
    times = run_zone_times(2900.0, FIVE, 9.0)  # 2715 s in the zones and 9 below: 176 s missing
    assert times is not None and times.exact
    assert (times.below_s, times.no_reading_s) == (9.0, 176.0)
    assert times.measured_s == 2724.0  # the dropout is in no share


def test_a_dropout_is_never_counted_as_easy():
    with_dropout = run_zone_times(2900.0, FIVE, 9.0)
    without = run_zone_times(2724.0, FIVE, 9.0)
    assert with_dropout is not None and without is not None
    assert with_dropout.easy_s == without.easy_s  # 176 more seconds of run, not one more of easy
    assert with_dropout.measured_s == without.measured_s


def test_without_the_exact_figure_the_whole_rest_counts_as_below_zone_1():
    times = run_zone_times(2900.0, FIVE, None)
    assert times is not None and not times.exact
    assert times.below_s == 185.0
    assert times.no_reading_s == 0.0  # it can't tell a dropout from slow running
    assert times.measured_s == 2900.0  # so the shares are of the whole run, as they always were


def test_easy_zone_3_and_zones_4_and_up_always_add_up_to_the_whole():
    for exact in (None, 9.0):
        times = run_zone_times(3000.0, FIVE, exact)
        assert times is not None
        rest = times.measured_s - times.easy_s - times.zone_s[2] - times.zone_s[3] - times.zone_s[4]
        assert rest == 0.0


def test_no_zone_times_means_no_result():
    assert run_zone_times(2700.0, (None, None, None, None, None), 9.0) is None
    assert run_zone_times(2700.0, (1.0, 2.0, None, 4.0, 5.0), 9.0) is None
    assert run_zone_times(2700.0, (1.0, 2.0), 9.0) is None


def test_zones_that_add_up_to_more_than_the_run_leave_no_negative_rest():
    times = run_zone_times(1000.0, FIVE, None)  # the zones add up to 2715 s
    assert times is not None
    assert (times.below_s, times.no_reading_s) == (0.0, 0.0)
    assert times.measured_s == sum(FIVE)
