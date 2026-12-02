"""The Auto, Light and Dark switch: a cookie the server reads, so the first paint is right.

The page's security policy allows no inline script, and a script in a file runs after the first
paint, so the choice is kept in a cookie and the server puts it on the page as `data-theme`.
"""

import html
import re

import pytest
from fastapi.testclient import TestClient

from runlog.config import load_settings
from runlog.web.app import STATIC_DIR, create_app
from runlog.web.pages import checked_next

CSS = (STATIC_DIR / "app.css").read_text()


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def page_theme(text: str) -> str | None:
    """The data-theme on the page's <html> tag, or None when it has none (Auto)."""
    tag = re.search(r"<html[^>]*>", text).group(0)
    found = re.search(r'data-theme="([^"]*)"', tag)
    return found.group(1) if found else None


def pressed(text: str) -> list[str]:
    """Which of the switch's buttons are pressed."""
    return re.findall(r'name="theme" value="(\w+)"[^>]*aria-pressed="true"', text)


# ---------------------------------------------------------------- what the page says


def test_with_no_choice_the_page_has_no_theme_and_auto_is_pressed(client):
    text = client.get("/").text
    assert page_theme(text) is None  # so the device's own setting decides
    assert pressed(text) == ["auto"]


@pytest.mark.parametrize("choice", ["light", "dark"])
def test_a_choice_is_put_on_the_page_and_its_button_is_pressed(client, choice):
    client.cookies.set("theme", choice)
    text = client.get("/").text
    assert page_theme(text) == choice and pressed(text) == [choice]


@pytest.mark.parametrize(
    "junk", ["", "auto", "blue", "DARK", '"><script>alert(1)</script>', "darker"]
)
def test_a_cookie_that_is_not_light_or_dark_is_the_same_as_none(client, junk):
    client.cookies.set("theme", junk)
    text = client.get("/").text
    assert page_theme(text) is None and pressed(text) == ["auto"]
    assert "alert(1)" not in text


def test_the_switch_has_three_buttons_in_a_labelled_group(client):
    text = client.get("/").text
    group = re.search(r'<form class="theme-switch"[^>]*>(.*?)</form>', text, re.S)
    assert 'role="group" aria-label="Colour theme"' in group.group(0)
    assert re.findall(r'name="theme" value="(\w+)"', group.group(1)) == ["auto", "light", "dark"]
    assert re.findall(r">(Auto|Light|Dark)</button>", group.group(1)) == ["Auto", "Light", "Dark"]
    assert 'method="post" action="/theme"' in group.group(0)


@pytest.mark.parametrize(
    "path", ["/", "/runs", "/totals", "/settings", "/types", "/export", "/missing"]
)
def test_every_page_has_the_switch_and_comes_back_to_itself(client, path):
    text = client.get(path).text  # even the error page of a missing one
    assert 'class="theme-switch"' in text
    assert f'name="next" value="{path}"' in text


def test_the_switch_comes_back_to_the_same_page_with_its_query(client, conn):
    text = client.get("/?before=2026-09-14").text
    back = html.unescape(re.search(r'name="next" value="([^"]*)"', text).group(1))
    assert back == "/?before=2026-09-14"


@pytest.mark.parametrize(
    "address",
    [
        "/runs?from=<script>alert(1)</script>&to=x",  # a bad date: what was typed is never echoed
        "/runs?from=2026-01-01&to=2026-01-31&x=%3Cb%3E",
        "/<script>alert(1)</script>",  # a page that doesn't exist
        "/runs?from=a b",
        '/runs?x="onfocus="alert(1)',
    ],
)
def test_an_address_with_anything_odd_in_it_is_never_copied_into_the_page(client, address):
    text = client.get(address).text
    assert 'class="theme-switch"' in text  # still there, and it goes home
    assert "alert(1)" not in text and "onfocus" not in text
    assert re.search(r'name="next" value="(/|/runs)"', text)


# ---------------------------------------------------------------- choosing


def test_choosing_dark_keeps_a_cookie_and_goes_back_to_the_page(client):
    reply = client.post(
        "/theme", data={"theme": "dark", "next": "/runs?show=all"}, follow_redirects=False
    )
    assert (reply.status_code, reply.headers["location"]) == (303, "/runs?show=all")
    cookie = reply.headers["set-cookie"].lower()
    assert cookie.startswith("theme=dark;")
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert "max-age=31536000" in cookie  # kept for a year, not just for this visit


def cookie_attributes(reply) -> list[str]:
    return [part.strip().lower() for part in reply.headers["set-cookie"].split(";")]


def test_the_cookie_is_not_marked_secure_on_plain_http(client):
    reply = client.post("/theme", data={"theme": "dark", "next": "/"}, follow_redirects=False)
    assert "secure" not in cookie_attributes(reply)


def test_the_cookie_is_secure_when_the_browser_came_over_https_through_a_proxy(settings, conn):
    behind = TestClient(
        create_app(
            load_settings(
                {
                    "RUNLOG_DATA_DIR": str(settings.data_dir),
                    "RUNLOG_TRUSTED_ORIGINS": "https://nas.example.ts.net",
                }
            )
        ),
        base_url="http://127.0.0.1:8000",  # the proxy talks plain http to the app
    )
    https = {"Origin": "https://nas.example.ts.net"}
    chosen = behind.post(
        "/theme", data={"theme": "dark", "next": "/"}, headers=https, follow_redirects=False
    )
    assert "secure" in cookie_attributes(chosen)
    cleared = behind.post(
        "/theme", data={"theme": "auto", "next": "/"}, headers=https, follow_redirects=False
    )
    assert "secure" in cookie_attributes(cleared)  # Auto removes the cookie, in the same way


def test_the_choice_lasts_on_the_pages_that_follow(client):
    client.post("/theme", data={"theme": "dark", "next": "/"}, follow_redirects=False)
    assert page_theme(client.get("/totals").text) == "dark"
    client.post("/theme", data={"theme": "light", "next": "/"}, follow_redirects=False)
    assert page_theme(client.get("/totals").text) == "light"


def test_choosing_auto_forgets_the_choice(client):
    client.post("/theme", data={"theme": "dark", "next": "/"}, follow_redirects=False)
    reply = client.post("/theme", data={"theme": "auto", "next": "/"}, follow_redirects=False)
    assert "max-age=0" in reply.headers["set-cookie"].lower()
    assert page_theme(client.get("/").text) is None


@pytest.mark.parametrize("data", [{}, {"theme": ""}, {"theme": "blue"}, {"theme": "Dark"}])
def test_anything_but_auto_light_or_dark_is_refused_in_words_and_sets_nothing(client, data):
    reply = client.post("/theme", data=data, follow_redirects=False)
    assert reply.status_code == 400 and "Choose Auto, Light or Dark." in reply.text
    assert "set-cookie" not in reply.headers


@pytest.mark.parametrize(
    ("asked", "sent_to"),
    [
        ("/", "/"),
        ("/runs?show=all&page=2", "/runs?show=all&page=2"),
        ("/activities/12", "/activities/12"),
        ("", "/"),
        ("totals", "/"),  # not a path from the root
        ("//evil.example", "/"),
        ("//evil.example/x?y=1", "/"),
        ("/\\evil.example", "/"),
        ("https://evil.example", "/"),
        ("javascript:alert(1)", "/"),
        ("/ok\r\nSet-Cookie: x=1", "/"),
    ],
)
def test_it_only_ever_goes_back_to_a_page_on_this_app(client, asked, sent_to):
    assert checked_next(asked) == sent_to
    reply = client.post("/theme", data={"theme": "dark", "next": asked}, follow_redirects=False)
    assert reply.status_code == 303 and reply.headers["location"] == sent_to


def test_a_page_on_another_origin_cannot_change_it(client):
    reply = client.post(
        "/theme", data={"theme": "dark", "next": "/"}, headers={"Origin": "http://evil.example"}
    )
    assert reply.status_code == 403 and "set-cookie" not in reply.headers


# ---------------------------------------------------------------- the stylesheet


def block_after(marker: str) -> str:
    start = CSS.index(marker)
    return CSS[CSS.index("{", start) + 1 : CSS.index("}", start)]


def declarations(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z0-9-]+): ([^;]+);", block))


def test_dark_has_the_same_colours_whether_it_comes_from_the_device_or_from_a_choice():
    from_device = declarations(block_after(':root:not([data-theme="light"]) {'))
    from_choice = declarations(block_after(':root[data-theme="dark"] {'))
    assert from_device and from_device == from_choice
    assert "--zone-5" in from_choice and "--text" in from_choice


def test_a_choice_of_light_beats_a_dark_device_and_a_choice_of_dark_beats_a_light_one():
    # The device's dark colours are skipped when light was chosen...
    assert '@media (prefers-color-scheme: dark) {\n  :root:not([data-theme="light"]) {' in CSS
    # ...and a chosen theme also says so to the browser, for form fields and scrollbars.
    assert ':root[data-theme="light"] { color-scheme: light; }' in CSS
    assert "color-scheme: dark;" in block_after(':root[data-theme="dark"] {')
    assert "color-scheme: light dark;" in block_after(":root {")  # Auto: both, the device decides


def test_the_switch_is_styled_as_one_pill_with_the_chosen_button_raised():
    assert ".theme-switch {" in CSS and '.theme-switch button[aria-pressed="true"] {' in CSS
