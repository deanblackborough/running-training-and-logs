"""The pages, end to end: requests go in through the web app and the database is checked after."""

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from runlog import profile
from runlog.web.app import create_app

HTMX = {"HX-Request": "true"}


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def add_run(conn, activity_id, day="2026-11-10", *, hour=7, type_key="running", is_run=1,
            name="Synthetic run", distance=8000.0, duration=2700.0, avg_hr=150, **extra):  # fmt: skip
    """Insert a made-up activity. Extra keyword arguments set other columns (watch_feel...)."""
    columns = {
        "garmin_activity_id": activity_id,
        "start_time_utc": f"{day}T{hour:02d}:30:00Z",
        "local_date": day,
        "type": type_key,
        "is_run": is_run,
        "garmin_name": name,
        "distance_m": distance,
        "duration_s": duration,
        "avg_hr": avg_hr,
        "max_hr": 170,
        **extra,
    }
    conn.execute(
        f"INSERT INTO activities ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        list(columns.values()),
    )
    conn.commit()


def add_laps(conn, activity_id, *laps):
    for index, (distance, seconds, partial) in enumerate(laps):
        conn.execute(
            "INSERT INTO laps (activity_id, lap_index, distance_m, duration_s, avg_hr, avg_cadence,"
            " elev_gain_m, is_partial) VALUES (?, ?, ?, ?, 140, 161.0, 5, ?)",
            (activity_id, index, distance, seconds, int(partial)),
        )
    conn.commit()


def type_ids(conn):
    return {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM enrichment_types")}


def saved(conn, activity_id):
    return {
        r["key"]: (r["value_num"], r["value_text"], r["note"])
        for r in conn.execute(
            "SELECT t.key, e.value_num, e.value_text, e.note FROM enrichments e"
            " JOIN enrichment_types t ON t.id = e.type_id WHERE e.activity_id = ?",
            (activity_id,),
        )
    }


def save_form(client, conn, activity_id, headers=None, **values):
    """Post the notes form. Values are given by type key: feel='3', feel_note='x', title='...'."""
    ids = type_ids(conn)
    data = {}
    for key, value in values.items():
        name, _, kind = key.partition("__")
        data[f"{'note' if kind == 'note' else 'value'}_{ids[name]}"] = value
    return client.post(f"/activities/{activity_id}/enrichments", data=data, headers=headers or {})


def set_start_date(conn, day="2026-11-01"):
    profile.set_value(conn, profile.ENRICHMENT_START_DATE, day, "user")
    conn.commit()


# ---------------------------------------------------------------- the run list


def test_an_empty_list_says_how_to_load_data(client):
    response = client.get("/")
    assert "Nothing here yet" in response.text and "runlog fetch" in response.text


def test_runs_are_listed_newest_first_with_their_numbers(client, conn):
    add_run(conn, 1, "2026-11-10", name="Older run")
    add_run(conn, 2, "2026-11-12", name="Newer run", distance=8000.0, duration=2700.0, avg_hr=151)
    text = client.get("/").text
    assert re.findall(r'<span class="run-title">([^<]+)</span>', text) == ["Newer run", "Older run"]
    assert "8.00 km · 45:00 · 5:38 /km · HR 151" in text
    assert "Thu 12 Nov 2026" in text


def test_other_activities_are_muted_and_never_get_a_pace_or_a_badge(client, conn):
    set_start_date(conn)
    add_run(conn, 1, "2026-11-12", type_key="walking", is_run=0, name="Evening walk")
    text = client.get("/").text
    assert 'class="run other"' in text
    assert "/km" not in text
    assert "Needs notes" not in text


def test_the_needs_notes_badge_follows_the_start_date_and_saved_values(client, conn):
    set_start_date(conn, "2026-11-10")
    add_run(conn, 1, "2026-11-09", name="Before the start date")
    add_run(conn, 2, "2026-11-10", name="On the start date")
    add_run(conn, 3, "2026-11-11", name="Already has notes")
    add_run(conn, 4, "2026-11-12", type_key="walking", is_run=0, name="A walk")
    save_form(client, conn, 3, feel="3")

    html = client.get("/").text
    items = {
        m.group(1): m.group(0)
        for m in re.finditer(
            r'<li class="run[^"]*">.*?<span class="run-title">([^<]+)</span>.*?</li>', html, re.S
        )
    }
    assert "Needs notes" not in items["Before the start date"]
    assert "Needs notes" in items["On the start date"]
    assert "Needs notes" not in items["Already has notes"]
    assert "Needs notes" not in items["A walk"]


def test_nothing_is_flagged_before_the_form_has_been_used(client, conn):
    add_run(conn, 1, "2026-11-12")
    text = client.get("/").text
    assert "Needs notes" not in text
    assert "No run is flagged as needing notes yet" in text


def test_a_title_replaces_the_garmin_name_and_ratings_show_as_chips(client, conn):
    add_run(conn, 1, "2026-11-12", name="Garmin's name")
    save_form(
        client, conn, 1, title="Hill reps by the canal", feel="3", rpe="6", notes="stiff", back="0"
    )
    text = client.get("/").text
    assert '<span class="run-title">Hill reps by the canal</span>' in text
    assert "Garmin&#39;s name" in text  # still shown, in smaller text
    for chip in ("feel 3", "rpe 6", "back 0", ">notes<"):
        assert chip in text
    assert "achilles" not in text  # nothing recorded: no chip, and certainly not "achilles 0"


def test_the_runs_only_filter(client, conn):
    add_run(conn, 1, "2026-11-12", name="A run")
    add_run(conn, 2, "2026-11-13", type_key="walking", is_run=0, name="A walk")
    assert "A walk" in client.get("/").text
    filtered = client.get("/?show=runs").text
    assert "A run" in filtered and "A walk" not in filtered


def test_the_list_is_paged(client, conn):
    first = date(2026, 1, 1)
    for number in range(45):
        add_run(
            conn,
            number + 1,
            (first + timedelta(days=number)).isoformat(),
            name=f"Run number {number + 1}",
        )
    page_one = client.get("/").text
    assert page_one.count('<li class="run') == 40
    assert "Older →" in page_one and "Newer" not in page_one
    assert "Run number 45" in page_one and "Run number 5<" not in page_one

    page_two = client.get("/?page=2").text
    assert page_two.count('<li class="run') == 5
    assert "← Newer" in page_two and "Older →" not in page_two
    assert "Run number 5<" in page_two


def test_a_silly_page_number_shows_the_first_page(client, conn):
    add_run(conn, 1)
    assert "Synthetic run" in client.get("/?page=0").text
    assert "Synthetic run" in client.get("/?page=-3").text


# ---------------------------------------------------------------- one run


def test_an_unknown_run_is_a_404(client):
    assert client.get("/activities/999").status_code == 404


def test_the_run_page_shows_the_numbers_and_the_laps(client, conn):
    add_run(conn, 1, "2026-11-12", name="Long run", aerobic_training_effect=3.1,
            anaerobic_training_effect=0.4, training_load=120.0, avg_cadence=160.6, elev_gain_m=55.0)  # fmt: skip
    add_laps(conn, 1, (1000.0, 371.0, False), (1000.0, 382.0, False), (9.0, 4.0, True))
    text = client.get("/activities/1").text
    for expected in ("Long run", "Thu 12 Nov 2026", "8.00 km", "45:00", "5:38 /km", "161 steps/min",
                     "55 m", "3.1 aerobic, 0.4 anaerobic", "Training load"):  # fmt: skip
        assert expected in text, expected
    assert text.count("<td>6:11 /km</td>") == 1  # lap 1
    assert '<tr class="partial"' in text  # the leftover final lap is marked
    assert "<td>0.01 km</td><td>0:04</td>\n              <td>–</td>" in text  # no pace for 9 m


def test_a_walk_has_no_laps_or_pace(client, conn):
    add_run(conn, 1, type_key="walking", is_run=0)
    add_laps(conn, 1, (1000.0, 600.0, False))  # even if laps were somehow there
    text = client.get("/activities/1").text
    assert "<h2>Laps</h2>" not in text and "Pace" not in text


def test_the_form_has_the_default_fields_with_buttons_for_each_scale(client, conn):
    add_run(conn, 1)
    ids = type_ids(conn)
    text = client.get("/activities/1").text
    for key in ("title", "notes", "feel", "rpe", "back", "achilles"):
        assert f'id="field-{ids[key]}"' in text, key
    feel = re.search(
        rf'<fieldset class="field" id="field-{ids["feel"]}">(.*?)</fieldset>', text, re.S
    ).group(1)
    assert [int(v) for v in re.findall(r'type="radio" name="value_\d+" value="(\d+)"', feel)] == [
        1,
        2,
        3,
        4,
        5,
    ]
    assert 'value=""' in feel  # the dash: not recorded
    assert "0 = no pain, 10 = unable to run" in text


def test_the_watchs_values_are_suggested_until_saved(client, conn):
    add_run(conn, 1, watch_feel=50, watch_rpe=40)
    text = client.get("/activities/1").text
    ids = type_ids(conn)
    assert f'name="value_{ids["feel"]}" value="3" checked' in text
    assert f'name="value_{ids["rpe"]}" value="4" checked' in text
    assert text.count("From your watch. Save to keep it.") == 2

    save_form(client, conn, 1, feel="3", rpe="4")
    assert saved(conn, 1)["feel"] == (3.0, None, None)  # saved only because the form was saved
    assert "From your watch" not in client.get("/activities/1").text


def test_no_suggestion_when_the_watch_recorded_nothing(client, conn):
    add_run(conn, 1)
    assert "From your watch" not in client.get("/activities/1").text


# ---------------------------------------------------------------- saving notes


def test_saving_with_htmx_returns_just_the_form_and_saves(client, conn):
    add_run(conn, 1)
    response = save_form(
        client, conn, 1, headers=HTMX, feel="3", feel__note="from km 5", back="0", title="Hill reps"
    )
    assert response.status_code == 200
    assert "<html" not in response.text and 'id="enrichment-form"' in response.text
    assert "Saved." in response.text
    assert saved(conn, 1) == {
        "feel": (3.0, None, "from km 5"),
        "back": (0.0, None, None),
        "title": (None, "Hill reps", None),
    }


def test_the_saved_values_are_selected_when_the_page_is_opened_again(client, conn):
    add_run(conn, 1)
    save_form(client, conn, 1, feel="4", feel__note="strong finish")
    text = client.get("/activities/1").text
    ids = type_ids(conn)
    assert f'name="value_{ids["feel"]}" value="4" checked' in text
    assert 'value="strong finish"' in text


def test_saving_without_javascript_redirects_back_to_the_page(client, conn):
    add_run(conn, 1)
    data = {f"value_{type_ids(conn)['feel']}": "3"}
    response = client.post("/activities/1/enrichments", data=data, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/activities/1"
    assert saved(conn, 1)["feel"] == (3.0, None, None)


def test_a_bad_value_saves_nothing_and_shows_what_was_typed(client, conn):
    add_run(conn, 1)
    response = save_form(
        client, conn, 1, headers=HTMX, feel="9", back="2", notes="should not be saved"
    )
    assert response.status_code == 200  # htmx doesn't swap error codes
    assert "Choose a whole number from 1 to 5." in response.text
    assert "Some values need fixing. Nothing was saved." in response.text
    ids = type_ids(conn)
    feel = re.search(
        rf'<fieldset class="field has-error" id="field-{ids["feel"]}">(.*?)</fieldset>',
        response.text,
        re.S,
    )
    assert feel and " checked" not in feel.group(1)  # no button is selected for the invalid 9...
    assert "should not be saved" in response.text  # ...but the other typed values are kept
    assert saved(conn, 1) == {}
    assert profile.get_enrichment_start_date(conn) is None


def test_a_bad_value_without_javascript_shows_the_whole_page_again(client, conn):
    add_run(conn, 1)
    ids = type_ids(conn)
    response = client.post("/activities/1/enrichments", data={f"value_{ids['feel']}": "9"})
    assert response.status_code == 200 and "<html" in response.text
    assert "Choose a whole number from 1 to 5." in response.text
    assert "hx-swap-oob" not in response.text  # those elements are only for htmx


def test_clearing_a_field_removes_the_value(client, conn):
    add_run(conn, 1)
    save_form(client, conn, 1, feel="3", back="2")
    save_form(client, conn, 1, feel="", back="2")
    assert list(saved(conn, 1)) == ["back"]


def test_fields_not_on_the_form_are_left_alone(client, conn):
    add_run(conn, 1)
    save_form(client, conn, 1, feel="3", back="2")
    save_form(client, conn, 1, title="Only the title")
    assert set(saved(conn, 1)) == {"feel", "back", "title"}


def test_unknown_fields_in_the_post_are_ignored(client, conn):
    add_run(conn, 1)
    client.post("/activities/1/enrichments", data={"value_9999": "5", "evil": "x"})
    assert saved(conn, 1) == {}


def test_saving_for_an_unknown_run_is_a_404(client):
    assert client.post("/activities/999/enrichments", data={}).status_code == 404


def test_the_first_save_sets_the_start_date_and_later_saves_keep_it(client, conn):
    add_run(conn, 1)
    before = date.today()
    save_form(client, conn, 1, feel="3")
    after = date.today()
    first = profile.get_enrichment_start_date(conn)
    assert first in (before, after)
    set_start_date(conn, "2026-01-01")
    save_form(client, conn, 1, feel="4")
    assert profile.get_enrichment_start_date(conn) == date(2026, 1, 1)


def test_saving_updates_the_title_and_the_badge_at_the_top_of_the_page(client, conn):
    set_start_date(conn, "2026-11-01")
    add_run(conn, 1, "2026-11-12", name="Garmin's name")
    assert "Needs notes" in client.get("/activities/1").text
    response = save_form(client, conn, 1, headers=HTMX, title="Hill reps")
    assert 'hx-swap-oob="true">Hill reps</h1>' in response.text
    assert "Garmin calls it: Garmin&#39;s name" in response.text
    assert 'id="needs-badge" hx-swap-oob="true"></span>' in response.text  # the badge is gone


def test_after_saving_there_is_a_link_to_the_next_run_needing_notes(client, conn):
    set_start_date(conn, "2026-11-01")
    add_run(conn, 1, "2026-11-10", name="Older run")
    add_run(conn, 2, "2026-11-12", name="Newer run")
    response = save_form(client, conn, 2, headers=HTMX, feel="3")
    assert 'href="/activities/1">Next run needing notes' in response.text
    last = save_form(client, conn, 1, headers=HTMX, feel="3")
    assert "Next run needing notes" not in last.text


def test_a_note_can_go_with_a_rating(client, conn):
    add_run(conn, 1)
    save_form(client, conn, 1, back="4", back__note="from km 5")
    assert saved(conn, 1)["back"] == (4.0, None, "from km 5")


# ---------------------------------------------------------------- "add another"


def make_type(client, **overrides):
    form = {
        "key": "hamstring",
        "label": "Hamstring",
        "value_kind": "scale",
        "scale_min": "0",
        "scale_max": "10",
    }
    form.update(overrides)
    return client.post("/types", data=form, follow_redirects=False)


def test_a_new_type_appears_on_every_runs_form_without_any_code_change(client, conn):
    add_run(conn, 1)
    make_type(client, show_by_default="1")
    ids = type_ids(conn)
    assert f'id="field-{ids["hamstring"]}"' in client.get("/activities/1").text
    save_form(client, conn, 1, hamstring="4")
    assert saved(conn, 1)["hamstring"] == (4.0, None, None)


def test_a_type_not_shown_by_default_is_offered_by_add_another(client, conn):
    add_run(conn, 1)
    make_type(client)  # "Show on every run's form" not ticked
    ids = type_ids(conn)
    text = client.get("/activities/1").text
    assert f'id="field-{ids["hamstring"]}"' not in text
    assert (
        f'<option id="add-option-{ids["hamstring"]}" value="{ids["hamstring"]}">Hamstring</option>'
        in text
    )

    field = client.get(f"/activities/1/field?type_id={ids['hamstring']}", headers=HTMX)
    assert field.status_code == 200
    assert f'id="field-{ids["hamstring"]}"' in field.text
    assert (
        f'id="add-option-{ids["hamstring"]}" hx-swap-oob="delete"' in field.text
    )  # no double adding

    save_form(client, conn, 1, hamstring="4")  # the added field is part of the form when posted
    assert saved(conn, 1)["hamstring"] == (4.0, None, None)
    text = client.get("/activities/1").text
    assert f'id="field-{ids["hamstring"]}"' in text  # now shown, because it has a value
    assert f'id="add-option-{ids["hamstring"]}"' not in text


def test_choosing_the_placeholder_does_nothing(client, conn):
    add_run(conn, 1)
    assert client.get("/activities/1/field?type_id=").status_code == 204
    assert client.get("/activities/1/field").status_code == 204
    assert client.get("/activities/1/field?type_id=abc").status_code == 204


def test_fields_that_cant_be_added_are_refused(client, conn):
    add_run(conn, 1)
    ids = type_ids(conn)
    save_form(client, conn, 1, feel="3")
    assert client.get("/activities/1/field?type_id=99999").status_code == 404  # no such type
    assert (
        client.get(f"/activities/1/field?type_id={ids['feel']}").status_code == 404
    )  # already has a value
    client.post(
        f"/types/{ids['back']}", data={"label": "Back", "scale_min": "0", "scale_max": "10"}
    )  # retired
    assert client.get(f"/activities/1/field?type_id={ids['back']}").status_code == 404
    assert client.get("/activities/999/field?type_id=1").status_code == 404


# ---------------------------------------------------------------- manage types


def test_the_types_page_lists_the_types_and_how_many_runs_use_each(client, conn):
    add_run(conn, 1)
    add_run(conn, 2)
    save_form(client, conn, 1, feel="3")
    save_form(client, conn, 2, feel="4", back="1")
    text = client.get("/types").text
    row = re.search(r"<tr[^>]*>\s*<td>How it felt</td>.*?</tr>", text, re.S).group(0)
    assert "<code>feel</code>" in row and "1 to 5" in row and "<td>2</td>" in row
    back = re.search(r"<tr[^>]*>\s*<td>Back</td>.*?</tr>", text, re.S).group(0)
    assert "<td>1</td>" in back


def test_adding_a_type_redirects_and_lists_it(client, conn):
    response = make_type(client, scale_hint="0 = no pain")
    assert response.status_code == 303 and response.headers["location"] == "/types?done=added"
    page = client.get("/types?done=added").text
    assert "Type added." in page and "<code>hamstring</code>" in page and "0 = no pain" in page


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"key": "feel"}, "already a type with the key"),
        ({"key": "Bad Key"}, "The key must start with a letter"),
        ({"scale_min": "5", "scale_max": "1"}, "bigger than the lowest"),
        ({"label": ""}, "Give it a name"),
    ],
)
def test_a_bad_new_type_shows_the_problem_and_keeps_what_was_typed(
    client, conn, overrides, message
):
    form = {
        "key": "hamstring",
        "label": "My label",
        "value_kind": "scale",
        "scale_min": "0",
        "scale_max": "10",
    }
    form.update(overrides)
    before = conn.execute("SELECT COUNT(*) FROM enrichment_types").fetchone()[0]

    response = client.post("/types", data=form)
    assert response.status_code == 200  # the form is shown again, not redirected
    assert message in response.text
    if form["label"]:
        assert 'value="My label"' in response.text  # what was typed is still there
    assert conn.execute("SELECT COUNT(*) FROM enrichment_types").fetchone()[0] == before


def test_editing_a_type(client, conn):
    ids = type_ids(conn)
    page = client.get(f"/types/{ids['back']}").text
    assert "Key <code>back</code>" in page and 'value="Back"' in page
    response = client.post(
        f"/types/{ids['back']}",
        data={
            "label": "Lower back",
            "scale_hint": "0 = fine",
            "scale_min": "0",
            "scale_max": "10",
            "active": "1",
            "sort_order": "5",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == "/types?done=saved"
    row = conn.execute(
        "SELECT label, scale_hint, sort_order, show_by_default, active FROM enrichment_types WHERE key = 'back'"
    ).fetchone()
    assert tuple(row) == ("Lower back", "0 = fine", 5, 0, 1)  # show_by_default wasn't ticked


def test_a_scale_with_data_is_locked_on_the_edit_page_and_on_the_server(client, conn):
    add_run(conn, 1)
    save_form(client, conn, 1, back="3")
    ids = type_ids(conn)
    page = client.get(f"/types/{ids['back']}").text
    assert "Locked, because runs already have values" in page
    assert '<input type="hidden" name="scale_min" value="0">' in page

    forged = client.post(
        f"/types/{ids['back']}", data={"label": "Back", "scale_min": "0", "scale_max": "5"}
    )
    assert "can&#39;t change once runs have values" in forged.text
    assert (
        conn.execute("SELECT scale_max FROM enrichment_types WHERE key = 'back'").fetchone()[0]
        == 10
    )

    same = client.post(
        f"/types/{ids['back']}",
        data={"label": "Back", "scale_min": "0", "scale_max": "10", "active": "1"},
        follow_redirects=False,
    )
    assert same.status_code == 303


def test_a_scale_without_data_can_be_edited(client, conn):
    ids = type_ids(conn)
    page = client.get(f"/types/{ids['achilles']}").text
    assert 'name="scale_max" inputmode="numeric" value="10"' in page
    client.post(
        f"/types/{ids['achilles']}",
        data={"label": "Achilles", "scale_min": "0", "scale_max": "5", "active": "1"},
    )
    assert (
        conn.execute("SELECT scale_max FROM enrichment_types WHERE key = 'achilles'").fetchone()[0]
        == 5
    )


def test_a_retired_type_disappears_from_forms_but_keeps_its_data(client, conn):
    add_run(conn, 1)
    add_run(conn, 2)
    save_form(client, conn, 1, back="3")
    ids = type_ids(conn)
    client.post(
        f"/types/{ids['back']}",
        data={"label": "Back", "scale_min": "0", "scale_max": "10", "show_by_default": "1"},
    )  # 'active' unticked
    with_value = client.get("/activities/1").text
    assert f'id="field-{ids["back"]}"' in with_value and "retired" in with_value
    assert f'id="field-{ids["back"]}"' not in client.get("/activities/2").text
    assert saved(conn, 1)["back"] == (3.0, None, None)
    save_form(
        client, conn, 2, back="5"
    )  # a forged post for a retired type with no value is ignored
    assert "back" not in saved(conn, 2)


def test_unknown_types_are_a_404(client):
    assert client.get("/types/999").status_code == 404
    assert client.post("/types/999", data={"label": "x"}).status_code == 404


# ---------------------------------------------------------------- settings


def test_the_settings_page_shows_and_saves_the_start_date(client, conn):
    assert 'value=""' in client.get("/settings").text
    response = client.post(
        "/settings", data={"enrichment_start_date": "2026-11-22"}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"] == "/settings?saved=true"
    assert profile.get_enrichment_start_date(conn) == date(2026, 11, 22)
    page = client.get("/settings?saved=true").text
    assert 'value="2026-11-22"' in page and "Saved." in page


@pytest.mark.parametrize("bad", ["", "tomorrow", "2026-13-45", "22/11/2026"])
def test_a_bad_start_date_is_refused(client, conn, bad):
    response = client.post("/settings", data={"enrichment_start_date": bad})
    assert "Enter a date" in response.text
    assert profile.get_enrichment_start_date(conn) is None


# ---------------------------------------------------------------- security


def test_a_post_from_another_origin_is_refused_and_changes_nothing(client, conn):
    add_run(conn, 1)
    ids = type_ids(conn)
    for origin in ("http://evil.example", "http://localhost:9999", "https://localhost", "null"):
        response = client.post(
            "/activities/1/enrichments",
            data={f"value_{ids['feel']}": "3"},
            headers={"Origin": origin},
        )
        assert response.status_code == 403, origin
    assert saved(conn, 1) == {}


def test_the_same_origin_is_allowed(client, conn):
    add_run(conn, 1)
    ids = type_ids(conn)
    response = client.post(
        "/activities/1/enrichments",
        data={f"value_{ids['feel']}": "3"},
        headers={"Origin": "http://localhost"},
    )
    assert response.status_code == 200
    assert saved(conn, 1)["feel"] == (3.0, None, None)


def test_a_post_the_browser_marks_cross_site_is_refused_even_without_an_origin(client, conn):
    add_run(conn, 1)
    ids = type_ids(conn)
    data = {f"value_{ids['feel']}": "3"}
    assert (
        client.post(
            "/activities/1/enrichments", data=data, headers={"Sec-Fetch-Site": "cross-site"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/activities/1/enrichments", data=data, headers={"Sec-Fetch-Site": "same-site"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/activities/1/enrichments", data=data, headers={"Sec-Fetch-Site": "same-origin"}
        ).status_code
        == 200
    )


def test_every_kind_of_change_is_protected(client, conn):
    evil = {"Origin": "http://evil.example"}
    ids = type_ids(conn)
    assert (
        client.post(
            "/types", data={"key": "x", "label": "x", "value_kind": "text"}, headers=evil
        ).status_code
        == 403
    )
    assert (
        client.post(f"/types/{ids['back']}", data={"label": "Hacked"}, headers=evil).status_code
        == 403
    )
    assert (
        client.post(
            "/settings", data={"enrichment_start_date": "2020-01-01"}, headers=evil
        ).status_code
        == 403
    )
    assert (
        conn.execute("SELECT label FROM enrichment_types WHERE key = 'back'").fetchone()[0]
        == "Back"
    )
    assert profile.get_enrichment_start_date(conn) is None


def test_looking_at_pages_from_another_origin_is_not_blocked(client, conn):
    add_run(conn, 1)
    assert (
        client.get("/", headers={"Origin": "http://evil.example"}).status_code == 200
    )  # only changes are protected


def test_security_headers_are_on_every_response(client, conn):
    add_run(conn, 1)
    for path in ("/", "/activities/1", "/types", "/settings", "/healthz", "/static/app.css"):
        headers = client.get(path).headers
        policy = headers["content-security-policy"]
        assert (
            "default-src 'self'" in policy
            and "script-src 'self'" in policy
            and "frame-ancestors 'none'" in policy
        ), path
        assert (
            headers["x-content-type-options"] == "nosniff"
            and headers["referrer-policy"] == "same-origin"
        )


def test_no_page_needs_inline_scripts_or_styles_because_the_policy_forbids_them(client, conn):
    add_run(conn, 1)
    make_type(client)
    ids = type_ids(conn)
    for path in (
        "/",
        "/activities/1",
        "/types",
        f"/types/{ids['back']}",
        "/settings",
        f"/activities/1/field?type_id={ids['hamstring']}",
    ):
        html = client.get(path, headers=HTMX).text
        assert not re.search(r"<script(?![^>]*\bsrc=)", html), f"inline script on {path}"
        assert not re.search(r"<style", html), f"inline style tag on {path}"
        assert not re.search(r'\sstyle="', html), f"style attribute on {path}"
        assert not re.search(r"\son[a-z]+=", html), f"inline event handler on {path}"
        assert not re.search(r"https?://(?!localhost)", html), f"external address on {path}"


def test_the_front_end_files_are_served_by_the_app_itself(client):
    htmx = client.get("/static/htmx.min.js")
    assert htmx.status_code == 200 and htmx.text.startswith("var htmx=")
    css = client.get("/static/app.css")
    assert css.status_code == 200 and "color-scheme" in css.text
    assert client.get("/static/../pyproject.toml").status_code == 404  # no way out of the folder
    page = client.get("/").text
    assert '<script src="/static/htmx.min.js" defer></script>' in page
