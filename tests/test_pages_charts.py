"""The heart rate and pace charts on a run's page, and the pictures behind them. All made up."""

import os
import re

import pytest
from fastapi.testclient import TestClient

from fit_factory import lap, make_fit_zip, readings, step, time_in_zone
from runlog import charts
from runlog.raw_store import RawStore
from runlog.web.app import create_app
from seed import add_run


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def save_file(settings, activity_id, rates, *, speed=None, **planned):
    """Save the file Garmin would have sent for an activity, with a reading a second."""
    records = readings(rates, speed=speed)
    store = RawStore(settings.raw_dir)
    store.save_activity_file(activity_id, make_fit_zip([lap()], records=records, **planned))


def pictures_of(page: str) -> list[str]:
    """The <picture> blocks on a page."""
    return re.findall(r"<picture.*?</picture>", page, flags=re.S)


RATES = [120 + number % 9 for number in range(120)]


def test_a_run_with_readings_shows_a_heart_rate_chart_and_a_pace_chart(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    page = client.get("/activities/1").text
    heart, pace = pictures_of(page)
    # The heart rate leads the page (its heading is for screen readers); pace is in the drawer.
    assert '<h2 class="visually-hidden">Heart rate</h2>' in page and "<h2>Pace</h2>" in page
    assert page.index("Heart rate</h2>") < page.index('<details class="more">')
    assert page.index('<details class="more">') < page.index("<h2>Pace</h2>")
    assert 'srcset="/activities/1/charts/heart-rate.svg?theme=dark"' in heart
    assert 'src="/activities/1/charts/heart-rate.svg?theme=light"' in heart
    assert 'srcset="/activities/1/charts/pace.svg?theme=dark"' in pace
    assert 'media="(prefers-color-scheme: dark)"' in heart


def test_the_chart_is_described_for_someone_who_cannot_see_it(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    heart, pace = pictures_of(client.get("/activities/1").text)
    assert 'alt="Heart rate against time over 1:59, from 120 to 128 beats per minute."' in heart
    assert 'alt="Pace against time over 1:59, about 5:33 per kilometre."' in pace


def test_the_pictures_use_no_inline_style_or_script(client, conn, settings):
    """The security policy forbids both, so a page that needed one would show nothing."""
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    for block in pictures_of(client.get("/activities/1").text):
        assert "style=" not in block and "<script" not in block and "onload" not in block


def test_a_ride_shows_its_heart_rate_but_no_pace(client, conn, settings):
    add_run(conn, 2, "2026-11-10", type_key="indoor_cycling", is_run=0, distance=0.0)
    save_file(settings, 2, RATES, speed=8.0)
    page = client.get("/activities/2").text
    assert len(pictures_of(page)) == 1 and "<h2>Pace</h2>" not in page
    assert client.get("/activities/2/charts/heart-rate.svg").status_code == 200
    assert client.get("/activities/2/charts/pace.svg").status_code == 404


def test_an_activity_with_no_saved_file_shows_no_chart_at_all(client, conn):
    add_run(conn, 3, "2026-11-10")
    page = client.get("/activities/3").text
    assert page.count("<picture") == 0 and "Heart rate</h2>" not in page
    assert client.get("/activities/3/charts/heart-rate.svg").status_code == 404


def test_a_file_that_cannot_be_read_costs_the_page_nothing_but_its_charts(client, conn, settings):
    add_run(conn, 4, "2026-11-10")
    RawStore(settings.raw_dir).save_activity_file(4, b"this is not a zip file")
    response = client.get("/activities/4")
    assert response.status_code == 200 and "<picture" not in response.text
    assert client.get("/activities/4/charts/heart-rate.svg").status_code == 404


def test_a_run_with_no_heart_rate_still_shows_pace(client, conn, settings):
    add_run(conn, 5, "2026-11-10")
    save_file(settings, 5, [None] * 120, speed=3.0)
    heart_or_pace = pictures_of(client.get("/activities/5").text)
    assert len(heart_or_pace) == 1 and "pace.svg" in heart_or_pace[0]


def test_the_notes_under_a_chart_explain_the_bands_of_a_plan(client, conn, settings):
    add_run(conn, 6, "2026-11-10", type_key="indoor_cycling", is_run=0, distance=0.0)
    store = RawStore(settings.raw_dir)
    plan = {
        "workout": {"sport": "cycling", "wkt_name": "Made up"},
        "steps": [step(0, seconds=120, hr=(110, 130))],
    }
    laps = [lap(seconds=120, wkt_step_index=0)]
    store.save_activity_file(6, make_fit_zip(laps, "cycling", records=readings(RATES), **plan))
    assert "The green bands are the heart rate each step" in client.get("/activities/6").text


# ---------------------------------------------------------------- the pictures


def test_a_chart_is_served_as_an_svg_picture_with_the_security_headers(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    response = client.get("/activities/1/charts/heart-rate.svg?theme=light")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/svg+xml"
    assert response.headers["cache-control"] == "no-store"
    assert "img-src 'self'" in response.headers["content-security-policy"]
    assert response.content.startswith(b"<?xml") and b"<script" not in response.content


def test_the_dark_picture_is_drawn_in_the_dark_colours(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    dark = client.get("/activities/1/charts/pace.svg?theme=dark").content
    light = client.get("/activities/1/charts/pace.svg?theme=light").content
    assert charts.THEMES["dark"]["line"].encode() in dark
    assert charts.THEMES["light"]["line"].encode() in light


def test_no_theme_or_a_strange_one_is_drawn_light(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES)
    light = client.get("/activities/1/charts/heart-rate.svg?theme=light").content
    assert client.get("/activities/1/charts/heart-rate.svg").content == light
    assert client.get("/activities/1/charts/heart-rate.svg?theme=../../etc").content == light


@pytest.mark.parametrize("name", ["cadence", "heart-rate.png", "..", "HEART-RATE", "pace;x"])
def test_a_chart_that_does_not_exist_is_not_found(client, conn, settings, name):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    assert client.get(f"/activities/1/charts/{name}.svg").status_code == 404


def test_the_chart_of_an_activity_that_does_not_exist_is_not_found(client, conn):
    assert client.get("/activities/999/charts/heart-rate.svg").status_code == 404


def test_a_file_that_is_downloaded_again_is_drawn_again(client, conn, settings):
    """The readings are kept in memory between requests, keyed by the file's modification time."""
    add_run(conn, 1, "2026-11-10")
    path = RawStore(settings.raw_dir).activity_dir(1) / "original.zip"
    save_file(settings, 1, [100] * 60)
    before = client.get("/activities/1/charts/heart-rate.svg").content
    assert client.get("/activities/1/charts/heart-rate.svg").content == before
    save_file(settings, 1, [100] * 30 + [160] * 30)
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # not the same instant
    assert client.get("/activities/1/charts/heart-rate.svg").content != before


# ---------------------------------------------------------------- the zone lines


def test_a_run_with_zones_in_its_file_shows_them_on_the_heart_rate_chart(client, conn, settings):
    add_run(conn, 7, "2026-11-10")
    save_file(settings, 7, RATES, zone_records=[time_in_zone()])
    page = client.get("/activities/7").text
    assert "The faint dashed lines mark the top of each heart rate zone" in page
    assert "(Z1 grey, Z2 blue)" in page
    picture = client.get("/activities/7/charts/heart-rate.svg").content
    assert charts.THEMES["light"]["zones"][1].encode() in picture


def test_a_ride_shows_its_zones_even_though_only_runs_save_them(client, conn, settings):
    """The zones come from the activity's own file, so any activity with them has the lines."""
    add_run(conn, 8, "2026-11-10", type_key="indoor_cycling", is_run=0, distance=0.0)
    store = RawStore(settings.raw_dir)
    fit = make_fit_zip([lap()], "cycling", zone_records=[time_in_zone()], records=readings(RATES))
    store.save_activity_file(8, fit)
    assert "(Z1 grey, Z2 blue)" in client.get("/activities/8").text
    picture = client.get("/activities/8/charts/heart-rate.svg?theme=dark").content
    assert charts.THEMES["dark"]["zones"][1].encode() in picture


def test_the_zones_in_the_database_are_not_what_the_chart_uses(client, conn, settings):
    """A run's own file has the zones of its day. Whatever else is saved is not substituted."""
    add_run(conn, 9, "2026-11-10", zone1_low_bpm=60, zone2_low_bpm=70, zone3_low_bpm=80,
            zone4_low_bpm=90, zone5_low_bpm=100, zone5_high_bpm=110)  # fmt: skip
    save_file(settings, 9, RATES)  # a file with no zone record
    assert "faint dashed lines" not in client.get("/activities/9").text


def test_the_pace_chart_has_no_zone_note(client, conn, settings):
    add_run(conn, 10, "2026-11-10")
    save_file(settings, 10, RATES, speed=3.0, zone_records=[time_in_zone()])
    heart, pace = pictures_of(client.get("/activities/10").text)
    page = client.get("/activities/10").text
    assert page.count("faint dashed lines") == 1  # under the heart rate chart only
    assert "pace.svg" in pace and "heart-rate.svg" in heart


# ---------------------------------------------------------------- hovering the pictures


def test_each_picture_is_wrapped_to_say_where_its_hover_numbers_are(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    page = client.get("/activities/1").text
    assert 'data-hover="/activities/1/charts/heart-rate.json"' in page
    assert 'data-hover="/activities/1/charts/pace.json"' in page
    assert '<script src="/static/chart-hover.js" defer></script>' in page


def test_the_hover_numbers_are_served_as_json_with_the_security_headers(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    response = client.get("/activities/1/charts/heart-rate.json")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    assert "default-src 'self'" in response.headers["content-security-policy"]  # fetch is allowed
    assert set(response.json()) == {"kind", "plot", "axis", "minutes", "points", "zones"}
    assert client.get("/activities/1/charts/pace.json").json()["kind"] == "pace"


def test_there_are_no_hover_numbers_where_there_is_no_chart(client, conn, settings):
    add_run(conn, 3, "2026-11-10")  # no saved file
    assert client.get("/activities/3/charts/heart-rate.json").status_code == 404
    assert client.get("/activities/999/charts/heart-rate.json").status_code == 404
    add_run(conn, 2, "2026-11-10", type_key="indoor_cycling", is_run=0, distance=0.0)
    save_file(settings, 2, RATES, speed=8.0)
    assert client.get("/activities/2/charts/heart-rate.json").status_code == 200
    assert client.get("/activities/2/charts/pace.json").status_code == 404  # no pace on a bike
    assert client.get("/activities/2/charts/cadence.json").status_code == 404


def test_the_hover_script_is_a_plain_file_that_sets_no_inline_style_attribute(client):
    """The security policy forbids an inline style attribute, so the script must not write one."""
    script = client.get("/static/chart-hover.js")
    assert script.status_code == 200 and "pointermove" in script.text
    for forbidden in ('setAttribute("style"', "cssText", "innerHTML", "eval(", "document.write"):
        assert forbidden not in script.text, forbidden


def test_the_diary_loads_the_hover_script_and_its_dots_keep_their_titles_for_no_script(
    client, conn
):
    from datetime import date, timedelta

    add_run(conn, 1, (date.today() - timedelta(days=1)).isoformat())
    page = client.get("/").text
    assert '<script src="/static/chart-hover.js" defer></script>' in page
    assert re.search(r'<a href="/activities/1" title="[^"]+" aria-label="[^"]+">', page)


# ---------------------------------------------------------------- the chosen theme


@pytest.mark.parametrize("choice", ["light", "dark"])
def test_with_a_chosen_theme_the_charts_are_that_themes_pictures_whatever_the_device_says(
    client, conn, settings, choice
):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    client.cookies.set("theme", choice)
    for picture in pictures_of(client.get("/activities/1").text):
        assert "<source" not in picture and "prefers-color-scheme" not in picture
        assert (
            f".svg?theme={choice}" in picture
            and f".svg?theme={'dark' if choice == 'light' else 'light'}" not in picture
        )


def test_with_no_choice_the_browser_still_picks_the_picture_from_the_device(client, conn, settings):
    add_run(conn, 1, "2026-11-10")
    save_file(settings, 1, RATES, speed=3.0)
    for picture in pictures_of(client.get("/activities/1").text):
        assert 'media="(prefers-color-scheme: dark)"' in picture and "theme=dark" in picture
        assert "theme=light" in picture
