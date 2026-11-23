"""The dashboard's tables as data (plan M6b): the numbers, the three formats, the page and the command."""

import csv
import io
import json
import re
import zipfile
from datetime import date

import pytest
from fastapi.testclient import TestClient

from runlog import dashboard
from runlog.cli import main
from runlog.export import dashboard_data as data
from runlog.export import dashboard_render as render
from runlog.formatting import format_duration, format_pace
from runlog.web.app import create_app
from seed import GARMIN_NAME, add_run, save

TODAY = date(2026, 11, 18)  # a Wednesday
ALL = list(data.TABLES)


@pytest.fixture
def log(conn):
    """A small made-up history. Last year's run has the exact time below zone 1, this year's doesn't."""
    add_run(conn, 1, "2025-12-30", distance=10000.0, duration=3000.0, avg_hr=140, elev_gain_m=50.0,
            zone1_s=300.0, zone2_s=1500.0, zone3_s=900.0, zone4_s=200.0, zone5_s=0.0,
            below_zone1_s=60.0)  # fmt: skip
    add_run(conn, 2, "2026-11-16", distance=8000.0, duration=2400.0, elev_gain_m=30.0,
            zone1_s=100.0, zone2_s=800.0, zone3_s=1000.0, zone4_s=400.0, zone5_s=50.0)  # fmt: skip
    add_run(conn, 3, "2026-11-17", distance=5000.0, duration=1500.0)  # no zone times
    add_run(conn, 4, "2026-11-17", type_key="indoor_cycling", is_run=0, distance=0.0,
            duration=3600.0)  # fmt: skip
    return conn


def build(conn, names=ALL, scope=None, today=TODAY):
    return data.build(conn, names, today, scope)


def table(built, name):
    return next(t for t in built.tables if t.name == name)


def row_on(built, name, start):
    return next(r for r in table(built, name).rows if r["start"] == start)


# ---------------------------------------------------------------- the numbers


def test_each_table_covers_the_whole_history_from_the_first_activity(log):
    built = build(log)
    assert [t.name for t in built.tables] == ALL
    weeks = table(built, "weeks").rows
    assert (weeks[0]["start"], weeks[-1]["start"]) == ("2025-12-29", "2026-11-16")
    assert len(weeks) == 47  # every week, the quiet ones too
    assert [r["start"] for r in table(built, "months").rows][:2] == ["2025-12-01", "2026-01-01"]
    assert len(table(built, "months").rows) == 12
    assert [r["start"] for r in table(built, "years").rows] == ["2025-01-01", "2026-01-01"]


def test_a_year_row_has_the_totals_as_plain_numbers(log):
    built = build(log)
    assert row_on(built, "years", "2026-01-01") == {
        "start": "2026-01-01",
        "end": "2026-12-31",
        "so_far": True,
        "data_from": None,
        "runs": 2,
        "distance_m": 13000.0,
        "duration_s": 3900,
        "pace_s_per_km": 300,
        "climb_m": 30,
        "avg_hr": 150,
        "other_activities": 1,
        "other_duration_s": 3600,
    }


def test_the_first_period_says_where_our_data_starts_and_the_current_one_that_it_is_going(log):
    built = build(log)
    first_year = row_on(built, "years", "2025-01-01")
    assert (first_year["data_from"], first_year["so_far"]) == ("2025-12-30", False)
    first_week = row_on(built, "weeks", "2025-12-29")
    assert first_week["data_from"] == "2025-12-30"  # the 29th is before the first activity
    this_week = row_on(built, "weeks", "2026-11-16")
    assert (this_week["so_far"], this_week["data_from"]) == (True, None)
    assert this_week["end"] == "2026-11-22"  # the period's own last day, though today is the 18th
    assert row_on(built, "weeks", "2026-11-09")["so_far"] is False


def test_a_quiet_week_is_zero_runs_and_has_no_pace_or_average_heart_rate(log):
    quiet = row_on(build(log), "weeks", "2026-03-02")
    assert (quiet["runs"], quiet["distance_m"], quiet["duration_s"]) == (0, 0.0, 0)
    assert (quiet["pace_s_per_km"], quiet["avg_hr"]) == (None, None)


def test_the_zone_table_has_each_zone_the_easy_time_and_the_shares(log):
    built = build(log)
    # The first week: the exact time below zone 1 is 60 s, and 40 s of the 3000 s had no reading.
    week = row_on(built, "easy_weeks", "2025-12-29")
    assert {k: week[k] for k in ("zone_runs", "below_zone1_s", "zone1_s", "zone2_s", "zone3_s")} == {
        "zone_runs": 1, "below_zone1_s": 60, "zone1_s": 300, "zone2_s": 1500, "zone3_s": 900,
    }  # fmt: skip
    assert (week["zone4_s"], week["zone5_s"], week["no_reading_s"]) == (200, 0, 40)
    assert week["easy_s"] == 60 + 300 + 1500
    # Shares are of the 2960 s that had a reading, so the dropout is in none of them.
    assert (week["easy_pct"], week["zone2_pct"]) == (62.8, 50.7)
    assert (week["zone3_pct"], week["zone4_up_pct"]) == (30.4, 6.8)


def test_without_the_exact_figure_the_rest_counts_as_below_zone_1_and_no_reading_is_zero(log):
    week = row_on(build(log), "easy_weeks", "2026-11-16")
    assert (week["runs"], week["zone_runs"]) == (2, 1)  # one of its two runs has zone times
    assert (week["below_zone1_s"], week["no_reading_s"]) == (50, 0)  # 2400 - 2350
    assert week["easy_s"] == 50 + 100 + 800 and week["easy_pct"] == 39.6
    assert week["zone4_up_pct"] == 18.8  # zones 4 and 5: 450 s of 2400


def test_a_period_with_no_zone_times_has_empty_zone_figures_never_zero(log):
    quiet = row_on(build(log), "easy_weeks", "2026-03-02")
    for column in data.TABLE_COLUMNS["easy_weeks"][8:-1]:
        assert quiet[column] is None, column
    assert quiet["zone_runs"] == 0 and quiet["zone_changes"] == 0


def test_the_columns_are_the_same_in_every_row_and_all_described(log):
    built = build(log)
    for t in built.tables:
        assert all(list(row) == list(t.columns) for row in t.rows), t.name
        assert all(column in data.COLUMNS for column in t.columns), t.name


# ---------------------------------------------------------------- the same figures as the dashboard


def test_every_figure_equals_the_dashboards_for_the_same_period(log):
    """The export and the page add up through one piece of code: this is the test that says so."""
    page = dashboard.build(log, TODAY)
    built = build(log)
    for name, shown in (("weeks", page.weeks), ("months", page.months)):
        exported = table(built, name).rows[::-1]  # the page shows the newest first
        for row, found in zip(shown.rows, exported, strict=False):
            assert row.runs == str(found["runs"]), (name, row.label)
            assert row.distance == f"{found['distance_m'] / 1000:.1f} km", (name, row.label)
            assert row.time == (format_duration(found["duration_s"]) if found["runs"] else "–")
            pace = format_pace(found["distance_m"], found["duration_s"]) if found["runs"] else "–"
            assert row.pace == pace, (name, row.label)
            assert row.climb == (f"{found['climb_m']} m" if found["climb_m"] else "–")
    # The page has no plain years table now, but the two year boxes are the export's years rows.
    years = {row["start"][:4]: row for row in table(built, "years").rows}
    for title, tile in page.tiles:
        if title in ("This year", "Last year"):
            found = years[tile.label]
            assert tile.runs == str(found["runs"]), title
            assert tile.distance == f"{found['distance_m'] / 1000:.1f} km", title
            assert tile.time == format_duration(found["duration_s"]), title
    for name, shown in (
        ("easy_weeks", page.easy_weeks),
        ("easy_months", page.easy_months),
        ("easy_years", page.easy_years),
    ):
        exported = table(built, name).rows[::-1]
        for row, found in zip(shown.rows, exported, strict=False):
            label = (name, row.label)
            assert row.runs == str(found["runs"]), label
            assert row.distance == f"{found['distance_m'] / 1000:.1f} km", label
            for text, column in (("easy_share", "easy_pct"), ("zone3", "zone3_pct"),
                                 ("zone4_up", "zone4_up_pct")):  # fmt: skip
                expected = "–" if found[column] is None else f"{found[column]:.0f}%"
                assert getattr(row, text) == expected, (label, text)
            expected_easy = "–" if found["easy_s"] is None else format_duration(found["easy_s"])
            assert row.easy == expected_easy, label
    # And the metric boxes: time easy this month and last.
    easy_tiles = {tile.title: tile for tile in page.metric_tiles}
    months = table(built, "easy_months").rows
    for title, found in (("Easy, this month", months[-1]), ("Easy, last month", months[-2])):
        expected = "–" if found["easy_s"] is None else format_duration(found["easy_s"])
        assert easy_tiles[title].value == expected, title


# ---------------------------------------------------------------- how much history


def test_since_a_date_cuts_the_first_period_and_says_so(log):
    built = build(log, ["weeks", "months", "years"], data.Scope("since", since=date(2026, 11, 3)))
    weeks = table(built, "weeks").rows
    assert (weeks[0]["start"], weeks[0]["data_from"]) == ("2026-11-02", "2026-11-03")
    assert len(weeks) == 3  # 2 Nov, 9 Nov and 16 Nov
    year = table(built, "years").rows
    assert [(r["start"], r["runs"], r["data_from"]) for r in year] == [
        ("2026-01-01", 2, "2026-11-03")
    ]


def test_since_a_date_before_our_data_changes_nothing(log):
    early = build(log, ["weeks"], data.Scope("since", since=date(2010, 1, 1)))
    assert early.tables[0].rows == build(log, ["weeks"]).tables[0].rows


def test_the_last_n_gives_the_newest_n_periods_of_each_table(log):
    built = build(log, ["weeks", "months", "years", "easy_weeks"], data.Scope("last", last=3))
    assert [r["start"] for r in table(built, "weeks").rows] == [
        "2026-11-02",
        "2026-11-09",
        "2026-11-16",
    ]
    assert [r["start"] for r in table(built, "months").rows] == [
        "2026-09-01",
        "2026-10-01",
        "2026-11-01",
    ]
    assert len(table(built, "years").rows) == 2  # there are only two
    assert len(table(built, "easy_weeks").rows) == 3


def test_the_last_n_is_not_cut_by_the_first_week_unless_the_data_is_that_short(log):
    built = build(log, ["weeks"], data.Scope("last", last=500))
    assert len(built.tables[0].rows) == 47 and built.tables[0].rows[0]["data_from"] == "2025-12-30"


def test_a_database_with_no_activities_gives_empty_tables(conn):
    built = build(conn)
    assert [t.name for t in built.tables] == ALL and all(t.rows == [] for t in built.tables)


@pytest.mark.parametrize(
    ("scope", "message"),
    [
        (data.Scope("since"), "Enter a date to start from"),
        (data.Scope("since", since=date(2026, 11, 19)), "in the future"),
        (data.Scope("last"), "Choose a number from 1 to"),
        (data.Scope("last", last=0), "Choose a number from 1 to"),
        (data.Scope("last", last=data.MAX_LAST + 1), "Choose a number from 1 to"),
        (data.Scope("forever"), "Choose the whole history"),
    ],
)
def test_a_scope_that_makes_no_sense_is_refused_in_words(scope, message):
    with pytest.raises(ValueError, match=message):
        data.check_scope(scope, TODAY)


def test_the_tables_are_checked_and_put_in_their_usual_order():
    assert data.check_tables(["years", "weeks"]) == ["weeks", "years"]
    with pytest.raises(ValueError, match="No such table: daily"):
        data.check_tables(["weeks", "daily"])
    with pytest.raises(ValueError, match="Choose at least one table"):
        data.check_tables([])


# ---------------------------------------------------------------- where the zones moved


def test_each_move_of_the_zones_is_a_row_and_counted_in_its_periods(conn):
    old = dict(zone1_low_bpm=98, zone2_low_bpm=123, zone3_low_bpm=139, zone4_low_bpm=151,
               zone5_low_bpm=165, zone5_high_bpm=177)  # fmt: skip
    new = dict(zone1_low_bpm=104, zone2_low_bpm=130, zone3_low_bpm=146, zone4_low_bpm=158,
               zone5_low_bpm=172, zone5_high_bpm=184)  # fmt: skip
    add_run(conn, 1, "2026-10-05", **old)
    add_run(conn, 2, "2026-11-10", **new)
    built = build(conn, ["zone_changes", "easy_months", "easy_weeks"])
    assert table(built, "zone_changes").rows == [
        {
            "date": "2026-11-10",
            "zone2_before_low_bpm": 123,
            "zone2_before_high_bpm": 138,
            "zone2_after_low_bpm": 130,
            "zone2_after_high_bpm": 145,
        }
    ]
    assert row_on(built, "easy_months", "2026-11-01")["zone_changes"] == 1
    assert row_on(built, "easy_months", "2026-10-01")["zone_changes"] == 0
    assert row_on(built, "easy_weeks", "2026-11-09")["zone_changes"] == 1


def test_the_zone_changes_can_be_limited_like_the_other_tables(conn):
    for number, shift in enumerate((0, 6, 12, 18), start=1):
        bounds = dict(zone1_low_bpm=98 + shift, zone2_low_bpm=123 + shift, zone3_low_bpm=139 + shift,
                      zone4_low_bpm=151 + shift, zone5_low_bpm=165 + shift,
                      zone5_high_bpm=177 + shift)  # fmt: skip
        add_run(conn, number, f"2026-0{number}-10", **bounds)
    assert len(table(build(conn, ["zone_changes"]), "zone_changes").rows) == 3
    since = data.Scope("since", since=date(2026, 3, 1))
    assert len(table(build(conn, ["zone_changes"], since), "zone_changes").rows) == 2
    last = data.Scope("last", last=1)
    assert [r["date"] for r in table(build(conn, ["zone_changes"], last), "zone_changes").rows] == [
        "2026-04-10"
    ]


# ---------------------------------------------------------------- nothing personal


def test_only_totals_leave_the_database(log):
    save(log, 2, "title", text="Secret hill reps by the canal")
    save(log, 2, "notes", text="my knee, near the school")
    built = build(log)
    text = render.render_json(built) + render.render_markdown(built)
    text += "".join(render.csv_files(built).values())
    for private in (GARMIN_NAME, "Sandwell", "Secret hill", "my knee", "school", "garmin_name"):
        assert private not in text, private


# ---------------------------------------------------------------- CSV, JSON and Markdown

YEARS_CSV = (
    "start,end,so_far,data_from,runs,distance_m,duration_s,pace_s_per_km,climb_m,avg_hr,"
    "other_activities,other_duration_s\n"
    "2025-01-01,2025-12-31,false,2025-12-30,1,10000.0,3000,300,50,140,0,0\n"
    "2026-01-01,2026-12-31,true,,2,13000.0,3900,300,30,150,1,3600\n"
)


def test_csv_is_one_table_with_a_header_a_decimal_point_and_empty_cells_for_not_recorded(log):
    text = render.render_csv(table(build(log, ["years"]), "years"))
    assert text == YEARS_CSV
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows[1]["data_from"] == "" and rows[1]["so_far"] == "true"  # empty, never zero
    assert "," not in rows[0]["distance_m"] and "e" not in rows[0]["distance_m"]


def test_a_quiet_weeks_csv_row_leaves_pace_and_heart_rate_empty(log):
    text = render.render_csv(table(build(log, ["weeks"]), "weeks"))
    quiet = next(line for line in text.splitlines() if line.startswith("2026-03-02,"))
    assert quiet == "2026-03-02,2026-03-08,false,,0,0.0,0,,0,,0,0"


def test_json_has_the_notes_the_column_meanings_and_a_row_per_period(log):
    built = build(log, ["years", "zone_changes"], data.Scope("last", last=5))
    document = json.loads(render.render_json(built))
    assert document["schema_version"] == data.SCHEMA_VERSION == 1
    assert document["generated_on"] == "2026-11-18"
    assert document["scope"] == {"kind": "last", "since": None, "last": 5}
    assert document["notes"] == render.NOTES
    assert list(document["tables"]) == ["years", "zone_changes"]
    years = document["tables"]["years"]
    assert years["title"] == "Years"
    assert [c["name"] for c in years["columns"]] == list(data.TABLE_COLUMNS["years"])
    assert all(c["meaning"] for c in years["columns"])
    assert years["rows"][1]["so_far"] is True and years["rows"][1]["data_from"] is None
    assert years["rows"][0]["distance_m"] == 10000.0
    assert document["tables"]["zone_changes"]["rows"] == []


def test_json_puts_each_row_on_one_line_so_a_long_history_stays_short(log):
    text = render.render_json(build(log, ["weeks"]))
    assert len([line for line in text.splitlines() if line.startswith('        {"start"')]) == 47
    assert text.endswith("}\n")


def test_markdown_is_a_document_with_how_to_read_it_pipe_tables_and_the_columns(log):
    text = render.render_markdown(build(log, ["years", "zone_changes"]))
    assert text.startswith(
        "# Dashboard data\n\nMade on 2026-11-18. The whole history. Tables: Years, Zone changes."
    )
    assert "## How to read this" in text and "## Years\n\n| start | end | so_far |" in text
    assert (
        "| 2026-01-01 | 2026-12-31 | true |  | 2 | 13000.0 | 3900 | 300 | 30 | 150 | 1 | 3600 |"
        in text
    )
    assert "## Zone changes\n\nNo rows." in text
    assert "- `so_far`: true while the period is still going" in text
    assert "- `zone2_s`" not in text  # only the columns of the tables that are there


def test_every_format_says_how_to_read_the_flags_and_what_easy_means(log):
    for text in (render.render_json(build(log)), render.render_markdown(build(log))):
        assert "so_far" in text and "data_from" in text
        assert "everything below the top of zone 2" in text
        assert "never means zero" in text


def test_file_names_say_the_table_and_the_day():
    one = data.DashboardData(TODAY, data.Scope(), [data.DataTable("months", "Months", ())])
    two = data.DashboardData(
        TODAY, data.Scope(), [one.tables[0], data.DataTable("years", "Years", ())]
    )
    assert render.file_name(one, "csv") == "runlog-months-2026-11-18.csv"
    assert render.file_name(one, "json") == "runlog-months-2026-11-18.json"
    assert render.file_name(two, "csv") == "runlog-dashboard-2026-11-18.zip"
    assert render.file_name(two, "json") == "runlog-dashboard-2026-11-18.json"
    assert render.file_name(two, "md") == "runlog-dashboard-2026-11-18.md"


def test_several_csv_tables_are_a_zip_with_a_file_each(log):
    built = build(log, ["years", "zone_changes"])
    content, media_type, name = render.render(built, "csv")
    assert (media_type, name) == ("application/zip", "runlog-dashboard-2026-11-18.zip")
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.namelist() == [
            "runlog-years-2026-11-18.csv",
            "runlog-zone_changes-2026-11-18.csv",
        ]
        assert archive.read("runlog-years-2026-11-18.csv").decode() == YEARS_CSV
        assert archive.testzip() is None


def test_the_same_tables_on_the_same_day_give_the_same_zip_bytes(log):
    built = build(log, ["years", "months"])
    assert render.csv_zip(built) == render.csv_zip(built)


def test_one_csv_table_is_a_plain_file_not_a_zip(log):
    content, media_type, name = render.render(build(log, ["years"]), "csv")
    assert (media_type, name) == ("text/csv", "runlog-years-2026-11-18.csv")
    assert content.decode() == YEARS_CSV


def test_an_unknown_format_is_refused(log):
    with pytest.raises(ValueError, match="Choose CSV, JSON or Markdown"):
        render.render(build(log), "xlsx")


# ---------------------------------------------------------------- the page


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def box(text):
    found = re.search(r'<textarea id="pack-text"[^>]*>(.*?)</textarea>', text, re.S)
    return None if found is None else found.group(1)


def test_the_export_page_leads_to_dashboard_data_and_back(client):
    assert '<a href="/export/data">Dashboard data</a>' in client.get("/export").text
    page = client.get("/export/data").text
    assert '<a href="/export">Training pack for Claude</a>' in page
    assert '<a href="/export/data" aria-current="true">Dashboard data</a>' in page


def test_the_first_visit_offers_every_table_ticked_and_the_whole_history(client):
    page = client.get("/export/data").text
    for name in ALL:
        assert f'name="table" value="{name}" checked' in page, name
    assert 'id="scope-all" name="scope" value="all" checked' in page
    assert '<option value="md" selected>' in page
    assert box(page) is None  # nothing is made until you ask


def test_markdown_is_shown_ready_to_copy_with_a_download_link(client, log):
    page = client.get("/export/data?table=years&table=months&format=md&scope=all").text
    text = box(page)
    assert text is not None and text.startswith("# Dashboard data")
    assert "## Years" in text and "## Months" in text and "## Weeks" not in text
    assert 'id="copy-pack"' in page
    assert "/export/data/download?table=months&amp;table=years&amp;format=md&amp;scope=all" in page


def test_json_is_shown_and_parses(client, log):
    page = client.get("/export/data?table=years&format=json&scope=all").text
    import html

    document = json.loads(html.unescape(box(page)))
    assert list(document["tables"]) == ["years"]


def test_csv_has_no_preview_and_says_a_zip_comes_for_several_tables(client, log):
    one = client.get("/export/data?table=years&format=csv&scope=all").text
    assert box(one) is None and "there is no preview" in one and "a zip" not in one
    several = client.get("/export/data?table=years&table=weeks&format=csv&scope=all").text
    assert box(several) is None and "a zip with a CSV file for each table" in several


def test_the_choices_stay_as_they_were_after_showing(client, log):
    page = client.get("/export/data?table=weeks&format=json&scope=since&since=2026-01-01").text
    assert 'name="table" value="weeks" checked' in page
    assert 'name="table" value="years" checked' not in page
    assert '<option value="json" selected>' in page
    assert 'id="scope-since" name="scope" value="since" checked' in page
    assert 'name="since" value="2026-01-01"' in page


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("format=md&scope=all", "Choose at least one table."),
        ("table=nonsense&format=md&scope=all", "No such table: nonsense"),
        ("table=years&format=xlsx&scope=all", "Choose CSV, JSON or Markdown."),
        ("table=years&format=md&scope=since&since=soon", "Enter a date, for example 2026-01-01."),
        ("table=years&format=md&scope=since&since=2999-01-01", "That date is in the future."),
        ("table=years&format=md&scope=last&last=lots", "Choose a number from 1 to"),
        ("table=years&format=md&scope=last&last=0", "Choose a number from 1 to"),
        ("table=years&format=md&scope=forever", "Choose the whole history"),
    ],
)
def test_a_wrong_choice_says_what_is_wrong_and_shows_no_data(client, log, query, message):
    page = client.get(f"/export/data?{query}").text
    assert message in page and box(page) is None and "export/data/download" not in page


def test_the_download_is_a_file_with_the_right_name_and_type(client, log):
    answer = client.get("/export/data/download?table=years&format=csv&scope=all")
    assert answer.status_code == 200 and answer.text == YEARS_CSV.replace(
        "2026-01-01,2026-12-31,true,,2,13000.0,3900,300,30,150,1,3600",
        answer.text.splitlines()[2],
    )
    assert answer.headers["content-type"] == "text/csv; charset=utf-8"
    day = date.today().isoformat()
    assert answer.headers["content-disposition"] == f'attachment; filename="runlog-years-{day}.csv"'


def test_several_csv_tables_download_as_a_zip(client, log):
    answer = client.get("/export/data/download?table=years&table=months&format=csv&scope=all")
    assert answer.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(answer.content)) as archive:
        assert len(archive.namelist()) == 2 and archive.testzip() is None
    assert (
        f"runlog-dashboard-{date.today().isoformat()}.zip" in answer.headers["content-disposition"]
    )


def test_json_and_markdown_download_with_their_own_names_and_types(client, log):
    as_json = client.get("/export/data/download?table=weeks&table=years&format=json&scope=all")
    assert as_json.headers["content-type"] == "application/json; charset=utf-8"
    assert list(json.loads(as_json.text)["tables"]) == ["weeks", "years"]
    assert "runlog-dashboard-" in as_json.headers["content-disposition"]
    as_md = client.get("/export/data/download?table=years&format=md&scope=last&last=1")
    assert as_md.headers["content-type"] == "text/markdown; charset=utf-8"
    assert as_md.text.startswith("# Dashboard data")
    assert "The last 1 periods of each table." in as_md.text


def test_a_bad_download_request_is_a_readable_400(client, log):
    answer = client.get("/export/data/download?table=years&format=csv&scope=since&since=nope")
    assert answer.status_code == 400 and "Enter a date" in answer.text


def test_the_download_covers_the_whole_history_not_just_the_twelve_rows_the_page_shows(client, log):
    document = json.loads(
        client.get("/export/data/download?table=weeks&format=json&scope=all").text
    )
    assert len(document["tables"]["weeks"]["rows"]) > 40


# ---------------------------------------------------------------- the command


def run_cli(*arguments):
    return main(["export-data", *arguments])


def test_one_csv_table_is_printed(log, capsys):
    assert run_cli("--tables", "years") == 0
    out = capsys.readouterr().out
    assert out.startswith("start,end,so_far,data_from,runs,distance_m,") and "2025-01-01" in out


def test_json_and_markdown_are_printed(log, capsys):
    assert run_cli("--tables", "years,months", "--format", "json") == 0
    assert list(json.loads(capsys.readouterr().out)["tables"]) == ["months", "years"]
    assert run_cli("--format", "md", "--last", "2") == 0
    assert capsys.readouterr().out.startswith("# Dashboard data")


def test_several_csv_tables_need_a_folder(log, capsys):
    assert run_cli("--tables", "years,months") == 2
    assert "give --output FOLDER" in capsys.readouterr().err


def test_csv_files_are_written_to_the_folder_one_per_table(log, tmp_path, capsys):
    folder = tmp_path / "out" / "nested"
    assert run_cli("--tables", "years,zone_changes", "--output", str(folder)) == 0
    day = date.today().isoformat()
    assert sorted(path.name for path in folder.iterdir()) == [
        f"runlog-years-{day}.csv",
        f"runlog-zone_changes-{day}.csv",
    ]
    assert (folder / f"runlog-years-{day}.csv").read_text().startswith("start,end,so_far")
    assert capsys.readouterr().err.count("Wrote ") == 2


def test_a_json_file_is_written_to_the_folder(log, tmp_path):
    assert run_cli("--tables", "years", "--format", "json", "--output", str(tmp_path)) == 0
    written = tmp_path / f"runlog-years-{date.today().isoformat()}.json"
    assert list(json.loads(written.read_text())["tables"]) == ["years"]


def test_all_tables_is_the_default(log, tmp_path):
    folder = tmp_path / "everything"
    assert run_cli("--output", str(folder)) == 0
    assert len(list(folder.iterdir())) == len(ALL)


def test_since_and_last_are_passed_on_and_only_one_is_allowed(log, capsys):
    assert run_cli("--tables", "weeks", "--since", "2026-11-01") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].startswith("2026-10-26,") and lines[1].split(",")[3] == "2026-11-01"
    with pytest.raises(SystemExit):
        run_cli("--since", "2026-11-01", "--last", "3")


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--tables", "daily"], "No such table: daily"),
        (["--tables", "years", "--last", "0"], "Choose a number from 1 to"),
        (["--tables", "years", "--since", "2999-01-01"], "in the future"),
    ],
)
def test_bad_choices_are_refused_with_exit_code_2(log, capsys, arguments, message):
    assert run_cli(*arguments) == 2
    assert message in capsys.readouterr().err


def test_without_a_database_it_says_so(settings, capsys):
    assert run_cli("--tables", "years") == 1
    assert "runlog init-db" in capsys.readouterr().err


def test_the_zone_changes_are_listed_oldest_first(conn):
    for number, shift in enumerate((0, 6, 12, 18), start=1):
        bounds = dict(zone1_low_bpm=98 + shift, zone2_low_bpm=123 + shift, zone3_low_bpm=139 + shift,
                      zone4_low_bpm=151 + shift, zone5_low_bpm=165 + shift,
                      zone5_high_bpm=177 + shift)  # fmt: skip
        add_run(conn, number, f"2026-0{number}-10", **bounds)
    rows = table(build(conn, ["zone_changes"]), "zone_changes").rows
    assert [row["date"] for row in rows] == ["2026-02-10", "2026-03-10", "2026-04-10"]
    assert [row["zone2_before_low_bpm"] for row in rows] == [123, 129, 135]
    assert [row["zone2_after_low_bpm"] for row in rows] == [129, 135, 141]


def test_every_file_in_the_zip_is_dated_the_day_it_was_made_not_the_time_of_the_download(log):
    """Otherwise the same tables would give different bytes from one second to the next."""
    content = render.csv_zip(build(log, ["years", "months", "weeks"]))
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        stamps = {info.date_time for info in archive.infolist()}
    assert stamps == {(2026, 11, 18, 0, 0, 0)}


# ---------------------------------------------------------------- the tables say Easy, not Zone 2


def test_the_zone_tables_are_called_easy_and_there_is_one_by_year():
    assert [name for name in data.TABLES if name.startswith("easy_")] == [
        "easy_weeks",
        "easy_months",
        "easy_years",
    ]
    assert [data.TABLES[name] for name in ("easy_weeks", "easy_months", "easy_years")] == [
        "Easy by week",
        "Easy by month",
        "Easy by year",
    ]
    assert not any("Zone 2" in title or "zone2" in name for name, title in data.TABLES.items())


def test_the_old_zone_2_table_names_are_gone_and_say_so(log):
    with pytest.raises(ValueError, match="No such table: zone2_weeks"):
        data.check_tables(["zone2_weeks"])
    with pytest.raises(ValueError, match="No such table: zone2_months"):
        data.check_tables(["zone2_months"])


def test_easy_by_year_has_a_row_per_year_with_the_zone_figures_and_the_zone_changes(log):
    built = build(log, ["easy_years", "years"])
    easy = {row["start"][:4]: row for row in table(built, "easy_years").rows}
    assert list(easy) == ["2025", "2026"]
    assert list(easy["2025"]) == list(data.TABLE_COLUMNS["easy_years"])
    # 2025 holds the run with the exact time below zone 1: 60 + 300 + 1500 s easy of 2960 s.
    assert (easy["2025"]["easy_s"], easy["2025"]["easy_pct"]) == (1860, 62.8)
    assert easy["2025"]["no_reading_s"] == 40
    # Its runs, distance and time are the plain years table's own.
    plain_years = {row["start"][:4]: row for row in table(built, "years").rows}
    for year in ("2025", "2026"):
        for column in ("runs", "distance_m", "duration_s", "so_far", "data_from"):
            assert easy[year][column] == plain_years[year][column], (year, column)
    assert easy["2026"]["zone_runs"] == 1 and easy["2026"]["runs"] == 2


def test_a_year_counts_the_zone_changes_inside_it(conn):
    old = dict(zone1_low_bpm=98, zone2_low_bpm=123, zone3_low_bpm=139, zone4_low_bpm=151,
               zone5_low_bpm=165, zone5_high_bpm=177)  # fmt: skip
    new = dict(zone1_low_bpm=104, zone2_low_bpm=130, zone3_low_bpm=146, zone4_low_bpm=158,
               zone5_low_bpm=172, zone5_high_bpm=184)  # fmt: skip
    add_run(conn, 1, "2025-10-05", **old)
    add_run(conn, 2, "2026-03-10", **new)
    add_run(conn, 3, "2026-09-10", **old)
    built = build(conn, ["easy_years"])
    assert [(row["start"][:4], row["zone_changes"]) for row in table(built, "easy_years").rows] == [
        ("2025", 0),
        ("2026", 2),
    ]


def test_the_command_takes_the_new_names(log, capsys):
    assert main(["export-data", "--tables", "easy_years"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("start,end,so_far,data_from,runs,distance_m,duration_s,zone_runs,")
    assert main(["export-data", "--tables", "zone2_months"]) == 2
    assert "No such table: zone2_months" in capsys.readouterr().err


def test_the_page_offers_the_easy_tables_and_not_zone_2(client):
    page = client.get("/export/data").text
    for name, title in (("easy_weeks", "Easy by week"), ("easy_months", "Easy by month"),
                        ("easy_years", "Easy by year")):  # fmt: skip
        assert f'value="{name}" checked' in page and title in page
    assert "Zone 2 by" not in page and 'value="zone2_' not in page
