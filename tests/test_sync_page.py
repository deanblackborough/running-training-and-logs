"""The Sync now button on the main page (plan M5d)."""

import re
import threading
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from fakes import FakeSource
from runlog import profile
from runlog.garmin import GarminAuthError
from runlog.sync import runner
from runlog.sync.runner import SyncOutcome, begin_run, finish_run
from runlog.web.app import create_app
from seed import add_run
from sync_helpers import detail, source_with, summary

HTMX = {"HX-Request": "true"}
TODAY = date.today()  # the page syncs up to the real today


@pytest.fixture
def client(keyed, conn):
    app = create_app(keyed)
    app.state.background_sync.threaded = False  # a sync has finished by the time the POST returns
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def threaded_client(keyed, conn):
    """The app as it really runs: a sync starts on a background thread."""
    return TestClient(create_app(keyed), base_url="http://localhost")


@pytest.fixture
def keyless_client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


class GatedSource(FakeSource):
    """A fake Garmin that waits for the test to say go, so a sync can be caught mid-way."""

    def __init__(self, activities):
        super().__init__(activities=activities)
        self.gate = threading.Event()
        self.reached = threading.Event()
        self.list_calls = 0

    def list_activities(self, **kwargs):
        self.list_calls += 1
        self.reached.set()
        assert self.gate.wait(15), "the test never opened the gate"
        yield from super().list_activities(**kwargs)


def box(html):
    """The Sync now box, out of a whole page or a fragment."""
    return re.search(r'<div id="sync".*?</p>\s*</div>', html, re.S).group(0)


def button(html):
    return re.search(r"<button[^>]*>.*?</button>", box(html), re.S).group(0)


def status_text(html):
    match = re.search(r'<p class="sync-status[^"]*"[^>]*>(.*?)</p>', box(html), re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", match.group(1))).strip()


def run_ids(conn):
    return [r[0] for r in conn.execute("SELECT garmin_activity_id FROM activities ORDER BY 1")]


def sync_rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM sync_runs ORDER BY id")]


def at(year, month, day, hour=8):
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


# ---------------------------------------------------------------- the box on the main page


def test_the_main_page_has_a_sync_now_button_beside_the_title(client):
    html = client.get("/").text
    assert '<div class="page-head">' in html
    assert html.index("<h1>Training log</h1>") < html.index('id="sync"')
    assert 'hx-post="/sync"' in html and 'method="post" action="/sync"' in html  # and no-JS works
    assert ">Sync now</button>" in button(html) and "disabled" not in button(html)
    assert status_text(html) == "Not synced from here yet."
    assert "hx-trigger" not in box(html)  # nothing is polling while nothing is running


def test_the_box_is_not_on_a_runs_own_page(client, conn):
    add_run(conn, 1, "2026-11-12")
    assert 'id="sync"' not in client.get("/activities/1").text


def test_without_a_garmin_key_the_button_is_off_and_says_why(keyless_client):
    html = keyless_client.get("/").text
    assert "disabled" in button(html)
    assert status_text(html) == (
        "No Garmin key is set. Add GARMIN_PERSONAL_API_KEY to .env and restart the app."
    )


def test_a_post_without_a_key_does_nothing(keyless_client, conn):
    response = keyless_client.post("/sync", headers=HTMX)
    assert response.status_code == 200
    assert status_text(response.text) == runner.NO_KEY
    assert sync_rows(conn) == []


# ---------------------------------------------------------------- one click brings in the run


def test_one_click_brings_in_the_run_with_its_notes_form_ready(client, conn, garmin):
    profile.set_value(conn, profile.ENRICHMENT_START_DATE, "2026-01-01", "user")
    conn.commit()
    garmin(source_with(summary(11, TODAY)))

    response = client.post("/sync", follow_redirects=False)  # an ordinary form post, no JavaScript
    assert (response.status_code, response.headers["location"]) == (303, "/")

    listed = client.get("/runs").text
    assert re.findall(r'<span class="run-title">([^<]+)</span>', listed) == ["Synthetic run"]
    assert "Needs notes" in listed  # the run is waiting for its notes
    page = client.get("/").text
    assert "Latest entry" in page and 'href="/activities/11"' in page  # and the diary has it too
    assert re.search(
        r"Last synced \w{3} \d{1,2} \w{3}, \d\d:\d\d: 1 new run, wellness up to date",
        status_text(page),
    )
    run_page = client.get("/activities/11").text
    assert 'id="enrichment-form"' in run_page and "Needs notes" in run_page


def test_the_htmx_click_answers_with_just_the_box_and_the_result(client, conn, garmin):
    garmin(source_with(summary(11, TODAY)))
    response = client.post("/sync", headers=HTMX)
    assert response.status_code == 200 and "<html" not in response.text
    assert response.text.lstrip().startswith('<div id="sync"')
    assert "1 new run, wellness up to date" in status_text(response.text)
    assert run_ids(conn) == [11]


def test_a_run_whose_feel_arrives_after_the_first_sync_is_updated_by_the_next(client, conn, garmin):
    source = source_with(summary(11, TODAY))
    garmin(source)
    client.post("/sync", headers=HTMX)
    source.details[11] = detail(11, feel=50, effort=40)  # answered on the watch afterwards
    response = client.post("/sync", headers=HTMX)
    assert "No new runs, 1 updated, wellness up to date" in status_text(response.text)
    assert "From your watch" in client.get("/activities/11").text  # the suggestion is on the form


def test_a_failed_pull_says_why_on_the_page_and_changes_nothing(client, conn, garmin):
    source = source_with(summary(11, TODAY))
    source.list_error = GarminAuthError("refused")
    garmin(source)
    response = client.post("/sync", headers=HTMX)
    assert "Garmin refused the key: it may have expired. Nothing was changed." in status_text(
        response.text
    )
    assert 'class="sync-status error"' in response.text
    assert run_ids(conn) == []
    assert sync_rows(conn)[0]["status"] == "failed"
    assert ">Sync now</button>" in button(response.text)  # and it can be tried again


# ---------------------------------------------------------------- how the last sync is shown


def test_the_last_sync_is_shown_with_when_it_was(client, conn):
    run_id = begin_run(conn, now=at(2026, 11, 21))
    finish_run(conn, run_id, SyncOutcome("ok", "2 new runs, 1 updated, wellness up to date"),
               now=at(2026, 11, 21))  # fmt: skip
    text = status_text(client.get("/").text)
    assert re.fullmatch(
        r"Last synced \w{3} \d{1,2} Nov, \d\d:\d\d: 2 new runs, 1 updated, wellness up to date",
        text,
    )
    assert "error" not in re.search(r'<p class="sync-status([^"]*)"', client.get("/").text).group(1)


def test_a_failed_last_sync_shows_the_last_good_one_too(client, conn):
    good = begin_run(conn, now=at(2026, 11, 20))
    finish_run(
        conn, good, SyncOutcome("ok", "1 new run, wellness up to date"), now=at(2026, 11, 20)
    )
    bad = begin_run(conn, now=at(2026, 11, 21))
    finish_run(conn, bad, SyncOutcome("failed", "Garmin refused the key: it may have expired."),
               now=at(2026, 11, 21))  # fmt: skip
    html = client.get("/").text
    text = status_text(html)
    assert re.match(r"Sync failed \(\w{3} \d{1,2} Nov, \d\d:\d\d\): Garmin refused the key", text)
    assert re.search(r"Last successful sync: \w{3} \d{1,2} Nov, \d\d:\d\d\.$", text)
    assert 'class="sync-status error"' in html


def test_the_time_is_shown_in_this_computers_time(client, conn):
    run_id = begin_run(conn, now=at(2026, 11, 21, hour=8))
    finish_run(conn, run_id, SyncOutcome("ok", "ok"), now=at(2026, 11, 21, hour=8))
    expected = at(2026, 11, 21, hour=8).astimezone()
    assert f"{expected:%H:%M}" in status_text(client.get("/").text)


# ---------------------------------------------------------------- not two at once


def test_a_sync_running_in_the_background_turns_the_button_off_and_refuses_a_second_click(
    threaded_client, conn, garmin
):
    source = GatedSource([summary(11, TODAY)])
    source.files[11] = source_with(summary(11, TODAY)).files[11]
    garmin(source)

    first = threaded_client.post("/sync", headers=HTMX)
    assert source.reached.wait(10)  # the sync is now inside Garmin's list call
    assert "Syncing…" in button(first.text) and "disabled" in button(first.text)
    assert 'hx-get="/sync/status"' in box(first.text) and 'hx-trigger="every 2s"' in box(first.text)
    assert "Asking Garmin for your recent days" in status_text(first.text)

    second = threaded_client.post("/sync", headers=HTMX)  # a second click, while it runs
    assert second.status_code == 200
    assert runner.BUSY in status_text(second.text)
    assert "disabled" in button(second.text)

    still = threaded_client.get("/sync/status")
    assert "HX-Refresh" not in still.headers and "Syncing…" in button(still.text)
    assert "Syncing…" in button(threaded_client.get("/").text)  # a reload shows it working too
    assert run_ids(conn) == []  # nothing yet

    source.gate.set()
    threaded_client.app.state.background_sync.wait()
    assert source.list_calls == 1  # two clicks, one pull
    assert len(sync_rows(conn)) == 1

    done = threaded_client.get("/sync/status")
    assert done.headers["HX-Refresh"] == "true"  # finished: the page reloads to show the runs
    assert "1 new run, wellness up to date" in status_text(done.text)
    assert run_ids(conn) == [11]
    assert ">Sync now</button>" in button(done.text) and "hx-trigger" not in box(done.text)


def test_a_plain_second_click_while_one_runs_is_sent_back_to_the_page(
    threaded_client, conn, garmin
):
    source = GatedSource([summary(11, TODAY)])
    garmin(source)
    threaded_client.post("/sync", headers=HTMX)
    assert source.reached.wait(10)
    again = threaded_client.post("/sync", follow_redirects=False)
    assert (again.status_code, again.headers["location"]) == (303, "/")
    source.gate.set()
    threaded_client.app.state.background_sync.wait()
    assert source.list_calls == 1


def test_a_sync_started_in_a_terminal_shows_as_running_and_blocks_the_button(client, conn, garmin):
    source = source_with(summary(11, TODAY))
    garmin(source)
    begin_run(conn)  # `runlog sync` is running in another process
    html = client.get("/").text
    assert "Syncing…" in button(html) and "disabled" in button(html)
    response = client.post("/sync", headers=HTMX)
    assert runner.BUSY in status_text(response.text)
    assert source.listed_window is None  # Garmin was not asked anything
    assert len(sync_rows(conn)) == 1


def test_a_sync_that_died_long_ago_does_not_keep_the_button_off(client, conn, garmin):
    begin_run(conn, now=datetime.now(UTC) - timedelta(minutes=15))
    html = client.get("/").text
    assert ">Sync now</button>" in button(html) and "disabled" not in button(html)
    garmin(source_with(summary(11, TODAY)))
    assert "1 new run" in status_text(client.post("/sync", headers=HTMX).text)


def test_the_status_url_with_nothing_running_tells_the_page_to_reload(client):
    response = client.get("/sync/status")
    assert response.status_code == 200 and response.headers["HX-Refresh"] == "true"


# ---------------------------------------------------------------- safety


def test_a_post_from_another_origin_is_refused_and_syncs_nothing(client, conn, garmin):
    source = source_with(summary(11, TODAY))
    garmin(source)
    response = client.post("/sync", headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert source.listed_window is None and sync_rows(conn) == [] and run_ids(conn) == []


def test_the_same_origin_is_accepted(client, conn, garmin):
    garmin(source_with(summary(11, TODAY)))
    response = client.post("/sync", headers={"Origin": "http://localhost", **HTMX})
    assert response.status_code == 200 and run_ids(conn) == [11]


def test_sync_is_only_ever_started_by_a_post(client, conn, garmin):
    source = source_with(summary(11, TODAY))
    garmin(source)
    assert client.get("/sync").status_code == 405  # a link or an image tag can't start one
    assert source.listed_window is None


def test_the_box_needs_no_inline_scripts_or_styles(client, conn):
    html = client.get("/").text
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "<style" not in html and not re.search(r"\son[a-z]+=", html)


def test_the_sync_box_is_styled(client):
    css = client.get("/static/app.css").text
    assert ".page-head { display: flex;" in css and ".sync { display: grid;" in css
    assert "button.secondary:disabled" in css
