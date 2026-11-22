"""The history backfill: everything Garmin has, safe to stop and run again (plan M6)."""

import threading
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

import pytest

from fakes import FakeSource, make_full_wellness_day
from runlog.db import connect
from runlog.garmin import GarminAuthError, GarminHttpError
from runlog.raw_store import RawStore
from runlog.sync import runner
from runlog.sync.backfill import (
    DEFAULT_WELLNESS_DAYS,
    HEARTBEAT_EVERY_S,
    WELLNESS_BLOCK_DAYS,
    run_backfill,
)
from runlog.sync.runner import BACKFILL_KIND, begin_run
from sync_helpers import source_with, summary

TODAY = date(2026, 11, 22)


def history():
    """Five activities over three years, newest first as Garmin lists them. One is a ride."""
    return [
        summary(5, date(2026, 11, 1)),
        summary(4, date(2024, 3, 1)),
        summary(3, date(2023, 7, 1), type_key="cycling"),
        summary(2, date(2023, 6, 1)),
        summary(1, date(2023, 5, 1)),
    ]


def go(keyed, **options):
    """A backfill with wellness left out unless a test asks for it."""
    options.setdefault("wellness_days", 0)
    return run_backfill(keyed, today=TODAY, **options)


def rows_of(conn, table, order, drop=()):
    cursor = conn.execute(f"SELECT * FROM {table} ORDER BY {order}")
    names = [d[0] for d in cursor.description]
    return [tuple(v for n, v in zip(names, row, strict=True) if n not in drop) for row in cursor]


def backfill_rows(conn):
    return [
        dict(r) for r in conn.execute("SELECT * FROM sync_runs WHERE kind = 'backfill' ORDER BY id")
    ]


# ---------------------------------------------------------------- bringing the history in


def test_the_whole_history_is_saved_and_read_into_the_database(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    outcome = go(keyed)
    assert outcome.status == "ok"
    assert outcome.message == (
        "Garmin lists 5 activities (4 runs), 2023-05-01 to 2026-11-01. "
        "Brought in 4 new runs and 1 other activity; wellness not fetched. The counts reconcile."
    )
    store = RawStore(keyed.raw_dir)
    assert store.activity_ids() == [1, 2, 3, 4, 5]
    assert all(store.has_activity_detail(i) and store.has_activity_file(i) for i in range(1, 6))
    assert [r[0] for r in conn.execute("SELECT garmin_activity_id FROM activities ORDER BY 1")] == [
        1,
        2,
        3,
        4,
        5,
    ]
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 8  # two laps for each run
    assert (outcome.listed, outcome.runs, outcome.to_download) == (5, 4, 5)
    assert (outcome.new_runs, outcome.new_other, outcome.updated) == (4, 1, 0)


def test_it_asks_for_the_whole_list_with_no_start_date_unless_told_otherwise(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    go(keyed)
    assert source.listed_window == (None, TODAY)  # everything up to today


def test_the_list_is_paged_by_the_adapter_so_a_long_history_is_all_saved(conn, keyed, garmin):
    many = [summary(1000 + i, date(2024, 1, 1) + timedelta(days=i)) for i in range(150)]
    garmin(source_with(*many))
    outcome = go(keyed)
    assert (
        outcome.listed == 150
        and conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 150
    )
    assert outcome.report.ok


def test_zone_times_and_the_run_walk_split_arrive_with_every_old_run(conn, keyed, garmin):
    zones = dict(hrTimeInZone_1=130.0, hrTimeInZone_2=860.0, hrTimeInZone_3=1205.0,
                 hrTimeInZone_4=510.0, hrTimeInZone_5=45.0)  # fmt: skip
    source = source_with(summary(1, date(2023, 5, 1), **zones))
    source.details[1] = {
        "activityId": 1,
        "summaryDTO": {},
        "splitSummaries": [{"splitType": "RWD_RUN", "duration": 2480.0, "distance": 7800.0},
                           {"splitType": "RWD_WALK", "duration": 350.0, "distance": 400.0}],
    }  # fmt: skip
    garmin(source)
    go(keyed)
    row = conn.execute("SELECT zone2_s, run_s, walk_s, run_distance_m FROM activities").fetchone()
    assert tuple(row) == (860.0, 2480.0, 350.0, 7800.0)


def test_the_activity_types_are_kept_and_only_runs_count_as_runs(conn, keyed, garmin):
    garmin(source_with(*history()))
    go(keyed)
    assert conn.execute("SELECT COUNT(*) FROM activities WHERE is_run = 1").fetchone()[0] == 4
    assert (
        conn.execute("SELECT type FROM activities WHERE garmin_activity_id = 3").fetchone()[0]
        == "cycling"
    )


def test_garmins_heart_rate_zones_are_saved_too(conn, keyed, garmin):
    source = source_with(*history())
    source.zones = {"trainingMethod": "HR_RESERVE", "maxHeartRateUsed": 177,
                    "restingHeartRateUsed": 46, "lactateThresholdHeartRateUsed": 156,
                    "zone1Floor": 98, "zone2Floor": 123, "zone3Floor": 139, "zone4Floor": 151,
                    "zone5Floor": 165}  # fmt: skip
    garmin(source)
    go(keyed)
    assert RawStore(keyed.raw_dir).read_profile_data("heart_rate_zones")["maxHeartRateUsed"] == 177
    assert conn.execute("SELECT value FROM profile WHERE key = 'max_hr'").fetchone()[0] == "177"


def test_the_backfill_is_recorded_in_sync_runs_as_its_own_kind(conn, keyed, garmin):
    garmin(source_with(*history()))
    go(keyed)
    (row,) = backfill_rows(conn)
    assert (row["kind"], row["status"], row["error"]) == ("backfill", "ok", None)
    assert (row["activities_seen"], row["activities_new"], row["activities_updated"]) == (5, 5, 0)
    assert row["message"].startswith("Garmin lists 5 activities") and row["finished_at"]
    assert not conn.execute("SELECT 1 FROM sync_runs WHERE kind = 'sync'").fetchone()  # not a sync


def test_it_used_the_key_the_token_file_and_the_throttle_from_the_settings(conn, keyed, garmin):
    opened = garmin(source_with(*history()))
    go(keyed)
    assert opened == [("made-up-key", keyed.bearer_token_file, keyed.garmin_throttle_seconds)]


# ---------------------------------------------------------------- only part of the history


def test_since_asks_garmin_only_for_activities_from_that_date_on(conn, keyed, garmin):
    source = source_with(*history())
    source.respect_window = True
    garmin(source)
    outcome = go(keyed, since=date(2024, 1, 1))
    assert source.listed_window == (date(2024, 1, 1), TODAY)
    assert [r[0] for r in conn.execute("SELECT garmin_activity_id FROM activities ORDER BY 1")] == [
        4,
        5,
    ]
    assert outcome.listed == 2 and outcome.report.ok and outcome.report.since == date(2024, 1, 1)


# ---------------------------------------------------------------- safe to stop and run again


def test_running_again_downloads_nothing_and_changes_nothing(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    go(keyed)
    activities = rows_of(conn, "activities", "garmin_activity_id", drop=("last_synced_at",))
    laps = rows_of(conn, "laps", "id")
    source.detail_calls.clear()
    source.file_calls.clear()

    outcome = go(keyed)
    assert (source.detail_calls, source.file_calls) == ([], [])  # the raw store is the checkpoint
    assert outcome.to_download == 0
    assert (outcome.new_runs, outcome.new_other, outcome.updated) == (0, 0, 0)
    assert outcome.message.endswith(
        "Brought in 0 new runs; wellness not fetched. The counts reconcile."
    )
    assert rows_of(conn, "activities", "garmin_activity_id", drop=("last_synced_at",)) == activities
    assert rows_of(conn, "laps", "id") == laps  # not even their internal ids


def test_a_run_that_was_stopped_carries_on_where_it_left_off(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    real = source.activity_detail

    def stop_at_the_third(activity_id):
        if len(source.detail_calls) == 2:
            raise KeyboardInterrupt  # the person pressed Ctrl-C
        return real(activity_id)

    source.activity_detail = stop_at_the_third
    stopped = go(keyed)
    assert stopped.status == "failed" and stopped.message == (
        "Stopped. What was saved is kept: run it again to carry on."
    )
    assert RawStore(keyed.raw_dir).has_activity_detail(5) and RawStore(
        keyed.raw_dir
    ).has_activity_detail(4)
    assert not RawStore(keyed.raw_dir).has_activity_detail(3)
    (row,) = backfill_rows(conn)
    assert row["status"] == "failed" and row["finished_at"]
    assert not runner.is_running(conn)  # the lock is free at once, not after ten minutes

    source.activity_detail = real
    source.detail_calls.clear()
    finished = go(keyed)
    assert source.detail_calls == [3, 2, 1]  # only what was missing
    assert finished.status == "ok" and finished.report.ok
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 5


def test_an_activity_whose_download_failed_is_retried_alone_next_time(conn, keyed, garmin):
    source = source_with(*history())
    source.detail_fails = {2}
    garmin(source)
    first = go(keyed)
    assert first.status == "failed"
    assert first.message.endswith("so run it again to retry it (activity 2 detail: detail broke).")
    assert first.report.differing_years == [2023]  # the year holding it doesn't reconcile
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 5  # the rest was parsed

    source.detail_fails = set()
    source.detail_calls.clear()
    second = go(keyed)
    assert source.detail_calls == [2] and second.status == "ok" and second.report.ok


def test_two_failures_are_counted_in_the_sentence(conn, keyed, garmin):
    source = source_with(*history())
    source.detail_fails = {1, 2}
    garmin(source)
    assert (
        "But 2 things could not be downloaded or read, so run it again to retry them"
        in go(keyed).message
    )


# ---------------------------------------------------------------- your notes and other data


def test_it_never_touches_enrichment(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    go(keyed)
    conn.execute("INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (4, 1, 'mine')")
    conn.commit()
    before = rows_of(conn, "enrichments", "id")
    source.details[4] = {
        "activityId": 4,
        "summaryDTO": {"directWorkoutFeel": 75},
        "splitSummaries": [],
    }
    source.detail_calls.clear()
    go(keyed)
    assert rows_of(conn, "enrichments", "id") == before


def test_it_never_deletes_an_activity_garmin_no_longer_lists(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    go(keyed)
    source.activities = [a for a in source.activities if a["activityId"] != 2]  # deleted in Garmin
    outcome = go(keyed)
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 5
    assert outcome.report.ok and outcome.report.rows[0].kept == 1  # kept, and not a difference


def test_everything_in_the_raw_store_is_parsed_not_just_what_was_just_fetched(conn, keyed, garmin):
    store = RawStore(keyed.raw_dir)
    old = summary(77, date(2022, 2, 2))
    store.save_activity_summary(77, old)  # saved earlier by `fetch`, never parsed
    garmin(source_with(*history()))
    go(keyed)
    assert (
        conn.execute("SELECT COUNT(*) FROM activities WHERE garmin_activity_id = 77").fetchone()[0]
        == 1
    )


# ---------------------------------------------------------------- wellness


def test_wellness_defaults_to_the_last_twelve_months_in_blocks_newest_first(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    go(keyed, wellness_days=DEFAULT_WELLNESS_DAYS)
    calls = source.wellness_calls
    assert DEFAULT_WELLNESS_DAYS == 365 and WELLNESS_BLOCK_DAYS == 90
    assert calls[0] == (TODAY - timedelta(days=89), TODAY)  # the newest block first
    assert len(calls) == 5
    for newer, older in zip(calls, calls[1:], strict=False):
        assert older[1] == newer[0] - timedelta(days=1)  # one after the other, no gap, no overlap
    assert calls[-1][0] == TODAY - timedelta(days=364)  # exactly 365 days in all
    assert sum((end - start).days + 1 for start, end in calls) == 365
    assert all((end - start).days + 1 <= 90 for start, end in calls)


def test_wellness_can_be_extended_or_switched_off(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    go(keyed, wellness_days=1500)
    assert len(source.wellness_calls) == 17 and source.wellness_calls[-1][0] == TODAY - timedelta(
        days=1499
    )
    source.wellness_calls.clear()
    go(keyed, wellness_days=0)
    assert source.wellness_calls == []


def test_wellness_days_are_saved_and_read_into_the_database(conn, keyed, garmin):
    source = source_with(*history())
    source.wellness = {date(2026, 11, 20): make_full_wellness_day("2026-11-20"),
                       date(2026, 11, 21): make_full_wellness_day("2026-11-21")}  # fmt: skip
    garmin(source)
    outcome = go(keyed, wellness_days=30)
    assert outcome.wellness_days == 2 and "wellness for 2 days" in outcome.message
    assert [r[0] for r in conn.execute("SELECT date FROM wellness_daily ORDER BY 1")] == [
        "2026-11-20",
        "2026-11-21",
    ]


def test_a_wellness_block_that_fails_does_not_lose_the_others(conn, keyed, garmin):
    source = source_with(*history())
    source.wellness = {date(2026, 11, 20): make_full_wellness_day("2026-11-20")}
    calls = []
    real = source.wellness_days

    def second_block_fails(start, end):
        calls.append((start, end))
        if len(calls) == 2:
            raise GarminHttpError("HTTP 400", 400)
        return real(start, end)

    source.wellness_days = second_block_fails
    garmin(source)
    outcome = go(keyed, wellness_days=365)
    assert len(calls) == 5  # it went on after the failure
    assert (
        outcome.status == "failed"
        and "wellness data" in outcome.message
        and "HTTP 400" in outcome.error
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM wellness_daily").fetchone()[0] >= 1
    )  # the others were kept
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 5


def test_a_refused_key_in_a_wellness_block_stops_everything_but_keeps_what_was_saved(
    conn, keyed, garmin
):
    source = source_with(*history())
    source.wellness_error = GarminAuthError("refused")
    garmin(source)
    outcome = go(keyed, wellness_days=30)
    assert outcome.status == "failed"
    assert (
        outcome.message
        == "Garmin refused the key: it may have expired. What was saved so far is kept."
    )
    assert RawStore(keyed.raw_dir).has_activity_detail(1)  # the activities were already saved
    assert not runner.is_running(conn)


# ---------------------------------------------------------------- when Garmin says no


def test_a_refused_key_at_the_list_changes_nothing(conn, keyed, garmin):
    source = source_with(*history())
    source.list_error = GarminAuthError("refused")
    garmin(source)
    outcome = go(keyed)
    assert (
        outcome.status == "failed"
        and "Garmin refused the key: it may have expired." in outcome.message
    )
    assert RawStore(keyed.raw_dir).activity_ids() == []
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0
    (row,) = backfill_rows(conn)
    assert row["status"] == "failed" and "refused" in row["error"]


def test_garmin_being_unreachable_at_the_list_is_reported(conn, keyed, garmin):
    source = source_with(*history())
    source.list_error = GarminHttpError("HTTP 503", 503)
    garmin(source)
    outcome = go(keyed)
    assert outcome.status == "failed"
    assert (
        outcome.message
        == "Could not get the list from Garmin (HTTP 503). What was saved so far is kept."
    )


def test_an_empty_history_is_not_an_error(conn, keyed, garmin):
    garmin(FakeSource(activities=[]))
    outcome = go(keyed)
    assert (outcome.status, outcome.message) == ("ok", "Garmin lists no activities in that window.")


def test_an_unexpected_error_still_frees_the_lock(conn, keyed, garmin, monkeypatch):
    garmin(source_with(*history()))

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("runlog.sync.backfill.parse_all", explode)
    outcome = go(keyed)
    assert (
        outcome.status == "failed" and "Something went wrong during the backfill" in outcome.message
    )
    (row,) = backfill_rows(conn)
    assert row["status"] == "failed" and "RuntimeError: boom" in row["error"] and row["finished_at"]
    assert not runner.is_running(conn)


# ---------------------------------------------------------------- the dry run


def test_a_dry_run_says_how_much_there_is_to_do_and_changes_nothing(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    outcome = go(keyed, dry_run=True, wellness_days=365)
    # 5 details + 5 files + 5 wellness blocks of 15 requests = 85, at 1.3 seconds each: 111 seconds.
    assert outcome.dry_run and outcome.status == "ok"
    assert (outcome.listed, outcome.runs, outcome.to_download, outcome.estimated_minutes) == (
        5,
        4,
        5,
        2,
    )
    assert outcome.message == (
        "Garmin lists 5 activities (4 runs), 2023-05-01 to 2026-11-01. 5 still need their detail or "
        "file: about 85 requests, roughly 2 minutes at this pace, plus a minute or two to read the "
        "files into the database. Nothing was downloaded."
    )
    assert (source.detail_calls, source.file_calls, source.wellness_calls) == ([], [], [])
    assert RawStore(keyed.raw_dir).activity_ids() == []
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 0  # not even a row


def test_a_dry_run_after_a_complete_backfill_has_nothing_to_download(conn, keyed, garmin):
    garmin(source_with(*history()))
    go(keyed)
    outcome = go(keyed, dry_run=True)
    assert (
        outcome.to_download == 0
        and "0 still need their detail or file: about 0 requests" in outcome.message
    )


def test_a_dry_run_counts_only_what_is_missing(conn, keyed, garmin):
    source = source_with(*history())
    garmin(source)
    store = RawStore(keyed.raw_dir)
    store.save_activity_detail(5, {"activityId": 5})  # detail saved earlier, file not
    outcome = go(keyed, dry_run=True)
    assert outcome.to_download == 5
    assert "about 9 requests" in outcome.message  # 4 details + 5 files


def test_a_dry_run_works_while_a_sync_is_running_because_it_only_reads(conn, keyed, garmin):
    garmin(source_with(*history()))
    begin_run(conn)  # a sync is running
    assert go(keyed, dry_run=True).status == "ok"


# ---------------------------------------------------------------- download only


def test_without_parsing_the_files_are_saved_but_not_read_into_the_database(conn, keyed, garmin):
    garmin(source_with(*history()))
    outcome = go(keyed, parse=False)
    assert outcome.status == "ok" and outcome.report is None
    assert outcome.message.endswith("Not read into the database yet: run `runlog parse`.")
    assert RawStore(keyed.raw_dir).activity_ids() == [1, 2, 3, 4, 5]
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0


# ---------------------------------------------------------------- progress, in words


def test_progress_is_reported_as_it_goes(conn, keyed, garmin):
    many = [summary(2000 + i, date(2025, 1, 1) + timedelta(days=i)) for i in range(60)]
    garmin(source_with(*many))
    said = []
    ticks = iter(range(0, 100000, 30))  # a clock that moves 30 seconds each time it is read
    run_backfill(keyed, today=TODAY, wellness_days=30, say=said.append, clock=lambda: next(ticks))
    assert said[0] == "Asking Garmin for the whole activity list..."
    assert said[1].startswith("Garmin lists 60 activities (60 runs), 2025-01-01 to 2025-03-01.")
    assert (
        "60 of them still need a download: about" in said[2]
        and "It is safe to stop and run it again." in said[2]
    )
    downloaded = [line for line in said if line.startswith("Downloaded")]
    assert [line.split()[1] for line in downloaded] == [
        "25",
        "50",
    ]  # every 25, and not at the very end
    assert all("minutes left" in line for line in downloaded)
    assert any(line.startswith("Wellness data ") for line in said)
    assert said[-1] == "Reading the files into the database..."


# ---------------------------------------------------------------- one job at a time


def test_a_sync_cannot_start_while_a_backfill_runs_and_says_why(conn, keyed, garmin):
    seen = {}

    class Spy(FakeSource):
        def list_activities(self, **kwargs):
            with closing(connect(keyed.db_path)) as other:
                seen["kind"] = runner.running_kind(other)
                seen["sync"] = runner.run_sync(keyed, today=TODAY)
                seen["second_backfill"] = run_backfill(keyed, today=TODAY, wellness_days=0)
            return super().list_activities(**kwargs)

    source = Spy(activities=history())
    garmin(source)
    go(keyed)
    assert seen["kind"] == "backfill"
    assert (seen["sync"].status, seen["sync"].message) == ("busy", runner.BACKFILL_BUSY)
    assert seen["second_backfill"].status == "busy"
    assert seen["second_backfill"].message.startswith("A backfill is already running.")
    assert not runner.is_running(conn)  # and afterwards it is free


def test_a_backfill_cannot_start_while_a_sync_runs(conn, keyed, garmin):
    garmin(source_with(*history()))
    begin_run(conn)
    outcome = go(keyed)
    assert (
        outcome.status == "busy"
        and outcome.message
        == "A sync is running right now. Try the backfill again in a minute or so."
    )
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0


def test_a_backfill_longer_than_ten_minutes_is_not_mistaken_for_a_dead_one(
    conn, keyed, garmin, monkeypatch
):
    """The heartbeat keeps the lock honest: age says nothing about a job that is still alive."""
    clock = {"seconds": 0.0}
    start = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(runner, "_now", lambda: start + timedelta(seconds=clock["seconds"]))
    checks = []

    class Slow(FakeSource):
        def activity_detail(self, activity_id):
            clock["seconds"] += 120  # each activity takes two minutes
            with closing(connect(keyed.db_path)) as other:
                row = other.execute("SELECT started_at, heartbeat_at FROM sync_runs").fetchone()
                age = clock["seconds"] / 60
                checks.append(
                    (age, runner.running_kind(other), runner.begin_run(other, kind="sync"))
                )
                assert row["heartbeat_at"] >= row["started_at"]
            return super().activity_detail(activity_id)

    many = [summary(3000 + i, date(2025, 1, 1) + timedelta(days=i)) for i in range(12)]
    source = Slow(activities=many)
    for item in many:
        source.files[item["activityId"]] = source_with(item).files[item["activityId"]]
    garmin(source)
    run_backfill(keyed, today=TODAY, wellness_days=0, clock=lambda: clock["seconds"])
    assert len(checks) == 12 and checks[-1][0] == 24.0  # twenty-four minutes in all
    assert all(
        kind == "backfill" and sync_id is None for _, kind, sync_id in checks
    )  # alive, and locked
    assert HEARTBEAT_EVERY_S < 120  # it beats at least as often as an activity is downloaded


def test_a_backfill_that_stopped_beating_is_dead_after_ten_minutes(conn, monkeypatch):
    now = {"t": datetime(2026, 11, 22, 9, 0, tzinfo=UTC)}
    monkeypatch.setattr(runner, "_now", lambda: now["t"])
    first = begin_run(conn, kind=BACKFILL_KIND)
    now["t"] += timedelta(minutes=9)
    assert runner.is_running(conn)  # nine minutes of silence is still alive
    now["t"] += timedelta(minutes=2)
    assert not runner.is_running(conn)  # eleven is dead
    assert begin_run(conn, kind="sync") is not None  # and a sync may start
    old = conn.execute(
        "SELECT status, error, message FROM sync_runs WHERE id = ?", (first,)
    ).fetchone()
    assert tuple(old) == ("failed", "interrupted", "The earlier backfill did not finish.")


def test_a_heartbeat_keeps_an_old_row_alive_and_only_running_rows_are_touched(conn):
    start = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
    run_id = begin_run(conn, now=start, kind=BACKFILL_KIND)
    runner.touch_run(conn, run_id, now=start + timedelta(minutes=30))
    assert runner.is_running(
        conn, now=start + timedelta(minutes=35)
    )  # 35 minutes old, 5 since a beat
    assert not runner.is_running(conn, now=start + timedelta(minutes=41))
    runner.finish_run(
        conn, run_id, runner.SyncOutcome("ok", "done"), now=start + timedelta(minutes=31)
    )
    runner.touch_run(conn, run_id, now=start + timedelta(hours=5))  # too late: it has finished
    assert (
        conn.execute("SELECT heartbeat_at FROM sync_runs WHERE id = ?", (run_id,)).fetchone()[0]
        == "2026-11-22T09:30:00Z"
    )


def test_a_row_from_before_heartbeats_existed_is_judged_by_its_start(conn):
    conn.execute(
        "INSERT INTO sync_runs (kind, started_at, status) VALUES ('sync', '2026-11-22T09:00:00Z', 'running')"
    )
    conn.commit()
    assert runner.is_running(conn, now=datetime(2026, 11, 22, 9, 5, tzinfo=UTC))
    assert not runner.is_running(conn, now=datetime(2026, 11, 22, 9, 11, tzinfo=UTC))


def test_the_two_kinds_lock_each_other_in_both_directions(conn):
    assert begin_run(conn, kind=BACKFILL_KIND) is not None
    assert begin_run(conn, kind="sync") is None and begin_run(conn, kind=BACKFILL_KIND) is None


def test_two_jobs_starting_at_the_same_moment_cannot_both_get_in(conn, settings):
    winners = []
    barrier = threading.Barrier(6)

    def start(kind):
        with closing(connect(settings.db_path)) as other:
            barrier.wait()
            run_id = begin_run(other, kind=kind)
            if run_id is not None:
                winners.append(kind)

    threads = [threading.Thread(target=start, args=(k,)) for k in ("sync", "backfill") * 3]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert len(winners) == 1


# ---------------------------------------------------------------- when it can't start


def test_without_a_key_nothing_is_attempted(conn, settings):
    outcome = run_backfill(settings, today=TODAY)
    assert (outcome.status, outcome.message) == ("failed", runner.NO_KEY)
    assert conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 0


def test_without_a_database_it_says_to_set_one_up(keyed):
    outcome = run_backfill(keyed, today=TODAY)
    assert (outcome.status, outcome.message) == ("failed", runner.NO_DATABASE)
    assert not keyed.db_path.exists()


def test_a_database_that_needs_migrating_is_refused(keyed):
    with closing(connect(keyed.db_path)) as conn:
        conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT)")
        conn.commit()
    assert run_backfill(keyed, today=TODAY).message == runner.NEEDS_UPDATE


# ---------------------------------------------------------------- the command


def test_the_backfill_command_prints_progress_the_result_and_the_table(conn, keyed, garmin, capsys):
    from runlog.cli import main

    garmin(source_with(*history()))
    assert main(["backfill", "--wellness-days", "0"]) == 0
    out = capsys.readouterr().out
    assert "Asking Garmin for the whole activity list..." in out
    assert "Garmin lists 5 activities (4 runs), 2023-05-01 to 2026-11-01." in out
    assert "The counts reconcile." in out
    table = out[out.index("Year") :]
    assert table.splitlines()[0].split()[:3] == ["Year", "Garmin", "runs"]
    assert "2023" in table and "ok" in table and "All" in table


def test_the_backfill_command_dry_run_prints_the_plan_and_exits_zero(conn, keyed, garmin, capsys):
    from runlog.cli import main

    garmin(source_with(*history()))
    assert main(["backfill", "--dry-run", "--wellness-days", "0"]) == 0
    out = capsys.readouterr().out
    assert (
        "Nothing was downloaded." in out and "Year" not in out
    )  # no table: nothing to compare yet


def test_the_backfill_command_passes_its_options_on(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    source.respect_window = True
    garmin(source)
    assert main(["backfill", "--since", "2024-01-01", "--wellness-days", "0", "--no-parse"]) == 0
    assert source.listed_window[0] == date(2024, 1, 1)
    assert "Not read into the database yet" in capsys.readouterr().out
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0


def test_the_backfill_command_exits_one_and_explains_when_it_fails(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    source.list_error = GarminAuthError("refused")
    garmin(source)
    assert main(["backfill"]) == 1
    captured = capsys.readouterr()
    assert "Garmin refused the key" in captured.err and "Year" not in captured.out


def test_the_backfill_command_exits_one_when_the_counts_differ(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    source.detail_fails = {2}
    garmin(source)
    assert main(["backfill", "--wellness-days", "0"]) == 1
    out = capsys.readouterr().out
    assert "DIFFERS" in out and "2023: 1 without their detail" in out


def test_a_negative_number_of_wellness_days_is_refused(capsys):
    from runlog.cli import main

    assert main(["backfill", "--wellness-days", "-1"]) == 2
    assert "--wellness-days must be 0 or more" in capsys.readouterr().err


def test_a_bad_date_is_refused_by_the_parser(capsys):
    from runlog.cli import main

    with pytest.raises(SystemExit) as stopped:
        main(["backfill", "--since", "last tuesday"])
    assert stopped.value.code == 2


def test_the_commands_appear_in_the_help():
    from runlog.cli import build_parser

    text = build_parser().format_help()
    assert "backfill" in text and "reconcile" in text


# ---------------------------------------------------------------- the reconcile command


def test_reconcile_asks_garmin_and_prints_the_table(conn, keyed, garmin, capsys):
    from runlog.cli import main

    garmin(source_with(*history()))
    go(keyed)
    capsys.readouterr()
    assert main(["reconcile"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split()[:3] == ["Year", "Garmin", "runs"] and "DIFFERS" not in out


def test_reconcile_exits_one_when_garmin_lists_more_than_we_hold(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    garmin(source)
    go(keyed)
    source.activities.append(summary(500, date(2025, 4, 4)))  # a new activity appeared in Garmin
    capsys.readouterr()
    assert main(["reconcile"]) == 1
    assert "2025: 1 listed by Garmin but not saved" in capsys.readouterr().out


def test_reconcile_offline_never_contacts_garmin(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    garmin(source)
    go(keyed)
    source.listed_window = "untouched"
    capsys.readouterr()
    assert main(["reconcile", "--offline"]) == 0
    assert source.listed_window == "untouched"
    assert "Garmin was not asked" in capsys.readouterr().out


def test_reconcile_since_only_compares_from_that_date(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    source.respect_window = True
    garmin(source)
    go(keyed)
    capsys.readouterr()
    assert main(["reconcile", "--since", "2024-01-01"]) == 0
    out = capsys.readouterr().out
    assert "2023" not in out and "Only activities from 2024-01-01 on were compared." in out


def test_reconcile_without_a_key_says_how_to_go_offline(conn, settings, capsys):
    from runlog.cli import main

    assert main(["reconcile"]) == 2
    assert "or use --offline" in capsys.readouterr().err
    assert main(["reconcile", "--offline"]) == 0  # no key needed offline


def test_reconcile_without_a_database_says_to_set_one_up(settings, capsys):
    from runlog.cli import main

    assert main(["reconcile", "--offline"]) == 1
    assert "no database yet" in capsys.readouterr().err


def test_reconcile_reports_garmin_failing(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(*history())
    source.list_error = GarminHttpError("HTTP 503", 503)
    garmin(source)
    assert main(["reconcile"]) == 1
    assert "Could not get the list from Garmin" in capsys.readouterr().err
