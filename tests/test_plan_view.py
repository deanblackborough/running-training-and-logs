"""What the plan pages show: a week beside the runs done, the weeks with a plan, and the plan on a
run's page. Nothing here links a run: the runner does, and these tests check the app only suggests.

Every value is made up. The week is Monday 4 to Sunday 10 January 2027.
"""

from datetime import date

import pytest

from runlog import diary, plan, plan_view
from seed import add_run

MONDAY = date(2027, 1, 4)
TODAY = date(2027, 1, 7)  # a Thursday in that week


def add(conn, day, kind="easy", title="Made-up session", km="8", **more):
    values = {"date": day, "type": kind, "title": title, "distance_km": km, **more}
    return plan.create_session(conn, values)


def week(conn, monday=MONDAY, today=TODAY):
    return plan_view.week_view(conn, monday, today)


def day_of(view, number):
    return view.days[number - 1]  # 1 is Monday


@pytest.fixture
def planned(conn):
    """A week: easy on Tue, a test on Thu, a long run on Sat, a bike ride on Sun, rest on Fri."""
    ids = {
        "tue": add(conn, "2027-01-05", "easy", "Made-up easy", "8", intensity="Z1-Z2"),
        "thu": add(conn, "2027-01-07", "test", "Made-up test", "8", duration_min="30"),
        "fri": add(conn, "2027-01-08", "rest", "Made-up rest", ""),
        "sat": add(conn, "2027-01-09", "long", "Made-up long", "18", fuel_g_per_h="40"),
        "sun": add(conn, "2027-01-10", "bike", "Made-up ride", "", duration_min="60"),
    }
    plan.set_week_label(conn, MONDAY, "test")
    return ids


# ---------------------------------------------------------------- a week


def test_a_week_has_seven_days_from_monday_with_the_sessions_on_their_days(conn, planned):
    view = week(conn)
    assert [(day.weekday, day.date_text) for day in view.days] == [
        ("Mon", "4 Jan"),
        ("Tue", "5 Jan"),
        ("Wed", "6 Jan"),
        ("Thu", "7 Jan"),
        ("Fri", "8 Jan"),
        ("Sat", "9 Jan"),
        ("Sun", "10 Jan"),
    ]
    assert [len(day.sessions) for day in view.days] == [0, 1, 0, 1, 1, 1, 1]
    assert (view.title, view.label, view.has_plan) == ("4 – 10 Jan 2027", "test", True)
    assert [day.is_today for day in view.days] == [False, False, False, True, False, False, False]
    assert view.is_this_week


def test_any_day_of_the_week_gives_the_same_week(conn, planned):
    assert week(conn, date(2027, 1, 10)).monday == MONDAY


def test_a_session_shows_its_figures_and_details_in_the_runners_words(conn, planned):
    easy = day_of(week(conn), 2).sessions[0]
    assert (easy.type, easy.type_label, easy.title, easy.figures) == (
        "easy",
        "Easy",
        "Made-up easy",
        "8 km",
    )
    assert easy.details == "Z1-Z2" and easy.edit_url == f"/plan/sessions/{planned['tue']}"
    assert easy.link_url == easy.edit_url + "#link"
    test = day_of(week(conn), 4).sessions[0]
    assert test.figures == "8 km · 30 min"
    long = day_of(week(conn), 6).sessions[0]
    assert long.details == "fuel 40 g/h"
    ride = day_of(week(conn), 7).sessions[0]
    assert ride.figures == "60 min"


def test_the_planned_distance_counts_running_sessions_only(conn, planned):
    figures = week(conn).figures
    assert figures.planned == "34"  # 8 + 8 + 18: the ride and the rest day are not in it
    assert figures.total == 4 and figures.done == 0  # rest is not a session to do


def test_a_run_linked_by_hand_shows_under_its_session_and_counts_toward_it(conn, planned):
    add_run(conn, 1, "2027-01-05", distance=8200.0)
    plan.link_activity(conn, 1, planned["tue"])
    view = week(conn)
    session = day_of(view, 2).sessions[0]
    assert session.state == "done" and len(session.runs) == 1
    line = session.runs[0]
    assert (line.id, line.headline, line.tag) == (1, "8.2 km", "")
    assert line.link == "/activities/1?plan=2027-01-04"
    assert line.radius == round(diary.dot_radius(8.2), 1)
    assert (view.figures.done, view.figures.linked_km) == (1, pytest.approx(8.2))
    assert "8.2 km of the 34 km planned is in linked runs" in view.figures.note


def test_a_run_done_on_another_day_than_its_session_says_so(conn, planned):
    add_run(conn, 1, "2027-01-06", distance=8000.0)  # the Wednesday
    plan.link_activity(conn, 1, planned["tue"])
    line = day_of(week(conn), 2).sessions[0].runs[0]
    assert line.tag == "ran Wed 6 Jan"
    assert day_of(week(conn), 3).others == []  # shown once, under its session


def test_nothing_is_linked_by_itself_a_run_on_a_planned_day_is_just_not_linked(conn, planned):
    add_run(conn, 1, "2027-01-05")
    view = week(conn)
    assert plan.session_of(conn, 1) is None
    assert day_of(view, 2).sessions[0].state == "none"  # the day has passed, no run linked
    assert [(line.id, line.tag) for line in day_of(view, 2).others] == [(1, "not linked")]
    assert view.figures.done == 0


def test_a_run_on_a_day_with_no_session_is_in_the_week_but_not_in_the_plan(conn, planned):
    add_run(conn, 1, "2027-01-06", distance=5000.0)
    view = week(conn)
    assert [(line.id, line.tag) for line in day_of(view, 3).others] == [(1, "not in the plan")]
    assert "5 km was in runs that aren't linked to this week's plan" in view.figures.note
    assert view.figures.run == "5"


def test_a_run_linked_to_a_session_in_another_week_says_where(conn, planned):
    other = add(conn, "2027-01-12", "easy", "Made-up next week")
    add_run(conn, 1, "2027-01-06")
    plan.link_activity(conn, 1, other)
    line = day_of(week(conn), 3).others[0]
    assert line.tag == "linked to Tue 12 Jan"


def test_the_state_of_a_session_follows_the_date_and_the_runs(conn, planned):
    states = [session.state for day in week(conn).days for session in day.sessions]
    assert states == ["none", "today", "rest", "later", "later"]  # Tue passed, Thu is today
    assert week(conn, today=date(2027, 1, 4)).days[1].sessions[0].state == "later"


def test_a_week_still_going_says_run_so_far_and_a_finished_one_says_run(conn, planned):
    assert week(conn).figures.run_word == "Run so far"
    assert week(conn, today=date(2027, 1, 11)).figures.run_word == "Run"


def test_a_running_session_with_no_distance_is_said_to_be_left_out_of_the_total(conn):
    add(conn, "2027-01-05", "easy", "Made-up by time", "", duration_min="45")
    assert "1 running session has no distance" in week(conn).figures.note


def test_a_week_with_no_plan_lists_its_runs_and_points_at_the_nearest_week_that_has_one(conn):
    add(conn, "2027-01-12", "easy", "Made-up later")
    plan.set_week_label(conn, date(2027, 1, 11), "build")
    add_run(conn, 1, "2027-01-06")
    view = week(conn)
    assert (view.has_plan, view.figures) == (False, None)
    assert [line.id for line in view.other_runs] == [1]
    assert view.nearest.url == "/plan?week=2027-01-11" and view.nearest.text == "11 – 17 Jan, build"


def test_the_nearest_week_with_a_plan_falls_back_to_the_last_one_before(conn):
    add(conn, "2026-12-29", "easy", "Made-up earlier")
    assert week(conn).nearest.url == "/plan?week=2026-12-28"
    empty = plan_view.week_view(conn, date(2030, 1, 7), TODAY)
    assert empty.nearest.url == "/plan?week=2026-12-28"


def test_a_database_with_no_plan_at_all_has_no_nearest_week(conn):
    view = week(conn)
    assert view.nearest is None and view.rail == []


def test_the_arrows_name_the_weeks_either_side_and_their_labels(conn):
    plan.set_week_label(conn, date(2026, 12, 28), "build")
    view = week(conn)
    assert (view.older.url, view.older.text) == ("/plan?week=2026-12-28", "28 Dec – 3 Jan, build")
    assert (view.newer.url, view.newer.text) == ("/plan?week=2027-01-11", "11 – 17 Jan")


# ---------------------------------------------------------------- the weeks with a plan


def test_the_rail_lists_only_weeks_with_a_plan_newest_first(conn, planned):
    add(conn, "2027-01-12", "easy", "Made-up second week", "9")
    add(conn, "2026-12-22", "easy", "Made-up earlier", "7")
    add_run(conn, 1, "2027-01-05")
    plan.link_activity(conn, 1, planned["tue"])
    rail = week(conn).rail
    assert [item.name for item in rail] == ["11 – 17 Jan", "4 – 10 Jan", "21 – 27 Dec"]
    current = rail[1]
    assert current.viewing and not rail[0].viewing
    assert (current.done, current.total) == (1, 4)
    assert current.note == "test · 34 km · this week"
    assert current.url == "/plan?week=2027-01-04"


def test_the_rail_stays_near_the_week_in_view(conn):
    add(conn, "2027-01-05")
    add(conn, "2027-04-06")  # fifteen weeks later: out of reach of the list
    assert [item.monday for item in week(conn).rail] == [MONDAY]
    assert plan_view.WEEKS_EITHER_SIDE == 8


# ---------------------------------------------------------------- one session's page


def test_a_session_page_lists_unlinked_runs_within_three_days_for_a_running_session(conn, planned):
    add_run(
        conn, 1, "2027-01-06"
    )  # within three days of the Saturday? no: three days before is Wed
    add_run(conn, 2, "2027-01-09")
    add_run(conn, 3, "2027-01-12")  # three days after
    add_run(conn, 4, "2027-01-13")  # four days after: too far
    add_run(conn, 5, "2027-01-09", is_run=0, type_key="cycling")  # a ride is not a run
    add_run(conn, 6, "2027-01-10")
    plan.link_activity(conn, 6, planned["tue"])  # already linked elsewhere
    page = plan_view.session_page(conn, plan.get_session(conn, planned["sat"]))
    assert [activity_id for activity_id, _ in page.candidates] == [1, 2, 3]
    assert page.can_link and page.runs == []
    assert page.day_text == "Saturday 9 January 2027" and page.week_url == "/plan?week=2027-01-04"


def test_a_bike_session_is_offered_rides_and_a_rest_day_is_offered_nothing(conn, planned):
    add_run(conn, 1, "2027-01-10")
    add_run(conn, 2, "2027-01-10", is_run=0, type_key="cycling")
    bike = plan_view.session_page(conn, plan.get_session(conn, planned["sun"]))
    assert [activity_id for activity_id, _ in bike.candidates] == [2]
    rest = plan_view.session_page(conn, plan.get_session(conn, planned["fri"]))
    assert rest.candidates == [] and not rest.can_link


def test_a_session_page_lists_the_runs_already_linked_to_it(conn, planned):
    add_run(conn, 1, "2027-01-09", hour=7)
    add_run(conn, 2, "2027-01-09", hour=9)
    plan.link_activity(conn, 1, planned["sat"])
    plan.link_activity(conn, 2, planned["sat"])
    page = plan_view.session_page(conn, plan.get_session(conn, planned["sat"]))
    assert [line.id for line in page.runs] == [1, 2] and page.candidates == []


def test_the_edit_form_starts_from_the_saved_session(conn, planned):
    values = plan_view.form_values(plan.get_session(conn, planned["sat"]))
    assert values == {
        "date": "2027-01-09",
        "type": "long",
        "title": "Made-up long",
        "distance_km": "18",
        "duration_min": "",
        "intensity": "",
        "target_hr_max": "",
        "fuel_g_per_h": "40",
        "notes": "",
    }
    assert plan.clean_fields(values).distance_km == 18  # and it posts back unchanged


# ---------------------------------------------------------------- the plan on a run's page


def activity_row(conn, activity_id):
    return conn.execute(
        "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()


def test_a_run_with_no_session_near_it_shows_nothing_so_it_looks_as_it_always_did(conn):
    add_run(conn, 1, "2027-01-05")
    assert plan_view.run_plan(conn, activity_row(conn, 1)) is None
    add(conn, "2027-01-12")  # a week later: not the run's day
    assert plan_view.run_plan(conn, activity_row(conn, 1)) is None


def test_a_run_on_the_day_of_a_session_is_offered_it_but_never_linked_to_it(conn, planned):
    add_run(conn, 1, "2027-01-05")
    shown = plan_view.run_plan(conn, activity_row(conn, 1))
    assert shown.linked is None and shown.selected is None
    assert (shown.suggestion.id, shown.suggestion.title) == (planned["tue"], "Made-up easy")
    assert shown.suggestion.figures == "8 km"
    assert plan.session_of(conn, 1) is None


def test_a_session_that_already_has_a_run_is_not_suggested_to_another(conn, planned):
    add_run(conn, 1, "2027-01-05", hour=7)
    add_run(conn, 2, "2027-01-05", hour=9)
    plan.link_activity(conn, 1, planned["tue"])
    shown = plan_view.run_plan(conn, activity_row(conn, 2))
    assert shown is not None and shown.suggestion is None  # the choices are still there
    labels = dict(shown.choices)
    assert labels[planned["tue"]].endswith("(has a run)")


def test_a_linked_run_shows_the_session_card_with_the_facts_that_were_planned(conn, planned):
    add_run(conn, 1, "2027-01-09")
    plan.link_activity(conn, 1, planned["sat"])
    shown = plan_view.run_plan(conn, activity_row(conn, 1))
    assert shown.suggestion is None and shown.selected == planned["sat"]
    card = shown.linked
    assert (card.title, card.type, card.type_label, card.day_text) == (
        "Made-up long",
        "long",
        "Long",
        "Sat 9 Jan",
    )
    assert card.facts == [("Distance", "18 km"), ("Fuel", "40 g/h")]
    assert card.edit_url == f"/plan/sessions/{planned['sat']}"


def test_a_run_is_only_offered_running_sessions_and_a_ride_only_bike_sessions(conn, planned):
    add_run(conn, 1, "2027-01-09")
    add_run(conn, 2, "2027-01-10", is_run=0, type_key="cycling")
    run_choices = dict(plan_view.run_plan(conn, activity_row(conn, 1)).choices)
    assert planned["sun"] not in run_choices and planned["fri"] not in run_choices
    assert planned["sat"] in run_choices
    ride = plan_view.run_plan(conn, activity_row(conn, 2))
    assert [session_id for session_id, _ in ride.choices] == [planned["sun"]]


def test_the_choices_are_the_sessions_within_three_days_by_date(conn, planned):
    add_run(conn, 1, "2027-01-07")
    shown = plan_view.run_plan(conn, activity_row(conn, 1))
    assert [session_id for session_id, _ in shown.choices] == [
        planned["tue"],  # two days before
        planned["thu"],
        planned["sat"],  # two days after
    ]
    assert shown.choices[1][1] == "Thu 7 Jan · Made-up test, 8 km · 30 min"


def test_a_session_linked_from_outside_the_window_stays_in_the_list_so_it_can_be_kept(conn):
    far = add(conn, "2027-01-20", "easy", "Made-up far away")
    add_run(conn, 1, "2027-01-05")
    plan.link_activity(conn, 1, far)
    shown = plan_view.run_plan(conn, activity_row(conn, 1))
    assert shown.selected == far and [session_id for session_id, _ in shown.choices] == [far]
