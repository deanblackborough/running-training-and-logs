"""The pages, end to end: requests go in through the web app and the database is checked after."""

import html
import json
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import seed as seeded
from runlog import dashboard, profile
from runlog.config import load_settings
from runlog.export import build_pack
from runlog.formatting import format_long_date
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
    text = client.get("/runs").text
    assert re.findall(r'<span class="run-title">([^<]+)</span>', text) == ["Newer run", "Older run"]
    assert "8.00 km · 45:00 · 5:38 /km · HR 151" in text
    assert "Thu 12 Nov 2026" in text


def test_other_activities_are_muted_and_never_get_a_pace_or_a_badge(client, conn):
    set_start_date(conn)
    add_run(conn, 1, "2026-11-12", type_key="walking", is_run=0, name="Evening walk")
    text = client.get("/runs?show=all").text
    assert 'class="run other"' in text
    assert "/km" not in text
    assert "Needs notes" not in text


def test_the_needs_notes_badge_follows_the_start_date_and_saved_values(client, conn):
    set_start_date(conn, "2026-11-10")
    add_run(conn, 1, "2026-11-09", name="Before the start date")
    add_run(conn, 2, "2026-11-10", name="On the start date")
    add_run(conn, 3, "2026-11-11", name="Already has notes")
    add_run(conn, 4, "2026-11-12", type_key="walking", is_run=0, name="A walk")
    save_form(client, conn, 3, back="3")

    html = client.get("/runs?show=all").text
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


def test_feel_and_effort_from_the_watch_do_not_count_as_notes(client, conn):
    """Plan D25: notes is anything the runner adds. Feel and effort are the watch's own questions."""
    set_start_date(conn, "2026-11-10")
    add_run(conn, 1, "2026-11-11", name="Only feel and effort")
    add_run(conn, 2, "2026-11-12", name="A title is a note")
    add_run(conn, 3, "2026-11-13", name="Text notes")
    add_run(conn, 4, "2026-11-14", name="Back rating")
    save_form(client, conn, 1, feel="3", rpe="5")
    save_form(client, conn, 2, title="Hill reps")
    save_form(client, conn, 3, notes="felt good")
    save_form(client, conn, 4, back="2")

    html = client.get("/runs").text
    items = {
        m.group(1): m.group(0)
        for m in re.finditer(
            r'<li class="run[^"]*">.*?<span class="run-title">([^<]+)</span>.*?</li>', html, re.S
        )
    }
    assert "Needs notes" in items["Only feel and effort"]
    assert "Needs notes" not in items["Hill reps"]  # the title replaces Garmin's name
    assert "Needs notes" not in items["Text notes"]
    assert "Needs notes" not in items["Back rating"]
    # The run's own page agrees with the list.
    assert "Needs notes" in client.get("/activities/1").text
    assert "Needs notes" not in client.get("/activities/2").text


def test_a_type_added_later_counts_as_a_note(client, conn):
    set_start_date(conn, "2026-11-10")
    add_run(conn, 1, "2026-11-11")
    make_type(client)
    save_form(client, conn, 1, hamstring="4")
    assert "Needs notes" not in client.get("/activities/1").text


def test_nothing_is_flagged_before_the_form_has_been_used(client, conn):
    add_run(conn, 1, "2026-11-12")
    text = client.get("/runs").text
    assert "Needs notes" not in text
    assert "No run is flagged as needing notes yet" in text


def test_a_title_replaces_the_garmin_name_and_ratings_show_as_chips(client, conn):
    add_run(conn, 1, "2026-11-12", name="Garmin's name")
    save_form(
        client, conn, 1, title="Hill reps by the canal", feel="3", rpe="6", notes="stiff", back="0"
    )
    text = client.get("/runs").text
    assert '<span class="run-title">Hill reps by the canal</span>' in text
    assert "Garmin&#39;s name" in text  # still shown, in smaller text
    for chip in ("feel 3", "rpe 6", "back 0", ">notes<"):
        assert chip in text
    assert "achilles" not in text  # nothing recorded: no chip, and certainly not "achilles 0"


def test_the_list_opens_on_runs_and_all_activities_is_one_click_away(client, conn):
    add_run(conn, 1, "2026-11-12", name="A run")
    add_run(conn, 2, "2026-11-13", type_key="walking", is_run=0, name="A walk")
    opening = client.get("/runs").text
    assert "A run" in opening and "A walk" not in opening
    assert '<a href="/runs#filters" aria-current="true">Runs</a>' in opening
    assert '<a href="/runs?show=all#filters">All activities</a>' in opening
    everything = client.get("/runs?show=all").text
    assert "A run" in everything and "A walk" in everything
    assert '<a href="/runs?show=all#filters" aria-current="true">All activities</a>' in everything
    explicit = client.get("/runs?show=runs").text
    assert "A run" in explicit and "A walk" not in explicit


def test_anything_but_all_means_runs(client, conn):
    add_run(conn, 1, "2026-11-12", name="A run")
    add_run(conn, 2, "2026-11-13", type_key="walking", is_run=0, name="A walk")
    assert "A walk" not in client.get("/runs?show=nonsense").text


def test_the_pager_keeps_the_choice_of_activities(client, conn):
    first = date(2026, 1, 1)
    for number in range(45):
        add_run(conn, number + 1, (first + timedelta(days=number)).isoformat())
    assert "/runs?page=2&amp;show=runs" in client.get("/runs").text
    assert "/runs?page=2&amp;show=all" in client.get("/runs?show=all").text


def week_of(today):
    return today - timedelta(days=today.weekday())


def test_the_main_page_shows_this_and_last_week_and_month(client, conn):
    today = date.today()
    add_run(conn, 1, today.isoformat(), distance=8000.0, duration=2700.0)
    add_run(conn, 2, (week_of(today) - timedelta(days=3)).isoformat(), distance=5000.0)
    text = client.get("/totals").text
    for heading in ("This week", "Last week", "This month", "Last month", "This year", "Last year"):
        assert heading in text, heading
    assert "8.0 km" in text  # today's run, this week
    assert "<summary>Weeks</summary>" in text and "<summary>Months</summary>" in text
    assert "<summary>Years</summary>" not in text  # the years are an Easy table now
    # Both tables start open (side by side on a laptop). Only a narrow screen closes the months.
    assert '<details class="totals-table" open>\n          <summary>Weeks' in text
    assert (
        '<details class="totals-table" open data-closed-on-narrow>\n          <summary>Months'
        in text
    )
    assert text.count('<svg class="bar accent"') == 24  # a bar for each of 12 weeks and 12 months
    assert "<meter" not in text


def test_the_easy_tables_come_below_the_weeks_and_months_tables_and_line_up_with_them(client, conn):
    add_run(conn, 1, date.today().isoformat(), distance=8000.0, duration=2830.0, **ZONES)
    text = client.get("/totals").text
    summaries = re.findall(r"<summary>([^<]+)</summary>", text)
    assert summaries == [
        "Weeks",
        "Months",
        "Easy, last 12 weeks",
        "Easy, last 12 months",
        "Easy, by year",
    ]
    assert "Zone 2" not in " ".join(summaries)  # the tables say what they are: easy
    tables = re.findall(r"<table[^>]*>.*?</table>", text, re.S)
    plain_tables = [t for t in tables if 'class="easy"' not in t and 'class="zones"' not in t]
    easy = [t for t in tables if 'class="easy"' in t]
    assert len(plain_tables) == 2 and len(easy) == 3
    for table in (*plain_tables, *easy[:2]):
        assert table.count("<tr") - 1 == 12, table[:60]  # twelve rows under the header, each
    assert easy[2].count("<tr") - 1 == 1  # by year: one year, the one the run is in
    # The weeks and months sit side by side on a laptop. The three Easy tables have eight columns,
    # which don't fit in half the page, so they are stacked. On a phone the months and the years
    # start closed.
    assert text.count('<div class="totals-tables">') == 1
    assert text.count('<div class="totals-tables stacked">') == 1
    assert text.count("data-closed-on-narrow") == 3
    assert text.index("Easy, last 12 weeks") > text.index("<summary>Months</summary>")


def easy_rows(text, table_number=0, with_breaks=False):
    """The rows of an Easy table (0 the weeks, 1 the months, 2 the years) as lists of cells.

    The marker rows that say the zones changed are left out unless `with_breaks` is true.
    """
    table = re.findall(r'<table class="easy">.*?</table>', text, re.S)[table_number]
    body = re.search(r"<tbody>(.*?)</tbody>", table, re.S).group(1)
    rows = re.findall(r"<tr(?: [^>]*)?>.*?</tr>", body, re.S)
    if not with_breaks:
        rows = [row for row in rows if "series-break" not in row]
    return [re.findall(r"<td[^>]*>(.*?)</td>", row, re.S) for row in rows]


def plain(cell):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()


def segments(cell):
    """The parts of a stacked bar as (colour class, start, width), each out of 100."""
    return [
        (match.group(1), float(match.group(2)), float(match.group(3)))
        for match in re.finditer(
            r'<rect class="bar-fill (zone-\d)" x="([0-9.]+)" width="([0-9.]+)"', cell
        )
    ]


def test_each_easy_row_shows_runs_distance_run_time_time_easy_and_the_mix(client, conn):
    add_run(conn, 0, "2020-01-01", type_key="walking", is_run=0)  # the data starts long ago
    add_run(conn, 1, date.today().isoformat(), distance=8000.0, duration=2830.0, **ZONES)
    text = client.get("/totals").text
    assert re.search(
        r"<th>Week</th><th>Runs</th><th>Distance</th><th>Run time</th>"
        r'<th title="Everything below the top of zone 2[^"]*">Easy</th>'
        r'<th class="bar-column">.*?</th><th title="Zone 3">Z3</th>'
        r'<th title="Zones 4 and 5 together">Z4\+</th>',
        text,
        re.S,
    )
    assert "Total time" not in text  # it is the run time: cycling is never in it
    easy_table = re.findall(r'<table class="easy">.*?</table>', text, re.S)[0]
    assert ">Zone 2<" not in easy_table  # the column says Easy, which is what it is
    rows = easy_rows(text)
    assert len(rows) == 12
    this_week = rows[0]
    # 80 s below zone 1, 130 s in zone 1 and 860 s in zone 2 make 17:50, 38% of the run.
    assert [plain(c) for c in this_week[1:5]] == ["1", "8.0 km", "47:10", "17:50 (38%)"]
    assert [plain(c) for c in this_week[6:8]] == ["43%", "20%"]  # zone 3, zones 4 and up
    # One bar split into grey, blue, green and amber, each part starting where the last one ended.
    parts = segments(this_week[5])
    assert [tone for tone, _, _ in parts] == ["zone-1", "zone-2", "zone-3", "zone-4"]
    assert parts[0][1] == 0 and all(
        parts[i][1] == pytest.approx(parts[i - 1][1] + parts[i - 1][2], abs=0.02) for i in (1, 2, 3)
    )
    assert parts[1][2] == pytest.approx(
        860 / 2830 * 100, abs=0.02
    )  # the blue part is zone 2: 860 of the run's 2830 s
    assert parts[-1][1] + parts[-1][2] <= 100.01
    assert 'aria-label="Easy 38%, zone 3 43%, zones 4 and 5 20%"' in this_week[5]


def test_a_week_where_only_some_runs_have_zone_times_says_so_beside_its_name(client, conn):
    add_run(conn, 0, "2020-01-01", type_key="walking", is_run=0)
    add_run(conn, 1, date.today().isoformat(), duration=2830.0, **ZONES)
    add_run(conn, 2, date.today().isoformat(), duration=3000.0)
    row = easy_rows(client.get("/totals").text)[0]
    assert "(1 of 2 runs)" in plain(row[0])
    assert plain(row[4]) == "17:50 (38%)"  # the share is of the run that has zone times


def test_a_week_with_no_data_looks_different_from_a_week_with_no_runs(client, conn):
    first = date.today() - timedelta(days=30)
    add_run(conn, 1, first.isoformat())
    text = client.get("/totals").text
    rows = easy_rows(text)
    weeks = [(plain(r[0]), plain(r[1]), plain(r[2])) for r in rows]
    no_data = [w for w in weeks if "no data" in w[0]]
    quiet = [w for w in weeks if w[1] == "0"]
    assert no_data and quiet
    assert all(w[1] == "–" and w[2] == "–" for w in no_data)  # unknown
    assert all(w[2] == "0.0 km" for w in quiet)  # a real gap: nothing was run
    # The no-data rows are muted, and say so in words beside the name.
    assert "tr.no-data td { color: var(--muted); }" in client.get("/static/app.css").text
    assert '<tr class="no-data">' in text and "(no data)" in text


def test_the_weeks_and_months_tables_mark_no_data_in_their_own_rows(client, conn):
    first = date.today() - timedelta(days=30)
    add_run(conn, 1, first.isoformat())
    text = client.get("/totals").text
    plain_rows = re.findall(
        r'<tr class="no-data">\s*<td class="label">(.*?)</td>\s*<td>(.*?)</td>\s*<td>(.*?)</td>',
        text,
        re.S,
    )
    assert plain_rows
    assert all(
        "no data" in plain(label) and runs == "–" and km == "–" for label, runs, km in plain_rows
    )


def test_every_no_data_row_is_muted_in_every_table_and_no_other_row_is(client, conn):
    first = date.today() - timedelta(days=30)
    add_run(conn, 1, first.isoformat())
    text = client.get("/totals").text
    tables = re.findall(r"<table(?: [^>]*)?>.*?</table>", text, re.S)
    assert len(tables) == 5
    for table in tables:
        body = re.search(r"<tbody>(.*?)</tbody>", table, re.S).group(1)
        rows = re.findall(r"<tr( [^>]*)?>(.*?)</tr>", body, re.S)
        flagged = [("no-data" in (attrs or "")) for attrs, _ in rows]
        said_so = ["(no data)" in plain(cells) for _, cells in rows]
        if "<th>Year</th>" in table:
            # The years start with the first run's year, so none of them comes before our data.
            assert len(rows) == date.today().year - first.year + 1
            assert not any(flagged) and not any(said_so)
        else:
            assert len(rows) == 12
            assert flagged == said_so and any(flagged), table[:60]


def test_a_retest_shows_a_marker_row_under_the_period_it_happened_in(client, conn):
    add_run(conn, 0, "2020-01-01", type_key="walking", is_run=0)
    old = dict(zone1_low_bpm=98, zone2_low_bpm=123, zone3_low_bpm=139, zone4_low_bpm=151,
               zone5_low_bpm=165, zone5_high_bpm=177)  # fmt: skip
    new = dict(zone1_low_bpm=104, zone2_low_bpm=130, zone3_low_bpm=146, zone4_low_bpm=158,
               zone5_low_bpm=172, zone5_high_bpm=184)  # fmt: skip
    add_run(
        conn, 1, (date.today() - timedelta(days=20)).isoformat(), duration=2830.0, **ZONES, **old
    )
    add_run(
        conn, 2, (date.today() - timedelta(days=2)).isoformat(), duration=2830.0, **ZONES, **new
    )
    text = client.get("/totals").text
    markers = re.findall(r'<tr class="series-break"><td colspan="8">(.*?)</td></tr>', text, re.S)
    assert markers, "no marker row"
    assert all("easy ran up to 138 bpm, now up to 145 bpm" in plain(m) for m in markers)
    assert all("Shares either side of this line use different zones." in plain(m) for m in markers)
    assert len(markers) == 3  # one under a week, one under a month and one under the year
    # The marker row is an extra row, not a week or month: each table still has twelve of those.
    for table in (0, 1):
        assert len(easy_rows(text, table)) == 12
        assert len(easy_rows(text, table, with_breaks=True)) == 13
    # From the year of the first run, 20 days ago (not from the walk in 2020: no running then).
    years = date.today().year - (date.today() - timedelta(days=20)).year + 1
    assert len(easy_rows(text, 2)) == years
    assert len(easy_rows(text, 2, with_breaks=True)) == years + 1
    assert "border-top: 2px dashed var(--zone-4)" in client.get("/static/app.css").text


def test_no_marker_when_the_zones_have_not_moved(client, conn):
    add_run(conn, 0, "2020-01-01", type_key="walking", is_run=0)
    add_run(conn, 1, date.today().isoformat(), duration=2830.0, **ZONES)
    assert 'class="series-break"' not in client.get("/totals").text


def test_the_page_says_zone_2_is_not_a_target(client, conn):
    add_run(conn, 1, date.today().isoformat(), **ZONES)
    text = client.get("/totals").text
    assert "Zone 3 is useful base work too, so a high share of easy is not a target." in text
    assert "Easy is everything below the top of zone 2: below zone 1, zone 1 and zone 2." in text
    assert "cycling and other activities left out" in text


def test_the_main_page_has_six_distance_tiles_then_easy_and_climb(client, conn):
    today = date.today()
    add_run(conn, 1, today.isoformat(), distance=8000.0, duration=2830.0, elev_gain_m=52.0, **ZONES)
    text = client.get("/totals").text
    tiles = re.findall(
        r'<div class="tile">\s*<h2>(.*?)</h2>\s*<p class="big">(.*?)</p>', text, re.S
    )
    titles = [
        re.sub(r"<[^>]+>", "", re.sub(r"\s*<small>.*?</small>", "", title)).strip()
        for title, _ in tiles
    ]
    assert titles == [
        "This week", "Last week", "This month", "Last month", "This year", "Last year",
        "Easy, this month", "Easy, last month", "Climb, this month", "Climb, last month",
    ]  # fmt: skip
    assert text.count('<div class="tiles tiles-distance">') == 1  # six boxes in the first row
    assert text.count('<div class="tiles tiles-metrics">') == 1  # four in the second
    values = dict(zip(titles, [value for _, value in tiles], strict=True))
    assert values["Easy, this month"] == "17:50"  # a time
    assert values["Climb, this month"] == "52 m"
    assert values["Easy, last month"] == values["Climb, last month"] == "–"
    css = client.get("/static/app.css").text
    assert "grid-template-columns: repeat(4, minmax(0, 1fr))" in css  # the easy and climb row
    assert "grid-template-columns: repeat(6, minmax(0, 1fr))" in css  # the six distance boxes


def test_the_tables_share_a_row_and_a_small_script_closes_the_months_on_a_phone(client, conn):
    add_run(conn, 1, date.today().isoformat())
    text = client.get("/totals").text
    assert '<div class="totals-tables">' in text
    assert '<script src="/static/totals-layout.js" defer></script>' in text
    script = client.get("/static/totals-layout.js")
    assert script.status_code == 200 and "data-closed-on-narrow" in script.text
    assert "(max-width: 60rem)" in script.text
    assert "@media (min-width: 60rem)" in client.get("/static/app.css").text  # the same breakpoint


def test_the_main_pages_use_the_wide_layout_and_form_pages_keep_a_column(client, conn):
    add_run(conn, 1, date.today().isoformat())
    for path in ("/", "/totals", "/runs", "/export"):
        assert "<main>" in client.get(path).text, path
    assert '<main class="narrow entry">' in client.get("/activities/1").text  # the diary page
    for path in ("/settings", "/types", f"/types/{type_ids(conn)['feel']}", "/missing"):
        assert '<main class="narrow">' in client.get(path).text, path
    css = client.get("/static/app.css").text
    assert "main { max-width: 80rem;" in css and "main.narrow { max-width: 44rem; }" in css


def test_the_run_page_reads_from_the_top_down_and_keeps_the_rest_in_a_drawer(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES)
    add_laps(conn, 1, (1000.0, 360.0, False))
    text = client.get("/activities/1").text
    markers = [
        '<p class="hero">',
        'class="easy"',
        '<dl class="meta">',
        'id="enrichment-form"',
        '<details class="more">',
        "Time in heart rate zones",
        "<h2>Laps</h2>",
    ]
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(
        positions
    )  # the distance, Easy, the figures, the form, then the rest
    css = client.get("/static/app.css").text
    assert "run-layout" not in css and "24rem" not in css  # one column: no form beside the numbers


def test_the_totals_count_runs_and_not_other_activities(client, conn):
    today = date.today().isoformat()
    add_run(conn, 1, today, distance=8000.0)
    add_run(conn, 2, today, type_key="indoor_cycling", is_run=0, distance=40000.0, duration=1800.0)
    text = client.get("/totals").text
    tile = re.search(
        r'<div class="tile">\s*<h2>(?:<a [^>]*>)?This week.*?</div>', text, re.S
    ).group(0)
    assert "8.0 km" in tile and "40.0 km" not in tile
    assert "1 other · 30:00" in tile  # cross-training time is shown, separately


def test_the_tiles_and_tables_are_on_the_totals_page_and_not_on_the_home_page(client, conn):
    add_run(conn, 1, date.today().isoformat())
    assert 'class="totals"' in client.get("/totals").text
    home = client.get("/").text
    assert 'class="totals"' not in home and 'class="tile"' not in home
    assert '<table class="easy"' not in home


def test_there_are_no_totals_until_there_is_a_run(client, conn):
    page = client.get("/totals").text
    assert 'class="totals"' not in page and "Nothing to add up yet" in page
    add_run(conn, 1, date.today().isoformat(), type_key="walking", is_run=0)
    assert 'class="totals"' not in client.get("/totals").text  # a walk is not a run


def test_the_main_pages_week_matches_the_export_packs_week(client, conn):
    today = date.today()
    for number, days_ago in enumerate((1, 3, 6, 9), start=1):
        add_run(conn, number, (today - timedelta(days=days_ago)).isoformat(),
                distance=1000.0 * number, duration=300.0 * number, elev_gain_m=10.0 * number)  # fmt: skip
    pack = build_pack(conn, weeks=2, today=today)
    this_week = dict(dashboard.build(conn, today).tiles)["This week"]
    packed = pack.weeks[-1].totals
    assert this_week.runs == str(packed.runs)
    assert this_week.distance == f"{packed.distance_km:.1f} km"


@pytest.mark.parametrize("path", ["/", "/totals", "/runs"])
def test_the_main_pages_need_no_inline_styles_or_scripts(client, conn, path):
    add_run(conn, 1, date.today().isoformat())
    text = client.get(path).text
    assert not re.search(r'\sstyle="|\son[a-z]+=', text)
    assert not re.search(r"<script(?![^>]*\bsrc=)", text)


def test_the_list_is_paged(client, conn):
    first = date(2026, 1, 1)
    for number in range(45):
        add_run(
            conn,
            number + 1,
            (first + timedelta(days=number)).isoformat(),
            name=f"Run number {number + 1}",
        )
    page_one = client.get("/runs").text
    assert page_one.count('<li class="run') == 40
    assert "Older →" in page_one and "Newer" not in page_one
    assert "Run number 45" in page_one and "Run number 5<" not in page_one

    page_two = client.get("/runs?page=2").text
    assert page_two.count('<li class="run') == 5
    assert "← Newer" in page_two and "Older →" not in page_two
    assert "Run number 5<" in page_two


def test_a_silly_page_number_shows_the_first_page(client, conn):
    add_run(conn, 1)
    assert "Synthetic run" in client.get("/runs?page=0").text
    assert "Synthetic run" in client.get("/runs?page=-3").text


# ---------------------------------------------------------------- one run


def test_an_unknown_run_is_a_404(client):
    assert client.get("/activities/999").status_code == 404


def test_the_run_page_shows_the_numbers_and_the_laps(client, conn):
    add_run(conn, 1, "2026-11-12", name="Long run", aerobic_training_effect=3.1,
            anaerobic_training_effect=0.4, training_load=120.0, avg_cadence=160.6, elev_gain_m=55.0)  # fmt: skip
    add_laps(conn, 1, (1000.0, 371.0, False), (1000.0, 382.0, False), (9.0, 4.0, True))
    text = client.get("/activities/1").text
    day = format_long_date("2026-11-12", date.today())  # "Thursday 12 November", plus the year
    for expected in ("Long run", f"<h1>{day}</h1>", '<p class="hero">8.00<span class="unit">km</span>',
                     "<dd>45:00</dd>", "<dd>5:38</dd>", "<dt>pace /km</dt>", "161 steps/min",
                     "<dd>55 m</dd>", "3.1 aerobic, 0.4 anaerobic", "Training load"):  # fmt: skip
        assert expected in text, expected
    assert text.count("<td>6:11 /km</td>") == 1  # lap 1
    assert '<tr class="partial"' in text  # the leftover final lap is marked
    assert re.search(r"<td>0.01 km</td><td>0:04</td>\s*<td>–</td>", text)  # no pace for 9 m


def hero_of(page):
    match = re.search(r'<p class="hero">(.*?)</p>', page, re.S)
    return match.group(1) if match else None


def test_an_activity_with_no_distance_leads_with_its_time(client, conn):
    """An indoor ride has no distance: a dash in the big type is just a black bar."""
    add_run(conn, 1, "2026-12-04", type_key="indoor_cycling", is_run=0, distance=None,
            duration=1158.0, avg_hr=109, max_hr=127, name="Easy 22 mins")  # fmt: skip
    page = client.get("/activities/1").text
    assert hero_of(page) == '19:18<span class="unit">min</span>'
    assert "–" not in hero_of(page)
    meta = re.search(r'<dl class="meta">(.*?)</dl>', page, re.S).group(1)
    assert "<dt>time</dt>" not in meta  # it is the big figure already
    assert "<dd>109</dd>" in meta and "average heart rate · 127 max" in meta


def test_an_activity_with_a_distance_of_zero_leads_with_its_time_too(client, conn):
    add_run(
        conn, 1, "2026-12-04", type_key="indoor_cycling", is_run=0, distance=0.0, duration=600.0
    )
    assert hero_of(client.get("/activities/1").text) == '10:00<span class="unit">min</span>'


def test_a_long_activity_with_no_distance_says_hours(client, conn):
    add_run(
        conn, 1, "2026-12-04", type_key="indoor_cycling", is_run=0, distance=None, duration=3734.0
    )
    assert hero_of(client.get("/activities/1").text) == '1:02:14<span class="unit">h</span>'


def test_an_activity_with_a_distance_still_leads_with_it(client, conn):
    add_run(conn, 1, "2026-12-04", type_key="cycling", is_run=0, distance=40000.0, duration=5400.0)
    page = client.get("/activities/1").text
    assert hero_of(page) == '40.00<span class="unit">km</span>'
    assert "<dt>time</dt>" in re.search(r'<dl class="meta">(.*?)</dl>', page, re.S).group(1)


def test_an_activity_with_no_distance_and_no_time_leaves_the_big_figure_out(client, conn):
    add_run(
        conn, 1, "2026-12-04", type_key="indoor_cycling", is_run=0, distance=None, duration=None
    )
    page = client.get("/activities/1")
    assert page.status_code == 200 and hero_of(page.text) is None


def test_a_run_with_no_distance_has_no_pace_tile_of_dashes(client, conn):
    add_run(conn, 1, "2026-12-04", distance=None, duration=1800.0)
    page = client.get("/activities/1").text
    assert hero_of(page) == '30:00<span class="unit">min</span>'
    assert "pace /km" not in page.split('<dl class="meta">')[1].split("</dl>")[0]


def test_a_walk_has_no_laps_or_pace(client, conn):
    add_run(conn, 1, type_key="walking", is_run=0)
    add_laps(conn, 1, (1000.0, 600.0, False))  # even if laps were somehow there
    text = client.get("/activities/1").text
    assert "<h2>Laps</h2>" not in text and "Pace" not in text


ZONES = dict(zone1_s=130.0, zone2_s=860.0, zone3_s=1205.0, zone4_s=510.0, zone5_s=45.0)


def zone_table(text):
    """The rows of the zones table as (zone, time, share), or None if the page has none."""
    match = re.search(r'<table class="zones">(.*?)</table>', text, re.S)
    if not match:
        return None
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", match.group(1), re.S)[1:]
    return [
        (
            re.search(r"<td>([^<]+)</td>", row).group(1),
            *re.findall(r"<td>([^<]+)</td>", row)[1:],
        )
        for row in rows
    ]


def test_a_run_page_shows_the_time_in_each_zone_and_the_rest(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES)  # the zones add up to 2750 s
    text = client.get("/activities/1").text
    assert "Time in heart rate zones" in text
    assert zone_table(text) == [  # the rest of the run first, then zone 1 up to zone 5
        ("Below zone 1", "1:20", "3%"),
        ("Zone 1", "2:10", "5%"),
        ("Zone 2", "14:20", "30%"),
        ("Zone 3", "20:05", "43%"),
        ("Zone 4", "8:30", "18%"),
        ("Zone 5", "0:45", "2%"),
    ]
    assert "had set on the day of the run" in text


ZONE_BOUNDS = dict(
    zone1_low_bpm=98,
    zone2_low_bpm=123,
    zone3_low_bpm=139,
    zone4_low_bpm=151,
    zone5_low_bpm=165,
    zone5_high_bpm=177,
)


def test_a_run_page_shows_the_heart_rates_each_zone_covered_that_day(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES, **ZONE_BOUNDS)
    text = client.get("/activities/1").text
    assert "<th>Heart rate</th>" in text
    assert zone_table(text) == [
        ("Below zone 1", "under 98 bpm", "1:20", "3%"),
        ("Zone 1", "98 to 122 bpm", "2:10", "5%"),
        ("Zone 2", "123 to 138 bpm", "14:20", "30%"),
        ("Zone 3", "139 to 150 bpm", "20:05", "43%"),
        ("Zone 4", "151 to 164 bpm", "8:30", "18%"),
        ("Zone 5", "165 to 177 bpm", "0:45", "2%"),
    ]
    assert "can differ a few beats from other runs" in text


def test_a_run_with_no_saved_ranges_shows_none_and_never_todays_zones(client, conn):
    """Plan D22: a run without boundaries is left without, not given the profile's zones."""
    profile.set_value(conn, "hr_zone1_floor", "111", "user")
    profile.set_value(conn, "hr_zone2_floor", "133", "user")
    conn.commit()
    add_run(conn, 1, duration=2830.0, **ZONES)
    text = client.get("/activities/1").text
    assert "Heart rate</th>" not in text and "bpm" not in text.split("<h2>Notes</h2>")[0]
    assert "111" not in text and "133" not in text
    assert "This run has no saved heart rate ranges" in text
    assert [row[0] for row in zone_table(text)][:2] == ["Below zone 1", "Zone 1"]


def test_boundaries_that_are_not_rising_are_treated_as_not_recorded(client, conn):
    broken = {**ZONE_BOUNDS, "zone3_low_bpm": 120}
    add_run(conn, 1, duration=2830.0, **ZONES, **broken)
    assert "bpm" not in client.get("/activities/1").text.split("<h2>Notes</h2>")[0]


def zone_bars(text):
    """Each zone bar on the page as (colour class, width of its filled part out of 100)."""
    return [
        (match.group(1), float(match.group(2)))
        for match in re.finditer(
            r'<svg class="bar (zone-[a-z0-9]+)"[^>]*><rect class="bar-track"[^>]*/>'
            r'<rect class="bar-fill" width="([0-9.]+)"',
            text,
        )
    ]


def test_the_zone_bars_are_scaled_to_the_whole_run_and_each_zone_has_its_own_colour(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES)
    text = client.get("/activities/1").text
    assert zone_bars(text) == [
        ("zone-below", 2.83),  # 80 s of 2830
        ("zone-1", 4.59),
        ("zone-2", 30.39),
        ("zone-3", 42.58),  # 1205 s of 2830, the 43% in the table
        ("zone-4", 18.02),
        ("zone-5", 1.59),
    ]
    # What a screen reader says for a bar: of the time with a heart rate reading.
    assert 'aria-label="43% of the time with a heart rate reading"' in text
    assert "<meter" not in text  # drawn as SVG: a meter's colours are ignored by some browsers


def test_a_bar_never_runs_past_the_end_of_its_track(client, conn):
    add_run(conn, 1, duration=1000.0, **ZONES)  # the zones add up to more than the run's time
    assert max(width for _, width in zone_bars(client.get("/activities/1").text)) <= 100


def bar_markup(value, maximum, label="x", tone="accent"):
    from runlog.web.pages import TEMPLATES

    return str(TEMPLATES.env.get_template("_bar.html").module.bar(value, maximum, label, tone))


def fill_width(markup):
    return float(re.search(r'class="bar-fill" width="([0-9.]+)"', markup).group(1))


def test_the_bar_template_clamps_and_copes_with_a_zero_maximum():
    """The pages never hand it a bad value, but a bar must never draw past its track."""
    assert fill_width(bar_markup(150, 100)) == 100  # over the end: stops at the end
    assert fill_width(bar_markup(5, 10)) == 50
    assert fill_width(bar_markup(0, 10)) == 0
    assert fill_width(bar_markup(7, 0)) == 0  # nothing to scale by: empty, no crash
    assert 'aria-label="a &amp; b"' in bar_markup(1, 2, "a & b")  # the label is escaped
    assert 'class="bar zone-3"' in bar_markup(1, 2, tone="zone-3")


def stacked_markup(segments, label="x"):
    from runlog.web.pages import TEMPLATES

    return str(TEMPLATES.env.get_template("_bar.html").module.stacked_bar(segments, label))


def test_the_stacked_bar_lays_its_parts_end_to_end_and_never_past_the_track():
    parts = segments(
        stacked_markup([(10, "zone-1"), (30, "zone-2"), (35, "zone-3"), (15, "zone-4")])
    )
    assert parts == [("zone-1", 0, 10), ("zone-2", 10, 30), ("zone-3", 40, 35), ("zone-4", 75, 15)]
    # Parts that add up to more than 100 are cut off at the end of the track.
    over = segments(stacked_markup([(60, "zone-1"), (60, "zone-2"), (60, "zone-3")]))
    assert over == [("zone-1", 0, 60), ("zone-2", 60, 40), ("zone-3", 100, 0)]
    assert segments(stacked_markup([])) == []  # no parts: just the empty track
    assert 'class="bar-track"' in stacked_markup([])
    assert 'aria-label="a &amp; b"' in stacked_markup([], "a & b")  # the label is escaped


def test_shares_never_add_up_to_more_than_a_whole_even_if_a_runs_zone_times_exceed_its_time(
    client, conn
):
    add_run(conn, 0, "2020-01-01", type_key="walking", is_run=0)
    add_run(
        conn,
        1,
        date.today().isoformat(),
        duration=1000.0,
        zone1_s=500.0,
        zone2_s=500.0,
        zone3_s=500.0,
        zone4_s=500.0,
        zone5_s=500.0,
    )  # 2500 s of zones in a 1000 s run
    row = easy_rows(client.get("/totals").text)[0]
    # Of the 2500 s: easy is zones 1 and 2, 1000 s or 16:40, 40%; zone 3 20%; zones 4 and up 40%.
    assert plain(row[4]) == "16:40 (40%)"
    assert [plain(row[6]), plain(row[7])] == ["20%", "40%"]
    parts = segments(row[5])
    assert sum(width for _, _, width in parts) <= 100.01 and parts[-1][1] + parts[-1][2] <= 100.01


def test_the_zone_colours_are_grey_then_blue_green_amber_and_raspberry_in_both_themes(client):
    css = client.get("/static/app.css").text
    light, dark = css.split("@media (prefers-color-scheme: dark)")[:2]
    for theme in (light, dark):
        colours = dict(re.findall(r"--(zone-[a-z0-9]+): (#[0-9a-f]{6});", theme))
        assert set(colours) == {"zone-grey", "zone-2", "zone-3", "zone-4", "zone-5"}
        assert len(set(colours.values())) == 5  # five different colours
    assert "svg.bar.zone-below, svg.bar.zone-1 { --bar: var(--zone-grey); }" in css  # the same grey
    for zone in (2, 3, 4, 5):
        assert f"svg.bar.zone-{zone} {{ --bar: var(--zone-{zone}); }}" in css


def test_the_laps_table_has_alternate_row_shading(client, conn):
    add_run(conn, 1)
    add_laps(conn, 1, (1000.0, 360.0, False), (1000.0, 350.0, False), (1000.0, 340.0, False))
    assert '<table class="laps">' in client.get("/activities/1").text
    assert (
        "table.laps tbody tr:nth-child(even) { background: var(--row-alt); }"
        in client.get("/static/app.css").text
    )


def test_the_distance_is_the_one_big_figure(client, conn):
    add_run(conn, 1)
    css = client.get("/static/app.css").text
    hero = float(
        re.search(r"\.hero \{[^}]*font-size: clamp\([\d.]+rem, [\d.]+vw, ([\d.]+)rem\)", css).group(
            1
        )
    )
    figure = float(re.search(r"\.meta dd \{[^}]*font-size: ([\d.]+)rem", css).group(1))
    assert hero >= 4 * figure  # nothing else on the page comes near it


def test_the_form_asks_how_it_felt_and_its_heading_is_shown(client, conn):
    add_run(conn, 1)
    assert "<h2>How did it feel?</h2>" in client.get("/activities/1").text
    css = client.get("/static/app.css").text
    assert ".run-notes" not in css  # the heading used to be hidden beside the numbers: no longer


def stat_labels(text):
    return re.findall(r"<dt>([^<]+)</dt>", text)


def easy_band(text):
    """The Easy band under a run's distance: its words, its parts and its bar, or None."""
    match = re.search(r'<section class="easy".*?</section>', text, re.S)
    if not match:
        return None
    band = match.group(0)
    return {
        "head": re.sub(
            r"<[^>]+>", "", re.search(r'<p class="easy-head">(.*?)</p>', band, re.S).group(1)
        ),
        "parts": [
            re.sub(r"<[^>]+>", "", part).strip()
            for part in re.findall(r"<li>(.*?)</li>", band, re.S)
        ],
        "bar": re.findall(r'<rect class="bar-fill (zone-\d)"', band),
    }


def test_a_run_leads_with_how_much_of_it_was_easy(client, conn):
    add_run(conn, 1, duration=2830.0, run_s=2480.0, walk_s=350.0, stand_s=0.0,
            run_distance_m=7800.0, **ZONES)  # fmt: skip
    text = client.get("/activities/1").text
    band = easy_band(text)
    # Everything below the top of zone 2: 1:20 below zone 1, 2:10 in zone 1 and 14:20 in zone 2,
    # of the 47:10 with a heart rate reading (the 2750 s in the zones, and the 80 s left over).
    assert band["head"] == "38% easy17:50 of 47:10 was below the top of zone 2"
    assert band["parts"] == [
        "Easy 38% · 17:50",
        "Zone 3 43% · 20:05",
        "Zones 4 and up 20% · 9:15",
    ]
    assert band["bar"] == ["zone-2", "zone-3", "zone-4"]
    assert "Time in zone 2" not in text  # the zones table still has zone 2 on its own
    # It is the three rows of the zones table added up.
    assert ("Below zone 1", "1:20", "3%") in zone_table(text)
    assert ("Zone 1", "2:10", "5%") in zone_table(text)
    assert ("Zone 2", "14:20", "30%") in zone_table(text)


def test_the_easy_band_comes_before_the_other_figures_and_zone_3_is_never_a_target(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES)
    text = client.get("/activities/1").text
    assert text.index('class="easy"') < text.index('<dl class="meta">')
    assert "target" not in easy_band_text(text).lower()


def easy_band_text(text):
    return re.search(r'<section class="easy".*?</section>', text, re.S).group(0)


def test_there_is_no_easy_band_without_zone_times_or_for_a_walk(client, conn):
    add_run(conn, 1)  # no zone times
    add_run(conn, 2, type_key="walking", is_run=0, **ZONES)
    assert easy_band(client.get("/activities/1").text) is None
    assert easy_band(client.get("/activities/2").text) is None


def test_with_the_exact_time_below_zone_1_a_dropout_has_its_own_row_and_is_not_easy(client, conn):
    # 2750 s in the zones, 20 s exactly below zone 1 and 60 s with no heart rate reading.
    add_run(conn, 1, duration=2830.0, below_zone1_s=20.0, **ZONES)
    text = client.get("/activities/1").text
    assert zone_table(text) == [
        ("Below zone 1", "0:20", "1%"),
        ("Zone 1", "2:10", "5%"),
        ("Zone 2", "14:20", "31%"),
        ("Zone 3", "20:05", "44%"),
        ("Zone 4", "8:30", "18%"),
        ("Zone 5", "0:45", "2%"),
        ("No heart rate reading", "1:00", "–"),
    ]
    # Easy is 20 + 130 + 860 s of the 2770 s with a reading: the dropout is neither.
    assert easy_band(text)["head"] == "36% easy16:50 of 46:10 was below the top of zone 2"
    assert 'title="Time under the lowest heart rate of zone 1"' in text
    assert "It is in no zone and in no share." in text
    rows = re.findall(r'<tr class="partial"[^>]*>', text)
    assert len(rows) == 2  # both the below zone 1 row and the dropout row are set apart


def test_without_the_exact_figure_the_whole_rest_is_below_zone_1_as_before(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES)
    text = client.get("/activities/1").text
    assert "The rest of the run: below zone 1, or with no heart rate reading" in text
    assert "No heart rate reading" not in text.replace("with no heart rate reading", "")


def test_a_run_whose_zones_fill_it_has_no_below_zone_1_row(client, conn):
    add_run(conn, 1, duration=2750.0, **ZONES)
    assert "Below zone 1" not in client.get("/activities/1").text


def test_a_run_with_no_zone_times_has_no_zones_section(client, conn):
    add_run(conn, 1)
    text = client.get("/activities/1").text
    assert "heart rate zones" not in text and zone_table(text) is None


def test_a_walk_never_shows_zones_or_run_walk_time(client, conn):
    add_run(conn, 1, type_key="walking", is_run=0, run_s=100.0, walk_s=50.0, **ZONES)
    text = client.get("/activities/1").text
    assert "heart rate zones" not in text and "Running time" not in text


def test_a_run_page_shows_running_and_walking_time_with_their_share(client, conn):
    add_run(conn, 1, duration=2830.0, run_s=2480.0, walk_s=350.0, stand_s=3.0,
            run_distance_m=7800.0, walk_distance_m=400.0)  # fmt: skip
    text = client.get("/activities/1").text
    assert "<dt>Running time</dt><dd>41:20 (88%)</dd>" in text
    assert "<dt>Walking time</dt><dd>5:50 (12%)</dd>" in text
    assert "<dt>Running pace</dt><dd>5:18 /km (no walking)</dd>" in text
    assert "Standing time" not in text  # three seconds is not worth a tile


def test_standing_shows_once_it_is_long_enough_to_matter(client, conn):
    add_run(conn, 1, run_s=2400.0, walk_s=100.0, stand_s=15.0, run_distance_m=7000.0)
    assert "<dt>Standing time</dt><dd>0:15 (1%)</dd>" in client.get("/activities/1").text


def test_a_run_with_no_walking_says_zero_walking(client, conn):
    add_run(conn, 1, run_s=2700.0, walk_s=0.0, stand_s=0.0, run_distance_m=8000.0)
    text = client.get("/activities/1").text
    assert "<dt>Walking time</dt><dd>0:00 (0%)</dd>" in text


def test_a_run_with_no_split_shows_no_running_or_walking_time(client, conn):
    add_run(conn, 1)
    text = client.get("/activities/1").text
    assert "Running time" not in text and "Walking time" not in text and "Running pace" not in text


def test_the_run_page_with_zones_needs_no_inline_styles_or_scripts(client, conn):
    add_run(conn, 1, duration=2830.0, **ZONES)
    text = client.get("/activities/1").text
    assert not re.search(r'\sstyle="|\son[a-z]+=', text)
    assert not re.search(r"<script(?![^>]*\bsrc=)", text)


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
    assert 'id="run-title" hx-swap-oob="true">Hill reps</span>' in response.text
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


def test_the_next_run_shortcut_stops_at_runs_with_only_the_watchs_answers(client, conn):
    set_start_date(conn, "2026-11-01")
    add_run(conn, 1, "2026-11-08", name="Has notes")
    add_run(conn, 2, "2026-11-09", name="Only feel and effort")
    add_run(conn, 3, "2026-11-10", name="Newest")
    save_form(client, conn, 1, back="1")
    save_form(client, conn, 2, feel="3", rpe="4")

    response = save_form(client, conn, 3, headers=HTMX, back="2")
    assert 'href="/activities/2">Next run needing notes' in response.text  # not run 1

    save_form(client, conn, 2, headers=HTMX, notes="easy")
    again = save_form(client, conn, 3, headers=HTMX, back="3")
    assert "Next run needing notes" not in again.text  # run 1 has notes too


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
    assert response.status_code == 303 and response.headers["location"] == "/settings?saved=start"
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


@pytest.fixture
def behind_tailscale(settings, conn):
    """The app as `tailscale serve` shows it: https outside, plain http and a loopback Host inside."""
    behind = load_settings(
        {
            "RUNLOG_DATA_DIR": str(settings.data_dir),
            "RUNLOG_TRUSTED_ORIGINS": "https://nas.example.ts.net",
        }
    )
    return TestClient(create_app(behind), base_url="http://127.0.0.1:8000")


def post_a_rating(client, conn, origin, host=None):
    ids = type_ids(conn)
    headers = {"Origin": origin, **({"Host": host} if host else {})}
    return client.post(
        "/activities/1/enrichments", data={f"value_{ids['feel']}": "3"}, headers=headers
    )


def test_behind_an_https_proxy_a_listed_origin_is_allowed_whichever_host_the_proxy_sends(
    behind_tailscale, conn
):
    add_run(conn, 1)
    for host in ("127.0.0.1:8000", "nas.example.ts.net"):
        conn.execute("DELETE FROM enrichments")
        conn.commit()
        response = post_a_rating(behind_tailscale, conn, "https://nas.example.ts.net", host)
        assert response.status_code == 200, host
        assert saved(conn, 1)["feel"] == (3.0, None, None), host


def test_the_same_post_is_refused_when_the_origin_is_not_listed(client, conn):
    add_run(conn, 1)
    assert post_a_rating(client, conn, "https://nas.example.ts.net").status_code == 403
    assert saved(conn, 1) == {}


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://nas.example.ts.net",  # the listed name, but not the listed scheme
        "https://nas.example.ts.net:8443",  # nor the listed port
        "https://nas.example.ts.net.evil.example",
        "null",
    ],
)
def test_listing_one_origin_opens_the_door_to_nothing_else(behind_tailscale, conn, origin):
    add_run(conn, 1)
    assert post_a_rating(behind_tailscale, conn, origin).status_code == 403
    assert saved(conn, 1) == {}


def test_the_host_name_of_a_listed_origin_passes_the_host_check_and_others_still_do_not(
    behind_tailscale,
):
    assert (
        behind_tailscale.get("/healthz", headers={"Host": "nas.example.ts.net"}).status_code == 200
    )
    assert behind_tailscale.get("/healthz", headers={"Host": "evil.example"}).status_code == 400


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


# ---------------------------------------------------------------- settings: athlete profile

GARMIN_ZONES = {
    "trainingMethod": "HR_RESERVE", "restingHeartRateUsed": 50, "lactateThresholdHeartRateUsed": 170,
    "zone1Floor": 110, "zone2Floor": 130, "zone3Floor": 145, "zone4Floor": 160, "zone5Floor": 175,
    "maxHeartRateUsed": 190, "sport": "DEFAULT",
}  # fmt: skip


def profile_values(conn):
    return {
        r["key"]: (r["value"], r["source"])
        for r in conn.execute("SELECT key, value, source FROM profile")
    }


def test_the_profile_form_shows_where_each_value_came_from(client, conn):
    profile.set_from_garmin(conn, "max_hr", "190")
    profile.set_value(conn, "lthr", "160", "user")
    conn.commit()
    page = client.get("/settings").text
    assert re.search(
        r'Max heart rate\s*<input name="max_hr"[^>]*value="190">\s*<small>from Garmin</small>', page
    )
    assert re.search(
        r'Lactate threshold heart rate\s*<input name="lthr"[^>]*value="160">\s*<small>set by you</small>',
        page,
    )
    assert re.search(
        r'Resting heart rate\s*<input name="resting_hr"[^>]*value="">\s*<small>not set</small>',
        page,
    )


def test_saving_the_profile_makes_changed_numbers_yours(client, conn):
    response = client.post(
        "/settings/profile",
        data={
            "max_hr": "185",
            "lthr": "160",
            "data_notes": "From 2026-11-22 my watch records 3D distance.",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == "/settings?saved=profile"
    assert profile_values(conn) == {
        "max_hr": ("185", "user"),
        "lthr": ("160", "user"),
        "data_notes": ("From 2026-11-22 my watch records 3D distance.", "user"),
    }
    page = client.get("/settings?saved=profile").text
    assert "Saved." in page and "my watch records 3D distance." in page


def test_a_bad_profile_is_shown_again_with_what_was_typed_and_nothing_saved(client, conn):
    response = client.post(
        "/settings/profile", data={"max_hr": "999", "lthr": "160", "data_notes": "keep this"}
    )
    assert response.status_code == 200
    assert "Max heart rate: should be between 30 and 250." in response.text
    assert 'value="999"' in response.text and "keep this" in response.text
    assert profile_values(conn) == {}


def test_the_reset_button_only_shows_when_you_have_your_own_values(client, conn):
    assert "Go back to Garmin" not in client.get("/settings").text
    profile.set_from_garmin(conn, "max_hr", "190")
    conn.commit()
    assert "Go back to Garmin" not in client.get("/settings").text  # Garmin's own don't count
    profile.set_value(conn, "lthr", "160", "user")
    conn.commit()
    assert "Go back to Garmin" in client.get("/settings").text


def test_resetting_takes_garmins_values_again_and_keeps_the_data_notes(client, conn, settings):
    from runlog.raw_store import RawStore

    RawStore(settings.raw_dir).save_profile_data("heart_rate_zones", GARMIN_ZONES)
    client.post("/settings/profile", data={"max_hr": "185", "data_notes": "my note"})
    assert profile_values(conn)["max_hr"] == ("185", "user")
    response = client.post("/settings/profile/reset", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/settings?saved=reset"
    values = profile_values(conn)
    assert values["max_hr"] == ("190", "garmin") and values["resting_hr"] == ("50", "garmin")
    assert values["data_notes"] == ("my note", "user")


def test_the_profile_forms_are_protected_from_other_origins(client, conn):
    evil = {"Origin": "http://evil.example"}
    assert client.post("/settings/profile", data={"max_hr": "185"}, headers=evil).status_code == 403
    assert client.post("/settings/profile/reset", headers=evil).status_code == 403
    assert profile_values(conn) == {}


# ---------------------------------------------------------------- about you and your training (D24, D26)


def about_form(**overrides):
    return {
        "about_me": "Aiming to finish a 30 km trail event in May.\nNo health issues to report.",
        "phase_base": "Four easy runs a week.",
        "phase_block": "Two hill sessions and a relaxed long ride.",
        **overrides,
    }


def textarea(page, name):
    match = re.search(rf'<textarea name="{name}"[^>]*>(.*?)</textarea>', page, re.S)
    return html.unescape(match.group(1))


def test_settings_has_a_section_about_you_and_your_training(client, conn):
    page = html.unescape(client.get("/settings").text)
    assert "<h2>About you and your training</h2>" in page
    assert 'action="/settings/about"' in page
    assert (
        textarea(page, "about_me"),
        textarea(page, "phase_base"),
        textarea(page, "phase_block"),
    ) == ("", "", "")
    assert re.search(
        r"""<input type="checkbox" name="in_block" value="1">\s*<span>I'm in a training block right now</span>""",
        page,
    )
    assert "Ticked means a training block, unticked means base building." in page
    assert "Until you save this, the pack doesn't say which phase you are in." in page
    assert "never in a file in the" in page and "repository" in page
    assert page.index("About you and your training") < page.index("<h2>Athlete profile</h2>")


def test_saving_about_you_stores_it_and_shows_it_again(client, conn):
    response = client.post("/settings/about", data={**about_form(), "in_block": "1"},
                           follow_redirects=False)  # fmt: skip
    assert response.status_code == 303 and response.headers["location"] == "/settings?saved=about"
    assert profile_values(conn) == {
        "about_me": (
            "Aiming to finish a 30 km trail event in May.\nNo health issues to report.",
            "user",
        ),
        "phase_base": ("Four easy runs a week.", "user"),
        "phase_block": ("Two hill sessions and a relaxed long ride.", "user"),
        "current_phase": ("block", "user"),
    }
    page = client.get("/settings?saved=about").text
    assert "Saved." in page
    assert textarea(page, "about_me").splitlines() == [
        "Aiming to finish a 30 km trail event in May.",
        "No health issues to report.",
    ]
    assert textarea(page, "phase_block") == "Two hill sessions and a relaxed long ride."
    assert re.search(r'<input type="checkbox" name="in_block" value="1" checked>', page)
    assert "Until you save this" not in page  # a phase is now set


def test_an_unticked_box_saves_base_building_and_shows_unticked_again(client, conn):
    client.post("/settings/about", data=about_form())  # no in_block in the post
    assert profile_values(conn)["current_phase"] == ("base", "user")
    page = client.get("/settings").text
    assert 'name="in_block" value="1">' in page and "checked" not in re.search(
        r'<input type="checkbox"[^>]*>', page
    ).group(0)
    assert "Until you save this" not in page


def test_clearing_a_box_removes_that_text(client, conn):
    client.post("/settings/about", data=about_form())
    client.post("/settings/about", data=about_form(about_me="", phase_base=""))
    assert set(profile_values(conn)) == {"phase_block", "current_phase"}


def test_a_text_that_is_too_long_is_shown_again_with_what_was_typed_and_nothing_saved(client, conn):
    client.post("/settings/about", data=about_form(about_me="kept"))
    response = client.post(
        "/settings/about",
        data={
            **about_form(phase_base="x" * 2001, phase_block="typed but not saved"),
            "in_block": "1",
        },
    )
    assert response.status_code == 200
    assert "Base building: keep it under 2000 characters." in response.text
    assert textarea(response.text, "phase_block") == "typed but not saved"  # what was typed
    assert re.search(r'name="in_block" value="1" checked', response.text)
    assert profile_values(conn)["about_me"] == ("kept", "user")  # nothing was changed
    assert profile_values(conn)["current_phase"] == ("base", "user")


def test_what_you_type_is_escaped_and_cannot_break_out_of_the_page(client, conn):
    nasty = "</textarea><script>alert(1)</script><b>bold</b>"
    client.post("/settings/about", data=about_form(about_me=nasty))
    page = client.get("/settings").text
    assert "<script>alert(1)</script>" not in page and "<b>bold</b>" not in page
    assert textarea(page, "about_me") == nasty  # it comes back as typed


def test_the_textareas_stop_at_the_same_limit_as_the_server(client):
    page = client.get("/settings").text
    for name in ("about_me", "phase_base", "phase_block"):
        assert re.search(rf'<textarea name="{name}"[^>]*maxlength="2000"', page)


def test_about_you_is_protected_from_other_origins(client, conn):
    response = client.post(
        "/settings/about", data=about_form(), headers={"Origin": "http://evil.example"}
    )
    assert response.status_code == 403 and profile_values(conn) == {}


def test_the_heart_rate_form_and_its_reset_leave_about_you_alone(client, conn):
    client.post("/settings/about", data={**about_form(), "in_block": "1"})
    before = {
        k: v
        for k, v in profile_values(conn).items()
        if k in ("about_me", "phase_base", "phase_block", "current_phase")
    }
    client.post("/settings/profile", data={"max_hr": "185", "data_notes": "x"})
    client.post("/settings/profile/reset")
    after = {k: v for k, v in profile_values(conn).items() if k in before}
    assert after == before


def test_the_export_page_carries_what_you_wrote_and_the_phase(client, conn):
    seeded.add_run(conn, 1, "2026-11-20")
    client.post("/settings/about", data={**about_form(), "in_block": "1"})
    page = html.unescape(client.get("/export?by=last&last=1&prompt=none").text)
    assert (
        "## About the runner\n- Aiming to finish a 30 km trail event in May.\n- No health issues to report."
        in page
    )
    assert "## Training phase\nRight now the runner is in a training block." in page
    assert "Base building, in the runner's words:\n- Four easy runs a week." in page


def test_the_download_has_it_too_with_and_without_the_analysis_request(client, conn):
    seeded.add_run(conn, 1, "2026-11-20")
    client.post("/settings/about", data=about_form())
    for query in ("prompt=none", "prompt=analysis"):
        text = client.get(f"/export/download?by=last&last=1&{query}").text
        assert "## About the runner\n- Aiming to finish a 30 km trail event in May." in text
        assert "Right now the runner is in base building." in text
    analysis_only = client.get("/export/download?by=last&last=1&prompt=analysis").text.split(
        "\n---\n"
    )[0]
    assert "30 km" not in analysis_only  # the request in front never holds the runner's own details


def test_the_json_download_has_the_background_and_the_phase(client, conn):
    seeded.add_run(conn, 1, "2026-11-20")
    client.post("/settings/about", data={**about_form(), "in_block": "1"})
    data = json.loads(client.get("/export/download?by=last&last=1&format=json").text)
    assert data["about_runner"][0] == "Aiming to finish a 30 km trail event in May."
    assert data["training_phase"]["current"] == "block"


def test_without_it_the_export_page_says_nothing_about_a_phase(client, conn):
    seeded.add_run(conn, 1, "2026-11-20")
    page = html.unescape(client.get("/export?by=last&last=1&prompt=none").text)
    assert "## About the runner" not in page and "## Training phase" not in page


def test_the_export_warning_covers_what_you_wrote_in_settings(client, conn):
    page = html.unescape(client.get("/export").text)
    assert 'what you wrote under "About you and your training" in Settings' in page
    assert "exactly as you typed them" in page and "read the pack through" in page


# ---------------------------------------------------------------- the export page


def seeded_run(conn, activity_id, day):
    seeded.add_run(conn, activity_id, day)
    for key, number in (("feel", 3), ("back", 2)):
        seeded.save(conn, activity_id, key, num=number)


def textarea_text(html_text):
    match = re.search(r'<textarea id="pack-text"[^>]*>(.*?)</textarea>', html_text, re.S)
    return html.unescape(match.group(1)) if match else None


def recent_day(days_ago=2):
    return (date.today() - timedelta(days=days_ago)).isoformat()


def test_the_export_page_shows_the_pack_ready_to_copy(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get("/export").text
    text = textarea_text(page)
    assert "# Training pack:" in text and "feel 3 · back 2" in text
    assert text.startswith("I'm sharing a data pack")  # the analysis request is on by default
    assert 'id="pack-text" class="pack" readonly' in page
    assert '<button type="button" id="copy-pack"' in page
    assert '<script src="/static/copy.js" defer></script>' in page
    assert "/export/download?by=last&amp;last=2&amp;prompt=analysis&amp;format=md" in page
    assert "read the pack through before you" in page  # the warning about your own words


def test_the_request_for_claude_can_be_left_out(client, conn):
    seeded_run(conn, 1, recent_day())
    text = textarea_text(client.get("/export?prompt=none").text)
    assert text.startswith("# Training pack:") and "I'm sharing a data pack" not in text


def test_the_export_page_can_show_json(client, conn):
    seeded_run(conn, 1, recent_day())
    data = json.loads(textarea_text(client.get("/export?format=json").text))
    assert data["schema_version"] == 6
    assert sum(len(week["runs"]) for week in data["weeks"]) == 1


def test_the_weeks_choice_changes_the_window(client, conn):
    seeded_run(conn, 1, recent_day(2))
    seeded_run(conn, 2, recent_day(20))
    # A run's own heading, not just its date: the date can also turn up as the name of a week in
    # the rolling totals (the Monday of that week), and that is there whatever the window is.
    heading = f"### {recent_day(20)} ("
    assert heading not in textarea_text(client.get("/export?weeks=1&prompt=none").text)
    assert heading in textarea_text(client.get("/export?weeks=4&prompt=none").text)


@pytest.mark.parametrize(
    "query",
    [
        "weeks=0",
        "weeks=abc",
        "weeks=999",
        "weeks=-2",
        "format=xml",
        "prompt=nope",
        "by=last&last=0",
        "by=last&last=abc",
        "by=last&last=501",
        "by=last&last=-1",
        "by=weeks&weeks=0",
        "by=since&since=",
        "by=since&since=yesterday",
        "by=since&since=2999-01-01",
        "by=since&since=2000-01-01",
        "by=nonsense",
    ],
)
def test_bad_export_choices_show_a_message_not_a_pack(client, conn, query):
    page = client.get(f"/export?{query}")
    assert page.status_code == 200
    assert 'role="alert"' in page.text and textarea_text(page.text) is None


def test_the_export_page_opens_on_the_last_two_runs(client, conn):
    for number, days_ago in enumerate((3, 5, 9), start=1):
        seeded.add_run(conn, number, recent_day(days_ago), distance=1000.0 * number)
    page = client.get("/export?prompt=none").text
    text = textarea_text(page)
    assert "(last 2 runs)" in text.splitlines()[0]
    runs = text.split("\n## Totals\n", 1)[1]  # the rolling totals look outside the choice
    assert "1.00 km" in runs and "2.00 km" in runs and "3.00 km" not in runs
    assert re.search(r'id="by-last" name="by" value="last" checked', page)
    assert 'name="last" inputmode="numeric" value="2"' in page


def test_the_last_run_can_be_chosen(client, conn):
    seeded.add_run(conn, 1, recent_day(3), distance=7000.0)
    seeded.add_run(conn, 2, recent_day(5), distance=4000.0)
    text = textarea_text(client.get("/export?by=last&last=1&prompt=none").text)
    assert "(last run)" in text.splitlines()[0]
    runs = text.split("\n## Totals\n", 1)[1]  # the rolling totals look outside the choice
    assert "7.00 km" in runs and "4.00 km" not in runs


def test_everything_since_a_date_can_be_chosen_and_the_page_remembers_it(client, conn):
    seeded.add_run(conn, 1, recent_day(3), distance=7000.0)
    seeded.add_run(conn, 2, recent_day(30), distance=4000.0)
    since = recent_day(10)
    page = client.get(f"/export?by=since&since={since}&prompt=none").text
    text = textarea_text(page)
    assert f"(since {since})" in text.splitlines()[0]
    runs = text.split("\n## Totals\n", 1)[1]  # the rolling totals look outside the choice
    assert "7.00 km" in runs and "4.00 km" not in runs
    assert re.search(r'id="by-since" name="by" value="since" checked', page)
    assert f'name="since" value="{since}"' in page
    assert 'id="by-last" name="by" value="last" checked' not in page


def test_each_choice_keeps_what_was_typed_in_the_others(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get("/export?by=weeks&weeks=6&last=3&since=2026-01-01").text
    assert 'name="weeks" inputmode="numeric" value="6"' in page
    assert 'name="last" inputmode="numeric" value="3"' in page
    assert re.search(r'id="by-weeks" name="by" value="weeks" checked', page)


def test_the_download_link_carries_only_the_choice_made(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get(f"/export?by=since&since={recent_day(4)}&last=9&prompt=none&format=md").text
    assert (
        f"/export/download?by=since&amp;since={recent_day(4)}&amp;prompt=none&amp;format=md" in page
    )


def test_the_download_follows_the_choice(client, conn):
    seeded.add_run(conn, 1, recent_day(3), distance=7000.0)
    seeded.add_run(conn, 2, recent_day(5), distance=4000.0)
    text = client.get("/export/download?by=last&last=1&prompt=none").text
    assert "(last run)" in text.splitlines()[0]
    assert "4.00 km" not in text.split("\n## Totals\n", 1)[1]  # the rolling blocks look wider
    text = client.get(f"/export/download?by=since&since={recent_day(4)}&prompt=none").text
    runs = text.split("\n## Totals\n", 1)[1]
    assert "7.00 km" in runs and "4.00 km" not in runs


@pytest.mark.parametrize("query", ["by=last&last=0", "by=since&since=nope", "by=other"])
def test_a_bad_choice_in_a_download_is_a_readable_400(client, conn, query):
    assert client.get(f"/export/download?{query}").status_code == 400


def test_the_pack_never_contains_garmins_own_name_for_a_run(client, conn):
    seeded_run(conn, 1, recent_day())
    for path in ("/export", "/export?format=json", "/export/download?format=md"):
        assert seeded.GARMIN_NAME not in client.get(path).text


def test_what_you_typed_cannot_break_out_of_the_box_on_the_page(client, conn):
    seeded.add_run(conn, 1, recent_day())
    seeded.save(conn, 1, "title", text="</textarea><script>alert(1)</script>")
    page = client.get("/export?prompt=none").text
    assert page.count("</textarea>") == 1  # only the real one
    assert "<script>alert(1)" not in page and "&lt;/textarea&gt;&lt;script&gt;" in page
    assert "</textarea><script>alert(1)</script>" in textarea_text(
        page
    )  # but the pack text is exact


def test_the_pack_can_be_downloaded_as_a_file(client, conn):
    seeded_run(conn, 1, recent_day())
    md = client.get("/export/download?weeks=8&prompt=none&format=md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert (
        md.headers["content-disposition"]
        == f'attachment; filename="training-pack-{date.today()}.md"'
    )
    assert md.text.startswith("# Training pack:")
    js = client.get("/export/download?format=json")
    assert js.headers["content-type"].startswith("application/json") and js.headers[
        "content-disposition"
    ].endswith('.json"')
    assert json.loads(js.text)["schema_version"] == 6


def test_a_bad_download_request_is_a_readable_400(client, conn):
    response = client.get("/export/download?weeks=0")
    assert response.status_code == 400 and "Choose a number of weeks" in response.text


def test_the_export_link_is_in_the_menu_and_the_copy_script_is_served(client, conn):
    assert '<a href="/export">Export</a>' in client.get("/").text
    script = client.get("/static/copy.js")
    assert script.status_code == 200 and "navigator.clipboard.writeText" in script.text


def test_typing_in_an_export_choice_selects_it_with_a_plain_script_file(client, conn):
    assert '<script src="/static/export-choice.js" defer></script>' in client.get("/export").text
    script = client.get("/static/export-choice.js")
    assert script.status_code == 200 and "radio.checked = true" in script.text


def test_the_export_page_needs_no_inline_scripts(client, conn):
    seeded_run(conn, 1, recent_day())
    html_text = client.get("/export").text
    assert not re.search(r"<script(?![^>]*\bsrc=)", html_text)
    assert not re.search(r'\sstyle="|\son[a-z]+=', html_text)


def test_static_files_are_always_revalidated_so_upgrades_show_up(client, conn):
    for path in ("/static/app.css", "/static/htmx.min.js", "/static/copy.js"):
        response = client.get(path)
        assert response.headers["cache-control"] == "no-cache", path
        assert response.headers["etag"]  # so the revalidation is a cheap 304
        assert (
            client.get(path, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
        )
    assert client.get("/").headers["cache-control"] == "no-store"  # health data is never kept


# ---------------------------------------------------------------- the tables say Easy, not Zone 2


def test_nothing_on_the_main_page_is_called_zone_2_and_the_plain_years_table_is_gone(client, conn):
    add_run(conn, 0, "2024-01-01", type_key="walking", is_run=0)
    add_run(conn, 1, date.today().isoformat(), distance=8000.0, duration=2830.0, **ZONES)
    text = client.get("/totals").text
    assert "Zone 2" not in text  # no heading, column, box or hint: easy is what it is
    assert "Easy, last 12 weeks" in text and "Easy, by year" in text
    assert "<summary>Years</summary>" not in text
    for title in ("Easy, this month", "Easy, last month"):
        assert title in text, title


def test_the_easy_by_year_table_has_a_row_per_year_with_links_and_the_same_columns(client, conn):
    add_run(conn, 0, "2022-01-01", type_key="walking", is_run=0)
    add_run(conn, 1, "2023-05-01", distance=10000.0, duration=3000.0, **ZONES)
    add_run(conn, 2, date.today().isoformat(), distance=8000.0, duration=2830.0, **ZONES)
    text = client.get("/totals").text
    table = re.findall(r'<table class="easy">.*?</table>', text, re.S)[2]
    assert "<th>Year</th>" in table
    rows = easy_rows(text, 2)
    labels = [plain(row[0]) for row in rows]
    # The table starts with the year of the first run, 2023, not the walk of 2022 before it.
    years = range(date.today().year, 2022, -1)
    assert [label.split(" ")[0] for label in labels] == [str(year) for year in years]
    assert "2022" not in " ".join(labels)
    # A year with runs links to them, a year with none does not.
    by_year = {plain(row[0]).split(" ")[0]: row for row in rows}
    assert (
        f'href="/runs?from={date.today().year}-01-01&amp;to={date.today().isoformat()}"'
        in by_year[str(date.today().year)][0]
    )
    if date.today().year > 2024:
        assert "<a " not in by_year["2024"][0] and plain(by_year["2024"][1]) == "0"
    # 2023's one run: 250 s below zone 1, 130 s in zone 1 and 860 s in zone 2 is 20:40, 41% of 3000 s.
    assert plain(by_year["2023"][4]) == "20:40 (41%)"


def test_an_easy_row_is_a_link_to_its_runs_but_a_row_with_none_is_plain_text(client, conn):
    add_run(conn, 0, "2020-01-01", type_key="walking", is_run=0)
    add_run(conn, 1, date.today().isoformat(), **ZONES)
    for number in (0, 1, 2):
        rows = easy_rows(client.get("/totals").text, number)
        linked = [row for row in rows if "<a " in row[0]]
        unlinked = [row for row in rows if "<a " not in row[0]]
        assert linked and all(plain(row[1]) != "0" for row in linked), number
        assert all(plain(row[1]) in ("0", "–") for row in unlinked), number


def test_the_by_year_table_does_not_list_the_years_before_the_first_run(client, conn):
    """Only cycling before 2022, as in the real data: no row of zeros for those years."""
    add_run(conn, 1, "2018-03-25", type_key="cycling", is_run=0)
    add_run(conn, 2, "2019-04-17", type_key="cycling", is_run=0)
    add_run(conn, 3, "2022-02-02", type_key="trail_running")
    text = client.get("/totals").text
    labels = [plain(row[0]).split(" ")[0] for row in easy_rows(text, 2)]
    assert labels == [str(year) for year in range(date.today().year, 2021, -1)]
    for year in ("2018", "2019", "2020", "2021"):
        assert year not in labels


# ---------------------------------------------------------------- export: history and size (M8)


def old_and_new_runs(conn):
    """A run 70 days ago and one 2 days ago, so asking for a month leaves the old one as history."""
    seeded.add_run(conn, 1, recent_day(70), distance=5000.0)
    seeded.add_run(conn, 2, recent_day(2), distance=9000.0)


def test_the_export_page_offers_earlier_history_and_starts_with_none(client, conn):
    page = client.get("/export").text
    assert '<select name="history">' in page
    assert re.search(r'<option value="0" selected>None</option>', page)
    for value in ("12", "24", "all"):
        assert f'<option value="{value}"' in page


def test_earlier_history_can_be_added_to_the_pack(client, conn):
    old_and_new_runs(conn)
    plain = textarea_text(client.get("/export?by=weeks&weeks=4&prompt=none").text)
    assert "Earlier history" not in plain
    text = textarea_text(client.get("/export?by=weeks&weeks=4&history=12&prompt=none").text)
    assert "## Earlier history, month by month" in text
    assert "1 run · 5.0 km" in text.split("## Totals")[0]  # the old run is in a month...
    assert "5.00 km" not in text.split("## Totals")[1]  # ...and not among the weeks
    assert "9.00 km" in text.split("## Totals")[1]


def test_the_page_keeps_the_history_choice_and_the_download_link_carries_it(client, conn):
    old_and_new_runs(conn)
    page = client.get("/export?by=weeks&weeks=4&history=all&prompt=none").text
    assert re.search(r'<option value="all" selected>', page)
    assert "history=all" in page.split("/export/download?")[1].split('"')[0]


def test_the_download_link_leaves_out_history_when_there_is_none(client, conn):
    old_and_new_runs(conn)
    page = client.get("/export?by=weeks&weeks=4&prompt=none").text
    assert "history=" not in page.split("/export/download?")[1].split('"')[0]


def test_the_downloaded_pack_has_the_history_too(client, conn):
    old_and_new_runs(conn)
    text = client.get("/export/download?by=weeks&weeks=4&history=12&prompt=none").text
    assert "## Earlier history, month by month" in text


@pytest.mark.parametrize("bad", ["lots", "-1", "241", "1.5"])
def test_a_bad_history_choice_shows_a_message_and_no_pack(client, conn, bad):
    page = client.get(f"/export?by=weeks&weeks=4&history={bad}")
    assert page.status_code == 200
    assert 'role="alert"' in page.text and textarea_text(page.text) is None
    assert client.get(f"/export/download?by=weeks&weeks=4&history={bad}").status_code == 400


def test_the_page_says_how_big_the_pack_is(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get("/export").text
    text = textarea_text(page)
    match = re.search(r'id="pack-size">([\d,]+) characters, roughly\s+([\d,]+) tokens', page)
    assert match and int(match.group(1).replace(",", "")) == len(text)
    assert int(match.group(2).replace(",", "")) == round(len(text) / 4, -2)


def test_the_request_menu_offers_the_plan_request_too(client, conn):
    page = client.get("/export").text
    assert '<option value="analysis" selected>Yes: analysis</option>' in page
    assert '<option value="plan">Yes: plan</option>' in page
    text = textarea_text(client.get("/export?prompt=plan").text)
    assert text.startswith("I'm sharing a data pack from my own running log")
    assert "training plan for the next [number of weeks] weeks" in text


# ---------------------------------------------------------------- the export page: one run


def run_page_text(client, query=""):
    return textarea_text(client.get(f"/export/run{query}").text)


def test_the_single_run_page_gives_the_latest_run_on_its_own(client, conn):
    seeded_run(conn, 1, recent_day(5))
    seeded_run(conn, 2, recent_day(2))
    seeded.add_run(conn, 3, recent_day(1), type_key="cycling", is_run=0)  # not a run
    page = client.get("/export/run")
    assert page.status_code == 200
    text = textarea_text(page.text)
    assert text.startswith(f"# {recent_day(2)} (") and "feel 3 · back 2" in text
    assert "Training pack" not in text and "How to read" not in text
    assert seeded.GARMIN_NAME not in page.text
    assert re.search(r'id="pack-size">[\d,]+ characters', page.text)
    assert 'id="copy-pack"' in page.text and "/static/copy.js" in page.text


def test_the_single_run_page_lists_the_newest_runs_with_the_chosen_one_selected(client, conn):
    seeded.add_run(conn, 1, recent_day(5), distance=5000.0)
    seeded.add_run(conn, 2, recent_day(2), distance=8000.0)
    page = client.get("/export/run").text
    options = re.findall(r'<option value="(\d+)"( selected)?>([^<]*)</option>', page)
    assert [(number, bool(chosen)) for number, chosen, _ in options] == [("2", True), ("1", False)]
    assert "8.00 km" in options[0][2] and "5.00 km" in options[1][2]
    assert recent_day(2)[:4] in options[0][2]  # a date you can read, with the year
    chosen = client.get("/export/run?run=1").text
    assert re.search(r'<option value="1" selected>', chosen)
    assert "5.00 km" in textarea_text(chosen) and "8.00 km" not in textarea_text(chosen)


def test_an_older_run_is_offered_when_it_was_asked_for(client, conn):
    for number in range(1, 36):  # more than the list shows
        seeded.add_run(conn, number, (date.today() - timedelta(days=100 - number)).isoformat())
    assert not re.search(r'<option value="1"', client.get("/export/run").text)
    page = client.get("/export/run?run=1").text
    assert re.search(r'<option value="1" selected>', page)
    assert textarea_text(page).startswith(f"# {(date.today() - timedelta(days=99)).isoformat()} (")


def test_the_single_run_page_can_show_json(client, conn):
    seeded_run(conn, 1, recent_day())
    data = json.loads(run_page_text(client, "?format=json"))
    assert data["kind"] == "single_run" and data["run"]["date"] == recent_day()
    assert "weeks" not in data


def test_the_single_run_can_be_downloaded(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get("/export/run").text
    link = html.unescape(re.search(r'href="(/export/run/download\?[^"]*)"', page).group(1))
    response = client.get(link)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="run-{recent_day()}.md"'
    )
    assert response.text == textarea_text(page)
    as_json = client.get("/export/run/download?run=1&format=json")
    assert as_json.headers["content-type"] == "application/json; charset=utf-8"
    assert as_json.headers["content-disposition"].endswith(f'run-{recent_day()}.json"')
    assert json.loads(as_json.text)["run"]["date"] == recent_day()


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("?run=999", "There is no run with the id 999"),
        ("?run=2020-01-01", "There is no run on 2020-01-01"),
        ("?run=banana", "Say which run"),
        ("?format=xml", "Choose Markdown or JSON"),
    ],
)
def test_a_single_run_that_cannot_be_given_says_why(client, conn, query, message):
    seeded_run(conn, 1, recent_day())
    page = client.get(f"/export/run{query}")
    assert page.status_code == 200
    assert message in html.unescape(page.text) and 'role="alert"' in page.text
    assert textarea_text(page.text) is None
    assert client.get(f"/export/run/download{query}").status_code == 400
    assert re.search(r'<option value="1"', page.text)  # the list is still there to choose from


def test_the_single_run_page_with_no_runs_says_so(client, conn):
    page = client.get("/export/run")
    assert page.status_code == 200 and "There are no runs yet" in page.text
    assert textarea_text(page.text) is None and "<option" in page.text  # only the format menu
    assert 'name="run"' in page.text and not re.search(r'<option value="\d+"', page.text)


def test_two_runs_on_one_day_are_told_apart_in_the_list(client, conn):
    seeded.add_run(conn, 1, recent_day(), hour=7, distance=5000.0)
    seeded.add_run(conn, 2, recent_day(), hour=17, distance=3000.0)
    page = client.get("/export/run").text
    assert "3.00 km" in textarea_text(page)  # the later one is the latest
    assert re.search(r'<option value="2" selected>', page) and re.search(
        r'<option value="1">', page
    )
    assert "5.00 km" in run_page_text(client, "?run=1")


def test_a_runs_own_page_links_to_its_export(client, conn):
    seeded_run(conn, 7, recent_day())
    seeded.add_run(conn, 8, recent_day(), type_key="cycling", is_run=0)
    assert 'href="/export/run?run=7"' in client.get("/activities/7").text
    assert "/export/run" not in client.get("/activities/8").text  # only a run has one
    link = client.get("/export/run?run=7")
    assert link.status_code == 200 and textarea_text(link.text).startswith(f"# {recent_day()} (")


@pytest.mark.parametrize(
    ("path", "current"),
    [
        ("/export", "Training pack for Claude"),
        ("/export/run", "Single run"),
        ("/export/data", "Dashboard data"),
    ],
)
def test_every_export_page_has_the_same_three_tabs(client, conn, path, current):
    seeded_run(conn, 1, recent_day())
    page = client.get(path).text
    tabs = re.search(r'<nav class="filters".*?</nav>', page, re.S).group(0)
    assert re.findall(r'href="([^"]+)"', tabs) == ["/export", "/export/run", "/export/data"]
    assert re.findall(r'<a [^>]*aria-current="true"[^>]*>([^<]*)</a>', tabs) == [current]
    assert "Which one do I want?" in page  # and the way to choose between them


# ---------------------------------------------------------------- the export page: what each option does


def test_every_option_on_the_pack_page_says_what_it_does(client, conn):
    page = " ".join(html.unescape(client.get("/export").text).split())  # one line, one space
    assert "Which runs" in page and "for the newest 12 weeks" in page
    assert "Adds one line of totals for each month" in page and "It has no individual runs" in page
    assert "Puts a ready-written request in front of the data" in page and "Markdown only." in page
    assert "Markdown reads best when pasted into Claude" in page
    assert 'href="/export/run"' in page  # the way to the smaller export


def test_the_request_menu_says_what_each_request_asks_for(client, conn):
    page = html.unescape(client.get("/export").text)
    assert "<strong>analysis</strong> reviews my recent training" in page
    assert "<strong>plan</strong> writes me a training plan" in page
    assert "fill in the [brackets]" in page


def test_the_pack_page_lists_how_much_space_each_part_takes(client, conn):
    # Today, not two days ago: this asks for the newest week only, and on a Monday or a Tuesday
    # two days ago is last week, so the pack had no runs and the test failed on those two days.
    seeded_run(conn, 1, recent_day(0))
    page = client.get("/export?by=last&last=1&prompt=none").text
    text = textarea_text(page)
    assert "What's in this pack" in html.unescape(page)
    guide = text[text.index("## How to read this pack") : text.index("## Data notes")]
    assert f"{len(guide):,} characters" in page
    assert "Your request" not in page  # none was chosen
    runs = re.search(r"The runs themselves</strong> <span class=\"size\">([\d,]+) characters", page)
    assert runs and int(runs.group(1).replace(",", "")) == len(text) - text.index("## Runs, oldest")
    assert "an AI that knows nothing about your log" in html.unescape(page)


def test_the_parts_list_counts_the_request_too(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get("/export?by=last&last=1&prompt=analysis").text
    text = textarea_text(page)
    request = text[: text.index("\n\n---\n\n") + len("\n\n---\n\n")]
    assert f'Your request</strong> <span class="size">{len(request):,} characters' in page


def test_json_has_no_parts_list(client, conn):
    seeded_run(conn, 1, recent_day())
    page = client.get("/export?by=last&last=1&format=json&prompt=none").text
    assert textarea_text(page) is not None and "What's in this pack" not in page
