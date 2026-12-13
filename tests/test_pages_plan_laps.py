"""A run done against a planned session has its pace and laps up the page, with a goal for each lap.

Every value is made up. A run with no session keeps the pace and the laps in "More about this run".
"""

import html
import re

import pytest
from fastapi.testclient import TestClient

from fit_factory import lap, make_fit_zip, readings
from runlog import plan
from runlog.raw_store import RawStore
from runlog.web.app import create_app
from seed import add_laps, add_run, add_workout, plan_lap, plan_step

HTMX = {"HX-Request": "true"}
RATES = [120 + number % 9 for number in range(120)]


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def text_of(markup):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def session(conn, **changes):
    values = {
        "date": "2026-01-06",
        "type": "easy",
        "title": "Made-up easy run",
        "distance_km": "8",
        "duration_min": "",
        "intensity": "Z1-Z2",
        "target_hr_max": "137",
        "fuel_g_per_h": "",
        "notes": "",
        **changes,
    }
    return plan.create_session(conn, values)


def run_with_laps(conn, settings, *, hrs=(130, 140, 136), activity_id=1):
    """A run with a recording (so it has both charts) and one lap for each heart rate given."""
    add_run(conn, activity_id, "2026-01-06")
    add_laps(conn, activity_id, *[(1000.0, 360.0, hr, False) for hr in hrs])
    store = RawStore(settings.raw_dir)
    store.save_activity_file(activity_id, make_fit_zip([lap()], records=readings(RATES, speed=3.0)))


def part(page, start, end):
    """The page between two markers."""
    return page[page.index(start) : page.index(end)]


def test_a_linked_run_has_its_pace_and_laps_above_the_notes_and_not_in_more(client, conn, settings):
    run_with_laps(conn, settings)
    plan.link_activity(conn, 1, session(conn))
    page = client.get("/activities/1").text
    up = part(page, 'id="run-up"', 'class="entry-notes"')
    assert "<h2>Pace</h2>" in up and 'class="laps with-goals"' in up and "<h2>Laps</h2>" in up
    drawer = page[page.index('<details class="more">') :]
    assert "<h2>Pace</h2>" not in drawer and "<h2>Laps</h2>" not in drawer
    # Heart rate first, then pace, then the laps, then (below them) the notes.
    assert page.index("Heart rate</h2>") < page.index("<h2>Pace</h2>") < page.index("<h2>Laps</h2>")
    assert page.index("<h2>Laps</h2>") < page.index('class="entry-notes"')


def test_a_run_with_no_session_keeps_its_pace_and_laps_in_more(client, conn, settings):
    run_with_laps(conn, settings)
    page = client.get("/activities/1").text
    assert "<h2>" not in part(page, 'id="run-up"', 'class="entry-notes"')  # the box is empty
    drawer = page[page.index('<details class="more">') :]
    assert "<h2>Pace</h2>" in drawer and "<h2>Laps</h2>" in drawer
    assert "Goal" not in text_of(page) and "with-goals" not in page


def test_each_lap_has_the_sessions_heart_rate_max_as_its_goal_and_says_how_it_came_out(
    client, conn, settings
):
    run_with_laps(conn, settings, hrs=(130, 140, 137))
    plan.link_activity(conn, 1, session(conn, target_hr_max="137"))
    page = client.get("/activities/1").text
    text = text_of(page)
    assert "Lap Goal Pace Distance Time HR Cadence Up" in text
    assert "1 up to 137 bpm 7 bpm under 6:00 /km 1.00 km" in text
    assert "2 up to 137 bpm 3 bpm over 6:00 /km 1.00 km" in text
    assert "3 up to 137 bpm at the max 6:00 /km 1.00 km" in text  # on the maximum: neither
    assert re.search(r'goal-result over">3 bpm over<', page)


def rows_of(page):
    """The laps table's rows as (class of the row, text of the row), without the header."""
    table = re.search(r'<table class="laps with-goals">(.*?)</table>', page, re.S).group(1)
    return [
        (re.search(r'<tr(?: class="([^"]*)")?', row).group(1) or "", text_of(row))
        for row in re.findall(r"<tr[ >].*?</tr>", table, re.S)[1:]
    ]


def test_a_lap_over_its_goal_is_tinted_red_and_one_under_it_blue_and_one_on_it_not_at_all(
    client, conn, settings
):
    run_with_laps(conn, settings, hrs=(130, 140, 137))
    plan.link_activity(conn, 1, session(conn, target_hr_max="137"))
    classes = [row_class for row_class, _ in rows_of(client.get("/activities/1").text)]
    assert classes == ["lap-under", "lap-over", ""]


def test_the_tint_goes_with_the_leftover_laps_own_style_not_instead_of_it(client, conn, settings):
    add_run(conn, 1, "2026-01-06")
    add_laps(conn, 1, (1000.0, 360.0, 150, False), (10.0, 5.0, 150, True))
    plan.link_activity(conn, 1, session(conn, target_hr_max="137"))
    classes = [row_class for row_class, _ in rows_of(client.get("/activities/1").text)]
    assert classes == ["lap-over", "partial lap-over"]


def watch_run(conn, steps, laps, **session_changes):
    add_run(conn, 1, "2026-01-06")
    add_workout(conn, 1, steps, laps, sport="running")
    plan.link_activity(conn, 1, session(conn, target_hr_max="", **session_changes))


def test_a_lap_whose_average_heart_rate_is_outside_the_steps_range_is_tinted_by_which_side(
    client, conn, settings
):
    watch_run(
        conn,
        [plan_step(0, seconds=300, hr=(100, 110))],
        [
            plan_lap(0, 300, avg_hr=105, distance=700.0),  # inside
            plan_lap(0, 300, avg_hr=95, distance=700.0),  # 5 under the bottom
            plan_lap(0, 300, avg_hr=120, distance=700.0),  # 10 over the top
        ],
    )
    rows = rows_of(client.get("/activities/1").text)
    assert [row_class for row_class, _ in rows] == ["", "lap-under", "lap-over"]
    assert "5 bpm below the range" in rows[1][1] and "10 bpm above the range" in rows[2][1]
    assert "inside the range" not in rows[0][1]  # on goal: nothing is said


def test_a_pace_faster_than_the_steps_range_is_over_and_a_slower_one_is_under(
    client, conn, settings
):
    # 2.5 to 3.0 metres a second is a pace of 5:33 to 6:40 a kilometre.
    watch_run(
        conn,
        [plan_step(0, metres=1000, speed=(2.5, 3.0))],
        [
            plan_lap(0, 360, distance=1000.0),  # 6:00: inside
            plan_lap(0, 300, distance=1000.0),  # 5:00: 33 s/km faster than the fastest
            plan_lap(0, 420, distance=1000.0),  # 7:00: 20 s/km slower than the slowest
        ],
    )
    rows = rows_of(client.get("/activities/1").text)
    assert [row_class for row_class, _ in rows] == ["", "lap-over", "lap-under"]
    assert "33 s/km faster than the range" in rows[1][1]
    assert "20 s/km slower than the range" in rows[2][1]


def test_a_lap_with_nothing_to_compare_to_is_not_tinted(client, conn, settings):
    watch_run(
        conn,
        [plan_step(0, seconds=300, zone=2)],  # a zone has no numbers to compare an average to
        [
            plan_lap(0, 300, avg_hr=150, distance=700.0),
            plan_lap(0, 5),
        ],  # and a lap with no readings
    )
    assert [row_class for row_class, _ in rows_of(client.get("/activities/1").text)] == ["", ""]


def test_with_no_heart_rate_max_and_no_workout_the_laps_come_up_without_a_goal_column(
    client, conn, settings
):
    run_with_laps(conn, settings)
    plan.link_activity(conn, 1, session(conn, target_hr_max=""))
    page = client.get("/activities/1").text
    text = text_of(page)
    assert "<h2>Laps</h2>" in part(page, 'id="run-up"', 'class="entry-notes"')
    assert "Lap Distance Time Pace HR Cadence Up" in text and "Goal" not in text


def test_a_laps_goal_is_the_target_of_the_watch_workout_step_it_was_done_against(
    client, conn, settings
):
    add_run(conn, 1, "2026-01-06")
    steps = [
        plan_step(0, seconds=300, hr=(100, 110), intensity="warmup"),
        plan_step(1, seconds=360, hr=(120, 130)),
    ]
    laps = [
        plan_lap(0, 300, avg_hr=105, distance=700.0, inside=240, below=60, above=0),
        plan_lap(1, 360, avg_hr=125, distance=1000.0, inside=360, below=0, above=0),
        plan_lap(None, 120, avg_hr=150, distance=300.0),  # outside the workout: the session's own
    ]
    add_workout(conn, 1, steps, laps, sport="running")
    plan.link_activity(conn, 1, session(conn, target_hr_max="140"))
    text = text_of(client.get("/activities/1").text)
    assert "1 5:00 at 100-110 bpm 80% · 20% below" in text
    assert "2 6:00 at 120-130 bpm 100%" in text
    assert "3 up to 140 bpm 10 bpm over" in text


def test_a_step_with_no_target_falls_back_to_the_sessions_heart_rate_max(client, conn, settings):
    add_run(conn, 1, "2026-01-06")
    steps = [plan_step(0, seconds=300)]  # no target at all
    add_workout(conn, 1, steps, [plan_lap(0, 300, avg_hr=120, distance=900.0)], sport="running")
    plan.link_activity(conn, 1, session(conn, target_hr_max="137"))
    text = text_of(client.get("/activities/1").text)
    assert "1 up to 137 bpm 17 bpm under" in text


def test_a_ride_linked_to_a_session_has_nothing_to_lift(client, conn, settings):
    add_run(conn, 1, "2026-01-06", type_key="indoor_cycling", is_run=0, distance=0.0)
    plan.link_activity(conn, 1, session(conn, type="bike", title="Made-up ride", intensity="Z1"))
    page = client.get("/activities/1").text
    assert "<h2>Laps</h2>" not in page and "<h2>Pace</h2>" not in page
    assert part(page, 'id="run-up"', 'class="entry-notes"').strip().count("<h2>") == 0


def test_linking_a_run_with_htmx_brings_its_pace_and_laps_up_without_a_reload(
    client, conn, settings
):
    run_with_laps(conn, settings)
    session_id = session(conn)
    response = client.post("/activities/1/plan", data={"session_id": str(session_id)}, headers=HTMX)
    body = response.text
    assert body.lstrip().startswith('<div id="plan-box"')
    boxes = {
        name: re.search(
            rf'<div id="{name}"[^>]*hx-swap-oob="true"[^>]*>(.*?)</div>\s*(?=<div id=|\Z)',
            body,
            re.S,
        )
        for name in ("run-up", "run-more-pace", "run-more-laps")
    }
    assert all(boxes.values()), body
    up = boxes["run-up"].group(1)
    assert "<h2>Pace</h2>" in up and "<h2>Laps</h2>" in up and "Goal" in text_of(up)
    assert text_of(boxes["run-more-pace"].group(1)) == ""
    assert text_of(boxes["run-more-laps"].group(1)) == ""


def test_taking_the_link_away_with_htmx_puts_them_back_in_more(client, conn, settings):
    run_with_laps(conn, settings)
    plan.link_activity(conn, 1, session(conn))
    body = client.post("/activities/1/plan", data={"session_id": ""}, headers=HTMX).text
    up = re.search(r'<div id="run-up"[^>]*hx-swap-oob="true"[^>]*>(.*?)</div>', body, re.S)
    assert up is not None and "<h2>" not in up.group(1)
    more_pace = re.search(
        r'<div id="run-more-pace"[^>]*hx-swap-oob="true"[^>]*>(.*?)</div>', body, re.S
    )
    assert more_pace is not None and "<h2>Pace</h2>" in more_pace.group(1)
    assert "<h2>Laps</h2>" in body and "with-goals" not in body.split('id="run-more-laps"')[1]


def test_a_link_that_fails_changes_nothing_on_the_page(client, conn, settings):
    run_with_laps(conn, settings)
    bike = session(conn, type="bike", title="Made-up ride")
    body = client.post("/activities/1/plan", data={"session_id": str(bike)}, headers=HTMX).text
    assert 'role="alert"' in body
    # The run is still unlinked, so its pace and laps are told to stay where they are: in More.
    up = re.search(r'<div id="run-up"[^>]*hx-swap-oob="true"[^>]*>(.*?)</div>', body, re.S)
    assert up is not None and "<h2>" not in up.group(1)
    assert plan.session_of(conn, 1) is None
