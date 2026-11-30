"""The filter links and the pager land on the list, not at the top of the page. All made up.

A link to another page starts that page at the top, and on page 1 the top is a long way of totals
above the list. Each of these links ends in #filters, the bar just above the list, so the browser
scrolls there when the page opens.
"""

import html
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from runlog.web.app import create_app
from seed import add_run

RANGE = "from=2025-03-01&to=2025-05-31"


@pytest.fixture
def client(settings, conn):
    """A client for a log of 85 runs, which is three pages: the middle one has both pager links."""
    first = date(2025, 3, 1)
    for number in range(85):
        add_run(conn, number + 1, (first + timedelta(days=number)).isoformat())
    return TestClient(create_app(settings), base_url="http://localhost")


def links_in(page: str, nav_class: str) -> list[str]:
    """The addresses in the <nav> with this class, as a browser would read them."""
    block = re.search(rf'<nav class="{nav_class}"[^>]*>(.*?)</nav>', page, flags=re.S)
    assert block, f"no {nav_class} bar on the page"
    return [html.unescape(link) for link in re.findall(r'href="([^"]*)"', block.group(1))]


LISTS = [
    "/",
    "/?show=all",
    "/?page=2",
    "/?page=3&show=all",
    f"/runs?{RANGE}",
    f"/runs?{RANGE}&show=all",
    f"/runs?{RANGE}&page=2",
    f"/runs?{RANGE}&page=3&show=all",
]


@pytest.mark.parametrize("address", LISTS)
def test_every_filter_and_pager_link_ends_at_the_bar_above_the_list(client, address):
    page = client.get(address).text
    filters, pager = links_in(page, "filters"), links_in(page, "pager")
    assert (
        len(filters) == 2 and pager
    )  # Runs, All activities, and at least one way to turn the page
    assert all(link.endswith("#filters") for link in filters + pager)
    assert page.count('id="filters"') == 1  # and the bar they point at is there, once


def test_the_middle_page_has_both_ways_to_turn_the_page_and_both_end_at_the_bar(client):
    older_and_newer = links_in(client.get("/?page=2").text, "pager")
    assert len(older_and_newer) == 2
    assert older_and_newer[0].startswith("/?page=1&show=runs")
    assert older_and_newer[1].startswith("/?page=3&show=runs")


@pytest.mark.parametrize("address", LISTS)
def test_a_link_with_its_anchor_opens_the_page_it_names_with_the_anchor_there(client, address):
    """Taking the anchor off gives the page the server sees: it must be a real list with the bar."""
    page = client.get(address).text
    for link in links_in(page, "filters") + links_in(page, "pager"):
        target = client.get(link.split("#")[0])
        assert target.status_code == 200 and 'id="filters"' in target.text


def test_the_choice_of_activities_survives_the_anchor(client):
    page = client.get("/?show=all").text
    pager = links_in(page, "pager")
    assert pager == ["/?page=2&show=all#filters"]
    assert 'aria-current="true">All activities</a>' in client.get(pager[0].split("#")[0]).text
