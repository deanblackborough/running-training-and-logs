"""Parsing planned workouts out of the raw store into the database (plan M10). All made up."""

import pytest

from fakes import make_full_summary
from fit_factory import lap, make_fit_zip, readings, repeat, step, zip_of
from runlog.raw_store import RawStore
from runlog.sync.parse import activity_row, parse_all

RIDE_PLAN = [
    step(0, seconds=300, hr=(100, 110)),
    step(1, seconds=180, hr=(110, 115)),
    step(2, seconds=300, hr=(100, 105)),
]


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "raw")


def save_ride(
    store,
    activity_id=11,
    *,
    steps=None,
    laps=None,
    records=None,
    compliance=74,
    type_key="indoor_cycling",
    sport="cycling",
    name="Easy 20 mins",
):
    """A made-up ride done against a workout: summary, detail (with Garmin's score) and a FIT zip."""
    store.save_activity_summary(activity_id, make_full_summary(activity_id, type_key=type_key))
    inner = {} if compliance is None else {"directWorkoutComplianceScore": compliance}
    store.save_activity_detail(activity_id, {"activityId": activity_id, "summaryDTO": inner})
    steps = RIDE_PLAN if steps is None else steps
    laps = laps or [
        lap(seconds=300.0, sport=sport, wkt_step_index=0),
        lap(seconds=180.0, sport=sport, wkt_step_index=1),
        lap(seconds=300.0, sport=sport, wkt_step_index=2),
        lap(seconds=12.0, sport=sport),
    ]
    store.save_activity_file(
        activity_id,
        make_fit_zip(
            laps,
            sport=sport,
            workout={"sport": sport, "wkt_name": name},
            steps=steps,
            records=records,
        ),
    )


def table(conn, name, order):
    return [tuple(row) for row in conn.execute(f"SELECT * FROM {name} ORDER BY {order}")]


def all_planned_tables(conn):
    return (
        table(conn, "workouts", "activity_id"),
        table(conn, "workout_steps", "activity_id, step_index"),
        table(conn, "laps", "id"),
    )


# ---------------------------------------------------------------- what is saved


def test_a_ride_done_against_a_plan_keeps_its_plan_and_its_laps(conn, store):
    # 100 s below, 80 s inside the first step's range.
    save_ride(store, records=readings([95] * 100 + [105] * 80 + [118] * 120))
    result = parse_all(conn, store)
    assert (result.activities, result.runs, result.workouts) == (1, 0, 1)

    workout = conn.execute("SELECT * FROM workouts").fetchone()
    assert (workout["activity_id"], workout["name"], workout["sport"]) == (
        11,
        "Easy 20 mins",
        "cycling",
    )
    steps = conn.execute("SELECT * FROM workout_steps ORDER BY step_index").fetchall()
    assert [row["step_index"] for row in steps] == [0, 1, 2]
    assert (steps[0]["duration_type"], steps[0]["duration_s"], steps[0]["target_type"]) == (
        "time",
        300.0,
        "heart_rate",
    )
    assert (steps[0]["target_low"], steps[0]["target_high"]) == (100.0, 110.0)

    laps = conn.execute("SELECT * FROM laps WHERE activity_id = 11 ORDER BY lap_index").fetchall()
    assert [row["planned_step"] for row in laps] == [0, 1, 2, None]
    assert (laps[0]["in_range_s"], laps[0]["below_range_s"]) == (80.0, 100.0)
    assert laps[3]["in_range_s"] is None  # the last lap is outside the plan
    assert laps[0]["avg_cadence"] is None  # a ride's cadence is not stored as steps per minute

    activity = conn.execute("SELECT workout_compliance, is_run FROM activities").fetchone()
    assert (activity["workout_compliance"], activity["is_run"]) == (74, 0)


def test_a_ride_done_without_a_plan_has_no_laps_and_no_workout(conn, store):
    store.save_activity_summary(11, make_full_summary(11, type_key="indoor_cycling"))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    store.save_activity_file(11, make_fit_zip([lap(), lap()], sport="cycling"))
    result = parse_all(conn, store)
    assert (result.activities, result.workouts) == (1, 0)
    assert all_planned_tables(conn) == ([], [], [])
    assert conn.execute("SELECT workout_compliance FROM activities").fetchone()[0] is None


def test_a_run_done_against_a_plan_keeps_all_its_laps_and_the_plan(conn, store):
    plan = [step(0, seconds=60), step(1, seconds=240, hr=(150, 160)), repeat(2, back_to=1, times=2)]
    laps = [lap(wkt_step_index=0), lap(wkt_step_index=1), lap(wkt_step_index=1)]
    store.save_activity_summary(11, make_full_summary(11))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    store.save_activity_file(
        11, make_fit_zip(laps, workout={"sport": "running", "wkt_name": "Hills"}, steps=plan)
    )
    result = parse_all(conn, store)
    assert (result.runs, result.runs_with_laps, result.workouts) == (1, 1, 1)
    assert [row[0] for row in conn.execute("SELECT planned_step FROM laps ORDER BY lap_index")] == [
        0,
        1,
        1,
    ]
    marker = conn.execute("SELECT * FROM workout_steps WHERE step_index = 2").fetchone()
    assert (marker["duration_type"], marker["repeat_from"], marker["repeat_times"]) == (
        "repeat",
        1,
        2,
    )


def test_a_run_with_the_watchs_placeholder_has_no_workout(conn, store):
    store.save_activity_summary(11, make_full_summary(11))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    store.save_activity_file(
        11,
        make_fit_zip([lap(wkt_step_index=0)], workout={"sport": "running"}, steps=[step(0)]),
    )
    result = parse_all(conn, store)
    assert (result.runs_with_laps, result.workouts) == (1, 0)
    assert table(conn, "workouts", "activity_id") == []
    assert conn.execute("SELECT planned_step FROM laps").fetchone()[0] is None


def test_a_strength_workout_is_not_kept(conn, store):
    save_ride(store, 11, type_key="strength_training", sport="training")
    result = parse_all(conn, store)
    assert (result.activities, result.workouts) == (1, 0)
    assert all_planned_tables(conn) == ([], [], [])


# ---------------------------------------------------------------- repeating and changing


def test_parsing_again_leaves_every_row_as_it_was(conn, store):
    save_ride(store, 11, records=readings([105] * 300))
    save_ride(store, 22, records=readings([105] * 300))
    parse_all(conn, store)
    before = all_planned_tables(conn)
    parse_all(conn, store)
    assert all_planned_tables(conn) == before
    assert len(before[0]) == 2 and len(before[1]) == 6 and len(before[2]) == 8


def test_a_changed_plan_updates_its_steps_in_place_and_drops_the_ones_it_lost(conn, store):
    save_ride(store, 11)
    parse_all(conn, store)
    shorter = [step(0, seconds=300, hr=(100, 110)), step(1, seconds=200, hr=(112, 118))]
    save_ride(store, 11, steps=shorter, name="Shorter")
    parse_all(conn, store)
    assert conn.execute("SELECT name FROM workouts").fetchone()[0] == "Shorter"
    rows = conn.execute("SELECT step_index, duration_s FROM workout_steps ORDER BY 1").fetchall()
    assert [tuple(row) for row in rows] == [(0, 300.0), (1, 200.0)]


def test_a_workout_that_is_gone_from_the_file_is_removed(conn, store):
    save_ride(store, 11)
    parse_all(conn, store)
    store.save_activity_file(11, make_fit_zip([lap(), lap()], sport="cycling"))  # no plan now
    parse_all(conn, store)
    assert all_planned_tables(conn) == ([], [], [])


def test_a_run_whose_plan_is_gone_keeps_its_laps_but_loses_the_links(conn, store):
    plan = [step(0, seconds=60, hr=(100, 120))]
    store.save_activity_summary(11, make_full_summary(11))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    store.save_activity_file(
        11,
        make_fit_zip(
            [lap(wkt_step_index=0)],
            workout={"sport": "running"},
            steps=plan,
            records=readings([110] * 60),
        ),  # fmt: skip
    )
    parse_all(conn, store)
    assert conn.execute("SELECT in_range_s FROM laps").fetchone()[0] is not None
    store.save_activity_file(11, make_fit_zip([lap()]))
    parse_all(conn, store)
    row = conn.execute("SELECT planned_step, in_range_s FROM laps").fetchone()
    assert (row["planned_step"], row["in_range_s"]) == (None, None)
    assert table(conn, "workouts", "activity_id") == []


def test_parsing_never_touches_the_runners_notes(conn, store):
    save_ride(store, 11)
    parse_all(conn, store)
    type_id = conn.execute("SELECT id FROM enrichment_types WHERE key = 'notes'").fetchone()[0]
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (11, ?, 'felt fine')",
        (type_id,),
    )
    conn.commit()
    store.save_activity_file(11, make_fit_zip([lap()], sport="cycling"))
    parse_all(conn, store)
    assert conn.execute("SELECT value_text FROM enrichments").fetchone()[0] == "felt fine"


# ---------------------------------------------------------------- files that can't be read


@pytest.mark.parametrize(
    "bad_zip",
    [zip_of({"activity.fit": b"garbage, not a FIT file"}), b"not even a zip"],
)
def test_an_unreadable_file_of_a_ride_is_logged_but_is_not_a_failure(conn, store, bad_zip, caplog):
    save_ride(store, 11)
    store.save_activity_file(11, bad_zip)
    result = parse_all(conn, store)
    assert result.failures == [] and result.activities == 1
    assert "could not read the FIT file" in caplog.text
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1


def test_an_unreadable_file_leaves_the_plan_already_saved_alone(conn, store):
    save_ride(store, 11)
    parse_all(conn, store)
    before = all_planned_tables(conn)
    store.save_activity_file(11, b"not even a zip")
    parse_all(conn, store)
    assert all_planned_tables(conn) == before


def test_an_unreadable_file_of_a_run_is_still_a_failure(conn, store):
    store.save_activity_summary(11, make_full_summary(11))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    store.save_activity_file(11, b"not even a zip")
    result = parse_all(conn, store)
    assert len(result.failures) == 1 and "laps" in result.failures[0]


def test_an_activity_with_no_file_is_not_counted_as_a_run_without_one(conn, store):
    store.save_activity_summary(11, make_full_summary(11, type_key="walking"))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    result = parse_all(conn, store)
    assert (result.activities, result.runs_without_file) == (1, 0)


def test_only_the_activities_asked_for_are_read(conn, store):
    save_ride(store, 11)
    save_ride(store, 22)
    result = parse_all(conn, store, activity_ids={22})
    assert result.workouts == 1
    assert [row[0] for row in conn.execute("SELECT activity_id FROM workouts")] == [22]


# ---------------------------------------------------------------- Garmin's score


@pytest.mark.parametrize(
    ("given", "kept"),
    [(74, 74), (74.4, 74), (0, 0), (100, 100), (101, None), (-1, None), ("74", None), (None, None)],
)
def test_the_compliance_score_is_a_whole_number_from_0_to_100(given, kept):
    detail = {"summaryDTO": {"directWorkoutComplianceScore": given}}
    assert activity_row(make_full_summary(11), detail)["workout_compliance"] == kept


def test_the_compliance_score_can_come_from_the_list_entry_too():
    summary = make_full_summary(11, directWorkoutComplianceScore=88)
    assert activity_row(summary)["workout_compliance"] == 88
