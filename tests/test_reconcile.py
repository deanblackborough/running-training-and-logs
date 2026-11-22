"""Do the counts add up? Year by year, Garmin's list against the raw store against the database."""

from datetime import date

import pytest

from runlog.raw_store import RawStore
from runlog.sync.reconcile import build_report, render_report
from seed import add_run
from sync_helpers import summary


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "raw")


def day(text):
    return date.fromisoformat(text)


def put(store, activity_id, when, *, detail=True, file=True, type_key="running"):
    """Save one activity in the raw store the way fetch does, and give back its list entry."""
    entry = summary(activity_id, day(when), type_key=type_key)
    store.save_activity_summary(activity_id, entry)
    if detail:
        store.save_activity_detail(activity_id, {"activityId": activity_id, "summaryDTO": {}})
    if file:
        store.save_activity_file(activity_id, b"a zip")
    return entry


def hold(conn, store, activity_id, when, *, distance=10000.0, type_key="running", **kwargs):
    """An activity that is saved and also in the database. Returns its list entry."""
    entry = put(store, activity_id, when, type_key=type_key, **kwargs)
    is_run = 1 if type_key == "running" else 0
    add_run(conn, activity_id, when, type_key=type_key, is_run=is_run, distance=distance)
    return entry


@pytest.fixture
def whole(conn, store):
    """Three years: 2023 has two runs and a ride, 2024 one run, 2026 one run. All present."""
    listed = [
        hold(conn, store, 1, "2023-05-01", distance=10000.0),
        hold(conn, store, 2, "2023-06-01", distance=5000.0),
        hold(conn, store, 3, "2023-07-01", distance=30000.0, type_key="cycling"),
        hold(conn, store, 4, "2024-03-01", distance=21097.0),
        hold(conn, store, 5, "2026-11-01", distance=8000.0),
    ]
    return listed


def rows(report):
    return {row.year: row for row in report.rows}


# ---------------------------------------------------------------- when everything adds up


def test_a_complete_history_reconciles_year_by_year(conn, store, whole):
    report = build_report(conn, store, whole)
    assert [row.year for row in report.rows] == [2023, 2024, 2026]  # oldest first
    first = rows(report)[2023]
    assert (first.garmin, first.garmin_runs) == (3, 2)  # a ride is listed but is not a run
    assert (first.saved, first.details, first.files) == (3, 3, 3)
    assert (first.database, first.runs, first.run_km) == (3, 2, 15.0)
    assert first.kept == 0 and first.ok and first.problems == []
    assert report.ok and report.differing_years == [] and report.offline is False


def test_the_runs_distance_is_the_runs_alone_in_kilometres_to_one_decimal(conn, store, whole):
    assert rows(build_report(conn, store, whole))[2024].run_km == 21.1  # 21097 m
    assert rows(build_report(conn, store, whole))[2023].run_km == 15.0  # the 30 km ride is left out


def test_an_empty_history_is_an_empty_report_that_reconciles(conn, store):
    report = build_report(conn, store, [])
    assert report.rows == [] and report.ok


# ---------------------------------------------------------------- when it doesn't


def test_an_activity_garmin_lists_that_was_never_saved_is_a_difference(conn, store, whole):
    listed = [*whole, summary(99, day("2023-08-01"))]  # Garmin has one more in 2023
    report = build_report(conn, store, listed)
    assert rows(report)[2023].garmin == 4 and rows(report)[2023].saved == 3
    assert rows(report)[2023].problems == ["1 listed by Garmin but not saved"]
    assert rows(report)[2024].ok and report.differing_years == [2023] and not report.ok


def test_a_saved_activity_that_is_not_in_the_database_says_to_run_parse(conn, store, whole):
    listed = [*whole, put(store, 98, "2024-04-01")]  # saved, never parsed
    report = build_report(conn, store, listed)
    assert rows(report)[2024].problems == ["1 saved but not in the database (run `runlog parse`)"]


def test_a_database_row_with_no_saved_list_entry_is_a_difference(conn, store, whole):
    add_run(conn, 97, "2024-05-01")
    assert rows(build_report(conn, store, whole))[2024].problems == [
        "1 in the database with no saved list entry"
    ]


def test_an_activity_without_its_detail_is_a_difference(conn, store, whole):
    listed = [*whole, hold(conn, store, 96, "2026-11-05", detail=False)]
    assert rows(build_report(conn, store, listed))[2026].problems == ["1 without their detail"]


def test_fewer_files_than_activities_is_not_a_difference(conn, store, whole):
    """Garmin has no original file for a manual entry, so files are reported, not required."""
    listed = [*whole, hold(conn, store, 95, "2026-11-06", file=False)]
    report = build_report(conn, store, listed)
    assert rows(report)[2026].saved == 2 and rows(report)[2026].files == 1
    assert rows(report)[2026].ok and report.ok


def test_several_problems_in_one_year_are_all_named(conn, store, whole):
    listed = [
        *whole,
        summary(94, day("2024-06-01")),
        hold(conn, store, 93, "2024-07-01", detail=False),
    ]
    problems = rows(build_report(conn, store, listed))[2024].problems
    assert problems == ["1 listed by Garmin but not saved", "1 without their detail"]


def test_a_year_only_garmin_knows_about_is_still_a_row(conn, store, whole):
    listed = [*whole, summary(92, day("2021-01-05"))]
    row = rows(build_report(conn, store, listed))[2021]
    assert (row.garmin, row.saved, row.database) == (1, 0, 0)
    assert row.problems == ["1 listed by Garmin but not saved"]


# ---------------------------------------------------------------- what Garmin no longer lists


def test_activities_we_hold_that_garmin_stopped_listing_are_kept_not_differences(
    conn, store, whole
):
    gone = hold(conn, store, 91, "2023-09-01")  # deleted in Garmin Connect since
    listed = [entry for entry in [*whole, gone] if entry["activityId"] != 91]
    report = build_report(conn, store, listed)
    row = rows(report)[2023]
    assert (row.garmin, row.saved, row.database, row.kept) == (3, 4, 4, 1)
    assert row.ok and report.ok  # kept is a note, never a problem (D16: a sync never deletes)


def test_kept_activities_are_explained_in_the_text(conn, store, whole):
    gone = hold(conn, store, 91, "2023-09-01")
    text = render_report(
        build_report(conn, store, [e for e in [*whole, gone] if e["activityId"] != 91])
    )
    assert "Kept: no longer listed by Garmin (deleted or merged there). Never removed here." in text


# ---------------------------------------------------------------- without asking Garmin


def test_offline_compares_the_saved_files_with_the_database_alone(conn, store, whole):
    report = build_report(conn, store, None)
    assert report.offline and report.ok
    row = rows(report)[2023]
    assert row.garmin is None and row.garmin_runs is None and row.saved == row.database == 3


def test_offline_still_notices_a_saved_activity_missing_from_the_database(conn, store, whole):
    put(store, 90, "2024-08-01")
    report = build_report(conn, store, None)
    assert rows(report)[2024].problems == ["1 saved but not in the database (run `runlog parse`)"]


def test_offline_has_no_kept_count_because_nothing_was_listed(conn, store, whole):
    assert all(row.kept == 0 for row in build_report(conn, store, None).rows)


# ---------------------------------------------------------------- only part of the history


def test_since_leaves_out_everything_before_it_on_every_side(conn, store, whole):
    report = build_report(
        conn, store, [e for e in whole if e["startTimeLocal"] >= "2024"], since=day("2024-01-01")
    )
    assert [row.year for row in report.rows] == [2024, 2026]  # 2023 is not compared
    assert report.since == day("2024-01-01") and report.ok


def test_since_in_the_middle_of_a_year_counts_that_year_from_that_date(conn, store, whole):
    listed = [e for e in whole if e["startTimeLocal"][:10] >= "2023-06-15"]
    report = build_report(conn, store, listed, since=day("2023-06-15"))
    row = rows(report)[2023]
    assert (row.garmin, row.saved, row.database) == (1, 1, 1)  # just the July ride
    assert report.ok


# ---------------------------------------------------------------- awkward entries


def test_a_list_entry_with_no_start_time_is_ignored(conn, store, whole):
    broken = {"activityId": 89, "activityType": {"typeKey": "running"}}
    assert build_report(conn, store, [*whole, broken]).ok


def test_the_year_comes_from_the_local_start_date(conn, store):
    """An activity at 23:30 on 31 December local time belongs to that year, whatever UTC says."""
    entry = hold(conn, store, 1, "2025-12-31")
    entry["startTimeLocal"] = "2025-12-31 23:30:00"
    entry["startTimeGMT"] = "2026-01-01 00:30:00"
    store.save_activity_summary(1, entry)
    assert [row.year for row in build_report(conn, store, [entry]).rows] == [2025]


# ---------------------------------------------------------------- the table in the terminal


def test_the_text_has_a_row_per_year_and_a_total(conn, store, whole):
    text = render_report(build_report(conn, store, whole))
    lines = text.splitlines()
    assert lines[0].split() == ["Year", "Garmin", "runs", "Saved", "details", "files", "Database",
                                "runs", "run", "km", "kept"]  # fmt: skip
    assert lines[1].replace(" ", "").replace("-", "") == ""  # the rule under the header
    by_year = {line.split()[0]: line.split() for line in lines[2:6]}
    assert by_year["2023"][:10] == ["2023", "3", "2", "3", "3", "3", "3", "2", "15.0", "ok"]
    assert by_year["All"][:10] == ["All", "5", "4", "5", "5", "5", "5", "4", "44.1", "ok"]
    assert "Files can be fewer than activities" in text and "Run km is for checking against" in text


def test_a_single_year_has_no_total_row(conn, store):
    entry = hold(conn, store, 1, "2026-11-01")
    text = render_report(build_report(conn, store, [entry]))
    assert not any(line.strip().startswith("All") for line in text.splitlines())


def test_a_differing_year_says_so_and_each_problem_is_listed_under_the_table(conn, store, whole):
    text = render_report(build_report(conn, store, [*whole, summary(99, day("2023-08-01"))]))
    lines = text.splitlines()
    assert next(line for line in lines if line.strip().startswith("2023")).split()[-1] == "DIFFERS"
    assert next(line for line in lines if line.strip().startswith("All")).split()[-1] == "DIFFERS"
    assert "2023: 1 listed by Garmin but not saved" in lines


def test_the_offline_text_has_no_garmin_columns_and_says_garmin_was_not_asked(conn, store, whole):
    text = render_report(build_report(conn, store, None))
    assert text.splitlines()[0].split()[:3] == ["Year", "Saved", "details"]
    assert "Garmin was not asked, so this compares the saved files with the database only." in text


def test_the_text_says_when_only_part_of_the_history_was_compared(conn, store, whole):
    report = build_report(
        conn, store, [e for e in whole if e["startTimeLocal"] >= "2026"], since=day("2026-01-01")
    )
    assert "Only activities from 2026-01-01 on were compared." in render_report(report)
