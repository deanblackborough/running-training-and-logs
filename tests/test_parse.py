import os
from datetime import UTC, date, datetime

import pytest

from fakes import make_full_summary, make_full_wellness_day
from fit_factory import lap, make_fit_zip, time_in_zone, zip_of
from runlog.raw_store import RawStore
from runlog.sync.parse import ParseError, activity_row, parse_all, wellness_row


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "raw")


def save_run(store, activity_id=11, laps=None, **summary_overrides):
    """Put a made-up run in the raw store: summary, detail and a FIT zip."""
    store.save_activity_summary(activity_id, make_full_summary(activity_id, **summary_overrides))
    store.save_activity_detail(activity_id, {"activityId": activity_id, "summaryDTO": {}})
    laps = (
        laps
        if laps is not None
        else [lap(), lap(), lap(distance=40.0, seconds=15.0, trigger="session_end")]
    )
    store.save_activity_file(activity_id, make_fit_zip(laps))


def table(conn, name, order):
    return [tuple(row) for row in conn.execute(f"SELECT * FROM {name} ORDER BY {order}")]


# ---------------------------------------------------------------- mapping one activity


def test_the_summary_is_mapped_to_columns():
    row = activity_row(make_full_summary(11))
    assert row == {
        "garmin_activity_id": 11,
        "start_time_utc": "2026-11-01T07:30:00Z",
        "local_date": "2026-11-01",
        "type": "running",
        "is_run": 1,
        "garmin_name": "Synthetic run",
        "distance_m": 8123.4,
        "duration_s": 2700.5,
        "elapsed_s": 2800.0,
        "avg_hr": 151,  # whole beats per minute
        "max_hr": 172,
        "avg_cadence": 160.5,
        "elev_gain_m": 55.0,
        "aerobic_training_effect": 3.1,
        "anaerobic_training_effect": 0.4,
        "training_load": 120.0,
        "training_effect_label": "AEROBIC_BASE",
        "watch_feel": None,  # the list entry never has the watch's self evaluation
        "watch_rpe": None,
        # No zone times or run/walk split in this made-up entry: not recorded.
        "zone1_s": None,
        "zone2_s": None,
        "zone3_s": None,
        "zone4_s": None,
        "zone5_s": None,
        "run_s": None,
        "walk_s": None,
        "stand_s": None,
        "run_distance_m": None,
        "walk_distance_m": None,
        "workout_compliance": None,
    }


def test_the_watchs_self_evaluation_comes_from_the_detail_json():
    detail = {"summaryDTO": {"directWorkoutFeel": 50, "directWorkoutRpe": 40}}
    row = activity_row(make_full_summary(11), detail)
    assert (row["watch_feel"], row["watch_rpe"]) == (50, 40)


def test_a_run_recorded_before_self_evaluation_was_on_has_none():
    row = activity_row(make_full_summary(11), {"summaryDTO": {"distance": 1.0}})
    assert (row["watch_feel"], row["watch_rpe"]) == (None, None)


# ---------------------------------------------------------------- time in zones and run/walk

ZONE_COLUMNS = ("zone1_s", "zone2_s", "zone3_s", "zone4_s", "zone5_s")
SPLIT_COLUMNS = ("run_s", "walk_s", "stand_s", "run_distance_m", "walk_distance_m")


def zones_summary(**overrides):
    """A list entry with Garmin's five zone times, made up. Pass hrTimeInZone_3=None to drop one."""
    values = {f"hrTimeInZone_{n}": float(n * 100 + 5) for n in range(1, 6)}
    values.update(overrides)
    return make_full_summary(11, **values)


def split_detail(*parts):
    """A detail JSON with Garmin's run/walk/stand entries: parts are (type, seconds, metres)."""
    splits = [
        {"splitType": kind, "duration": seconds, "distance": metres}
        for kind, seconds, metres in parts
    ]
    splits.append({"splitType": "INTERVAL_ACTIVE", "duration": 9999.0, "distance": 99999.0})
    return {"summaryDTO": {}, "splitSummaries": splits}


def test_time_in_each_zone_comes_from_the_list_entry():
    row = activity_row(zones_summary())
    assert [row[column] for column in ZONE_COLUMNS] == [105.0, 205.0, 305.0, 405.0, 505.0]


def test_a_zone_with_no_time_is_zero_not_missing():
    row = activity_row(zones_summary(hrTimeInZone_5=0.0))
    assert row["zone5_s"] == 0.0


def test_zone_times_are_all_or_nothing():
    row = activity_row(zones_summary(hrTimeInZone_3=None))
    assert [row[column] for column in ZONE_COLUMNS] == [None] * 5


def test_zone_times_that_are_negative_or_not_numbers_count_as_missing():
    for bad in (-1.0, "lots", True):
        row = activity_row(zones_summary(hrTimeInZone_2=bad))
        assert [row[column] for column in ZONE_COLUMNS] == [None] * 5, bad


def test_the_detail_json_can_supply_zone_times_the_list_entry_lacks():
    detail = {"summaryDTO": {f"hrTimeInZone_{n}": float(n) for n in range(1, 6)}}
    row = activity_row(make_full_summary(11), detail)
    assert [row[column] for column in ZONE_COLUMNS] == [1.0, 2.0, 3.0, 4.0, 5.0]


def test_the_run_walk_and_stand_split_comes_from_the_detail_json():
    detail = split_detail(
        ("RWD_RUN", 2211.6, 6223.1), ("RWD_WALK", 510.0, 763.1), ("RWD_STAND", 3.0, 0.0)
    )
    row = activity_row(make_full_summary(11), detail)
    assert [row[column] for column in SPLIT_COLUMNS] == [2211.6, 510.0, 3.0, 6223.1, 763.1]


def test_a_part_garmin_left_out_is_zero_when_the_rest_of_the_split_is_there():
    # A run with no walking in it has no walking entry. That is a measured zero.
    row = activity_row(make_full_summary(11), split_detail(("RWD_RUN", 2700.0, 8100.0)))
    assert [row[column] for column in SPLIT_COLUMNS] == [2700.0, 0.0, 0.0, 8100.0, 0.0]


def test_no_split_at_all_is_not_recorded_rather_than_zero():
    for detail in (
        None,
        {"summaryDTO": {}},
        {"summaryDTO": {}, "splitSummaries": []},
        {"summaryDTO": {}, "splitSummaries": [{"splitType": "INTERVAL_ACTIVE", "duration": 5.0}]},
        {"summaryDTO": {}, "splitSummaries": "oops"},
    ):
        row = activity_row(make_full_summary(11), detail)
        assert [row[column] for column in SPLIT_COLUMNS] == [None] * 5, detail


def test_a_split_entry_with_a_bad_number_is_missing_not_an_error():
    detail = {
        "summaryDTO": {},
        "splitSummaries": [{"splitType": "RWD_RUN", "duration": "x"}, "junk", None],
    }
    row = activity_row(make_full_summary(11), detail)
    assert row["run_s"] is None and row["walk_s"] == 0.0


def test_zones_and_the_split_reach_the_database_and_reparsing_changes_nothing(conn, store):
    store.save_activity_summary(11, zones_summary())
    store.save_activity_detail(
        11, split_detail(("RWD_RUN", 2400.0, 7000.0), ("RWD_WALK", 300.0, 400.0))
    )
    store.save_activity_file(11, make_fit_zip([lap()]))
    parse_all(conn, store)
    columns = ", ".join(ZONE_COLUMNS + SPLIT_COLUMNS)
    saved = tuple(conn.execute(f"SELECT {columns} FROM activities").fetchone())
    assert saved == (105.0, 205.0, 305.0, 405.0, 505.0, 2400.0, 300.0, 0.0, 7000.0, 400.0)
    before = table(conn, "activities", "garmin_activity_id")
    parse_all(conn, store)
    assert table(conn, "activities", "garmin_activity_id") == before


def test_a_later_fetch_with_the_split_fills_in_a_run_that_had_none(conn, store):
    save_run(store, 11)
    parse_all(conn, store)
    assert conn.execute("SELECT run_s FROM activities").fetchone()[0] is None
    store.save_activity_detail(11, split_detail(("RWD_RUN", 100.0, 300.0)))
    parse_all(conn, store)
    assert conn.execute("SELECT run_s FROM activities").fetchone()[0] == 100.0


def test_the_detail_fills_gaps_the_summary_leaves():
    summary = {
        "activityId": 5,
        "startTimeGMT": "2026-11-01 07:30:00",
        "startTimeLocal": "2026-11-01 08:30:00",
        "activityType": {"typeKey": "running"},
    }
    detail = {
        "summaryDTO": {
            "distance": 5000.0,
            "duration": 1500.0,
            "averageHR": 140.0,
            "averageRunCadence": 170.0,
            "trainingEffect": 2.5,
        }
    }
    row = activity_row(summary, detail)
    assert row["distance_m"] == 5000.0
    assert row["avg_hr"] == 140
    assert row["avg_cadence"] == 170.0
    assert row["aerobic_training_effect"] == 2.5


def test_the_summary_wins_when_both_have_a_value():
    detail = {"summaryDTO": {"distance": 1.0}}
    assert activity_row(make_full_summary(11), detail)["distance_m"] == 8123.4


def test_the_detail_timestamp_format_is_understood():
    summary = {"activityId": 5, "activityType": {"typeKey": "running"}}
    detail = {
        "summaryDTO": {
            "startTimeGMT": "2026-11-01T07:30:00.0",
            "startTimeLocal": "2026-11-01T08:30:00.0",
        }
    }
    row = activity_row(summary, detail)
    assert (row["start_time_utc"], row["local_date"]) == ("2026-11-01T07:30:00Z", "2026-11-01")


def test_missing_optional_fields_become_none_not_errors():
    summary = {
        "activityId": 5,
        "startTimeGMT": "2026-11-01 07:30:00",
        "startTimeLocal": "2026-11-01 08:30:00",
        "activityType": {"typeKey": "indoor_cycling"},
    }
    row = activity_row(summary)
    for column in ("garmin_name", "distance_m", "duration_s", "elapsed_s", "avg_hr", "max_hr",
                   "avg_cadence", "elev_gain_m", "aerobic_training_effect",
                   "anaerobic_training_effect", "training_load"):  # fmt: skip
        assert row[column] is None, column


def test_wrongly_typed_values_become_none():
    row = activity_row(make_full_summary(11, distance="far", averageHR=True, activityName=42))
    assert (row["distance_m"], row["avg_hr"], row["garmin_name"]) == (None, None, None)


@pytest.mark.parametrize(
    ("summary", "message"),
    [
        ({"startTimeGMT": "2026-11-01 07:30:00", "startTimeLocal": "2026-11-01 08:30:00", "activityType": {"typeKey": "running"}}, "activityId"),
        ({"activityId": "11", "startTimeGMT": "2026-11-01 07:30:00", "startTimeLocal": "2026-11-01 08:30:00", "activityType": {"typeKey": "running"}}, "activityId"),
        ({"activityId": 1, "startTimeLocal": "2026-11-01 08:30:00", "activityType": {"typeKey": "running"}}, "start time"),
        ({"activityId": 1, "startTimeGMT": "tomorrow", "startTimeLocal": "2026-11-01 08:30:00", "activityType": {"typeKey": "running"}}, "start time"),
        ({"activityId": 1, "startTimeGMT": "2026-11-01 07:30:00", "startTimeLocal": "2026-11-01 08:30:00"}, "type"),
    ],
)  # fmt: skip
def test_an_id_a_start_time_and_a_type_are_required(summary, message):
    with pytest.raises(ParseError, match=message):
        activity_row(summary)


@pytest.mark.parametrize(
    ("type_key", "expected"),
    [
        ("running", 1),
        ("ultra_run", 1),
        ("trail_running", 1),
        ("walking", 0),
        ("runToBikeTransition_v2", 0),
    ],
)
def test_is_run_comes_from_the_explicit_type_list(type_key, expected):
    assert activity_row(make_full_summary(1, type_key=type_key))["is_run"] == expected


# ---------------------------------------------------------------- parsing the raw store


def test_a_run_and_its_laps_are_saved(conn, store):
    save_run(store, 11)
    result = parse_all(conn, store)
    assert (result.activities, result.runs, result.runs_with_laps) == (1, 1, 1)
    assert result.failures == []

    activity = conn.execute("SELECT * FROM activities").fetchone()
    assert activity["garmin_activity_id"] == 11
    assert activity["is_run"] == 1
    assert activity["source"] == "api"
    assert activity["distance_m"] == 8123.4

    laps = conn.execute("SELECT * FROM laps ORDER BY lap_index").fetchall()
    assert [lap_["lap_index"] for lap_ in laps] == [0, 1, 2]
    assert laps[0]["distance_m"] == 1000.0 and laps[0]["avg_cadence"] == 161.0
    assert [lap_["is_partial"] for lap_ in laps] == [0, 0, 1]


def test_other_activity_types_are_stored_without_laps(conn, store):
    save_run(store, 11)
    save_run(store, 22, type_key="walking")  # has a FIT file too, but laps are only read for runs
    result = parse_all(conn, store)
    assert (result.activities, result.runs, result.runs_with_laps) == (2, 1, 1)
    assert (
        conn.execute("SELECT is_run FROM activities WHERE garmin_activity_id = 22").fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM laps WHERE activity_id = 22").fetchone()[0] == 0


def test_parsing_again_changes_nothing(conn, store):
    save_run(store, 11)
    save_run(store, 22, type_key="walking")
    store.save_wellness_day(date(2026, 11, 1), make_full_wellness_day("2026-11-01"))
    parse_all(conn, store)
    before = (
        table(conn, "activities", "garmin_activity_id"),
        table(conn, "laps", "activity_id, lap_index"),
        table(conn, "wellness_daily", "date"),
    )
    parse_all(conn, store)
    after = (
        table(conn, "activities", "garmin_activity_id"),
        table(conn, "laps", "activity_id, lap_index"),
        table(conn, "wellness_daily", "date"),
    )
    assert before == after
    assert len(before[0]) == 2 and len(before[1]) == 3 and len(before[2]) == 1  # no duplicates


def test_parsing_again_leaves_every_row_exactly_as_it_was_including_lap_ids(conn, store):
    # Several activities, so that rewriting one activity's laps would give them new ids.
    for activity_id in (11, 22, 33):
        save_run(store, activity_id)
    parse_all(conn, store)
    before = table(conn, "laps", "id")
    parse_all(conn, store)
    assert table(conn, "laps", "id") == before  # the whole row, id included
    assert [row[0] for row in before] == list(range(1, 10))  # and no gaps or growth


def test_a_changed_lap_is_updated_in_place_and_the_other_laps_keep_their_ids(conn, store):
    for activity_id in (11, 22):
        save_run(store, activity_id, laps=[lap(), lap(), lap()])
    parse_all(conn, store)
    ids_before = {tuple(r[1:3]): r[0] for r in table(conn, "laps", "id")}
    save_run(store, 11, laps=[lap(), lap(distance=500.0), lap()])  # the second lap changed
    parse_all(conn, store)
    ids_after = {tuple(r[1:3]): r[0] for r in table(conn, "laps", "id")}
    assert ids_after == ids_before
    assert (
        conn.execute(
            "SELECT distance_m FROM laps WHERE activity_id = 11 AND lap_index = 1"
        ).fetchone()[0]
        == 500.0
    )


def test_fewer_laps_than_before_removes_the_extra_ones(conn, store):
    save_run(store, 11, laps=[lap(), lap(), lap(), lap()])
    parse_all(conn, store)
    save_run(store, 11, laps=[lap(), lap()])
    parse_all(conn, store)
    assert [r[0] for r in conn.execute("SELECT lap_index FROM laps ORDER BY lap_index")] == [0, 1]


def test_changed_values_are_updated_and_first_seen_is_kept(conn, store):
    save_run(store, 11)
    parse_all(conn, store)
    conn.execute("UPDATE activities SET first_seen_at = '2020-01-01T00:00:00Z'")
    conn.commit()
    save_run(store, 11, activityName="Renamed in Garmin Connect", distance=9000.0)
    parse_all(conn, store)
    row = conn.execute("SELECT * FROM activities").fetchone()
    assert (row["garmin_name"], row["distance_m"]) == ("Renamed in Garmin Connect", 9000.0)
    assert row["first_seen_at"] == "2020-01-01T00:00:00Z"
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1


def test_parsing_never_touches_enrichment(conn, store):
    """Decision D5: a re-parse must not overwrite notes or ratings."""
    save_run(store, 11)
    parse_all(conn, store)
    type_id = conn.execute("SELECT id FROM enrichment_types WHERE key = 'feel'").fetchone()[0]
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_num, note) VALUES (11, ?, 4, 'felt strong')",
        (type_id,),
    )
    conn.commit()
    before = table(conn, "enrichments", "id")
    save_run(store, 11, activityName="Renamed")
    parse_all(conn, store)
    assert table(conn, "enrichments", "id") == before


def test_the_missing_from_garmin_flag_survives_a_reparse(conn, store):
    save_run(store, 11)
    parse_all(conn, store)
    conn.execute("UPDATE activities SET missing_from_garmin_at = '2026-11-02T00:00:00Z'")
    conn.commit()
    parse_all(conn, store)
    assert (
        conn.execute("SELECT missing_from_garmin_at FROM activities").fetchone()[0]
        == "2026-11-02T00:00:00Z"
    )


def test_laps_are_replaced_as_a_whole(conn, store):
    save_run(store, 11, laps=[lap(), lap()])
    parse_all(conn, store)
    save_run(store, 11, laps=[lap(), lap(), lap(), lap(distance=10.0, trigger="session_end")])
    parse_all(conn, store)
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 4


def test_last_synced_at_is_when_the_raw_summary_was_last_written(conn, store):
    save_run(store, 11)
    moment = datetime(2026, 11, 20, 12, 30, 15, tzinfo=UTC)
    os.utime(store.activity_dir(11) / "summary.json", (moment.timestamp(), moment.timestamp()))
    parse_all(conn, store)
    assert (
        conn.execute("SELECT last_synced_at FROM activities").fetchone()[0]
        == "2026-11-20T12:30:15Z"
    )


# ---------------------------------------------------------------- awkward activities


def test_a_run_without_a_file_is_saved_and_its_old_laps_are_kept(conn, store):
    save_run(store, 11)
    parse_all(conn, store)
    (store.activity_dir(11) / "original.zip").unlink()
    result = parse_all(conn, store)
    assert result.runs_without_file == 1 and result.runs_with_laps == 0
    assert result.failures == []
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 3  # not deleted


def test_a_run_with_no_detail_file_still_parses(conn, store):
    save_run(store, 11)
    (store.activity_dir(11) / "detail.json").unlink()
    assert parse_all(conn, store).failures == []
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1


@pytest.mark.parametrize(
    "bad_zip",
    [
        zip_of({"activity.fit": b"garbage, not a FIT file"}),
        zip_of({"notes.txt": b"no fit file here"}),
        b"not even a zip",
    ],
)
def test_an_unreadable_file_costs_the_laps_not_the_activity(conn, store, bad_zip):
    save_run(store, 11)
    parse_all(conn, store)  # laps from a good file are already in the database
    store.save_activity_file(11, bad_zip)
    store.save_activity_summary(11, make_full_summary(11, activityName="Updated"))
    result = parse_all(conn, store)
    assert len(result.failures) == 1 and "laps" in result.failures[0]
    assert conn.execute("SELECT garmin_name FROM activities").fetchone()[0] == "Updated"
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 3  # the old laps remain


def test_one_broken_activity_does_not_stop_the_others(conn, store):
    save_run(store, 11)
    save_run(store, 22, startTimeGMT=None)  # no start time
    save_run(store, 33)
    (store.activity_dir(44)).mkdir(parents=True)
    (store.activity_dir(44) / "summary.json").write_text("{ this is not json", encoding="utf-8")
    result = parse_all(conn, store)
    assert result.activities == 2
    assert len(result.failures) == 2
    assert {row[0] for row in conn.execute("SELECT garmin_activity_id FROM activities")} == {11, 33}


def test_a_summary_for_a_different_activity_is_refused(conn, store):
    save_run(store, 11)
    store.save_activity_summary(11, make_full_summary(99))  # the id inside doesn't match the folder
    result = parse_all(conn, store)
    assert result.activities == 0
    assert "not 11" in result.failures[0]


def test_an_empty_raw_store_is_fine(conn, store):
    result = parse_all(conn, store)
    assert (result.activities, result.wellness_days, result.failures) == (0, 0, [])


# ---------------------------------------------------------------- wellness


def test_a_full_wellness_day_is_mapped():
    row = wellness_row(date(2026, 11, 1), make_full_wellness_day("2026-11-01"))
    assert row == {
        "date": "2026-11-01",
        "resting_hr": 49,
        "hrv_last_night": 41,
        "hrv_weekly_avg": 43,
        "hrv_status": "BALANCED",
        "sleep_duration_s": 27000,
        "sleep_score": 81,
        "body_battery_high": 91,
        "body_battery_low": 12,
        "stress_avg": 28,
        "vo2max": 51.0,
        "steps": 9876,
    }


def test_a_sparse_wellness_day_gets_nulls_not_errors():
    day = make_full_wellness_day("2026-11-01")
    del day["vo2max"], day["sleep"]  # no VO2 max change that day, and no sleep recorded
    row = wellness_row(date(2026, 11, 1), day)
    assert row["vo2max"] is None and row["sleep_duration_s"] is None and row["sleep_score"] is None
    assert row["resting_hr"] == 49


def test_an_empty_wellness_day_gets_all_nulls():
    row = wellness_row(date(2026, 11, 1), {})
    assert all(value is None for key, value in row.items() if key != "date")


def test_wellness_days_are_saved_and_repeatable(conn, store):
    store.save_wellness_day(date(2026, 11, 1), make_full_wellness_day("2026-11-01"))
    store.save_wellness_day(date(2026, 11, 2), {"daily_summary": {"calendarDate": "2026-11-02"}})
    first = parse_all(conn, store)
    second = parse_all(conn, store)
    assert first.wellness_days == second.wellness_days == 2
    assert conn.execute("SELECT COUNT(*) FROM wellness_daily").fetchone()[0] == 2
    assert (
        conn.execute("SELECT resting_hr FROM wellness_daily WHERE date = '2026-11-01'").fetchone()[
            0
        ]
        == 49
    )


def test_a_broken_wellness_file_is_reported_and_the_rest_are_saved(conn, store):
    store.save_wellness_day(date(2026, 11, 1), make_full_wellness_day("2026-11-01"))
    store.wellness_path(date(2026, 11, 2)).write_text(
        "[1, 2, 3]", encoding="utf-8"
    )  # not an object
    result = parse_all(conn, store)
    assert result.wellness_days == 1
    assert len(result.failures) == 1 and "2026-11-02" in result.failures[0]


# ---------------------------------------------------------------- zone boundaries from the FIT file

BOUNDS = (98, 123, 139, 151, 165, 177)


def boundaries(conn, activity_id=11):
    row = conn.execute(
        "SELECT zone1_low_bpm, zone2_low_bpm, zone3_low_bpm, zone4_low_bpm, zone5_low_bpm,"
        " zone5_high_bpm FROM activities WHERE garmin_activity_id = ?",
        (activity_id,),
    ).fetchone()
    return tuple(row)


def save_zone_file(store, activity_id=11, records=None):
    store.save_activity_file(activity_id, make_fit_zip([lap(), lap()], zone_records=records))


def test_the_zone_boundaries_of_the_day_are_saved_with_the_run(conn, store):
    save_run(store, 11)
    save_zone_file(store, records=[time_in_zone(BOUNDS)])
    assert parse_all(conn, store).failures == []
    assert boundaries(conn) == BOUNDS


def test_runs_on_different_days_keep_their_own_boundaries(conn, store):
    save_run(store, 11)
    save_zone_file(store, 11, [time_in_zone((98, 123, 139, 151, 165, 177))])
    save_run(store, 22)
    save_zone_file(store, 22, [time_in_zone((97, 122, 138, 150, 164, 175))])
    parse_all(conn, store)
    assert boundaries(conn, 11) == (98, 123, 139, 151, 165, 177)
    assert boundaries(conn, 22) == (97, 122, 138, 150, 164, 175)


def test_a_run_whose_file_has_no_time_in_zone_record_has_null_boundaries(conn, store):
    save_run(store, 11)
    save_zone_file(store, records=[])
    parse_all(conn, store)
    assert boundaries(conn) == (None,) * 6


def test_a_run_whose_boundaries_are_not_trusted_has_null_boundaries(conn, store):
    save_run(store, 11)
    save_zone_file(store, records=[time_in_zone((98, 123, 139, 151, 165))])  # one short
    parse_all(conn, store)
    assert boundaries(conn) == (None,) * 6


@pytest.mark.parametrize("bad", [(5, 123, 139, 151, 165, 177), (98, 123, 139, 151, 165, 252)])
def test_boundaries_outside_a_possible_heart_rate_are_not_saved(conn, store, bad):
    save_run(store, 11)
    save_zone_file(store, records=[time_in_zone(bad)])
    parse_all(conn, store)
    assert boundaries(conn) == (None,) * 6


def test_a_changed_file_updates_the_boundaries_and_none_replaces_old_ones(conn, store):
    save_run(store, 11)
    save_zone_file(store, records=[time_in_zone(BOUNDS)])
    parse_all(conn, store)
    save_zone_file(store, records=[time_in_zone((97, 122, 138, 150, 164, 175))])
    parse_all(conn, store)
    assert boundaries(conn) == (97, 122, 138, 150, 164, 175)
    save_zone_file(store, records=[])  # a file with no record: the run really has none
    parse_all(conn, store)
    assert boundaries(conn) == (None,) * 6


def test_an_unreadable_or_missing_file_leaves_saved_boundaries_alone(conn, store):
    save_run(store, 11)
    save_zone_file(store, records=[time_in_zone(BOUNDS)])
    parse_all(conn, store)
    store.save_activity_file(11, zip_of({"activity.fit": b"garbage, not a FIT file"}))
    parse_all(conn, store)
    assert boundaries(conn) == BOUNDS  # the file could not be read, so nothing is overwritten
    (store.activity_dir(11) / "original.zip").unlink()
    parse_all(conn, store)
    assert boundaries(conn) == BOUNDS


def test_parsing_again_with_boundaries_leaves_every_row_exactly_as_it_was(conn, store):
    for activity_id in (11, 22):
        save_run(store, activity_id)
        save_zone_file(store, activity_id, [time_in_zone(BOUNDS)])
    parse_all(conn, store)
    before = table(conn, "activities", "garmin_activity_id")
    parse_all(conn, store)
    assert table(conn, "activities", "garmin_activity_id") == before


def test_other_activity_types_never_get_boundaries(conn, store):
    save_run(store, 22, type_key="walking")
    store.save_activity_file(22, make_fit_zip([lap()], zone_records=[time_in_zone(BOUNDS)]))
    parse_all(conn, store)
    assert boundaries(conn, 22) == (None,) * 6


def test_parsing_boundaries_never_touches_enrichment_or_the_zone_times(conn, store):
    save_run(store, 11, hrTimeInZone_1=130.0, hrTimeInZone_2=860.0, hrTimeInZone_3=1205.0,
             hrTimeInZone_4=510.0, hrTimeInZone_5=45.0)  # fmt: skip
    parse_all(conn, store)
    conn.execute("INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (11, 1, 'x')")
    conn.commit()
    times_before = conn.execute("SELECT zone1_s, zone5_s FROM activities").fetchone()
    save_zone_file(store, records=[time_in_zone(BOUNDS)])
    parse_all(conn, store)
    assert tuple(conn.execute("SELECT zone1_s, zone5_s FROM activities").fetchone()) == tuple(
        times_before
    )
    assert conn.execute("SELECT COUNT(*) FROM enrichments").fetchone()[0] == 1


# ---------------------------------------------------------------- parsing only part of the store


def test_parsing_can_be_limited_to_some_activities(conn, store):
    for activity_id in (11, 22, 33):
        save_run(store, activity_id)
    result = parse_all(conn, store, activity_ids=[11, 33])
    assert [r[0] for r in conn.execute("SELECT garmin_activity_id FROM activities ORDER BY 1")] == [
        11,
        33,
    ]
    assert result.activities == 2


def test_an_empty_list_of_activities_parses_none(conn, store):
    save_run(store, 11)
    assert parse_all(conn, store, activity_ids=[]).activities == 0
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0


def test_parsing_can_be_limited_to_some_wellness_days(conn, store):
    for day in (date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)):
        store.save_wellness_day(day, make_full_wellness_day(day.isoformat()))
    result = parse_all(conn, store, wellness_days=[date(2026, 11, 2)])
    assert [r[0] for r in conn.execute("SELECT date FROM wellness_daily")] == ["2026-11-02"]
    assert result.wellness_days == 1


def test_a_limited_parse_leaves_other_rows_exactly_as_they_were(conn, store):
    for activity_id in (11, 22):
        save_run(store, activity_id)
    parse_all(conn, store)
    before = table(conn, "activities", "garmin_activity_id")
    laps_before = table(conn, "laps", "id")
    save_run(store, 11, activityName="Renamed")
    parse_all(conn, store, activity_ids=[11])
    after = table(conn, "activities", "garmin_activity_id")
    assert after[1] == before[1]  # activity 22 was not touched
    assert after[0] != before[0] and table(conn, "laps", "id") == laps_before


def test_without_a_limit_everything_is_still_parsed(conn, store):
    for activity_id in (11, 22):
        save_run(store, activity_id)
    assert parse_all(conn, store).activities == 2


# ---------------------------------------------------------------- the exact time below zone 1 (M6b)

GARMIN_ZONES = dict(
    hrTimeInZone_1=224.4, hrTimeInZone_2=900.0, hrTimeInZone_3=1545.0,
    hrTimeInZone_4=46.0, hrTimeInZone_5=0.0,
)  # fmt: skip
FILE_TIMES = [9.2, 224.4, 900.0, 1545.0, 46.0, 0.0, 0.0]  # below zone 1, zones 1 to 5, above


def below_zone1(conn, activity_id=11):
    return conn.execute(
        "SELECT below_zone1_s FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()[0]


def save_times_file(store, times, activity_id=11):
    record = time_in_zone(BOUNDS, time_in_hr_zone=times)
    store.save_activity_file(activity_id, make_fit_zip([lap(), lap()], zone_records=[record]))


def test_the_exact_time_below_zone_1_comes_from_the_fit_file(conn, store):
    save_run(store, 11, **GARMIN_ZONES)
    save_times_file(store, FILE_TIMES)
    assert parse_all(conn, store).failures == []
    assert below_zone1(conn) == pytest.approx(9.2)


def test_a_file_that_disagrees_with_garmins_zone_times_is_not_trusted(conn, store):
    """If the file's zones aren't the ones Garmin listed, its first number may mean something else."""
    save_run(store, 11, **GARMIN_ZONES)
    save_times_file(store, [9.2, 224.4, 700.0, 1545.0, 46.0, 0.0, 0.0])  # zone 2 is 200 s out
    parse_all(conn, store)
    assert below_zone1(conn) is None


def test_a_few_tenths_of_a_second_of_rounding_is_allowed(conn, store):
    save_run(store, 11, **GARMIN_ZONES)
    save_times_file(store, [9.2, 224.9, 899.6, 1545.4, 46.3, 0.0, 0.0])
    parse_all(conn, store)
    assert below_zone1(conn) == pytest.approx(9.2)


def test_a_run_with_no_zone_times_from_garmin_gets_no_exact_figure(conn, store):
    save_run(store, 11)  # the list entry has no zone times
    save_times_file(store, FILE_TIMES)
    parse_all(conn, store)
    assert below_zone1(conn) is None


def test_a_file_with_no_time_in_zone_record_leaves_it_empty(conn, store):
    save_run(store, 11, **GARMIN_ZONES)
    save_zone_file(store, records=[])
    parse_all(conn, store)
    assert below_zone1(conn) is None


def test_the_exact_figure_is_filled_in_for_a_run_that_was_parsed_without_it(conn, store):
    """Runs already in the database get it when `parse` is run again: no download is needed."""
    save_run(store, 11, **GARMIN_ZONES)
    save_zone_file(store, records=[])
    parse_all(conn, store)
    assert below_zone1(conn) is None
    save_times_file(store, FILE_TIMES)
    parse_all(conn, store)
    assert below_zone1(conn) == pytest.approx(9.2)


def test_an_unreadable_or_missing_file_leaves_the_saved_figure_alone(conn, store):
    save_run(store, 11, **GARMIN_ZONES)
    save_times_file(store, FILE_TIMES)
    parse_all(conn, store)
    store.save_activity_file(11, zip_of({"activity.fit": b"garbage, not a FIT file"}))
    parse_all(conn, store)
    assert below_zone1(conn) == pytest.approx(9.2)
    (store.activity_dir(11) / "original.zip").unlink()
    parse_all(conn, store)
    assert below_zone1(conn) == pytest.approx(9.2)


def test_parsing_again_with_the_exact_figure_leaves_every_row_exactly_as_it_was(conn, store):
    for activity_id in (11, 22):
        save_run(store, activity_id, **GARMIN_ZONES)
        save_times_file(store, FILE_TIMES, activity_id)
    parse_all(conn, store)
    before = table(conn, "activities", "garmin_activity_id")
    parse_all(conn, store)
    assert table(conn, "activities", "garmin_activity_id") == before


def test_the_exact_figure_is_never_a_guess_from_the_leftover(conn, store):
    """Garmin's zones leave 100 s of the run over, but the file says nothing: stays NULL."""
    save_run(store, 11, **GARMIN_ZONES, duration=3000.0)
    save_zone_file(store, records=[])
    parse_all(conn, store)
    assert below_zone1(conn) is None


def test_time_above_zone_5_is_part_of_garmins_zone_5(conn, store):
    """Found on four real runs: the list's zone 5 is the file's zone 5 plus the time above it."""
    save_run(store, 11, **{**GARMIN_ZONES, "hrTimeInZone_5": 393.7})
    save_times_file(store, [30.9, 224.4, 900.0, 1545.0, 46.0, 378.0, 15.7])
    parse_all(conn, store)
    assert below_zone1(conn) == pytest.approx(30.9)


def test_zone_5_must_still_agree_once_the_time_above_it_is_added(conn, store):
    save_run(store, 11, **{**GARMIN_ZONES, "hrTimeInZone_5": 393.7})
    save_times_file(store, [30.9, 224.4, 900.0, 1545.0, 46.0, 378.0, 0.0])  # 15.7 s short
    parse_all(conn, store)
    assert below_zone1(conn) is None
