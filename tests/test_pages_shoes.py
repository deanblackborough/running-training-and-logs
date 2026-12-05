"""The shoe pages, end to end: requests go in through the web app and the database is checked after.

Every value is made up. The dates are in the past, so they hold whatever today's date is.
"""

import html
import re

import pytest
from fastapi.testclient import TestClient

from runlog import shoes
from runlog.web.app import create_app
from seed import add_run

HTMX = {"HX-Request": "true"}
LONG_AGO = "2026-01-01"


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def add_shoe(conn, name="Pegasus", *, start="400", as_of=LONG_AGO, replace_at="", default=True):
    form = {"name": name, "start_km": start, "as_of_date": as_of, "replace_at_km": replace_at}
    if default:
        form["is_default"] = "1"
    from datetime import date

    return shoes.create_shoe(conn, form, today=date.today())


def text_of(response):
    """The page as plain text: tags gone, entities decoded, spaces squeezed."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", response.text)))


def shoe_form(**changes):
    form = {"name": "Pegasus", "start_km": "400", "as_of_date": LONG_AGO, "replace_at_km": ""}
    form.update(changes)
    return {key: value for key, value in form.items() if value is not None}


# ---------------------------------------------------------------- the shoes page


def test_the_shoes_page_with_no_shoes_asks_for_the_first_one(client):
    page = client.get("/shoes")
    assert page.status_code == 200
    assert "No shoes yet" in page.text
    # The first shoe is offered as the default, and the date starts at today.
    assert re.search(r'name="is_default"[^>]*checked', page.text)
    assert re.search(r'name="as_of_date"[^>]*value="\d{4}-\d{2}-\d{2}"', page.text)


def test_adding_a_shoe_saves_it_and_shows_it(client, conn):
    response = client.post(
        "/shoes", data=shoe_form(start_km="412.6", is_default="1"), follow_redirects=False
    )
    assert (response.status_code, response.headers["location"]) == (303, "/shoes?done=added")
    (shoe,) = [use.shoe for use in shoes.list_uses(conn)]
    assert (shoe.name, shoe.start_km, shoe.replace_at_km, shoe.is_default) == (
        "Pegasus",
        412.6,
        650.0,
        True,
    )
    page = text_of(client.get("/shoes?done=added"))
    assert "Shoe added." in page and "Pegasus" in page and "default" in page
    assert "413 of 650 km" in page  # a whole number of kilometres, as Garmin shows it


def test_a_bad_shoe_shows_the_message_keeps_what_was_typed_and_saves_nothing(client, conn):
    page = client.post("/shoes", data=shoe_form(name="Mine", start_km="lots"))
    assert page.status_code == 200  # not an error code: htmx and browsers both show the page
    assert "must be a number of kilometres" in page.text
    assert 'value="Mine"' in page.text and 'value="lots"' in page.text
    assert shoes.list_uses(conn) == []


def test_the_list_shows_the_mileage_the_runs_and_the_last_run(client, conn):
    shoe_id = add_shoe(conn, start="400", as_of="2026-11-30")
    add_run(conn, 1, "2026-12-01", distance=10000.0)
    add_run(conn, 2, "2026-12-03", distance=5000.0)
    shoes.set_run_shoe(conn, 1, shoe_id)
    shoes.set_run_shoe(conn, 2, shoe_id)
    page = text_of(client.get("/shoes"))
    assert "415 of 650 km" in page
    assert "Thu 3 Dec 2026" in page  # the last run, written the way the rest of the app writes it


def test_a_shoe_near_its_limit_is_flagged_and_a_retired_one_is_not(client, conn):
    add_shoe(conn, "Worn", start="600", default=False)
    add_shoe(conn, "Fresh", start="100", default=False)
    retired = add_shoe(conn, "Gone", start="640", default=False)
    conn.execute("UPDATE shoes SET retired_on = '2026-11-01' WHERE id = ?", (retired,))
    conn.commit()
    page = text_of(client.get("/shoes"))
    assert page.count("replace soon") == 1
    assert re.search(r"Worn[^|]*replace soon", page)
    assert "retired" in page


def test_a_shoe_past_its_limit_says_so(client, conn):
    add_shoe(conn, "Over", start="700")
    assert "past its limit" in text_of(client.get("/shoes"))


def test_with_no_default_the_page_says_new_runs_get_no_shoe(client, conn):
    add_shoe(conn, default=False)
    assert "No shoe is the default" in client.get("/shoes").text
    add_shoe(conn, "Other", default=True)
    assert "No shoe is the default" not in client.get("/shoes").text


def test_a_shoe_name_is_escaped_everywhere_it_appears(client, conn):
    hostile = '<script>alert("x")</script>'
    shoe_id = add_shoe(conn, hostile)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    for address in ("/shoes", f"/shoes/{shoe_id}", "/activities/1", "/runs"):
        page = client.get(address)
        assert page.status_code == 200
        assert hostile not in page.text, address
        assert "&lt;script&gt;" in page.text, address


def test_each_shoe_on_the_list_is_a_link_to_its_edit_page(client, conn):
    """The name is the link, so it is in reach on a phone, where the table scrolls sideways."""
    first = add_shoe(conn, "Pegasus")
    second = add_shoe(conn, "Vomero", default=False)
    page = client.get("/shoes")
    assert f'<a href="/shoes/{first}">Pegasus</a>' in page.text
    assert f'<a href="/shoes/{second}">Vomero</a>' in page.text
    assert ">Edit<" not in page.text


# ---------------------------------------------------------------- one shoe


def test_the_edit_page_shows_the_shoe(client, conn):
    shoe_id = add_shoe(conn, start="412.5", as_of="2026-11-30")
    add_run(conn, 1, "2026-11-29")
    shoes.set_run_shoe(conn, 1, shoe_id)
    page = client.get(f"/shoes/{shoe_id}")
    assert page.status_code == 200
    assert 'value="412.5"' in page.text and 'value="2026-11-30"' in page.text
    assert "already in the starting mileage" in text_of(page)  # run 1 is dated before 30 Nov
    assert "Delete this shoe" not in page.text  # it has a run, so it can only be retired


@pytest.mark.parametrize("address", ["/shoes/999", f"/shoes/{2**70}", "/shoes/0", "/shoes/-1"])
def test_an_unknown_shoe_is_a_404(client, address):
    assert client.get(address).status_code == 404
    assert client.post(address, data=shoe_form()).status_code == 404
    assert client.post(f"{address}/delete").status_code == 404


def test_saving_a_shoe_changes_it(client, conn):
    shoe_id = add_shoe(conn)
    response = client.post(
        f"/shoes/{shoe_id}",
        data=shoe_form(name="Pegasus 41", start_km="410", replace_at_km="700"),
        follow_redirects=False,
    )
    assert (response.status_code, response.headers["location"]) == (303, "/shoes?done=saved")
    shoe = shoes.get_shoe(conn, shoe_id)
    assert (shoe.name, shoe.start_km, shoe.replace_at_km) == ("Pegasus 41", 410.0, 700.0)
    assert not shoe.is_default  # the box was left unticked


def test_retiring_a_shoe_from_the_page(client, conn):
    shoe_id = add_shoe(conn, default=True)
    client.post(f"/shoes/{shoe_id}", data=shoe_form(is_default="1", retired="1"))
    shoe = shoes.get_shoe(conn, shoe_id)
    assert shoe.retired_on is not None and not shoe.is_default


def test_a_bad_edit_shows_the_message_with_what_was_typed(client, conn):
    shoe_id = add_shoe(conn)
    page = client.post(f"/shoes/{shoe_id}", data=shoe_form(name="Renamed", as_of_date="soon"))
    assert page.status_code == 200
    assert "Enter the date of the last run" in page.text and 'value="Renamed"' in page.text
    assert shoes.get_shoe(conn, shoe_id).name == "Pegasus"


def test_a_shoe_with_no_runs_can_be_deleted_from_its_page(client, conn):
    shoe_id = add_shoe(conn)
    assert "Delete this shoe" in client.get(f"/shoes/{shoe_id}").text
    response = client.post(f"/shoes/{shoe_id}/delete", follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/shoes?done=deleted")
    assert shoes.get_shoe(conn, shoe_id) is None


def test_a_shoe_with_runs_is_not_deleted_even_if_asked(client, conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    page = client.post(f"/shoes/{shoe_id}/delete")
    assert page.status_code == 200 and "Retire it instead" in page.text
    assert shoes.get_shoe(conn, shoe_id) is not None


# ---------------------------------------------------------------- the shoe on a run's page


def test_a_run_shows_no_shoe_box_until_a_shoe_exists(client, conn):
    add_run(conn, 1, "2026-12-01")
    assert 'id="shoe-box"' not in client.get("/activities/1").text
    add_shoe(conn)
    assert 'id="shoe-box"' in client.get("/activities/1").text


def test_a_ride_has_no_shoe_box(client, conn):
    add_shoe(conn)
    add_run(conn, 1, "2026-12-01", type_key="cycling", is_run=0)
    assert 'id="shoe-box"' not in client.get("/activities/1").text


def test_the_box_lists_the_shoes_with_the_runs_own_selected(client, conn):
    first = add_shoe(conn, "First", default=True)
    second = add_shoe(conn, "Second", default=False)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, second)
    page = client.get("/activities/1").text
    options = re.findall(r'<option value="(\d*)"( selected)?>([^<]*)</option>', page)
    shoe_options = [o for o in options if o[2] in ("No shoe", "First", "Second")]
    assert shoe_options == [
        ("", "", "No shoe"),
        (str(first), "", "First"),
        (str(second), " selected", "Second"),
    ]


def test_the_box_says_how_much_the_shoe_has_done(client, conn):
    shoe_id = add_shoe(conn, start="600", as_of="2026-11-30")
    add_run(conn, 1, "2026-12-01", distance=10000.0)
    shoes.set_run_shoe(conn, 1, shoe_id)
    page = text_of(client.get("/activities/1"))
    assert "Pegasus has done 610 km of 650" in page
    assert "not added again" not in page


def test_a_run_inside_the_starting_mileage_says_it_is_not_added_again(client, conn):
    shoe_id = add_shoe(conn, as_of="2026-11-30")
    add_run(conn, 1, "2026-11-30")
    shoes.set_run_shoe(conn, 1, shoe_id)
    assert "not added again" in text_of(client.get("/activities/1"))


def test_choosing_a_shoe_saves_it_and_goes_back_to_the_run(client, conn):
    shoe_id = add_shoe(conn, default=False)
    add_run(conn, 1, "2026-12-01")
    response = client.post(
        "/activities/1/shoe", data={"shoe_id": str(shoe_id)}, follow_redirects=False
    )
    assert (response.status_code, response.headers["location"]) == (303, "/activities/1")
    assert shoes.shoe_of(conn, 1) == shoe_id


def test_choosing_a_shoe_with_htmx_answers_with_just_the_box(client, conn):
    shoe_id = add_shoe(conn, default=False)
    add_run(conn, 1, "2026-12-01")
    response = client.post("/activities/1/shoe", data={"shoe_id": str(shoe_id)}, headers=HTMX)
    assert response.status_code == 200
    assert response.text.lstrip().startswith("<form") and 'id="shoe-box"' in response.text
    assert "<html" not in response.text and "Saved." in response.text
    assert shoes.shoe_of(conn, 1) == shoe_id


def test_choosing_no_shoe_clears_it(client, conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    client.post("/activities/1/shoe", data={"shoe_id": ""})
    assert shoes.shoe_of(conn, 1) is None


def test_moving_a_run_to_another_shoe_moves_its_kilometres(client, conn):
    old = add_shoe(conn, "Old", start="300", default=False)
    new = add_shoe(conn, "New", start="0", default=True)
    add_run(conn, 1, "2026-12-01", distance=12000.0)
    shoes.set_run_shoe(conn, 1, old)
    client.post("/activities/1/shoe", data={"shoe_id": str(new)})
    page = text_of(client.get("/shoes"))
    assert "300 of 650 km" in page and "12 of 650 km" in page


@pytest.mark.parametrize("choice", ["999", "abc", "-1", str(2**70)])
def test_a_bad_choice_is_refused_with_a_message_and_changes_nothing(client, conn, choice):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    for headers in ({}, HTMX):
        page = client.post("/activities/1/shoe", data={"shoe_id": choice}, headers=headers)
        assert page.status_code == 200
        assert 'role="alert"' in page.text
        assert shoes.shoe_of(conn, 1) == shoe_id


def test_a_retired_shoe_cannot_be_chosen(client, conn):
    first = add_shoe(conn, "First", default=True)
    retired = add_shoe(conn, "Gone", default=False)
    conn.execute("UPDATE shoes SET retired_on = '2026-12-01' WHERE id = ?", (retired,))
    conn.commit()
    add_run(conn, 1, "2026-12-02")
    shoes.set_run_shoe(conn, 1, first)
    page = client.post("/activities/1/shoe", data={"shoe_id": str(retired)})
    assert "is retired" in page.text
    assert shoes.shoe_of(conn, 1) == first


def test_a_shoe_cannot_be_set_on_a_ride_or_a_missing_activity(client, conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01", type_key="cycling", is_run=0)
    assert client.post("/activities/1/shoe", data={"shoe_id": str(shoe_id)}).status_code == 400
    assert client.post("/activities/404/shoe", data={"shoe_id": str(shoe_id)}).status_code == 404
    assert client.post(f"/activities/{2**70}/shoe", data={"shoe_id": "1"}).status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM activity_shoes").fetchone()[0] == 0


def test_saving_the_notes_does_not_touch_the_shoe(client, conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    client.post("/activities/1/enrichments", data={"notes": "felt fine"})
    assert shoes.shoe_of(conn, 1) == shoe_id


# ---------------------------------------------------------------- the list, the home page, settings


def test_the_run_list_names_the_shoe(client, conn):
    shoe_id = add_shoe(conn, "Pegasus")
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    shoes.set_run_shoe(conn, 1, shoe_id)
    page = text_of(client.get("/runs"))
    assert page.count("Pegasus") == 1  # only the run that has it


def test_the_home_page_says_when_a_shoe_is_nearly_worn_out(client, conn):
    add_run(conn, 1, "2026-12-01")
    add_shoe(conn, "Worn", start="600")
    page = text_of(client.get("/"))
    assert "Worn has done 600 of 650 km" in page and "nearly time to replace it" in page


def test_the_home_page_says_so_when_a_shoe_is_past_its_limit(client, conn):
    add_run(conn, 1, "2026-12-01")
    add_shoe(conn, "Over", start="700")
    assert "past the distance you set" in text_of(client.get("/"))


def test_the_home_page_is_quiet_for_a_fresh_shoe_and_a_retired_one(client, conn):
    add_run(conn, 1, "2026-12-01")
    add_shoe(conn, "Fresh", start="100", default=True)
    retired = add_shoe(conn, "Old", start="700", default=False)
    conn.execute("UPDATE shoes SET retired_on = '2026-11-01' WHERE id = ?", (retired,))
    conn.commit()
    page = text_of(client.get("/"))
    assert "has done" not in page


def test_settings_points_to_the_shoes(client):
    assert 'href="/shoes"' in client.get("/settings").text
