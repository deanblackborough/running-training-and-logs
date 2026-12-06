"""The training plan's own rules: what a session may hold, and how runs are linked to sessions.

Every value is made up. The dates are in 2027, a Monday-to-Sunday week from 4 January.
"""

from datetime import date

import pytest

from runlog import enrichment, plan
from seed import add_run, save

MONDAY = date(2027, 1, 4)


def values(**changes):
    """What the form posts for one session, by the names of the pasted table's columns."""
    form = {"date": "2027-01-05", "type": "easy", "title": "Made-up easy run", "distance_km": "8"}
    form.update(changes)
    return form


def add(conn, **changes):
    return plan.create_session(conn, values(**changes))


# ---------------------------------------------------------------- what a session may hold


def test_a_session_keeps_what_it_is_given_and_nothing_it_is_not():
    fields = plan.clean_fields(
        values(
            type="structured",
            title="  Made-up tempo  ",
            distance_km="9.5",
            duration_min="55",
            intensity="Z3 upper",
            target_hr_max="152",
            fuel_g_per_h="40",
            notes="line one\nline two",
        )
    )
    assert fields == plan.Fields(
        day=date(2027, 1, 5),
        type="structured",
        title="Made-up tempo",
        distance_km=9.5,
        duration_min=55,
        intensity="Z3 upper",
        target_hr_max=152,
        fuel_g_per_h=40,
        notes="line one\nline two",
    )
    bare = plan.clean_fields(values(distance_km=""))
    assert (bare.distance_km, bare.duration_min, bare.intensity, bare.notes) == (None,) * 4


def test_the_types_are_the_planned_ones_and_strength_is_not_one_of_them():
    assert plan.TYPES == ("easy", "long", "structured", "test", "race", "bike", "rest")
    assert plan.RUN_TYPES == ("easy", "long", "structured", "test", "race")
    for kind in plan.TYPES:
        assert plan.clean_fields(values(type=kind, distance_km="")).type == kind
    for refused in ("strength", "", "run"):
        with pytest.raises(plan.PlanError, match="type must be one of"):
            plan.clean_fields(values(type=refused))
    assert plan.clean_fields(values(type=" Easy ")).type == "easy"  # a chat may capitalise


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"date": "05/01/2027"}, "written like"),
        ({"date": "2027-02-30"}, "written like"),
        ({"date": "1999-12-31"}, "between"),
        ({"date": "2101-01-01"}, "between"),
        ({"title": "   "}, "title"),
        ({"title": "x" * 101}, "title"),
        ({"distance_km": "eight"}, "distance"),
        ({"distance_km": "8.123"}, "distance"),
        ({"distance_km": "0"}, "distance"),
        ({"distance_km": "1001"}, "distance"),
        ({"distance_km": "-3"}, "distance"),
        ({"duration_min": "0"}, "time"),
        ({"duration_min": "1441"}, "time"),
        ({"duration_min": "1.5"}, "time"),
        ({"target_hr_max": "59"}, "heart rate"),
        ({"target_hr_max": "231"}, "heart rate"),
        ({"fuel_g_per_h": "201"}, "fuel"),
        ({"fuel_g_per_h": "-1"}, "fuel"),
        ({"intensity": "x" * 61}, "intensity"),
        ({"notes": "x" * 1001}, "notes"),
    ],
)
def test_something_out_of_range_is_refused_with_words(changes, message):
    with pytest.raises(plan.PlanError) as refused:
        plan.clean_fields(values(**changes))
    assert message in str(refused.value).lower()


@pytest.mark.parametrize("number", ["٣", "９", "3e2", "0x10", "1_0", "3x"])
def test_numbers_that_only_look_like_numbers_are_refused(number):
    with pytest.raises(plan.PlanError):
        plan.clean_fields(values(duration_min=number))


def test_a_rest_day_has_neither_a_distance_nor_a_time():
    with pytest.raises(plan.PlanError, match="rest day has no distance or time"):
        plan.clean_fields(values(type="rest", distance_km="5"))
    with pytest.raises(plan.PlanError, match="rest day has no distance or time"):
        plan.clean_fields(values(type="rest", distance_km="", duration_min="30"))
    assert plan.clean_fields(values(type="rest", distance_km="", title="Rest")).type == "rest"


def test_a_week_label_is_short_and_may_be_empty():
    assert plan.clean_label("  step-back ") == "step-back"
    assert plan.clean_label("   ") is None
    with pytest.raises(plan.PlanError):
        plan.clean_label("x" * 41)


# ---------------------------------------------------------------- adding, changing and removing


def test_sessions_on_one_day_keep_the_order_they_were_added_in(conn):
    first = add(conn, title="Made-up morning")
    second = add(conn, title="Made-up evening")
    found = plan.sessions_between(conn, MONDAY, date(2027, 1, 10))
    assert [(one.id, one.position, one.title) for one in found] == [
        (first, 1, "Made-up morning"),
        (second, 2, "Made-up evening"),
    ]


def test_sessions_come_back_by_day_and_only_the_days_asked_for(conn):
    add(conn, date="2027-01-09")
    add(conn, date="2027-01-05")
    add(conn, date="2027-01-11")  # the next Monday: not in this week
    found = plan.sessions_between(conn, MONDAY, date(2027, 1, 10))
    assert [one.day for one in found] == [date(2027, 1, 5), date(2027, 1, 9)]
    assert plan.has_any_session(conn)


def test_a_day_holds_at_most_nine_sessions(conn):
    for number in range(plan.MAX_PER_DAY):
        add(conn, title=f"Made-up {number}")
    with pytest.raises(plan.PlanError, match="up to 9 sessions"):
        add(conn)
    assert len(plan.sessions_between(conn, date(2027, 1, 5), date(2027, 1, 5))) == 9


def test_changing_a_session_changes_it_and_a_new_day_takes_the_first_free_place(conn):
    add(conn, date="2027-01-06", title="Made-up Wednesday")
    moving = add(conn, title="Made-up mover")
    plan.update_session(conn, moving, values(date="2027-01-06", title="Made-up moved", type="long"))
    saved = plan.get_session(conn, moving)
    assert (saved.day, saved.position, saved.title, saved.type) == (
        date(2027, 1, 6),
        2,
        "Made-up moved",
        "long",
    )


def test_a_refused_change_changes_nothing(conn):
    session_id = add(conn)
    before = plan.get_session(conn, session_id)
    with pytest.raises(plan.PlanError):
        plan.update_session(conn, session_id, values(distance_km="far"))
    assert plan.get_session(conn, session_id) == before
    with pytest.raises(plan.PlanError, match="no longer exists"):
        plan.update_session(conn, session_id + 99, values())


def test_a_session_cannot_become_a_type_its_linked_runs_cannot_be_done_against(conn):
    add_run(conn, 1, "2027-01-05")
    session_id = add(conn)
    plan.link_activity(conn, 1, session_id)
    with pytest.raises(plan.PlanError, match="Unlink them first"):
        plan.update_session(conn, session_id, values(type="bike"))
    with pytest.raises(plan.PlanError, match="Unlink them first"):
        plan.update_session(conn, session_id, values(type="rest", distance_km=""))
    plan.update_session(conn, session_id, values(type="race"))  # still a running session
    assert plan.get_session(conn, session_id).type == "race"


def test_deleting_a_session_keeps_the_runs_and_what_was_written_about_them(conn):
    add_run(conn, 1, "2027-01-05")
    save(conn, 1, "notes", text="a made-up note")
    session_id = add(conn)
    plan.link_activity(conn, 1, session_id)
    assert plan.delete_session(conn, session_id) == 1
    assert plan.get_session(conn, session_id) is None
    assert plan.session_of(conn, 1) is None
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1
    assert enrichment.load_saved(conn, 1)
    with pytest.raises(plan.PlanError, match="no longer exists"):
        plan.delete_session(conn, session_id)


# ---------------------------------------------------------------- naming a week


def test_a_week_can_be_named_renamed_and_have_its_name_taken_away(conn):
    plan.set_week_label(conn, MONDAY, "test")
    assert plan.week_labels(conn, MONDAY, MONDAY) == {MONDAY: "test"}
    plan.set_week_label(conn, MONDAY, "step-back")
    assert plan.week_labels(conn, MONDAY, MONDAY) == {MONDAY: "step-back"}
    plan.set_week_label(conn, MONDAY, "  ")
    assert plan.week_labels(conn, MONDAY, MONDAY) == {}


def test_only_a_monday_can_start_a_named_week(conn):
    with pytest.raises(plan.PlanError, match="Monday"):
        plan.set_week_label(conn, date(2027, 1, 5), "test")
    with pytest.raises(plan.PlanError):
        plan.set_week_label(conn, MONDAY, "x" * 41)


# ---------------------------------------------------------------- linking runs to sessions


def test_a_run_is_linked_to_a_running_session_and_unlinked_again(conn):
    add_run(conn, 1, "2027-01-05")
    session_id = add(conn)
    assert plan.session_of(conn, 1) is None
    plan.link_activity(conn, 1, session_id)
    assert plan.session_of(conn, 1) == session_id
    assert plan.linked_count(conn, session_id) == 1
    plan.link_activity(conn, 1, None)
    assert plan.session_of(conn, 1) is None
    plan.link_activity(conn, 1, None)  # nothing to take away is not a problem


def test_linking_a_run_again_moves_it_so_it_is_never_in_two_sessions(conn):
    add_run(conn, 1, "2027-01-05")
    first, second = add(conn), add(conn, date="2027-01-07")
    plan.link_activity(conn, 1, first)
    plan.link_activity(conn, 1, second)
    assert plan.session_of(conn, 1) == second
    assert plan.linked_counts(conn, [first, second]) == {second: 1}


def test_one_session_can_have_more_than_one_run(conn):
    add_run(conn, 1, "2027-01-09", hour=7)
    add_run(conn, 2, "2027-01-09", hour=9)
    session_id = add(conn, date="2027-01-09", type="long")
    plan.link_activity(conn, 1, session_id)
    plan.link_activity(conn, 2, session_id)
    assert plan.linked_counts(conn, [session_id]) == {session_id: 2}


@pytest.mark.parametrize(
    ("is_run", "kind", "allowed"),
    [
        (1, "easy", True),
        (1, "long", True),
        (1, "structured", True),
        (1, "test", True),
        (1, "race", True),
        (1, "bike", False),
        (1, "rest", False),
        (0, "bike", True),
        (0, "easy", False),
        (0, "rest", False),
    ],
)
def test_which_activities_go_with_which_sessions(conn, is_run, kind, allowed):
    add_run(conn, 1, "2027-01-05", is_run=is_run, type_key="running" if is_run else "cycling")
    session_id = add(conn, type=kind, distance_km="" if kind == "rest" else "8")
    assert plan.can_link(kind, bool(is_run)) is allowed
    if allowed:
        plan.link_activity(conn, 1, session_id)
        assert plan.session_of(conn, 1) == session_id
    else:
        with pytest.raises(plan.PlanError):
            plan.link_activity(conn, 1, session_id)
        assert plan.session_of(conn, 1) is None


def test_a_rest_day_says_why_it_takes_no_run(conn):
    add_run(conn, 1, "2027-01-05")
    rest = add(conn, type="rest", title="Rest", distance_km="")
    with pytest.raises(plan.PlanError, match="rest day has nothing"):
        plan.link_activity(conn, 1, rest)


def test_linking_to_something_that_is_not_there_is_a_message_not_a_crash(conn):
    add_run(conn, 1, "2027-01-05")
    huge = 10**30
    for activity_id, session_id in ((2, None), (huge, None), (1, 99), (1, huge), (1, -1)):
        with pytest.raises(plan.PlanError):
            plan.link_activity(conn, activity_id, session_id)


def test_choosing_a_session_from_a_form(conn):
    assert plan.choose_session("") is None
    assert plan.choose_session("  7 ") == 7
    for bad in ("seven", "-1", "1.5", "٣", "1; DROP TABLE plan_sessions"):
        with pytest.raises(plan.PlanError, match="Choose a session"):
            plan.choose_session(bad)


def test_the_window_for_suggesting_partners_is_three_days_either_side():
    assert plan.window(date(2027, 1, 9)) == (date(2027, 1, 6), date(2027, 1, 12))
