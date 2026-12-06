"""The plan pages, end to end: requests go in through the web app and the database is checked after.

Every value is made up. The plan is in January 2026, in the past, so the pages mean the same
whatever today's date is. The one thing tested against today is the page with no `week`.
"""

import html
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from runlog import plan, plan_import
from runlog.rollups import monday_of
from runlog.web.app import create_app
from seed import add_run

HTMX = {"HX-Request": "true"}
HEADER = "\t".join(plan_import.REQUIRED)


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def text_of(response):
    """The page as plain text: tags gone, entities decoded, spaces squeezed."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", response.text)))


def session_form(**changes):
    form = {
        "date": "2026-01-06",
        "type": "easy",
        "title": "Made-up easy run",
        "distance_km": "8",
        "duration_min": "",
        "intensity": "Z1-Z2",
        "target_hr_max": "137",
        "fuel_g_per_h": "",
        "notes": "",
    }
    form.update(changes)
    return form


def add(conn, **changes):
    return plan.create_session(conn, session_form(**changes))


def paste(*rows):
    return "\n".join([HEADER, *["\t".join(cells) for cells in rows]])


EASY = ("2026-01-06", "Tue", "easy", "Made-up easy", "8", "", "Z1-Z2", "137", "", "", "test")
LONG = ("2026-01-10", "Sat", "long", "Made-up long", "18", "", "Z1-Z2", "137", "40", "flat", "test")


# ---------------------------------------------------------------- the week


def test_there_is_a_plan_entry_in_the_menu_on_every_page(client):
    for path in ("/", "/plan", "/runs", "/settings"):
        assert 'href="/plan"' in client.get(path).text, path
    assert 'href="/plan" aria-current="page"' in client.get("/plan").text
    assert 'href="/plan" aria-current="page"' not in client.get("/runs").text


def test_with_no_plan_at_all_the_page_says_so_and_offers_both_ways_in(client):
    page = client.get("/plan?week=2026-01-05")
    assert page.status_code == 200
    text = text_of(page)
    assert "Nothing is planned for this week" in text and "No week near this one has a plan" in text
    assert 'href="/plan/import"' in page.text
    assert 'href="/plan/sessions/new?date=2026-01-05"' in page.text  # Monday of a week not now


def test_the_page_with_no_week_is_this_week(client):
    page = client.get("/plan")
    assert page.status_code == 200
    monday = monday_of(date.today())
    assert f'href="/plan/sessions/new?date={date.today().isoformat()}"' in page.text
    assert "this week" in page.text
    assert client.get(f"/plan?week={monday.isoformat()}").text.count("this week") >= 1


@pytest.mark.parametrize("week", ["soon", "2027-13-01", "1969-01-06", "2101-01-04", "04-01-2027"])
def test_a_week_that_is_not_a_date_is_a_plain_error_page(client, week):
    response = client.get("/plan", params={"week": week})
    assert response.status_code == 400
    assert "date like 2026-10-01" in text_of(response) or "Choose a date between" in text_of(
        response
    )


def test_an_address_with_markup_in_it_is_never_copied_into_the_page(client):
    response = client.get("/plan", params={"week": "<script>alert(1)</script>"})
    assert response.status_code == 400 and "alert(1)" not in response.text


def test_a_week_shows_its_sessions_the_runs_linked_to_them_and_the_rail(client, conn):
    easy, long = add(conn), add(conn, date="2026-01-10", type="long", title="Made-up long")
    add(conn, date="2026-01-13", title="Made-up next week")
    plan.set_week_label(conn, date(2026, 1, 5), "test")
    add_run(conn, 1, "2026-01-06", distance=8200.0)
    plan.link_activity(conn, 1, easy)
    page = client.get("/plan?week=2026-01-05")
    text = text_of(page)
    assert "5 – 11 Jan 2026" in text and "Made-up easy run" in text and "Made-up long" in text
    assert "8.2 km" in text and "Sessions done 1 of 2" in text
    assert f'href="/plan/sessions/{long}"' in page.text
    assert 'href="/activities/1?plan=2026-01-05"' in page.text  # the run, and the way back
    assert "Weeks with a plan" in text and "12 – 18 Jan" in text
    assert 'aria-current="page"' in page.text
    assert "No run linked" in text and "Link a run" in text  # the long run, a day in the past


def test_what_is_planned_is_escaped_never_run_as_markup(client, conn):
    add(conn, title="<script>alert(1)</script>", notes="<b>bold</b>")
    page = client.get("/plan?week=2026-01-05")
    assert "<script>alert(1)</script>" not in page.text and "<b>bold</b>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_the_confirmation_in_the_address_is_one_of_a_few_fixed_sentences(client):
    assert "Session added." in client.get("/plan?week=2026-01-05&done=added").text
    odd = client.get("/plan?week=2026-01-05&done=<script>alert(1)</script>")
    assert odd.status_code == 200 and "alert(1)" not in odd.text and 'role="status"' not in odd.text


def test_no_plan_page_needs_inline_script_or_style(client, conn):
    session_id = add(conn)
    add_run(conn, 1, "2026-01-06")
    for path in (
        "/plan?week=2026-01-05",
        "/plan/import",
        "/plan/sessions/new",
        f"/plan/sessions/{session_id}",
        "/activities/1",
    ):
        text = client.get(path).text
        assert not re.search(r'\sstyle="|\son[a-z]+=', text), path
        assert not re.search(r"<script(?![^>]*\ssrc=)", text), path


def test_a_week_can_be_named_renamed_and_unnamed(client, conn):
    add(conn)
    response = client.post(
        "/plan/weeks/2026-01-05/label", data={"label": "step-back"}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"].endswith("&done=label")
    assert plan.week_labels(conn, date(2026, 1, 5), date(2026, 1, 5)) == {
        date(2026, 1, 5): "step-back"
    }
    assert "step-back" in client.get("/plan?week=2026-01-05").text
    client.post("/plan/weeks/2026-01-05/label", data={"label": ""})
    assert plan.week_labels(conn, date(2026, 1, 5), date(2026, 1, 5)) == {}


def test_a_week_name_that_is_too_long_comes_back_with_what_was_typed(client, conn):
    add(conn)
    response = client.post("/plan/weeks/2026-01-05/label", data={"label": "x" * 41})
    assert response.status_code == 200 and "label" in text_of(response).lower()
    assert "x" * 41 in response.text and 'role="alert"' in response.text
    assert plan.week_labels(conn, date(2026, 1, 5), date(2026, 1, 5)) == {}


# ---------------------------------------------------------------- one session


def test_the_new_session_form_starts_on_the_date_asked_for(client):
    page = client.get("/plan/sessions/new?date=2026-01-13")
    assert page.status_code == 200 and 'name="date" required value="2026-01-13"' in page.text
    assert '<option value="easy" selected>Easy</option>' in page.text
    assert "strength" not in page.text.lower()
    for kind in plan.TYPES:
        assert f'<option value="{kind}"' in page.text
    today = client.get("/plan/sessions/new?date=not-a-date")
    assert f'value="{date.today().isoformat()}"' in today.text  # a bad date is just today


def test_adding_a_session_saves_it_and_shows_its_week(client, conn):
    response = client.post(
        "/plan/sessions",
        data=session_form(date="2026-01-13", type="structured", title="Made-up tempo", notes="hm"),
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plan?week=2026-01-12&done=added"
    (saved,) = plan.sessions_between(conn, date(2026, 1, 13), date(2026, 1, 13))
    assert (saved.type, saved.title, saved.distance_km, saved.notes) == (
        "structured",
        "Made-up tempo",
        8,
        "hm",
    )
    assert "Session added." in client.get(response.headers["location"]).text


def test_a_session_with_a_problem_comes_back_with_everything_typed_and_saves_nothing(client, conn):
    response = client.post(
        "/plan/sessions",
        data=session_form(distance_km="far", title="Made-up keep me", notes="my notes"),
    )
    assert response.status_code == 200
    assert 'role="alert"' in response.text and "distance" in text_of(response).lower()
    assert 'value="Made-up keep me"' in response.text and "my notes" in response.text
    assert not plan.has_any_session(conn)


def test_the_edit_page_shows_the_session_and_saving_changes_it(client, conn):
    session_id = add(conn, notes="a made-up note")
    page = client.get(f"/plan/sessions/{session_id}")
    assert page.status_code == 200
    assert 'value="Made-up easy run"' in page.text and "a made-up note" in page.text
    assert "Tuesday 6 January 2026" in page.text
    response = client.post(
        f"/plan/sessions/{session_id}",
        data=session_form(title="Made-up renamed", date="2026-01-14"),
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"].endswith("&done=saved")
    saved = plan.get_session(conn, session_id)
    assert (saved.title, saved.day) == ("Made-up renamed", date(2026, 1, 14))


def test_a_refused_edit_changes_nothing_and_keeps_what_was_typed(client, conn):
    session_id = add(conn)
    response = client.post(
        f"/plan/sessions/{session_id}", data=session_form(duration_min="0", title="Made-up typed")
    )
    assert response.status_code == 200 and 'value="Made-up typed"' in response.text
    assert plan.get_session(conn, session_id).title == "Made-up easy run"


def test_deleting_a_session_keeps_the_run_that_was_linked_to_it(client, conn):
    session_id = add(conn)
    add_run(conn, 1, "2026-01-06")
    plan.link_activity(conn, 1, session_id)
    response = client.post(f"/plan/sessions/{session_id}/delete", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].endswith("&done=deleted")
    assert plan.get_session(conn, session_id) is None
    assert client.get("/activities/1").status_code == 200 and plan.session_of(conn, 1) is None


@pytest.mark.parametrize("number", ["9" * 30, "-5", "0", "123456"])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/plan/sessions/{n}"),
        ("POST", "/plan/sessions/{n}"),
        ("POST", "/plan/sessions/{n}/delete"),
        ("POST", "/plan/sessions/{n}/link"),
        ("POST", "/plan/sessions/{n}/unlink"),
    ],
)
def test_a_session_that_is_not_there_is_a_missing_page(client, method, path, number):
    response = client.request(method, path.format(n=number), data=session_form())
    assert response.status_code == 404


# ---------------------------------------------------------------- linking from a session's page


def test_a_run_is_linked_from_the_session_page_and_unlinked_again(client, conn):
    session_id = add(conn, date="2026-01-10", type="long")
    add_run(conn, 7, "2026-01-10", distance=18200.0)
    page = client.get(f"/plan/sessions/{session_id}")
    assert '<option value="7">' in page.text and "No run is linked" in text_of(page)
    response = client.post(
        f"/plan/sessions/{session_id}/link", data={"activity_id": "7"}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"].endswith(
        "?done=linked#link"
    )
    assert plan.session_of(conn, 7) == session_id
    linked = client.get(response.headers["location"].split("#")[0])
    assert "Run linked." in linked.text and "18.2 km" in linked.text
    assert '<option value="7">' not in linked.text  # no longer on offer
    client.post(f"/plan/sessions/{session_id}/unlink", data={"activity_id": "7"})
    assert plan.session_of(conn, 7) is None


def test_the_wrong_kind_of_activity_is_refused_with_the_page_again(client, conn):
    bike = add(conn, type="bike", title="Made-up ride")
    add_run(conn, 7, "2026-01-06")
    response = client.post(f"/plan/sessions/{bike}/link", data={"activity_id": "7"})
    assert response.status_code == 200 and 'role="alert"' in response.text
    assert plan.session_of(conn, 7) is None
    nothing = client.post(f"/plan/sessions/{bike}/link", data={"activity_id": ""})
    assert "Choose a run from the list" in nothing.text
    huge = client.post(f"/plan/sessions/{bike}/link", data={"activity_id": "9" * 30})
    assert huge.status_code == 200 and "No such activity" in huge.text


def test_unlinking_only_takes_a_run_off_the_session_it_is_on(client, conn):
    first, second = add(conn), add(conn, date="2026-01-07")
    add_run(conn, 7, "2026-01-06")
    plan.link_activity(conn, 7, first)
    client.post(f"/plan/sessions/{second}/unlink", data={"activity_id": "7"})
    assert plan.session_of(conn, 7) == first


def test_a_rest_day_says_it_takes_no_run(client, conn):
    rest = add(conn, type="rest", title="Made-up rest", distance_km="")
    assert "nothing to link a run to" in text_of(client.get(f"/plan/sessions/{rest}"))


# ---------------------------------------------------------------- pasting a plan in


def test_the_import_page_has_the_request_for_the_chat_and_a_copy_button(client):
    page = client.get("/plan/import")
    assert page.status_code == 200
    box = re.search(r'<textarea id="pack-text"[^>]*>(.*?)</textarea>', page.text, re.S)
    assert html.unescape(box.group(1)) == plan_import.format_request()
    assert 'id="copy-pack"' in page.text and 'src="/static/copy.js"' in page.text
    assert 'name="text"' in page.text and 'value="replace" checked' in page.text


def test_a_preview_shows_every_row_and_what_would_happen_and_writes_nothing(client, conn):
    page = client.post("/plan/import", data={"text": paste(EASY, LONG), "mode": "replace"})
    assert page.status_code == 200
    text = text_of(page)
    assert "2 rows in 1 week: 2 new, 0 changed, 0 unchanged" in text
    assert "Made-up easy" in text and "Made-up long" in text and "40 g/h" in text
    assert "5 – 11 Jan" in text and "about 26 km" in text
    assert re.search(r'<button type="submit" class="primary">Save 2 sessions</button>', page.text)
    assert 'name="text" value="' in page.text  # the save form carries the paste
    assert not plan.has_any_session(conn)


def test_a_preview_with_a_problem_says_so_and_the_save_button_is_off(client, conn):
    bad = ("2026-01-07", "Mon") + EASY[2:]  # 7 January 2026 is a Wednesday
    page = client.post("/plan/import", data={"text": paste(EASY, bad), "mode": "replace"})
    text = text_of(page)
    assert "1 row has a problem" in text and "The day says Mon" in text
    assert re.search(r'class="primary" disabled', page.text)
    assert not plan.has_any_session(conn)


def test_a_table_that_cannot_be_read_says_why(client):
    page = client.post("/plan/import", data={"text": "a\tb\nc\td", "mode": "replace"})
    assert "can't be read" in text_of(page) and "columns are missing" in text_of(page)
    assert re.search(r'class="primary" disabled', page.text)
    empty = client.post("/plan/import", data={"text": "   ", "mode": "replace"})
    assert "Paste the plan first" in text_of(empty)


def test_saving_the_paste_saves_it_and_shows_the_first_week(client, conn):
    response = client.post(
        "/plan/import/save",
        data={"text": paste(EASY, LONG), "mode": "replace"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plan?week=2026-01-05&done=imported"
    assert len(plan.sessions_between(conn, date(2026, 1, 5), date(2026, 1, 11))) == 2
    assert plan.week_labels(conn, date(2026, 1, 5), date(2026, 1, 5)) == {date(2026, 1, 5): "test"}
    page = client.get(response.headers["location"])
    assert "Plan saved." in page.text and "Made-up long" in page.text


def test_saving_a_paste_with_a_problem_saves_nothing_at_all(client, conn):
    bad = ("2026-01-07", "Mon") + EASY[2:]
    response = client.post("/plan/import/save", data={"text": paste(EASY, bad), "mode": "replace"})
    assert response.status_code == 200 and "nothing was saved" in text_of(response)
    assert not plan.has_any_session(conn)


def test_what_is_saved_is_what_the_text_says_not_what_an_earlier_preview_showed(client, conn):
    """The save reads the text again, so a change to the database in between can't slip through."""
    text = paste(EASY)
    assert client.post("/plan/import", data={"text": text, "mode": "replace"}).status_code == 200
    add(conn, date="2026-01-06", title="Made-up added meanwhile")  # lands on the same place
    client.post("/plan/import/save", data={"text": text, "mode": "replace"})
    titles = [one.title for one in plan.sessions_between(conn, date(2026, 1, 5), date(2026, 1, 11))]
    assert titles == ["Made-up easy"]  # replaced, as the preview now would have said


def test_adding_only_adds_and_replacing_replaces_when_a_week_is_already_planned(client, conn):
    add(conn, date="2026-01-07", title="Made-up already there")
    client.post("/plan/import/save", data={"text": paste(EASY), "mode": "add"})
    assert len(plan.sessions_between(conn, date(2026, 1, 5), date(2026, 1, 11))) == 2
    client.post("/plan/import/save", data={"text": paste(EASY), "mode": "replace"})
    assert len(plan.sessions_between(conn, date(2026, 1, 5), date(2026, 1, 11))) == 1
    client.post("/plan/import/save", data={"text": paste(LONG), "mode": "nonsense"})  # = replace
    titles = [one.title for one in plan.sessions_between(conn, date(2026, 1, 5), date(2026, 1, 11))]
    assert titles == ["Made-up long"]


# ---------------------------------------------------------------- the plan on a run's page


def test_a_run_with_no_plan_looks_as_it_always_did(client, conn):
    add_run(conn, 1, "2026-01-06")
    page = client.get("/activities/1")
    assert page.status_code == 200
    assert "From your plan" not in page.text and "Link it" not in page.text
    assert "Link to a session" not in page.text


def test_a_run_on_a_planned_day_is_offered_the_session_and_is_not_linked_by_looking(client, conn):
    session_id = add(conn, title="Made-up easy")
    add_run(conn, 1, "2026-01-06")
    page = client.get("/activities/1")
    text = text_of(page)
    assert "This day's plan was Made-up easy, 8 km" in text and "isn't linked to it" in text
    assert f'name="session_id" value="{session_id}"' in page.text and "Link it" in text
    assert "From your plan" not in text
    assert plan.session_of(conn, 1) is None  # opening the page linked nothing
    assert client.get("/plan?week=2026-01-05").status_code == 200
    assert plan.session_of(conn, 1) is None  # and neither did the week


def test_choosing_to_link_with_htmx_swaps_in_the_card(client, conn):
    session_id = add(conn, title="Made-up easy", notes="a made-up note")
    add_run(conn, 1, "2026-01-06")
    response = client.post("/activities/1/plan", data={"session_id": str(session_id)}, headers=HTMX)
    assert response.status_code == 200
    text = text_of(response)
    assert "Linked to the plan." in text and "From your plan" in text
    assert "Made-up easy" in text and "a made-up note" in text and "Distance 8 km" in text
    assert response.text.lstrip().startswith('<div id="plan-box"')  # only the box, not the page
    assert plan.session_of(conn, 1) == session_id


def test_the_card_has_unlink_and_a_list_to_pick_another_session(client, conn):
    first = add(conn, title="Made-up easy")
    second = add(conn, date="2026-01-07", title="Made-up other")
    add_run(conn, 1, "2026-01-06")
    plan.link_activity(conn, 1, first)
    page = client.get("/activities/1")
    assert "From your plan" in page.text and f'href="/plan/sessions/{first}"' in page.text
    assert re.search(
        rf'<option value="{second}">Wed 7 Jan · Made-up other, 8 km</option>', page.text
    )
    assert re.search(rf'<option value="{first}" selected>', page.text)
    unlinked = client.post("/activities/1/plan", data={"session_id": ""}, headers=HTMX)
    assert "Unlinked." in text_of(unlinked) and plan.session_of(conn, 1) is None
    moved = client.post("/activities/1/plan", data={"session_id": str(second)}, headers=HTMX)
    assert plan.session_of(conn, 1) == second and "Made-up other" in moved.text


def test_without_javascript_the_same_buttons_post_and_come_back_to_the_run(client, conn):
    session_id = add(conn)
    add_run(conn, 1, "2026-01-06")
    response = client.post(
        "/activities/1/plan", data={"session_id": str(session_id)}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"] == "/activities/1"
    assert plan.session_of(conn, 1) == session_id


def test_a_link_that_cannot_be_made_says_why_and_changes_nothing(client, conn):
    bike = add(conn, type="bike", title="Made-up ride")
    add_run(conn, 1, "2026-01-06")
    plain = client.post("/activities/1/plan", data={"session_id": str(bike)}, headers=HTMX)
    assert plain.status_code == 200 and 'role="alert"' in plain.text
    assert "can only be linked to a running session" in text_of(plain)
    full = client.post("/activities/1/plan", data={"session_id": str(bike)})
    assert full.status_code == 200 and "<h1>" in full.text and 'role="alert"' in full.text
    for bad in ("seven", "-1", "9" * 30, "99999"):
        response = client.post("/activities/1/plan", data={"session_id": bad}, headers=HTMX)
        assert response.status_code == 200 and 'role="alert"' in response.text, bad
    assert plan.session_of(conn, 1) is None


def test_a_ride_is_linked_to_a_bike_session_and_nothing_else(client, conn):
    ride = add(conn, type="bike", title="Made-up ride", distance_km="")
    easy = add(conn, title="Made-up easy")
    add_run(conn, 1, "2026-01-06", is_run=0, type_key="cycling")
    page = client.get("/activities/1")
    assert str(ride) in page.text and "Made-up ride" in page.text
    assert f'<option value="{easy}"' not in page.text
    client.post("/activities/1/plan", data={"session_id": str(ride)})
    assert plan.session_of(conn, 1) == ride
    refused = client.post("/activities/1/plan", data={"session_id": str(easy)}, headers=HTMX)
    assert "Only a bike session" in text_of(refused) and plan.session_of(conn, 1) == ride


def test_a_run_missing_from_the_database_is_a_missing_page(client, conn):
    assert client.post("/activities/55/plan", data={"session_id": ""}).status_code == 404
    assert client.post("/activities/" + "9" * 30 + "/plan", data={}).status_code == 404


def test_a_run_opened_from_the_plan_goes_back_to_the_plan(client, conn):
    add(conn)
    add_run(conn, 1, "2026-01-06")
    page = client.get("/activities/1?plan=2026-01-06")  # any day of the week
    assert 'href="/plan?week=2026-01-05">Back to the plan' in page.text
    assert 'href="/plan" aria-current="page"' in page.text
    for bad in ("soon", "2027-13-45", ""):
        other = client.get("/activities/1", params={"plan": bad})
        assert other.status_code == 200 and "Back to the log" in other.text, bad


def test_a_second_run_on_a_day_whose_session_has_one_can_still_be_linked(client, conn):
    session_id = add(conn, date="2026-01-10", type="long")
    add_run(conn, 1, "2026-01-10", hour=7)
    add_run(conn, 2, "2026-01-10", hour=9)
    plan.link_activity(conn, 1, session_id)
    page = client.get("/activities/2")
    assert "Link it" not in page.text and "(has a run)" in page.text
    client.post("/activities/2/plan", data={"session_id": str(session_id)}, headers=HTMX)
    assert plan.linked_count(conn, session_id) == 2


# ---------------------------------------------------------------- the export's request


def textarea_text(page):
    match = re.search(r'<textarea id="pack-text"[^>]*>(.*?)</textarea>', page.text, re.S)
    return html.unescape(match.group(1)) if match else None


def test_the_plan_request_in_an_export_ends_with_the_table_to_paste_back(client, conn):
    add_run(conn, 1, "2026-11-10")
    text = textarea_text(client.get("/export?prompt=plan"))
    assert "## The table to paste back" in text
    assert plan_import.format_request() in text
    assert text.index("## The table to paste back") < text.index("# Training pack")
    assert "week_label" not in textarea_text(client.get("/export?prompt=analysis"))
    assert "week_label" not in textarea_text(client.get("/export?prompt=none"))
