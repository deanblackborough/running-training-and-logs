"""The list of runs behind a figure (plan M6b): /runs?from=...&to=..., and the links to it."""

import html
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from runlog import dashboard
from runlog.web.app import create_app
from seed import add_run


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def listed_ids(text):
    """The ids of the runs on a list page, in the order shown."""
    return [int(found) for found in re.findall(r'<a href="/activities/(\d+)', text)]


def hrefs(text):
    return [html.unescape(found) for found in re.findall(r'<a href="([^"]+)"', text)]


def october(conn):
    add_run(conn, 1, "2025-09-30", distance=5000.0, duration=1500.0)  # the day before
    add_run(conn, 2, "2025-10-01", distance=10000.0, duration=3000.0)  # the first day
    add_run(conn, 3, "2025-10-15", distance=8000.0, duration=2400.0)
    add_run(conn, 4, "2025-10-31", distance=6000.0, duration=1800.0)  # the last day
    add_run(conn, 5, "2025-11-01", distance=7000.0, duration=2100.0)  # the day after
    add_run(conn, 6, "2025-10-20", type_key="indoor_cycling", is_run=0, distance=30000.0)


# ---------------------------------------------------------------- what the list holds


def test_the_list_holds_the_runs_from_the_first_day_to_the_last_both_included(client, conn):
    october(conn)
    page = client.get("/runs?from=2025-10-01&to=2025-10-31")
    assert page.status_code == 200
    assert listed_ids(page.text) == [4, 3, 2]  # newest first, neither neighbouring day, no cycling


def test_it_has_a_heading_and_the_totals_of_what_it_lists(client, conn):
    october(conn)
    text = client.get("/runs?from=2025-10-01&to=2025-10-31").text
    assert "<h1>Runs in October 2025</h1>" in text
    assert "<title>Runs in October 2025 · runlog</title>" in text
    totals = re.search(r'<p class="range-totals">(.*?)</p>', text, re.S).group(1)
    totals = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", totals)).strip()
    # Three runs: 24.0 km in 2 hours is 5:00 a kilometre. The cycling is shown apart.
    assert totals.startswith("3 runs · 24.0 km · 2:00:00 · 5:00 /km")
    assert "1 other · 45:00" in totals
    assert '<a href="/">← The log</a> · <a href="/totals">The totals</a>' in text


def test_all_activities_is_one_click_away_and_adds_the_cycling(client, conn):
    october(conn)
    runs_only = client.get("/runs?from=2025-10-01&to=2025-10-31").text
    assert 'href="/runs?from=2025-10-01&amp;to=2025-10-31&amp;show=all#filters"' in runs_only
    assert (
        '<a href="/runs?from=2025-10-01&amp;to=2025-10-31#filters" aria-current="true">Runs</a>'
        in runs_only
    )
    everything = client.get("/runs?from=2025-10-01&to=2025-10-31&show=all").text
    assert listed_ids(everything) == [4, 6, 3, 2]  # the cycling on the 20th joins in, by date
    assert 'aria-current="true">All activities</a>' in everything
    # The totals stay runs only, whichever list is shown (D21).
    assert "<strong>3 runs</strong>" in everything


def test_a_range_with_no_runs_says_so_and_lists_nothing(client, conn):
    october(conn)
    text = client.get("/runs?from=2024-01-01&to=2024-01-31").text
    assert "No runs in this time." in text and listed_ids(text) == []
    assert "Nothing in this time." in text


def test_a_single_day_is_named_by_its_date(client, conn):
    october(conn)
    text = client.get("/runs?from=2025-10-15&to=2025-10-15").text
    assert "<h1>Runs on 15 Oct 2025</h1>" in text and listed_ids(text) == [3]


def test_a_range_that_is_not_a_month_is_named_by_its_two_dates(client, conn):
    october(conn)
    text = client.get("/runs?from=2025-09-30&to=2025-10-15").text
    assert "<h1>Runs from 30 Sep 2025 to 15 Oct 2025</h1>" in text
    assert listed_ids(text) == [3, 2, 1]


def test_the_pager_keeps_the_dates_and_the_choice_of_activities(client, conn):
    first = date(2025, 3, 1)
    for number in range(45):
        add_run(conn, number + 1, (first + timedelta(days=number)).isoformat())
    text = client.get("/runs?from=2025-03-01&to=2025-04-14").text
    assert "/runs?from=2025-03-01&amp;to=2025-04-14&amp;page=2&amp;show=runs" in text
    second = client.get("/runs?from=2025-03-01&to=2025-04-14&page=2&show=all").text
    assert len(listed_ids(second)) == 5
    assert "/runs?from=2025-03-01&amp;to=2025-04-14&amp;page=1&amp;show=all" in second
    assert "Page 2" in second


# ---------------------------------------------------------------- bad dates are refused in words


@pytest.mark.parametrize(
    "query",
    [
        "?from=2025-10-01",
        "?to=2025-10-31",
        "?from=October&to=2025-10-31",
        "?from=2025-02-30&to=2025-03-01",
        "?from=2025-10-01&to=2025-13-01",
        "?from=2025-10-31&to=2025-10-01",
        "?from=0001-01-01&to=2025-10-01",
        "?from=2025-10-01&to=9999-12-31",
    ],
)
def test_bad_or_backwards_dates_are_refused_with_a_message(client, conn, query):
    page = client.get(f"/runs{query}")
    assert page.status_code == 400
    assert "<h1>Something went wrong</h1>" in page.text
    assert re.search(
        r"two dates like 2026-10-01|after the end date|between 1970 and 2100", page.text
    )


def test_what_was_typed_in_a_bad_date_is_never_echoed_back(client, conn):
    page = client.get("/runs?from=<script>alert(1)</script>&to=x")
    assert page.status_code == 400
    assert "alert(1)" not in page.text


def test_without_dates_it_is_the_whole_list_of_runs(client, conn):
    october(conn)
    page = client.get("/runs")
    assert page.status_code == 200 and "<h1>Runs</h1>" in page.text
    assert listed_ids(page.text) == [5, 4, 3, 2, 1]  # every run, newest first, no cycling


# ---------------------------------------------------------------- the links on the totals page


def test_the_totals_page_links_each_period_with_runs_to_its_list(client, conn):
    today = date.today()
    add_run(conn, 1, today.isoformat(), distance=8000.0, duration=2400.0, elev_gain_m=30.0)
    links = [link for link in hrefs(client.get("/totals").text) if link.startswith("/runs?")]
    first_of_month = today.replace(day=1).isoformat()
    monday = (today - timedelta(days=today.weekday())).isoformat()
    assert f"/runs?from={monday}&to={today.isoformat()}" in links  # this week
    assert f"/runs?from={first_of_month}&to={today.isoformat()}" in links  # this month
    assert f"/runs?from={today.year}-01-01&to={today.isoformat()}" in links  # this year
    assert all(re.fullmatch(r"/runs\?from=\d{4}-\d\d-\d\d&to=\d{4}-\d\d-\d\d", x) for x in links)


def test_a_period_with_no_runs_is_not_a_link_on_the_totals_page(client, conn):
    add_run(conn, 1, date.today().isoformat())
    add_run(conn, 2, (date.today() - timedelta(days=40)).isoformat(), type_key="walking", is_run=0)
    text = client.get("/totals").text
    last_week = dict(dashboard.build(conn, date.today()).tiles)["Last week"]
    assert last_week.runs == "0" and last_week.link == ""
    assert "<h2>Last week" in text  # its name is there, as text and not as a link


def test_following_a_link_gives_the_figures_of_the_row_it_came_from(client, conn):
    """The list's total line is the very number in the table cell, for week, month and year."""
    today = date.today()
    add_run(conn, 1, today.isoformat(), distance=8000.0, duration=2400.0, elev_gain_m=30.0)
    add_run(conn, 2, (today - timedelta(days=2)).isoformat(), distance=5000.0, duration=1500.0)
    built = dashboard.build(conn, today)
    # The weeks and months tables, then the Easy tables (whose time column is the run time).
    rows = [(row, row.time) for row in (built.weeks.rows[0], built.months.rows[0])] + [
        (row, row.run_time)
        for row in (built.easy_weeks.rows[0], built.easy_months.rows[0], built.easy_years.rows[0])
    ]
    for row, time in rows:
        if not row.link:
            continue
        text = client.get(row.link).text
        totals = re.search(r'<p class="range-totals">(.*?)</p>', text, re.S).group(1)
        totals = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", totals)).strip()
        assert f"{row.runs} runs" in totals or f"{row.runs} run" in totals
        assert row.distance in totals and time in totals, row.label


def test_a_run_opened_from_a_list_links_back_to_that_list(client, conn):
    october(conn)
    text = client.get("/runs?from=2025-10-01&to=2025-10-31").text
    assert '<a href="/activities/3?from=2025-10-01&amp;to=2025-10-31">' in text
    run = client.get("/activities/3?from=2025-10-01&to=2025-10-31").text
    assert (
        '<a class="muted" href="/runs?from=2025-10-01&amp;to=2025-10-31">Back to Runs in October 2025</a>'
        in run
    )


def test_a_run_opened_any_other_way_links_back_to_the_log(client, conn):
    october(conn)
    way_back = '<a class="muted" href="/">Back to the log</a>'
    assert way_back in client.get("/activities/3").text
    # A bad range only loses the way back. It never hides the run, and is never echoed.
    broken = client.get("/activities/3?from=<b>&to=nonsense")
    assert broken.status_code == 200 and way_back in broken.text
    assert "<b>" not in broken.text.split("<main")[1]
    backwards = client.get("/activities/3?from=2025-10-31&to=2025-10-01")
    assert way_back in backwards.text


def test_the_pages_still_work_without_a_database_row_for_the_range(client, conn):
    assert client.get("/runs?from=2025-10-01&to=2025-10-31").status_code == 200
