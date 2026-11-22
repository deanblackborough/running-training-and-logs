"""Sync: a fetch of the last two weeks followed by a parse (plan M5d, decision D23)."""

import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest

from runlog.db import connect
from runlog.garmin import GarminAuthError, GarminHttpError
from runlog.raw_store import RawStore
from runlog.sync import runner
from runlog.sync.runner import STALE_AFTER, SyncOutcome, begin_run, describe, is_running, run_sync
from sync_helpers import detail, source_with, summary

TODAY = date(2026, 11, 22)


def sync_rows(conn):
    return [dict(row) for row in conn.execute("SELECT * FROM sync_runs ORDER BY id")]


def activity_ids(conn):
    return [r[0] for r in conn.execute("SELECT garmin_activity_id FROM activities ORDER BY 1")]


# ---------------------------------------------------------------- what a sync brings in


def test_a_new_run_is_fetched_parsed_and_described(conn, keyed, garmin):
    source = source_with(summary(11))
    opened = garmin(source)
    outcome = run_sync(keyed, today=TODAY)
    assert (outcome.status, outcome.message) == ("ok", "1 new run, wellness up to date")
    assert (outcome.new_runs, outcome.new_other, outcome.updated) == (1, 0, 0)
    assert activity_ids(conn) == [11]
    assert conn.execute("SELECT COUNT(*) FROM laps WHERE activity_id = 11").fetchone()[0] == 2
    # It used the key, the token file and the throttle from the settings, like `fetch` does.
    assert opened == [("made-up-key", keyed.bearer_token_file, keyed.garmin_throttle_seconds)]


def test_the_sync_is_recorded_in_sync_runs(conn, keyed, garmin):
    garmin(source_with(summary(11), summary(22, type_key="indoor_cycling")))
    before = datetime.now(UTC)
    run_sync(keyed, today=TODAY)
    (row,) = sync_rows(conn)
    assert (row["kind"], row["status"], row["error"]) == ("sync", "ok", None)
    assert (row["activities_seen"], row["activities_new"], row["activities_updated"]) == (2, 2, 0)
    assert row["message"] == "1 new run and 1 other activity, wellness up to date"
    assert row["finished_at"] is not None and row["started_at"] <= row["finished_at"]
    assert datetime.strptime(row["started_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=UTC
    ) >= before.replace(microsecond=0)


def test_it_asks_garmin_for_fourteen_days_of_activities_and_seven_of_wellness(conn, keyed, garmin):
    source = source_with(summary(11))
    garmin(source)
    run_sync(keyed, today=TODAY)
    assert source.listed_window == (date(2026, 11, 9), TODAY)  # 14 days, today included
    assert source.wellness_window == (date(2026, 11, 16), TODAY)  # 7 days


def test_details_are_downloaded_again_but_files_are_not(conn, keyed, garmin):
    source = source_with(summary(11))
    garmin(source)
    run_sync(keyed, today=TODAY)
    run_sync(keyed, today=TODAY)
    assert source.detail_calls == [11, 11]  # the self evaluation can arrive late
    assert source.file_calls == [11]  # the file never changes


def test_a_new_other_activity_is_counted_apart_from_runs(conn, keyed, garmin):
    garmin(source_with(summary(22, type_key="indoor_cycling")))
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.message == "No new runs, 1 new other activity, wellness up to date"
    assert (outcome.new_runs, outcome.new_other) == (0, 1)


def test_a_run_whose_feel_arrives_late_is_updated(conn, keyed, garmin):
    source = source_with(summary(11))
    garmin(source)
    assert run_sync(keyed, today=TODAY).message == "1 new run, wellness up to date"
    assert conn.execute("SELECT watch_feel, watch_rpe FROM activities").fetchone()[:] == (
        None,
        None,
    )

    source.details[11] = detail(11, feel=50, effort=40)  # answered on the watch afterwards
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.message == "No new runs, 1 updated, wellness up to date"
    assert outcome.updated == 1
    assert tuple(conn.execute("SELECT watch_feel, watch_rpe FROM activities").fetchone()) == (
        50,
        40,
    )


def test_a_sync_with_nothing_new_says_so_and_changes_nothing(conn, keyed, garmin):
    garmin(source_with(summary(11)))
    run_sync(keyed, today=TODAY)
    snapshot = [tuple(r) for r in conn.execute("SELECT * FROM activities")]
    laps = [tuple(r) for r in conn.execute("SELECT * FROM laps")]
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.message == "No new runs, wellness up to date"
    assert [tuple(r) for r in conn.execute("SELECT * FROM activities")] == snapshot
    assert [tuple(r) for r in conn.execute("SELECT * FROM laps")] == laps  # not even their ids


def test_a_sync_never_touches_enrichment(conn, keyed, garmin):
    source = source_with(summary(11))
    garmin(source)
    run_sync(keyed, today=TODAY)
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_text) VALUES (11, 1, 'mine')"
    )
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT * FROM enrichments")]
    source.details[11] = detail(11, feel=75, effort=50)
    run_sync(keyed, today=TODAY)
    assert [tuple(r) for r in conn.execute("SELECT * FROM enrichments")] == before


def test_an_activity_garmin_no_longer_lists_is_kept(conn, keyed, garmin):
    """D16: a sync never deletes. A run that vanished from Garmin stays, with its notes."""
    source = source_with(summary(11), summary(22))
    garmin(source)
    run_sync(keyed, today=TODAY)
    source.activities = [summary(22)]  # 11 was deleted in Garmin Connect
    run_sync(keyed, today=TODAY)
    assert activity_ids(conn) == [11, 22]


def test_only_what_was_just_fetched_is_parsed(conn, keyed, garmin):
    """Older raw files are left alone, so a sync stays quick as the history grows."""
    store = RawStore(keyed.raw_dir)
    store.save_activity_summary(99, summary(99, day=date(2026, 1, 5)))  # fetched long ago
    garmin(source_with(summary(11)))
    run_sync(keyed, today=TODAY)
    assert activity_ids(conn) == [11]  # 99 is in the raw store but was not parsed


def test_the_wellness_days_it_fetched_reach_the_database(conn, keyed, garmin):
    from fakes import make_full_wellness_day

    source = source_with(summary(11))
    source.wellness = {TODAY: make_full_wellness_day(TODAY.isoformat())}
    garmin(source)
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.wellness_days == 1
    assert conn.execute("SELECT date FROM wellness_daily").fetchall()[0][0] == TODAY.isoformat()


# ---------------------------------------------------------------- when it can't, or can't fully


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (GarminAuthError("refused"), "Garmin refused the key: it may have expired. Nothing was changed."),
        (GarminHttpError("HTTP 503", 503), "Could not get your data from Garmin (HTTP 503). Nothing was changed."),
    ],
)  # fmt: skip
def test_a_failed_pull_says_why_and_changes_nothing(conn, keyed, garmin, error, message):
    source = source_with(summary(11))
    source.list_error = error
    garmin(source)
    outcome = run_sync(keyed, today=TODAY)
    assert (outcome.status, outcome.message) == ("failed", message)
    assert activity_ids(conn) == []  # the new run was not brought in
    (row,) = sync_rows(conn)
    assert (row["status"], row["message"]) == ("failed", message)
    assert row["error"] and row["finished_at"]  # why, technically, and that it is over


def test_a_refused_key_leaves_the_database_exactly_as_it_was(conn, keyed, garmin):
    source = source_with(summary(11))
    garmin(source)
    run_sync(keyed, today=TODAY)
    activities = [tuple(r) for r in conn.execute("SELECT * FROM activities")]
    laps = [tuple(r) for r in conn.execute("SELECT * FROM laps")]

    source.list_error = GarminAuthError("refused")
    source.activities = [summary(33)]  # there would have been a new run
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.status == "failed"
    assert [tuple(r) for r in conn.execute("SELECT * FROM activities")] == activities
    assert [tuple(r) for r in conn.execute("SELECT * FROM laps")] == laps


def test_a_refused_key_at_the_token_step_is_reported_the_same_way(conn, keyed, monkeypatch):
    @contextmanager
    def refuse(*args, **kwargs):
        raise GarminAuthError("Garmin did not accept the API key (HTTP 401).")
        yield  # pragma: no cover

    monkeypatch.setattr("runlog.garmin.open_source", refuse)
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.message == "Garmin refused the key: it may have expired. Nothing was changed."
    assert "HTTP 401" in sync_rows(conn)[0]["error"]
    assert sync_rows(conn)[0]["status"] == "failed"


def test_one_download_failing_still_brings_in_the_rest_but_is_not_a_success(conn, keyed, garmin):
    source = source_with(summary(11), summary(22))
    source.detail_fails = {22}
    garmin(source)
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.status == "failed"
    assert outcome.message.startswith("2 new runs. But 1 thing could not be downloaded or read")
    assert "activity 22 detail" in outcome.message
    assert activity_ids(conn) == [11, 22]  # what could be saved was saved
    assert sync_rows(conn)[0]["status"] == "failed"  # so it doesn't count as the last good sync


def test_an_unexpected_error_still_finishes_the_row(conn, keyed, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner, "_sync", explode)
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.status == "failed" and "Something went wrong" in outcome.message
    (row,) = sync_rows(conn)
    assert row["status"] == "failed" and row["finished_at"] and "RuntimeError: boom" in row["error"]
    assert not is_running(conn)  # never left saying "running"


def test_without_a_key_nothing_is_attempted_and_nothing_is_recorded(conn, settings):
    outcome = run_sync(settings, today=TODAY)
    assert (outcome.status, outcome.message) == ("failed", runner.NO_KEY)
    assert sync_rows(conn) == []


def test_without_a_database_it_says_to_set_one_up(keyed):
    outcome = run_sync(keyed, today=TODAY)
    assert (outcome.status, outcome.message) == ("failed", runner.NO_DATABASE)
    assert not keyed.db_path.exists()  # looking must not create it


def test_a_database_that_needs_migrating_is_refused(keyed, garmin):
    with closing(connect(keyed.db_path)) as conn:
        conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT)")
        conn.commit()
    outcome = run_sync(keyed, today=TODAY)
    assert (outcome.status, outcome.message) == ("failed", runner.NEEDS_UPDATE)


# ---------------------------------------------------------------- one at a time


def test_a_second_sync_is_refused_while_one_is_running_and_contacts_nobody(conn, keyed, garmin):
    source = source_with(summary(11))
    garmin(source)
    assert begin_run(conn) is not None  # another sync is running (say, `runlog sync` in a terminal)
    outcome = run_sync(keyed, today=TODAY)
    assert (outcome.status, outcome.message) == ("busy", runner.BUSY)
    assert source.listed_window is None  # Garmin was not asked anything
    assert len(sync_rows(conn)) == 1  # and no second row


def test_a_sync_that_died_stops_blocking_after_ten_minutes(conn, keyed, garmin):
    garmin(source_with(summary(11)))
    old = begin_run(conn, now=datetime.now(UTC) - timedelta(minutes=11))
    assert not is_running(conn)  # already stale, so it doesn't count as running
    outcome = run_sync(keyed, today=TODAY)
    assert outcome.status == "ok"
    rows = {row["id"]: row for row in sync_rows(conn)}
    assert (rows[old]["status"], rows[old]["error"]) == ("failed", "interrupted")
    assert rows[old]["message"] == "The earlier sync did not finish."
    assert len(rows) == 2


def test_a_sync_started_nine_minutes_ago_still_counts_as_running(conn, keyed, garmin):
    """The limit is ten minutes: a slow sync is not mistaken for a dead one."""
    begin_run(conn, now=datetime.now(UTC) - timedelta(minutes=9))
    assert is_running(conn)
    garmin(source_with(summary(11)))
    assert run_sync(keyed, today=TODAY).status == "busy"


def test_a_sync_started_eleven_minutes_ago_no_longer_counts(conn):
    begin_run(conn, now=datetime.now(UTC) - timedelta(minutes=11))
    assert not is_running(conn)
    assert STALE_AFTER == timedelta(minutes=10)


def test_two_syncs_starting_at_the_same_moment_cannot_both_get_in(conn, settings):
    """The check and the insert are one transaction that takes the write lock first."""
    winners = []
    barrier = threading.Barrier(6)

    def start():
        with closing(connect(settings.db_path)) as other:
            barrier.wait()
            run_id = begin_run(other)
            if run_id is not None:
                winners.append(run_id)

    threads = [threading.Thread(target=start) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert len(winners) == 1
    assert len(sync_rows(conn)) == 1


def test_finishing_frees_the_lock(conn, keyed, garmin):
    garmin(source_with(summary(11)))
    run_sync(keyed, today=TODAY)
    assert not is_running(conn)
    assert run_sync(keyed, today=TODAY).status == "ok"  # and the next one can start


# ---------------------------------------------------------------- the sentence


def outcome(**fields):
    return SyncOutcome("ok", "", **fields)


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        (dict(new_runs=2, updated=1), "2 new runs, 1 updated, wellness up to date"),
        (dict(new_runs=1), "1 new run, wellness up to date"),
        (dict(), "No new runs, wellness up to date"),
        (dict(updated=3), "No new runs, 3 updated, wellness up to date"),
        (dict(new_runs=1, new_other=2), "1 new run and 2 other activities, wellness up to date"),
        (dict(new_other=1), "No new runs, 1 new other activity, wellness up to date"),
    ],
)
def test_the_result_in_plain_words(fields, text):
    assert describe(outcome(**fields), []) == text


def test_problems_are_named_and_the_sentence_says_to_try_again():
    text = describe(outcome(new_runs=1), ["activity 5 file: HTTP 500", "wellness data: slow"])
    assert text == (
        "1 new run. But 2 things could not be downloaded or read, so try again "
        "(activity 5 file: HTTP 500)."
    )


def test_the_latest_runs_are_the_last_attempt_and_the_last_good_one(conn):
    from runlog.sync.runner import finish_run, latest_runs

    assert latest_runs(conn) == (None, None)
    first = begin_run(conn, now=datetime(2026, 11, 20, 8, 0, tzinfo=UTC))
    finish_run(conn, first, SyncOutcome("ok", "1 new run, wellness up to date"),
               now=datetime(2026, 11, 20, 8, 1, tzinfo=UTC))  # fmt: skip
    second = begin_run(conn, now=datetime(2026, 11, 21, 8, 0, tzinfo=UTC))
    finish_run(conn, second, SyncOutcome("failed", "Garmin refused the key."),
               now=datetime(2026, 11, 21, 8, 1, tzinfo=UTC))  # fmt: skip
    last, last_ok = latest_runs(conn)
    assert (last.status, last.message) == ("failed", "Garmin refused the key.")
    assert (last_ok.status, last_ok.started_at) == ("ok", "2026-11-20T08:00:00Z")


def test_the_new_columns_exist_after_migrating(conn):
    names = [row["name"] for row in conn.execute("PRAGMA table_info(sync_runs)")]
    assert {"activities_updated", "message", "error", "status"} <= set(names)


def test_a_sync_run_row_rejects_a_made_up_status(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sync_runs (kind, started_at, status) VALUES ('sync', 'x', 'sleeping')"
        )


# ---------------------------------------------------------------- the command


def test_the_sync_command_prints_the_result_and_exits_zero(conn, keyed, garmin, capsys):
    from runlog.cli import main

    garmin(source_with(summary(11, day=date.today())))  # the command syncs up to today
    assert main(["sync"]) == 0
    assert capsys.readouterr().out.strip() == "1 new run, wellness up to date"


def test_the_sync_command_exits_one_and_says_why_when_it_fails(conn, keyed, garmin, capsys):
    from runlog.cli import main

    source = source_with(summary(11))
    source.list_error = GarminAuthError("refused")
    garmin(source)
    assert main(["sync"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Garmin refused the key" in captured.err


def test_the_sync_command_without_a_key_explains(settings, capsys):
    from runlog.cli import main

    assert main(["sync"]) == 1
    assert "No Garmin key is set" in capsys.readouterr().err


def test_the_sync_command_while_another_is_running_says_so(conn, keyed, garmin, capsys):
    from runlog.cli import main

    garmin(source_with(summary(11)))
    begin_run(conn)
    assert main(["sync"]) == 1
    assert runner.BUSY in capsys.readouterr().err


def test_the_sync_command_appears_in_the_help(capsys):
    from runlog.cli import build_parser

    assert "sync" in build_parser().format_help()
