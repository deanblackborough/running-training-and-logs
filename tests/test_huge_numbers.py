"""A number too big for SQLite is "no such thing", never a crash. Every address that takes a number."""

import pytest
from fastapi.testclient import TestClient

from runlog import runs
from runlog.db.connection import SQLITE_MAX_INT, is_row_id
from runlog.web.app import create_app
from seed import add_run

HUGE = "9" * 30
JUST_PAST = str(SQLITE_MAX_INT + 1)


@pytest.fixture
def client(settings, conn):
    # The test client re-raises a crash in a page instead of answering 500, so a regression fails loudly.
    return TestClient(create_app(settings), base_url="http://localhost")


def test_only_numbers_that_fit_in_sqlite_can_be_ids():
    assert is_row_id(1) and is_row_id(SQLITE_MAX_INT)
    assert not is_row_id(0) and not is_row_id(-5) and not is_row_id(SQLITE_MAX_INT + 1)


@pytest.mark.parametrize("number", [HUGE, JUST_PAST, "-" + HUGE])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/activities/{n}"),
        ("GET", "/activities/{n}/charts/heart-rate.svg"),
        ("GET", "/activities/{n}/charts/heart-rate.json"),
        ("GET", "/activities/{n}/field?type_id=1"),
        ("POST", "/activities/{n}/enrichments"),
        ("GET", "/types/{n}"),
        ("POST", "/types/{n}"),
        ("GET", "/plan/sessions/{n}"),
        ("POST", "/plan/sessions/{n}"),
        ("POST", "/plan/sessions/{n}/delete"),
        ("POST", "/plan/sessions/{n}/link"),
        ("POST", "/plan/sessions/{n}/unlink"),
        ("POST", "/activities/{n}/plan"),
    ],
)
def test_an_id_too_big_for_sqlite_is_a_missing_thing(client, method, path, number):
    response = client.request(method, path.format(n=number), data={} if method == "POST" else None)
    assert response.status_code == 404


@pytest.mark.parametrize("number", [HUGE, JUST_PAST, "-" + HUGE])
def test_a_page_number_too_big_for_sqlite_is_just_a_page_past_the_end(client, number):
    assert client.get(f"/runs?page={number}").status_code == 200
    assert client.get(f"/runs?from=2026-01-01&to=2026-12-31&page={number}").status_code == 200


def test_page_numbers_are_kept_inside_what_the_list_can_use(conn):
    result = runs.list_page(conn, page=10**30, runs_only=True, start=None)
    assert result.page == runs.MAX_PAGE and result.rows == []


@pytest.mark.parametrize("number", [HUGE, JUST_PAST])
def test_a_field_type_id_too_big_for_sqlite_is_a_missing_type(client, conn, number):
    add_run(conn, 1, "2026-11-10")  # the run exists: it is the type that does not
    assert client.get(f"/activities/1/field?type_id={number}").status_code == 404


@pytest.mark.parametrize("number", [HUGE, JUST_PAST])
def test_a_session_or_run_id_in_a_plan_form_is_a_message_never_a_crash(client, conn, number):
    from runlog import plan

    add_run(conn, 1, "2026-01-06")
    session_id = plan.create_session(
        conn, {"date": "2026-01-06", "type": "easy", "title": "Made-up", "distance_km": "8"}
    )
    for path, data in (
        ("/activities/1/plan", {"session_id": number}),
        (f"/plan/sessions/{session_id}/link", {"activity_id": number}),
        (f"/plan/sessions/{session_id}/unlink", {"activity_id": number}),
    ):
        response = client.post(path, data=data, headers={"HX-Request": "true"})
        assert response.status_code == 200, path
    assert plan.session_of(conn, 1) is None
