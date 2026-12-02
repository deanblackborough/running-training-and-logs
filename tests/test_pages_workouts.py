"""The planned workout on a run's page (plan M10). Every value is made up."""

import html
import re

import pytest
from fastapi.testclient import TestClient

from runlog import runs
from runlog.web.app import create_app
from seed import add_run, add_workout, plan_lap, plan_step, save, set_profile

RAMP = [
    plan_step(0, seconds=300, hr=(100, 110), intensity="warmup"),
    plan_step(1, seconds=180, hr=(110, 115)),
    plan_step(2, seconds=300, hr=(100, 105), intensity="cooldown"),
]


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def text_of(client, activity_id):
    """The page as text, with tags and spacing removed, so what a person reads can be checked."""
    page = client.get(f"/activities/{activity_id}").text
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def add_ride(conn, activity_id=1, **workout):
    add_run(conn, activity_id, "2026-11-10", type_key="indoor_cycling", is_run=0, distance=0.0)
    laps = [
        plan_lap(0, 300, avg_hr=97, inside=180, below=120, above=0),
        plan_lap(1, 180, avg_hr=111, inside=137, below=43, above=0),
    ]
    add_workout(conn, activity_id, RAMP, laps, compliance=74, **workout)


def test_a_ride_done_against_a_plan_shows_the_plan_beside_what_was_done(client, conn):
    add_ride(conn)
    page = client.get("/activities/1").text
    assert '<table class="plan">' in page
    text = text_of(client, 1)
    assert "Planned workout" in text and "Easy 20 mins" in text and "Cycling" in text
    assert "1 Warm up 5:00 at 100-110 bpm 5:00 97 60% · 40% below" in text
    assert "2 3:00 at 110-115 bpm 3:00 111 76% · 24% below" in text


def test_the_steps_the_workout_stopped_before_are_shown_as_not_done(client, conn):
    add_ride(conn)
    page = client.get("/activities/1").text
    assert "3 Cool down 5:00 at 100-105 bpm Not done" in text_of(client, 1)
    assert 'class="partial" title="The workout stopped before this step"' in page


def test_garmins_score_is_shown_as_garmins_and_unexplained(client, conn):
    add_ride(conn)
    text = text_of(client, 1)
    assert "Garmin's compliance score 74" in text
    assert "how it is worked out isn't published" in text


def test_a_workout_with_no_name_says_only_its_sport(client, conn):
    add_run(conn, 6, "2026-11-15", type_key="indoor_cycling", is_run=0)
    add_workout(conn, 6, RAMP, [plan_lap(0)], name=None, compliance=61)
    page = client.get("/activities/6").text
    assert '<p class="plan-title"><span class="muted">Cycling · Garmin' in page
    assert "<strong>" not in page.split('class="plan-title"')[1].split("</p>")[0]


def test_no_score_is_shown_when_garmin_gave_none(client, conn):
    add_run(conn, 1, "2026-11-10", type_key="indoor_cycling", is_run=0)
    add_workout(conn, 1, RAMP, [plan_lap(0)], compliance=None)
    assert "compliance" not in text_of(client, 1)


def test_the_page_says_a_skipped_workout_cannot_be_seen(client, conn):
    add_ride(conn)
    assert "A workout that was scheduled but never started can't be seen here" in text_of(client, 1)


def test_a_run_shows_both_the_plan_and_its_laps(client, conn):
    add_run(conn, 2, "2026-11-11")
    laps = [plan_lap(1, 240, avg_hr=170, distance=1000.0, inside=200, below=0, above=40)]
    add_workout(conn, 2, [plan_step(1, metres=1000, speed=(3.0, 3.4))], laps, sport="running")
    page = client.get("/activities/2").text
    assert '<table class="plan">' in page and '<table class="laps">' in page
    expected = "1 1.00 km at 4:54-5:33/km 4:00 · 1.00 km · 4:00 /km 170 83% · 17% above"
    assert expected in text_of(client, 2)


def test_an_activity_without_a_plan_has_no_planned_workout_section(client, conn):
    add_run(conn, 3, "2026-11-12")
    assert "Planned workout" not in client.get("/activities/3").text


def test_a_plan_the_file_did_not_link_shows_the_plan_alone_and_says_why(client, conn):
    add_run(conn, 4, "2026-11-13", type_key="indoor_cycling", is_run=0)
    add_workout(conn, 4, RAMP, [plan_lap(None, 300)])
    text = text_of(client, 4)
    assert "doesn't say which lap belonged to which step, so only the plan is shown" in text
    assert "Not done" not in text
    assert "1 Warm up 5:00 at 100-110 bpm – –" in text


def test_workout_names_from_garmin_are_escaped(client, conn):
    add_run(conn, 5, "2026-11-14", type_key="indoor_cycling", is_run=0)
    add_workout(conn, 5, RAMP, [plan_lap(0)], name="<script>alert(1)</script>")
    page = client.get("/activities/5").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page


def test_the_plan_table_has_alternate_row_shading(client):
    css = client.get("/static/app.css").text
    assert "table.plan tbody tr:nth-child(even) { background: var(--row-alt); }" in css


def test_a_long_step_run_as_laps_gets_a_table_of_totals(client, conn):
    add_run(conn, 7, "2026-11-16")
    long_step = [plan_step(0, seconds=3720, speed=(2.4, 3.0), intensity="interval")]
    laps = [
        plan_lap(0, 330, avg_hr=140, distance=1000.0, inside=200, below=10, above=100),
        plan_lap(0, 340, avg_hr=150, distance=1000.0, inside=100, below=0, above=240),
    ]
    add_workout(conn, 7, long_step, laps, sport="running")
    page = client.get("/activities/7").text
    assert page.count('<table class="plan">') == 2  # the totals, then the laps
    text = text_of(client, 7)
    assert "Steps done in more than one lap · all their laps together" in text
    assert (
        "Step Planned Laps Done Avg HR In range 1 Interval 1:02:00 at 5:33-6:57/km 2 11:10 · 2.00 km · 5:35 /km 145 "
        in text
    )
    assert "A step's total adds its laps' time and readings" in text
    # The summary comes first, then the lap by lap table that it sums up.
    assert text.index("Steps done in more than one lap") < text.index("Lap by lap")
    assert text.index("Lap by lap") < text.index("5:30 · 1.00 km · 5:30 /km 140")


def test_a_ride_with_one_lap_a_step_has_no_table_of_totals(client, conn):
    add_ride(conn)
    page = client.get("/activities/1").text
    assert page.count('<table class="plan">') == 1
    assert "more than one lap" not in text_of(client, 1)
    assert "Lap by lap" not in text_of(client, 1)  # it is only a label when there is a summary
    assert "A step's total adds" not in text_of(client, 1)


# ---------------------------------------------------------------- the badge in the listing

BADGE = 'class="badge workout"'


def test_a_run_done_against_a_workout_has_a_workout_badge_in_the_list(client, conn):
    add_run(conn, 10, "2026-11-12")
    add_run(conn, 11, "2026-11-13")
    save(conn, 10, "title", text="With a plan")
    save(conn, 11, "title", text="Without one")
    add_workout(conn, 10, RAMP, [plan_lap(0)], name="Hills", sport="running")
    page = client.get("/runs").text
    assert page.count(BADGE) == 1
    items = page.split('<li class="run')[1:]  # one piece for each activity in the list
    with_plan = next(item for item in items if "With a plan" in item)
    without_plan = next(item for item in items if "Without one" in item)
    assert BADGE in with_plan and BADGE not in without_plan
    assert 'title="Done against a planned workout: Hills">Workout</span>' in page


def test_a_workout_with_no_name_still_gets_the_badge_but_no_colon(client, conn):
    add_run(conn, 10, "2026-11-12")
    add_workout(conn, 10, RAMP, [plan_lap(0)], name=None, sport="running")
    assert 'title="Done against a planned workout">Workout</span>' in client.get("/runs").text


def test_the_workout_name_in_the_badge_is_escaped(client, conn):
    add_run(conn, 10, "2026-11-12")
    add_workout(conn, 10, RAMP, [plan_lap(0)], name='"><script>alert(1)</script>', sport="running")
    page = client.get("/runs").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_a_ride_has_the_badge_when_the_list_shows_all_activities(client, conn):
    add_ride(conn)
    assert BADGE not in client.get("/runs").text  # the list shows runs unless asked for all
    page = client.get("/runs?show=all").text
    assert page.count(BADGE) == 1 and "Done against a planned workout: Easy 20 mins" in page


def test_the_badge_is_in_the_list_behind_a_week_too(client, conn):
    add_run(conn, 10, "2026-11-12")
    add_workout(conn, 10, RAMP, [plan_lap(0)], sport="running")
    page = client.get("/runs?from=2026-11-09&to=2026-11-15").text
    assert page.count(BADGE) == 1


def test_a_run_can_show_the_workout_and_the_needs_notes_badges_together(client, conn):
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 10, "2026-11-12")
    add_workout(conn, 10, RAMP, [plan_lap(0)], sport="running")
    page = client.get("/runs").text
    assert BADGE in page and "Needs notes" in page
    assert page.index(BADGE) < page.index("Needs notes")  # the fact first, then the request


def test_the_workout_badge_is_a_plain_fact_and_the_needs_notes_badge_is_the_dashed_request(client):
    css = client.get("/static/app.css").text
    assert re.search(r"\.badge\.workout \{[^}]*border-style: solid", css)  # a fact: solid
    assert re.search(r"\.badge \{[^}]*border: 1px dashed", css)  # a request: dashed, like the ring
    assert "--info-bg" not in css and "--info-text" not in css  # no colour of its own


def test_a_full_page_of_activities_asks_for_the_workouts_once(conn):
    for number in range(1, 41):
        add_run(conn, number, "2026-11-01")
    add_workout(conn, 5, RAMP, [plan_lap(0)], sport="running")
    statements = []
    conn.set_trace_callback(statements.append)
    page = runs.list_page(conn, page=1, runs_only=True, start=None)
    conn.set_trace_callback(None)
    assert len(page.rows) == 40 and sum(row.has_workout for row in page.rows) == 1
    assert len([sql for sql in statements if "FROM workouts" in sql]) == 1  # not one per row
