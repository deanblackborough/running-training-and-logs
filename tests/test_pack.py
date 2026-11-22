import json
from dataclasses import asdict
from datetime import date

import pytest

from runlog.enrichment import create_type
from runlog.export import build_pack, render_json, render_markdown
from seed import GARMIN_NAME, add_laps, add_run, make_training_log, save, set_profile

TODAY = date(2026, 11, 22)  # a Sunday. With weeks=4 the window starts on 2026-10-26.


@pytest.fixture
def pack(conn):
    make_training_log(conn)
    return build_pack(conn, weeks=4, today=TODAY)


def run_on(pack, day):
    return next(run for run in pack.runs if run.date == day)


# ---------------------------------------------------------------- the window


def test_the_window_covers_whole_weeks_ending_today(conn):
    pack = build_pack(conn, weeks=8, today=TODAY)
    assert (pack.window_start, pack.window_end, pack.weeks) == ("2026-09-28", "2026-11-22", 8)
    assert pack.generated_on == "2026-11-22"


def test_only_runs_inside_the_window_are_listed_oldest_first(pack):
    assert [run.date for run in pack.runs] == [
        "2026-11-01",
        "2026-11-12",
        "2026-11-15",
        "2026-11-20",
    ]


def test_the_first_and_last_days_of_the_window_are_included(conn):
    add_run(conn, 1, "2026-10-26")  # the first day
    add_run(conn, 2, "2026-10-25")  # the day before
    add_run(conn, 3, "2026-11-22")  # today
    add_run(conn, 4, "2026-11-23")  # tomorrow
    assert [r.date for r in build_pack(conn, weeks=4, today=TODAY).runs] == [
        "2026-10-26",
        "2026-11-22",
    ]


@pytest.mark.parametrize("weeks", [0, -1, 105])
def test_a_silly_number_of_weeks_is_refused(conn, weeks):
    with pytest.raises(ValueError, match="weeks"):
        build_pack(conn, weeks=weeks, today=TODAY)


def test_an_empty_log_gives_an_empty_pack(conn):
    pack = build_pack(conn, weeks=8, today=TODAY)
    assert pack.runs == [] and pack.other_activities == []
    assert (pack.totals.runs, pack.totals.distance_km, pack.totals.duration) == (0, 0, "0:00")


# ---------------------------------------------------------------- a run's numbers


def test_a_runs_numbers_are_rounded_for_reading(pack):
    run = run_on(pack, "2026-11-15")
    assert (run.weekday, run.distance_km, run.duration, run.pace) == ("Sun", 8.2, "47:10", "5:45")
    assert (run.avg_hr, run.max_hr) == (151, 170)
    assert (run.cadence_spm, run.elevation_gain_m, run.training_load) == (160, 55, 120)
    assert (run.aerobic_training_effect, run.anaerobic_training_effect) == (3.1, 0.4)


def test_missing_numbers_stay_missing_not_zero(conn):
    add_run(conn, 1, "2026-11-20", distance=0.0, duration=None, avg_hr=None, max_hr=None)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.distance_km is None and run.pace is None and run.duration == ""
    assert (run.avg_hr, run.cadence_spm, run.training_load) == (None, None, None)


def test_there_is_no_pace_for_a_very_short_distance(conn):
    add_run(conn, 1, "2026-11-20", distance=60.0, duration=30.0)
    assert build_pack(conn, weeks=4, today=TODAY).runs[0].pace is None


# ---------------------------------------------------------------- ratings and notes


def test_ratings_come_in_type_order_and_the_title_is_kept_apart(pack):
    run = run_on(pack, "2026-11-15")
    assert run.title == "Hill reps by the canal"
    assert [entry.key for entry in run.entries] == ["notes", "feel", "rpe", "back", "achilles"]


def test_a_rating_of_zero_is_kept_because_it_is_a_real_answer(pack):
    entries = {entry.key: entry for entry in run_on(pack, "2026-11-15").entries}
    assert entries["achilles"].value == 0 and entries["achilles"].kind == "scale"
    assert entries["back"].value == 4 and entries["back"].note == "from km 5"
    assert isinstance(entries["feel"].value, int)  # 3, not 3.0


def test_every_kind_of_value_is_carried_across(conn):
    create_type(conn, {"key": "temp", "label": "Temp", "value_kind": "number"})
    create_type(conn, {"key": "race_day", "label": "Race day", "value_kind": "bool"})
    add_run(conn, 1, "2026-11-20")
    save(conn, 1, "temp", num=-3.5)
    save(conn, 1, "race_day", num=0)
    save(conn, 1, "notes", text="legs heavy")
    entries = {
        e.key: (e.kind, e.value) for e in build_pack(conn, weeks=4, today=TODAY).runs[0].entries
    }
    assert entries == {
        "notes": ("text", "legs heavy"),
        "temp": ("number", -3.5),
        "race_day": ("bool", False),
    }


def test_a_run_has_one_of_three_note_states(pack):
    assert run_on(pack, "2026-11-01").notes_status == "before_notes_started"
    assert run_on(pack, "2026-11-12").notes_status == "not_recorded"
    assert run_on(pack, "2026-11-15").notes_status == "recorded"


def test_a_run_with_only_a_title_counts_as_having_notes(conn):
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 1, "2026-11-12")
    save(conn, 1, "title", text="Just a title")
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.notes_status == "recorded" and run.entries == []


def test_before_any_notes_are_recorded_no_run_is_flagged_as_missing_them(conn):
    add_run(conn, 1, "2026-11-12")
    assert build_pack(conn, weeks=4, today=TODAY).runs[0].notes_status == "before_notes_started"


# ---------------------------------------------------------------- the watch's own answers


def test_the_watchs_answers_are_offered_where_nothing_is_saved(pack):
    assert run_on(pack, "2026-11-20").watch_suggestions == {"feel": 3, "rpe": 4}


def test_a_saved_value_replaces_the_watchs_answer_for_that_rating_only(conn):
    add_run(conn, 1, "2026-11-20", watch_feel=50, watch_rpe=40)
    save(conn, 1, "feel", num=5)
    run = build_pack(conn, weeks=4, today=TODAY).runs[0]
    assert run.watch_suggestions == {
        "rpe": 4
    }  # the saved feel wins; the effort is still the watch's


def test_no_watch_answer_means_no_suggestion(pack):
    assert run_on(pack, "2026-11-15").watch_suggestions == {}
    assert run_on(pack, "2026-11-12").watch_suggestions == {}


# ---------------------------------------------------------------- laps


def test_laps_carry_their_own_pace_and_heart_rate(pack):
    laps = run_on(pack, "2026-11-15").laps
    assert [(lap.number, lap.pace, lap.avg_hr, lap.partial) for lap in laps] == [
        (1, "6:00", 140, False),
        (2, "5:40", 150, False),
        (3, "5:50", 155, False),
        (4, "5:50", 150, True),
    ]
    assert laps[3].distance_km == 0.7 and laps[3].duration == "4:05"


def test_a_leftover_lap_of_a_few_metres_is_left_out_but_a_real_one_is_kept(conn):
    add_run(conn, 1, "2026-11-19")
    add_laps(conn, 1, (1000.0, 360.0, 140, False), (9.0, 4.0, 150, True))
    add_run(conn, 2, "2026-11-20")
    add_laps(conn, 2, (1000.0, 360.0, 140, False), (99.0, 40.0, 150, True))
    add_run(conn, 3, "2026-11-21")
    add_laps(conn, 3, (1000.0, 360.0, 140, False), (100.0, 40.0, 150, True))
    laps = {run.date: run.laps for run in build_pack(conn, weeks=4, today=TODAY).runs}
    assert len(laps["2026-11-19"]) == 1  # 9 m: dropped
    assert len(laps["2026-11-20"]) == 1  # 99 m: dropped
    assert len(laps["2026-11-21"]) == 2  # 100 m: kept


def test_a_run_without_laps_has_an_empty_list(pack):
    assert run_on(pack, "2026-11-12").laps == []


# ---------------------------------------------------------------- other activities and totals


def test_other_activities_get_one_short_entry_each(pack):
    [other] = pack.other_activities
    assert (other.date, other.weekday, other.type) == ("2026-11-16", "Mon", "indoor_cycling")
    assert (other.duration, other.avg_hr, other.distance_km) == ("16:51", 111, None)


def test_totals(pack):
    totals = pack.totals
    assert totals.runs == 4 and totals.other_activities == 1
    assert totals.distance_km == 30.2  # 10 + 5 + 8.2 + 6.99
    assert totals.duration_s == 3600 + 1500 + 2830 + 2725 and totals.duration == "2:57:35"
    assert totals.runs_with_notes == 1


# ---------------------------------------------------------------- the legend


def test_the_legend_explains_each_rating_but_not_the_title(pack):
    legend = {item.key: item for item in pack.legend}
    assert list(legend) == ["notes", "feel", "rpe", "back", "achilles"]
    assert (legend["feel"].scale_min, legend["feel"].scale_max) == (1, 5)
    assert legend["achilles"].hint == "0 = no pain, 10 = unable to run"
    assert legend["notes"].kind == "text" and not legend["notes"].retired


def test_a_retired_type_is_explained_only_if_it_appears_in_the_pack(conn):
    from runlog.enrichment import update_type

    make_training_log(conn)
    back_id = conn.execute("SELECT id FROM enrichment_types WHERE key = 'back'").fetchone()[0]
    update_type(conn, back_id, {"label": "Back", "scale_min": "0", "scale_max": "10"})  # retire it
    legend = {item.key: item for item in build_pack(conn, weeks=4, today=TODAY).legend}
    assert legend["back"].retired  # run 3 still has a back value

    only_old = build_pack(conn, weeks=1, today=TODAY)  # a window without run 3
    assert "back" not in {item.key for item in only_old.legend}


# ---------------------------------------------------------------- athlete and data notes


def test_the_athlete_section_has_only_what_is_set(conn):
    assert build_pack(conn, weeks=4, today=TODAY).athlete == {}
    set_profile(
        conn,
        max_hr="177",
        lthr="156",
        hr_zone1_floor="98",
        hr_zone2_floor="123",
        hr_zone_method="HR_RESERVE",
    )
    assert build_pack(conn, weeks=4, today=TODAY).athlete == {
        "max_hr_bpm": 177,
        "lactate_threshold_hr_bpm": 156,
        "heart_rate_zones": [{"zone": 1, "starts_at_bpm": 98}, {"zone": 2, "starts_at_bpm": 123}],
        "heart_rate_zone_method": "HR_RESERVE",
    }


def test_data_notes_say_when_notes_started_and_add_the_runners_own(conn):
    set_profile(
        conn,
        enrichment_start_date="2026-11-22",
        data_notes="From 2026-11-22 my watch records 3D distance.\n\n  And   I changed shoes ",
    )
    notes = build_pack(conn, weeks=4, today=TODAY).data_notes
    assert (
        "started recording ratings and notes on 2026-11-22" in notes[0] and "not zero" in notes[0]
    )
    assert notes[1:] == ["From 2026-11-22 my watch records 3D distance.", "And I changed shoes"]


def test_data_notes_say_so_when_nothing_has_been_recorded_yet(conn):
    assert (
        "has not recorded ratings or notes for any run yet"
        in build_pack(conn, weeks=4, today=TODAY).data_notes[0]
    )


# ---------------------------------------------------------------- privacy


def test_garmins_own_names_never_reach_the_pack_in_either_format(conn):
    make_training_log(conn)
    pack = build_pack(conn, weeks=4, today=TODAY)
    for text in (render_markdown(pack), render_json(pack)):
        assert GARMIN_NAME not in text and "Sandwell" not in text


def field_names(value):
    """Every key used anywhere in a nested JSON structure."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from field_names(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from field_names(inner)


def test_no_id_location_or_name_fields_exist_anywhere_in_the_json(conn):
    make_training_log(conn)
    names = set(field_names(json.loads(render_json(build_pack(conn, weeks=4, today=TODAY)))))
    exact = {"id", "activity_id", "garmin_activity_id", "name", "garmin_name", "activity_name"}
    assert not names & exact, names & exact
    for word in (
        "garmin",
        "latitude",
        "longitude",
        "gps",
        "position",
        "owner",
        "image",
        "serial",
        "url",
    ):
        assert not [name for name in names if word in name.lower()], word


def test_garmins_activity_ids_never_appear(conn):
    add_run(conn, 987654321, "2026-11-20")
    add_laps(conn, 987654321, (1000.0, 360.0, 140, False))
    pack = build_pack(conn, weeks=4, today=TODAY)
    assert len(pack.runs) == 1  # the run is there...
    for text in (render_markdown(pack), render_json(pack)):
        assert "987654321" not in text  # ...but its id is not


def test_a_title_the_runner_typed_does_appear_because_it_is_their_own_words(conn):
    make_training_log(conn)
    assert "Hill reps by the canal" in render_markdown(build_pack(conn, weeks=4, today=TODAY))


def test_the_pack_is_one_object_both_formats_agree(conn):
    make_training_log(conn)
    pack = build_pack(conn, weeks=4, today=TODAY)
    data = json.loads(render_json(pack))
    assert data == json.loads(json.dumps(asdict(pack)))
    markdown = render_markdown(pack)
    for run in data["runs"]:
        assert run["date"] in markdown
        if run["distance_km"]:
            assert f"{run['distance_km']:.2f} km" in markdown
        if run["pace"]:
            assert f"{run['pace']}/km" in markdown
