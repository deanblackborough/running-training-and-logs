"""Limits and fixed points: typed in Settings, shown to Claude in the pack (M11, plan D53).

The runner's own caps on their training and the days and routines they have to plan around were
only in a chat, so a plan could not respect them. Dated lines drop out of the pack once the date
has passed. Every value here is made up.
"""

import html
import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

import seed
from runlog import profile
from runlog.export import build_pack, load_prompt, render_json, render_markdown
from runlog.profile import FixedPoint, ProfileError, parse_fixed_points, save_plan
from runlog.web.app import create_app

TODAY = date(2026, 12, 1)  # a Tuesday


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def stored(conn):
    return {
        r["key"]: (r["value"], r["source"])
        for r in conn.execute(
            "SELECT key, value, source FROM profile WHERE key IN ('limits', 'fixed_points')"
        )
    }


def pack_of(conn, **choice):
    return build_pack(conn, today=TODAY, **(choice or {"weeks": 2}))


def textarea(page, name):
    match = re.search(rf'<textarea name="{name}"[^>]*>(.*?)</textarea>', page, re.S)
    return html.unescape(match.group(1))


# ---------------------------------------------------------------- reading the fixed points


def test_a_line_with_a_date_is_a_dated_point():
    (point,) = parse_fixed_points("2026-12-03 Dentist at five")
    assert point == FixedPoint(date(2026, 12, 3), date(2026, 12, 3), "Dentist at five")


def test_a_range_has_a_first_and_a_last_day():
    (point,) = parse_fixed_points("2026-12-03 to 2026-12-05 Away, no running")
    assert (point.first_day, point.last_day) == (date(2026, 12, 3), date(2026, 12, 5))
    assert point.text == "Away, no running"


def test_a_line_with_no_date_is_standing():
    (point,) = parse_fixed_points("Office days are Monday and Wednesday")
    assert point == FixedPoint(None, None, "Office days are Monday and Wednesday")


@pytest.mark.parametrize(
    "line", ["2026-12-03: Dentist", "2026-12-03 - Dentist", "2026-12-03,  Dentist"]
)
def test_a_separator_after_the_date_is_dropped(line):
    assert parse_fixed_points(line)[0].text == "Dentist"


def test_lines_blank_lines_and_spaces(conn):
    points = parse_fixed_points("\n  2026-12-03    Dentist   at five \n\n   \nStanding   thing\n")
    assert [p.text for p in points] == ["Dentist at five", "Standing thing"]


def test_the_word_to_is_not_case_sensitive():
    (point,) = parse_fixed_points("2026-12-03 TO 2026-12-04 Away")
    assert point.last_day == date(2026, 12, 4)


def test_a_date_inside_the_text_does_not_make_a_line_dated():
    (point,) = parse_fixed_points("Back on 2026-12-03 from the trip")
    assert point.first_day is None


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("2026-13-45 Dentist", "line 1: 2026-13-45 isn't a real date."),
        ("2026-02-30 Dentist", "line 1: 2026-02-30 isn't a real date."),
        ("2026-12-3 Dentist", "line 1: write the date in full, like 2026-12-03."),
        ("2026-1-03 Dentist", "line 1: write the date in full, like 2026-12-03."),
        ("2026-12-05 to 2026-12-03 Away", "line 1: the last day is before the first."),
        ("2026-12-03", "line 1: say what is on 2026-12-03."),
        ("2026-12-03 : ", "line 1: say what is on 2026-12-03."),
        ("2026-12-03 to 2026-12-05", "line 1: say what is on 2026-12-03 to 2026-12-05."),
        ("2026-12-03 to 2026-02-31 Away", "line 1: 2026-02-31 isn't a real date."),
    ],
)
def test_a_line_that_starts_like_a_date_but_cannot_be_read_is_refused(line, message):
    with pytest.raises(ProfileError) as refused:
        parse_fixed_points(line)
    assert str(refused.value) == message


def test_the_message_names_the_line_counting_blank_lines():
    with pytest.raises(ProfileError, match="line 3: 2026-13-01 isn't a real date"):
        parse_fixed_points("Standing\n\n2026-13-01 Dentist")


def test_when_not_strict_a_bad_line_is_kept_as_a_standing_one():
    points = parse_fixed_points("2026-13-45 Dentist\n2026-12-03 Fine", strict=False)
    assert [(p.first_day, p.text) for p in points] == [
        (None, "2026-13-45 Dentist"),
        (date(2026, 12, 3), "Fine"),
    ]


def test_a_past_line_is_past_only_when_its_last_day_is_before_today():
    single = FixedPoint(date(2026, 11, 30), date(2026, 11, 30), "x")
    ranged = FixedPoint(date(2026, 11, 28), date(2026, 12, 1), "x")
    standing = FixedPoint(None, None, "x")
    assert single.is_past(TODAY) and not ranged.is_past(TODAY) and not standing.is_past(TODAY)
    assert not FixedPoint(date(2026, 12, 1), date(2026, 12, 1), "x").is_past(TODAY)  # today


def test_the_current_points_are_the_dated_ones_soonest_first_then_the_standing_ones():
    text = (
        "Standing one\n"
        "2026-12-10 Later\n"
        "2026-11-20 Gone\n"
        "2026-12-02 to 2026-12-03 Trip\n"
        "2026-12-02 Same start, shorter\n"
        "Standing two\n"
        "2026-12-01 Today"
    )
    current = profile.current_fixed_points(text, TODAY)
    assert [p.text for p in current] == [
        "Today", "Same start, shorter", "Trip", "Later", "Standing one", "Standing two",
    ]  # fmt: skip


# ---------------------------------------------------------------- saving


def test_saving_stores_both_texts_as_typed_and_as_yours(conn):
    save_plan(conn, {"limits": "  Up to 30 km a week\r\nLong run up to 14 km ",
                     "fixed_points": "2026-12-03 Dentist\nOffice days are Monday"})  # fmt: skip
    assert stored(conn) == {
        "limits": ("Up to 30 km a week\nLong run up to 14 km", "user"),
        "fixed_points": ("2026-12-03 Dentist\nOffice days are Monday", "user"),
    }


def test_a_blank_text_clears_that_value(conn):
    save_plan(conn, {"limits": "x", "fixed_points": "y"})
    save_plan(conn, {"limits": "   ", "fixed_points": "y"})
    assert set(stored(conn)) == {"fixed_points"}
    save_plan(conn, {})
    assert stored(conn) == {}


@pytest.mark.parametrize(
    ("key", "label"), [("limits", "My limits"), ("fixed_points", "Fixed points")]
)
def test_a_text_that_is_too_long_is_refused_and_nothing_at_all_is_saved(conn, key, label):
    save_plan(conn, {"limits": "kept", "fixed_points": "kept too"})
    with pytest.raises(ProfileError, match=f"{label}: keep it under 2000 characters"):
        save_plan(conn, {"limits": "changed", "fixed_points": "changed", key: "x" * 2001})
    assert stored(conn) == {"limits": ("kept", "user"), "fixed_points": ("kept too", "user")}


def test_exactly_the_longest_text_is_accepted(conn):
    save_plan(conn, {"limits": "x" * 2000})
    assert len(stored(conn)["limits"][0]) == 2000


def test_a_date_that_cannot_be_read_refuses_the_whole_form_with_its_line(conn):
    save_plan(conn, {"limits": "kept"})
    with pytest.raises(ProfileError) as refused:
        save_plan(conn, {"limits": "changed", "fixed_points": "Fine\n2026-13-45 Dentist"})
    assert str(refused.value) == "Fixed points, line 2: 2026-13-45 isn't a real date."
    assert stored(conn) == {"limits": ("kept", "user")}


def test_saving_this_form_leaves_the_other_settings_alone(conn):
    profile.set_value(conn, "about_me", "Goals.", "user")
    profile.set_value(conn, "max_hr", "180", "user")
    conn.commit()
    save_plan(conn, {"limits": "x"})
    values = profile.all_values(conn)
    assert (values["about_me"], values["max_hr"]) == ("Goals.", "180")


def test_saving_the_about_form_leaves_limits_and_fixed_points_alone(conn):
    save_plan(conn, {"limits": "x", "fixed_points": "y"})
    profile.save_about(conn, {"about_me": "Goals."})
    assert stored(conn) == {"limits": ("x", "user"), "fixed_points": ("y", "user")}


# ---------------------------------------------------------------- the Settings page


def test_settings_has_a_section_for_them_after_about_you_and_before_the_athlete(client, conn):
    page = html.unescape(client.get("/settings").text)
    assert "<h2>Limits and fixed points</h2>" in page
    assert 'action="/settings/limits"' in page
    assert (textarea(page, "limits"), textarea(page, "fixed_points")) == ("", "")
    assert (
        "2026-12-03 to 2026-12-05" in page
        and "drops out of the pack when the date has passed" in page
    )
    assert page.index("About you and your training") < page.index("Limits and fixed points")
    assert page.index("Limits and fixed points") < page.index("<h2>Athlete profile</h2>")


def test_saving_stores_it_and_shows_it_again(client, conn):
    response = client.post(
        "/settings/limits",
        data={"limits": "Up to 30 km a week", "fixed_points": "2026-12-03 Dentist\nSome routine"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == "/settings?saved=limits"
    page = client.get("/settings?saved=limits").text
    assert "Saved." in page
    assert textarea(page, "limits") == "Up to 30 km a week"
    assert textarea(page, "fixed_points").splitlines() == ["2026-12-03 Dentist", "Some routine"]


def test_a_bad_date_shows_the_page_again_with_what_was_typed_and_saves_nothing(client, conn):
    client.post("/settings/limits", data={"limits": "kept"})
    response = client.post(
        "/settings/limits",
        data={"limits": "typed", "fixed_points": "Fine\n2026-02-30 Dentist"},
    )
    assert response.status_code == 200
    assert "Fixed points, line 2: 2026-02-30 isn&#39;t a real date." in response.text
    assert textarea(response.text, "limits") == "typed"
    assert textarea(response.text, "fixed_points") == "Fine\n2026-02-30 Dentist"
    assert stored(conn) == {"limits": ("kept", "user")}


def test_what_you_type_is_escaped_and_cannot_break_out_of_the_page(client, conn):
    nasty = "</textarea><script>alert(1)</script><b>bold</b>"
    client.post("/settings/limits", data={"limits": nasty, "fixed_points": nasty})
    page = client.get("/settings").text
    assert "<script>alert(1)</script>" not in page and "<b>bold</b>" not in page
    assert textarea(page, "limits") == nasty and textarea(page, "fixed_points") == nasty


def test_the_boxes_stop_at_the_same_limit_as_the_server(client):
    page = client.get("/settings").text
    for name in ("limits", "fixed_points"):
        assert re.search(rf'<textarea name="{name}"[^>]*maxlength="2000"', page)


def test_it_is_protected_from_other_origins(client, conn):
    response = client.post(
        "/settings/limits", data={"limits": "x"}, headers={"Origin": "http://evil.example"}
    )
    assert response.status_code == 403 and stored(conn) == {}


def test_the_page_says_how_many_dated_lines_are_already_past(client, conn):
    old = "2020-01-01 Long gone\n2020-02-02 to 2020-02-03 Also gone\n2999-01-01 Far ahead\nStanding"
    client.post("/settings/limits", data={"fixed_points": old})
    page = " ".join(html.unescape(client.get("/settings").text).split())
    assert "2 dated lines above are in the past, so they are no longer in the pack." in page


def test_one_past_line_is_said_in_the_singular_and_none_says_nothing(client, conn):
    client.post("/settings/limits", data={"fixed_points": "2020-01-01 Gone\n2999-01-01 Ahead"})
    page = " ".join(html.unescape(client.get("/settings").text).split())
    assert "1 dated line above is in the past, so it is no longer in the pack." in page
    client.post("/settings/limits", data={"fixed_points": "2999-01-01 Ahead"})
    assert "in the past" not in client.get("/settings").text


# ---------------------------------------------------------------- in the pack


def with_plan(conn, **texts):
    seed.add_run(conn, 1, "2026-11-30")
    seed.set_profile(conn, **texts)


def test_a_pack_with_neither_has_neither_section(conn):
    seed.add_run(conn, 1, "2026-11-30")
    text = render_markdown(pack_of(conn))
    assert "Limits the runner has set" not in text and "Fixed points to plan around" not in text
    pack = pack_of(conn)
    assert (pack.limits, pack.fixed_points) == ([], [])


def test_limits_are_listed_as_typed_one_per_line(conn):
    with_plan(conn, limits="Up to 30 km a week\n\n  Long run   up to 14 km  ")
    text = render_markdown(pack_of(conn))
    assert "## Limits the runner has set\n- Up to 30 km a week\n- Long run up to 14 km\n\n" in text


def test_the_fixed_points_are_dated_ones_soonest_first_then_standing(conn):
    with_plan(
        conn,
        fixed_points=(
            "Office days are Monday\n2026-12-10 Later\n2026-12-03 to 2026-12-04 Away\n"
            "2026-12-02 Dentist"
        ),
    )
    text = render_markdown(pack_of(conn))
    assert (
        "## Fixed points to plan around\n"
        "- Wed 2026-12-02: Dentist\n"
        "- Thu 2026-12-03 to Fri 2026-12-04: Away\n"
        "- Thu 2026-12-10: Later\n"
        "- Office days are Monday\n\n"
    ) in text


def test_a_dated_line_drops_out_the_day_after_its_last_day(conn):
    with_plan(
        conn, fixed_points="2026-11-30 Yesterday\n2026-12-01 Today\n2026-11-29 to 2026-11-30 Trip"
    )
    assert [p.text for p in pack_of(conn).fixed_points] == ["Today"]


def test_a_range_that_has_started_is_still_there(conn):
    with_plan(conn, fixed_points="2026-11-29 to 2026-12-02 Away")
    (point,) = pack_of(conn).fixed_points
    assert (point.first_day, point.last_day) == ("2026-11-29", "2026-12-02")


def test_when_every_dated_line_is_past_and_there_is_nothing_else_there_is_no_section(conn):
    with_plan(conn, fixed_points="2020-01-01 Gone")
    assert "Fixed points to plan around" not in render_markdown(pack_of(conn))


def test_a_line_that_cannot_be_read_never_stops_a_pack_being_made(conn):
    seed.add_run(conn, 1, "2026-11-30")
    conn.execute("INSERT INTO profile (key, value, source) VALUES ('fixed_points', ?, 'user')",
                 ("2026-13-45 Edited by hand\n2026-12-03 Fine",))  # fmt: skip
    conn.commit()
    assert [p.text for p in pack_of(conn).fixed_points] == ["Fine", "2026-13-45 Edited by hand"]


def test_the_section_comes_after_the_training_phase_and_before_the_guide(conn):
    with_plan(conn, limits="x", fixed_points="y", about_me="Goals.", current_phase="base")
    headings = [
        line for line in render_markdown(pack_of(conn)).splitlines() if line.startswith("## ")
    ]
    assert headings[:5] == [
        "## About the runner",
        "## Training phase",
        "## Limits the runner has set",
        "## Fixed points to plan around",
        "## How to read this pack",
    ]


def test_the_guide_explains_each_only_when_it_is_there(conn):
    seed.add_run(conn, 1, "2026-11-30")
    guide = " ".join(pack_of(conn).reading_guide)
    assert "Limits are the runner's own caps" not in guide and "Fixed points are days" not in guide
    seed.set_profile(conn, limits="x")
    guide = " ".join(pack_of(conn).reading_guide)
    assert "Limits are the runner's own caps on their training, exactly as they typed them" in guide
    assert "Fixed points are days" not in guide
    seed.set_profile(conn, fixed_points="y")
    guide = " ".join(pack_of(conn).reading_guide)
    assert "Fixed points are days and routines the runner has to plan around" in guide
    assert "a line with no date is standing" in guide


def test_the_json_carries_both(conn):
    with_plan(conn, limits="One\nTwo", fixed_points="2026-12-03 to 2026-12-04 Away\nStanding")
    data = json.loads(render_json(pack_of(conn)))
    assert data["limits"] == ["One", "Two"]
    assert data["fixed_points"] == [
        {"first_day": "2026-12-03", "last_day": "2026-12-04", "text": "Away"},
        {"first_day": None, "last_day": None, "text": "Standing"},
    ]


def test_the_pack_is_the_same_whatever_the_window(conn):
    with_plan(conn, limits="x", fixed_points="2026-12-03 Dentist")
    for choice in ({"last": 1}, {"weeks": 8}, {"since": date(2026, 11, 25)}):
        pack = pack_of(conn, **choice)
        assert pack.limits == ["x"] and [p.text for p in pack.fixed_points] == ["Dentist"]


def test_the_export_page_carries_them(client, conn):
    seed.add_run(conn, 1, "2026-11-30")
    client.post(
        "/settings/limits",
        data={"limits": "Up to 30 km a week", "fixed_points": "2999-01-01 Far ahead"},
    )
    page = html.unescape(client.get("/export?by=last&last=1&prompt=none").text)
    assert "## Limits the runner has set\n- Up to 30 km a week" in page
    assert "## Fixed points to plan around\n- Tue 2999-01-01: Far ahead" in page


# ---------------------------------------------------------------- the requests in front of the pack


@pytest.mark.parametrize("name", ["analysis", "plan"])
def test_both_requests_say_to_respect_the_limits_and_the_fixed_points(name):
    text = load_prompt(name)
    assert 'If the pack has "Limits the runner has set"' in text
    assert 'If it has "Fixed points to plan around"' in text
    assert "plan around them" in text
