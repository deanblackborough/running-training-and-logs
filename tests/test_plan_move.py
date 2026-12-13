"""Moving a planned session to another day, or swapping two days: the rules, then the pages.

Every value is made up. The dates are in 2027: Monday 4 January to Sunday 10 January.
"""

import html
import re
from dataclasses import replace
from datetime import date

import pytest
from fastapi.testclient import TestClient

from runlog import plan
from runlog.web.app import create_app
from seed import add_run

MON, TUE, WED, THU, FRI, SAT, SUN = (date(2027, 1, day) for day in range(4, 11))


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def add(conn, day, kind="easy", title=None, km="8"):
    rest = kind == "rest"
    return plan.create_session(
        conn,
        {
            "date": day.isoformat(),
            "type": kind,
            "title": title or ("Made-up rest" if rest else f"Made-up {kind}"),
            "distance_km": "" if rest else km,
        },
    )


def where(conn, session_id):
    session = plan.get_session(conn, session_id)
    return session.day, session.position


def titles_on(conn, day):
    return [session.title for session in plan.sessions_between(conn, day, day)]


def text_of(response):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


# ---------------------------------------------------------------- moving


def test_a_session_moves_to_an_empty_day_and_is_still_the_same_session(conn):
    session_id = add(conn, THU, title="Made-up thursday run")
    before = plan.get_session(conn, session_id)
    assert plan.move_session(conn, session_id, FRI) == plan.MOVED
    after = plan.get_session(conn, session_id)
    assert (after.day, after.position) == (FRI, 1)
    assert after.content == replace(before.content, day=FRI)
    assert titles_on(conn, THU) == []


def test_a_moved_session_keeps_its_linked_runs(conn):
    session_id = add(conn, THU)
    add_run(conn, 1, "2027-01-07")
    plan.link_activity(conn, 1, session_id)
    plan.move_session(conn, session_id, FRI)
    assert plan.session_of(conn, 1) == session_id


def test_a_session_moved_onto_another_session_goes_beside_it(conn):
    run = add(conn, THU, title="Made-up run")
    bike = add(conn, FRI, kind="bike", title="Made-up ride")
    assert plan.move_session(conn, run, FRI) == plan.MOVED
    assert titles_on(conn, FRI) == ["Made-up ride", "Made-up run"]
    assert where(conn, bike) == (FRI, 1) and where(conn, run) == (FRI, 2)


def test_what_is_left_on_the_day_it_left_is_numbered_from_one_again(conn):
    first = add(conn, THU, title="Made-up first")
    second = add(conn, THU, kind="bike", title="Made-up second")
    plan.move_session(conn, first, FRI)
    assert where(conn, second) == (THU, 1)  # not left at 2: a pasted table counts from 1


def test_a_run_moved_onto_a_rest_day_sends_the_rest_day_to_the_day_it_left(conn):
    run = add(conn, THU, title="Made-up run")
    rest = add(conn, FRI, kind="rest")
    assert plan.move_session(conn, run, FRI) == plan.EXCHANGED
    assert titles_on(conn, FRI) == ["Made-up run"]
    assert titles_on(conn, THU) == ["Made-up rest"]
    assert where(conn, run) == (FRI, 1) and where(conn, rest) == (THU, 1)


def test_a_rest_day_moved_onto_a_day_with_a_run_sends_the_run_to_the_day_it_left(conn):
    rest = add(conn, FRI, kind="rest")
    run = add(conn, THU, title="Made-up run")
    assert plan.move_session(conn, rest, THU) == plan.EXCHANGED
    assert where(conn, rest) == (THU, 1) and where(conn, run) == (FRI, 1)


def test_a_rest_day_moved_onto_another_rest_day_is_just_moved(conn):
    first = add(conn, THU, kind="rest", title="Made-up rest one")
    add(conn, FRI, kind="rest", title="Made-up rest two")
    assert plan.move_session(conn, first, FRI) == plan.MOVED
    assert titles_on(conn, FRI) == ["Made-up rest two", "Made-up rest one"]


def test_a_session_can_move_into_another_week(conn):
    session_id = add(conn, SUN)
    plan.move_session(conn, session_id, date(2027, 1, 11))
    assert where(conn, session_id) == (date(2027, 1, 11), 1)


# ---------------------------------------------------------------- swapping


def test_swapping_trades_everything_on_the_two_days_and_keeps_each_days_order(conn):
    run = add(conn, THU, title="Made-up run")
    bike = add(conn, THU, kind="bike", title="Made-up ride")
    long_run = add(conn, FRI, kind="long", title="Made-up long")
    assert plan.move_session(conn, run, FRI, swap=True) == plan.SWAPPED
    assert titles_on(conn, THU) == ["Made-up long"]
    assert titles_on(conn, FRI) == ["Made-up run", "Made-up ride"]
    assert where(conn, long_run) == (THU, 1)
    assert where(conn, run) == (FRI, 1) and where(conn, bike) == (FRI, 2)


def test_swapping_with_an_empty_day_is_refused_and_changes_nothing(conn):
    run = add(conn, THU)
    with pytest.raises(plan.PlanError, match="nothing to swap with"):
        plan.move_session(conn, run, FRI, swap=True)
    assert where(conn, run) == (THU, 1)


def test_swapping_two_days_that_together_would_not_fit_is_refused_and_changes_nothing(conn):
    ids = [add(conn, THU, title=f"Made-up thursday {n}") for n in range(5)]
    others = [add(conn, FRI, title=f"Made-up friday {n}") for n in range(5)]
    with pytest.raises(plan.PlanError, match="more than 9"):
        plan.move_session(conn, ids[0], FRI, swap=True)
    assert [where(conn, one) for one in ids] == [(THU, n) for n in range(1, 6)]
    assert [where(conn, one) for one in others] == [(FRI, n) for n in range(1, 6)]


# ---------------------------------------------------------------- what is refused


def test_a_move_onto_its_own_day_is_refused(conn):
    session_id = add(conn, THU)
    with pytest.raises(plan.PlanError, match="already planned for that day"):
        plan.move_session(conn, session_id, THU)


def test_a_move_onto_a_full_day_is_refused_and_nothing_changes(conn):
    session_id = add(conn, THU)
    for number in range(9):
        add(conn, FRI, title=f"Made-up friday {number}")
    with pytest.raises(plan.PlanError, match="up to 9"):
        plan.move_session(conn, session_id, FRI)
    assert where(conn, session_id) == (THU, 1)


def test_an_exchange_that_does_not_fit_leaves_both_days_as_they_were(conn):
    run = add(conn, THU, title="Made-up run")
    for number in range(8):
        add(conn, THU, kind="bike", title=f"Made-up ride {number}")  # Thursday now has 9
    rest = add(conn, FRI, kind="rest")
    with pytest.raises(plan.PlanError, match="up to 9"):
        plan.move_session(conn, run, FRI)
    assert where(conn, run) == (THU, 1) and where(conn, rest) == (FRI, 1)


def test_a_date_out_of_range_and_a_session_that_is_gone_are_refused(conn):
    session_id = add(conn, THU)
    with pytest.raises(plan.PlanError, match="between 2000 and 2100"):
        plan.move_session(conn, session_id, date(1999, 12, 31))
    with pytest.raises(plan.PlanError, match="no longer exists"):
        plan.move_session(conn, 999, FRI)


# ---------------------------------------------------------------- the week page


def week(client, monday="2027-01-04"):
    return client.get(f"/plan?week={monday}")


def test_every_session_on_the_week_has_a_move_form_that_lists_the_days_and_what_is_on_them(
    client, conn
):
    run = add(conn, THU, title="Made-up run")
    rest = add(conn, FRI, kind="rest", title="Made-up rest")
    page = week(client).text
    for session_id in (run, rest):
        assert f'action="/plan/sessions/{session_id}/move"' in page
    options = re.findall(r'<option value="(2027-01-\d\d)"([^>]*)>([^<]*)</option>', page)
    # Each form lists the seven days; the first form is Thursday's session (the days are in order).
    first_form = options[:7]
    assert [value for value, _, _ in first_form] == [f"2027-01-{day:02d}" for day in range(4, 11)]
    assert "Thu 7 Jan · Made-up run" in html.unescape(page)
    assert "Fri 8 Jan · Made-up rest" in html.unescape(page)
    assert "Sat 9 Jan · nothing planned" in html.unescape(page)
    here = [attrs for value, attrs, _ in first_form if value == "2027-01-07"][0]
    after = [attrs for value, attrs, _ in first_form if value == "2027-01-08"][0]
    assert "disabled" in here and "selected" in after  # not to its own day; the next day is chosen


def test_a_session_on_the_last_day_defaults_to_the_day_before(client, conn):
    add(conn, SUN)
    options = re.findall(r'<option value="(2027-01-\d\d)"([^>]*)>', week(client).text)
    assert "selected" in [attrs for value, attrs in options if value == "2027-01-09"][0]
    assert "disabled" in [attrs for value, attrs in options if value == "2027-01-10"][0]


def test_a_week_with_no_sessions_has_no_move_form(client, conn):
    assert "/move" not in week(client).text


def test_moving_from_the_page_goes_to_the_week_it_landed_in_and_says_so(client, conn):
    session_id = add(conn, THU, title="Made-up run")
    response = client.post(
        f"/plan/sessions/{session_id}/move",
        data={"day": "2027-01-08", "other_date": "", "action": "move"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plan?week=2027-01-04&done=moved"
    assert where(conn, session_id) == (FRI, 1)
    assert "Session moved." in text_of(client.get(response.headers["location"]))


def test_the_other_date_box_wins_over_the_list_and_can_name_another_week(client, conn):
    session_id = add(conn, SUN)
    response = client.post(
        f"/plan/sessions/{session_id}/move",
        data={"day": "2027-01-08", "other_date": "2027-01-12", "action": "move"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/plan?week=2027-01-11&done=moved"
    assert where(conn, session_id) == (date(2027, 1, 12), 1)


def test_the_swap_button_swaps_the_days(client, conn):
    run = add(conn, THU, title="Made-up run")
    long_run = add(conn, FRI, kind="long", title="Made-up long")
    response = client.post(
        f"/plan/sessions/{run}/move",
        data={"day": "2027-01-08", "other_date": "", "action": "swap"},
        follow_redirects=False,
    )
    assert response.headers["location"].endswith("done=swapped")
    assert where(conn, run) == (FRI, 1) and where(conn, long_run) == (THU, 1)
    assert "The two days are swapped." in text_of(client.get(response.headers["location"]))


def test_moving_onto_a_rest_day_says_the_rest_day_took_its_place(client, conn):
    run = add(conn, THU, title="Made-up run")
    add(conn, FRI, kind="rest")
    response = client.post(
        f"/plan/sessions/{run}/move",
        data={"day": "2027-01-08", "action": "move"},
        follow_redirects=False,
    )
    assert response.headers["location"].endswith("done=exchanged")
    assert "the rest day took the place it left" in text_of(
        client.get(response.headers["location"])
    )


@pytest.mark.parametrize(
    ("form", "words"),
    [
        ({"day": "2027-01-07", "action": "move"}, "already planned for that day"),
        ({"day": "2027-01-09", "action": "swap"}, "nothing to swap with"),
        ({"day": "", "other_date": "", "action": "move"}, "written like 2027-01-12"),
        ({"day": "2027-01-08", "other_date": "next friday", "action": "move"}, "written like"),
        ({"day": "2027-1-8", "action": "move"}, "written like"),
    ],
)
def test_a_move_that_cannot_be_made_shows_the_week_again_with_why_and_changes_nothing(
    client, conn, form, words
):
    session_id = add(conn, THU)
    response = client.post(f"/plan/sessions/{session_id}/move", data=form)
    assert response.status_code == 200
    assert 'role="alert"' in response.text and words in text_of(response)
    assert where(conn, session_id) == (THU, 1)


def test_moving_a_session_that_is_not_there_is_a_missing_page(client, conn):
    response = client.post("/plan/sessions/999/move", data={"day": "2027-01-08"})
    assert response.status_code == 404


def test_a_linked_run_is_still_under_its_session_after_the_session_moves(client, conn):
    session_id = add(conn, THU, title="Made-up run")
    add_run(conn, 1, "2027-01-07")
    plan.link_activity(conn, 1, session_id)
    client.post(f"/plan/sessions/{session_id}/move", data={"day": "2027-01-08", "action": "move"})
    assert plan.session_of(conn, 1) == session_id
    text = text_of(week(client))
    assert "ran Thu 7 Jan" in text  # the run keeps its own date, shown under the session's new day
