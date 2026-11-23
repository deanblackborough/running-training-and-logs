import pytest

from fit_factory import lap, make_fit, make_fit_zip, time_in_zone, zip_of
from runlog.garmin.fit import FitError, fit_from_zip, parse_laps, read_fit

# ---------------------------------------------------------------- getting the FIT file out of the ZIP


def test_the_fit_file_is_taken_out_of_the_zip():
    fit = make_fit([lap()])
    assert fit_from_zip(zip_of({"activity.fit": fit})) == fit


def test_the_file_extension_is_matched_in_any_case():
    fit = make_fit([lap()])
    assert fit_from_zip(zip_of({"ACTIVITY.FIT": fit})) == fit


def test_a_zip_without_a_fit_file_is_an_error():
    with pytest.raises(FitError, match="no .fit file"):
        fit_from_zip(zip_of({"notes.txt": b"hello"}))


def test_something_that_is_not_a_zip_is_an_error():
    with pytest.raises(FitError, match="not a valid ZIP"):
        fit_from_zip(b"definitely not a zip")


# ---------------------------------------------------------------- laps


def test_lap_values_are_read():
    laps = parse_laps(make_fit([lap(1000.0, 371.0), lap(1000.0, 382.0, avg_heart_rate=132)]))
    assert [lap_.lap_index for lap_ in laps] == [0, 1]
    first = laps[0]
    assert first.distance_m == 1000.0
    assert first.duration_s == 371.0
    assert (first.avg_hr, first.max_hr) == (127, 140)
    assert first.elev_gain_m == 12
    assert laps[1].duration_s == 382.0
    assert laps[1].avg_hr == 132


def test_cadence_is_in_steps_per_minute_for_both_feet():
    # Garmin stores one foot's strides per minute plus a fraction: 2 x (80 + 0.5) = 161 steps.
    assert parse_laps(make_fit([lap()]))[0].avg_cadence == 161.0
    assert parse_laps(make_fit([lap(avg_fractional_cadence=None)]))[0].avg_cadence == 160.0


def test_timer_time_is_preferred_but_elapsed_time_is_a_fallback():
    with_both = parse_laps(make_fit([lap(seconds=300.0, total_elapsed_time=320.0)]))
    assert with_both[0].duration_s == 300.0
    elapsed_only = parse_laps(make_fit([lap(seconds=None, total_elapsed_time=320.0)]))
    assert elapsed_only[0].duration_s == 320.0


def test_missing_fields_become_none():
    bare = {"total_distance": 500.0, "lap_trigger": "manual"}
    only = parse_laps(make_fit([bare]))[0]
    assert only.distance_m == 500.0
    assert (only.duration_s, only.avg_hr, only.max_hr) == (None, None, None)
    assert (only.avg_cadence, only.elev_gain_m) == (None, None)


def test_a_file_with_no_laps_gives_an_empty_list():
    assert parse_laps(make_fit([])) == []


# ---------------------------------------------------------------- the leftover final lap


def test_a_short_last_lap_of_a_distance_lapped_run_is_partial():
    laps = parse_laps(
        make_fit([lap(), lap(), lap(distance=9.0, seconds=4.0, trigger="session_end")])
    )
    assert [lap_.is_partial for lap_ in laps] == [False, False, True]


def test_a_long_leftover_is_partial_too():
    laps = parse_laps(make_fit([lap(), lap(distance=811.0, seconds=300.0, trigger="session_end")]))
    assert laps[1].is_partial


def test_a_last_lap_that_is_a_full_lap_is_not_partial():
    laps = parse_laps(make_fit([lap(), lap(distance=1000.0, trigger="session_end")]))
    assert not laps[1].is_partial


def test_a_last_lap_only_just_short_is_not_partial():
    # 999 m is within 1% of a full lap: rounding, not a leftover.
    laps = parse_laps(make_fit([lap(), lap(distance=999.0, trigger="session_end")]))
    assert not laps[1].is_partial


def test_a_short_last_interval_lapped_by_hand_is_not_partial():
    laps = parse_laps(
        make_fit(
            [
                lap(400.0, 90.0, trigger="manual"),
                lap(200.0, 60.0, trigger="manual"),
                lap(100.0, 30.0, trigger="session_end"),
            ]
        )
    )
    assert not any(lap_.is_partial for lap_ in laps)


def test_a_single_lap_is_never_partial():
    laps = parse_laps(make_fit([lap(distance=300.0, trigger="session_end")]))
    assert not laps[0].is_partial


def test_a_lap_in_the_middle_is_never_partial():
    laps = parse_laps(make_fit([lap(), lap(distance=50.0, trigger="session_end"), lap()]))
    assert not any(lap_.is_partial for lap_ in laps)


# ---------------------------------------------------------------- bad files


def test_a_file_that_is_not_fit_is_an_error():
    with pytest.raises(FitError, match="not a FIT file"):
        parse_laps(b"this is not a fit file at all")


def test_a_truncated_file_is_refused_rather_than_trusted():
    data = make_fit([lap(), lap(), lap()])
    with pytest.raises(FitError, match="decode error"):
        parse_laps(data[:-20])


def test_an_empty_file_is_an_error():
    with pytest.raises(FitError):
        parse_laps(b"")


def test_the_zip_helper_and_parser_work_together():
    laps = parse_laps(fit_from_zip(make_fit_zip([lap(), lap()])))
    assert len(laps) == 2


# ---------------------------------------------------------------- heart rate zone boundaries


def test_the_zone_boundaries_come_from_the_session_record():
    fit = make_fit([lap()], zone_records=[time_in_zone()])
    assert read_fit(fit).zone_boundaries == (98, 123, 139, 151, 165, 177)


def test_laps_and_boundaries_come_from_one_read_of_the_file():
    summary = read_fit(make_fit([lap(), lap(950.0, 400.0)], zone_records=[time_in_zone()]))
    assert [lap_.distance_m for lap_ in summary.laps] == [1000.0, 950.0]
    assert summary.zone_boundaries is not None


def test_only_the_whole_sessions_record_counts_not_a_laps_or_a_splits():
    records = [
        time_in_zone((90, 110, 130, 150, 170, 190), reference="split", reference_index=3),
        time_in_zone((98, 123, 139, 151, 165, 177)),
        time_in_zone((91, 111, 131, 151, 171, 191), reference="lap", reference_index=2),
    ]
    assert read_fit(make_fit([lap()], zone_records=records)).zone_boundaries == (
        98, 123, 139, 151, 165, 177,
    )  # fmt: skip


def test_a_file_with_no_time_in_zone_record_has_no_boundaries():
    assert read_fit(make_fit([lap()])).zone_boundaries is None


def test_a_session_record_without_boundaries_gives_none():
    fit = make_fit([lap()], zone_records=[time_in_zone(boundaries=None)])
    assert read_fit(fit).zone_boundaries is None


@pytest.mark.parametrize(
    "boundaries",
    [
        (98, 123, 139, 151, 165),  # one short
        (98, 123, 139, 151, 165, 177, 190),  # one too many
        (98, 123, 123, 151, 165, 177),  # not rising
        (98, 123, 139, 130, 165, 177),  # goes backwards
    ],
)
def test_boundaries_that_are_not_six_rising_numbers_are_not_trusted(boundaries):
    fit = make_fit([lap()], zone_records=[time_in_zone(boundaries)])
    assert read_fit(fit).zone_boundaries is None


def test_a_damaged_file_is_still_refused_by_the_new_reader():
    good = make_fit([lap()], zone_records=[time_in_zone()])
    with pytest.raises(FitError):
        read_fit(good[:-30])
    with pytest.raises(FitError, match="not a FIT file"):
        read_fit(b"definitely not a FIT file at all")


# ---------------------------------------------------------------- the time below zone 1 (M6b)


def test_the_time_in_each_zone_comes_from_the_session_record():
    record = time_in_zone(time_in_hr_zone=[9.2, 224.4, 900.0, 1545.0, 46.0, 0.0, 3.5])
    summary = read_fit(make_fit([lap()], zone_records=[record]))
    # Seven numbers: below zone 1, zones 1 to 5, above zone 5.
    assert summary.time_in_zones == (9.2, 224.4, 900.0, 1545.0, 46.0, 0.0, 3.5)


def test_only_the_whole_sessions_times_count_not_a_laps_or_a_splits():
    records = [
        time_in_zone(reference="lap", reference_index=1, time_in_hr_zone=[1, 2, 3, 4, 5, 6, 7]),
        time_in_zone(time_in_hr_zone=[9.0, 224.0, 900.0, 1545.0, 46.0, 0.0, 0.0]),
        time_in_zone(reference="split", reference_index=2, time_in_hr_zone=[7, 6, 5, 4, 3, 2, 1]),
    ]
    summary = read_fit(make_fit([lap()], zone_records=records))
    assert summary.time_in_zones == (9.0, 224.0, 900.0, 1545.0, 46.0, 0.0, 0.0)


def test_a_file_with_no_time_in_zone_record_has_no_zone_times():
    assert read_fit(make_fit([lap()])).time_in_zones is None


@pytest.mark.parametrize(
    "times",
    [
        [9.0, 224.4, 900.0, 1545.0, 46.0, 0.0],  # six: which one is which?
        [9.0, 224.4, 900.0, 1545.0, 46.0, 0.0, 0.0, 0.0],  # eight
        [9.0, 224.4, 900.0, 1545.0, 46.0],  # five
    ],
)
def test_a_list_of_the_wrong_length_is_not_trusted(times):
    fit = make_fit([lap()], zone_records=[time_in_zone(time_in_hr_zone=times)])
    assert read_fit(fit).time_in_zones is None


def test_a_session_record_without_times_gives_none():
    fit = make_fit([lap()], zone_records=[time_in_zone(time_in_hr_zone=None)])
    assert read_fit(fit).time_in_zones is None
