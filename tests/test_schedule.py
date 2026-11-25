"""The daily sync (plan M7): when one is due, the loop that runs it, and how the app starts it."""

import threading
import time as clock
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient

from runlog.config import load_settings
from runlog.sync import runner
from runlog.sync.schedule import (
    MAX_RETRIES,
    RETRY,
    RETRY_AFTER,
    SCHEDULED,
    START,
    START_SKIP_WITHIN,
    Attempt,
    Scheduler,
    backup_due,
    decide,
    latest_slot,
    recent_attempts,
)
from runlog.web.app import create_app
from sync_helpers import add_sync, source_with, summary

SIX = time(6, 0)


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute)


def ok(started, minutes=1):
    return Attempt(started, started + timedelta(minutes=minutes), "ok", "No new runs")


def failed(started, message="Could not get your data from Garmin (503). Nothing was changed."):
    return Attempt(started, started + timedelta(minutes=1), "failed", message)


# ---------------------------------------------------------------- the scheduled moment


def test_the_latest_slot_is_today_once_the_time_has_passed_and_yesterday_before_it():
    assert latest_slot(at(24, 9), SIX) == at(24, 6)
    assert latest_slot(at(24, 6), SIX) == at(24, 6)  # on the dot counts
    assert latest_slot(at(24, 5, 59), SIX) == at(23, 6)
    assert latest_slot(at(24, 0, 0), time(23, 30)) == at(23, 23, 30)


# ---------------------------------------------------------------- is a sync due


def test_with_no_sync_ever_one_is_due_and_it_is_a_start_sync_when_starting():
    assert decide([], at(24, 12), SIX) == SCHEDULED
    assert decide([], at(24, 12), SIX, starting=True) == START


def test_a_start_sync_is_skipped_when_one_was_attempted_in_the_last_half_hour():
    """Restarting the app a few times in a row must not hammer Garmin."""
    just_now = [ok(at(24, 11, 40))]
    assert decide(just_now, at(24, 12), SIX, starting=True) is None
    assert START_SKIP_WITHIN == timedelta(minutes=30)
    earlier = [ok(at(24, 11, 29))]  # 31 minutes ago
    assert decide(earlier, at(24, 12), SIX, starting=True) == START


def test_a_failed_attempt_a_few_minutes_ago_also_stops_a_start_sync():
    assert decide([failed(at(24, 11, 50))], at(24, 12), SIX, starting=True) is None


def test_the_daily_sync_is_due_at_the_set_time_and_not_before():
    last_night = [ok(at(23, 21))]
    assert decide(last_night, at(24, 5, 59), SIX) is None
    assert decide(last_night, at(24, 6, 0), SIX) == SCHEDULED


def test_once_todays_sync_has_run_none_is_due_until_tomorrow():
    done = [ok(at(24, 6, 1))]
    assert decide(done, at(24, 12), SIX) is None
    assert decide(done, at(24, 23, 59), SIX) is None
    assert decide(done, at(25, 6, 0), SIX) == SCHEDULED


def test_a_missed_slot_is_made_up_as_soon_as_the_app_is_running_again():
    """The Mac was asleep at 06:00 and woke at 11:00: the sync is due straight away."""
    last_night = [ok(at(23, 21))]
    assert decide(last_night, at(24, 11), SIX) == SCHEDULED
    # and after several days off, one sync (its window reaches back) is enough
    assert decide([ok(at(18, 6))], at(24, 11), SIX) == SCHEDULED


def test_a_sync_attempted_after_the_slot_counts_even_if_it_failed():
    """It is the retry rule's job to try again, not the schedule's."""
    assert decide([failed(at(24, 6, 2))], at(24, 6, 10), SIX) is None


def test_a_failed_sync_is_tried_again_after_half_an_hour():
    attempts = [failed(at(24, 6, 0))]  # it finished at 06:01
    assert decide(attempts, at(24, 6, 30), SIX) is None
    assert decide(attempts, at(24, 6, 31), SIX) == RETRY
    assert RETRY_AFTER == timedelta(minutes=30)


def test_it_gives_up_after_the_first_try_and_four_more():
    five = [failed(at(24, 6 + n)) for n in range(MAX_RETRIES, -1, -1)]  # 5 failures, newest first
    assert len(five) == 5 and decide(five, at(24, 12), SIX) is None
    four = five[1:]
    assert decide(four, at(24, 12), SIX) == RETRY  # the fifth try is still allowed
    assert MAX_RETRIES == 4


def test_a_good_sync_between_failures_resets_the_count():
    attempts = [
        failed(at(24, 9)),
        ok(at(24, 8)),
        failed(at(24, 7)),
        failed(at(24, 6, 30)),
        failed(at(24, 6)),
    ]
    assert (
        decide(attempts, at(24, 12), SIX) == RETRY
    )  # only one failure in a row since the good one


def test_a_refused_key_is_not_retried_because_only_a_person_can_fix_it():
    refused = [failed(at(24, 6), runner.KEY_REFUSED)]
    assert decide(refused, at(24, 12), SIX) is None
    assert (
        decide(refused, at(25, 6), SIX) == SCHEDULED
    )  # but tomorrow's scheduled try still happens


def test_nothing_is_due_while_a_sync_is_running():
    assert decide([], at(24, 12), SIX, starting=True, running=True) is None
    assert decide([ok(at(23, 21))], at(24, 12), SIX, running=True) is None


# ---------------------------------------------------------------- reading the attempts


def test_the_attempts_are_the_finished_syncs_newest_first_in_local_time(conn, utc):
    add_sync(conn, datetime(2026, 11, 20, 6, 0, tzinfo=UTC), "ok")
    add_sync(
        conn, datetime(2026, 11, 21, 6, 0, tzinfo=UTC), "failed", message="Garmin refused the key."
    )
    add_sync(conn, datetime(2026, 11, 21, 7, 0, tzinfo=UTC), "ok", kind="backfill")  # not a sync
    conn.execute(
        "INSERT INTO sync_runs (kind, started_at, status) VALUES ('sync', '2026-11-22T06:00:00Z', 'running')"
    )
    conn.commit()
    got = recent_attempts(conn)
    assert [(a.started, a.status, a.message) for a in got] == [
        (datetime(2026, 11, 21, 6, 0), "failed", "Garmin refused the key."),
        (datetime(2026, 11, 20, 6, 0), "ok", ""),
    ]
    assert got[0].finished == datetime(2026, 11, 21, 6, 1)


# ---------------------------------------------------------------- the scheduler's look at the clock


class Recorder:
    """Stands in for run_sync and remembers that it was asked."""

    def __init__(self):
        self.calls = 0

    def __call__(self, settings):
        self.calls += 1
        return runner.SyncOutcome("ok", "No new runs, wellness up to date")


def test_it_does_nothing_without_a_key_or_with_the_daily_sync_turned_off(conn, settings):
    keyless, sync = Scheduler(settings, sync=Recorder()), Recorder()
    assert Scheduler(settings, sync=sync).tick() is None and sync.calls == 0
    off = load_settings(
        {
            "RUNLOG_DATA_DIR": str(settings.data_dir),
            "GARMIN_PERSONAL_API_KEY": "k",
            "RUNLOG_SYNC_TIME": "off",
        }
    )
    assert Scheduler(off, sync=sync).tick() is None and sync.calls == 0
    assert keyless.tick() is None


def test_it_does_nothing_without_a_database(tmp_path):
    keyed = load_settings(
        {"RUNLOG_DATA_DIR": str(tmp_path / "nothing-here"), "GARMIN_PERSONAL_API_KEY": "k"}
    )
    sync = Recorder()
    assert Scheduler(keyed, sync=sync).tick() is None and sync.calls == 0


def test_it_does_nothing_while_the_database_needs_updating(conn, keyed):
    conn.execute(
        "DELETE FROM schema_migrations WHERE version = (SELECT MAX(version) FROM schema_migrations)"
    )
    conn.commit()
    sync = Recorder()
    assert Scheduler(keyed, sync=sync).tick() is None and sync.calls == 0


def test_the_first_look_syncs_because_the_app_has_just_started(conn, keyed):
    sync = Recorder()
    scheduler = Scheduler(keyed, sync=sync)
    assert scheduler.tick(at(24, 12)) is not None and sync.calls == 1


def test_a_sync_that_ran_makes_the_next_look_find_nothing_due(conn, keyed, garmin, utc):
    """With the real run_sync: its row in sync_runs is what the next look reads."""
    garmin(source_with(summary(11, day=date.today())))
    scheduler = Scheduler(keyed)  # the real run_sync and the real clock
    assert scheduler.tick().status == "ok"
    assert scheduler.tick() is None  # attempted just now, after the latest slot: nothing is due
    assert conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 1


def test_a_later_look_syncs_again_at_the_next_scheduled_time(conn, keyed, garmin, utc):
    garmin(source_with(summary(11, day=date.today())))
    scheduler = Scheduler(keyed, now=lambda: datetime.now())
    scheduler.tick()
    sync = Recorder()
    later = Scheduler(keyed, sync=sync)
    later._first_look = False
    tomorrow_six = datetime.combine(date.today() + timedelta(days=1), SIX)
    assert later.tick(tomorrow_six) is not None and sync.calls == 1


def test_it_does_not_start_one_while_another_is_running(conn, keyed):
    runner.begin_run(conn)  # a sync is running (say the Sync now button)
    sync = Recorder()
    assert Scheduler(keyed, sync=sync).tick(at(24, 12)) is None and sync.calls == 0


def test_the_loop_checks_regularly_and_stops_when_asked(conn, keyed):
    seen = []
    done = threading.Event()

    def sync(settings):
        seen.append(clock.monotonic())
        done.set()
        return runner.SyncOutcome("ok", "x")

    scheduler = Scheduler(keyed, sync=sync, check_every=0.01, start_delay=0)
    scheduler.start()
    assert done.wait(5)
    scheduler.stop()
    assert scheduler._thread is not None and not scheduler._thread.is_alive()
    assert scheduler._thread.daemon  # it never keeps the app from exiting
    assert len(seen) >= 1  # the first look found a sync due, as the app had just started


def test_the_loop_survives_a_look_that_fails(conn, keyed, monkeypatch):
    calls = []

    def boom(self, now=None):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("something odd")

    monkeypatch.setattr(Scheduler, "tick", boom)
    scheduler = Scheduler(keyed, check_every=0.01, start_delay=0)
    scheduler.start()
    deadline = clock.monotonic() + 5
    while len(calls) < 4 and clock.monotonic() < deadline:
        clock.sleep(0.01)
    scheduler.stop()
    assert len(calls) >= 4  # it kept looking after the two that raised


def test_stopping_before_the_first_look_ends_it_at_once(conn, keyed):
    sync = Recorder()
    scheduler = Scheduler(keyed, sync=sync, check_every=0.01, start_delay=30)
    scheduler.start()
    scheduler.stop()
    assert not scheduler._thread.is_alive() and sync.calls == 0


# ---------------------------------------------------------------- how the app starts it


class FakeScheduler:
    started = stopped = 0

    def __init__(self, settings):
        self.settings = settings

    def start(self):
        type(self).started += 1

    def stop(self):
        type(self).stopped += 1


@pytest.fixture
def fake_scheduler(monkeypatch):
    FakeScheduler.started = FakeScheduler.stopped = 0
    monkeypatch.setattr("runlog.web.app.Scheduler", FakeScheduler)
    return FakeScheduler


def test_the_app_starts_its_scheduler_when_serving_and_stops_it_at_the_end(
    keyed, conn, fake_scheduler
):
    app = create_app(keyed, schedule=True)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/healthz").status_code == 200
        assert fake_scheduler.started == 1 and fake_scheduler.stopped == 0
        assert isinstance(app.state.scheduler, FakeScheduler)
    assert fake_scheduler.stopped == 1


def test_the_app_has_no_scheduler_unless_asked(keyed, conn, fake_scheduler):
    with TestClient(create_app(keyed), base_url="http://localhost"):
        assert fake_scheduler.started == 0  # tests and `create_app()` alone start nothing


def test_the_app_has_no_scheduler_without_a_key_when_the_daily_backup_is_off_too(
    settings, conn, fake_scheduler
):
    nothing_to_do = load_settings(
        {"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_BACKUP_TIME": "off"}
    )
    with TestClient(create_app(nothing_to_do, schedule=True), base_url="http://localhost"):
        assert fake_scheduler.started == 0


def test_the_app_still_has_a_scheduler_without_a_key_because_it_backs_up(
    settings, conn, fake_scheduler
):
    """No Garmin key means no syncing, but the daily backup doesn't need Garmin at all."""
    with TestClient(create_app(settings, schedule=True), base_url="http://localhost"):
        assert fake_scheduler.started == 1


def test_the_app_has_no_scheduler_when_the_daily_sync_is_off(settings, conn, fake_scheduler):
    off = load_settings(
        {
            "RUNLOG_DATA_DIR": str(settings.data_dir),
            "GARMIN_PERSONAL_API_KEY": "k",
            "RUNLOG_SYNC_TIME": "off",
            "RUNLOG_BACKUP_TIME": "off",
        }
    )
    with TestClient(create_app(off, schedule=True), base_url="http://localhost"):
        assert fake_scheduler.started == 0


def test_serve_turns_the_scheduler_on(settings, monkeypatch):
    import sys
    import types

    from runlog.cli import main

    seen = {}
    monkeypatch.setattr("runlog.web.app.create_app", lambda s, **kw: seen.update(kw) or "the app")
    monkeypatch.setitem(
        sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **kw: seen.update(app=app))
    )
    assert main(["serve"]) == 0
    assert seen == {"schedule": True, "app": "the app"}


# ---------------------------------------------------------------- the daily backup (plan M9)

HALF_SIX = time(6, 30)


def test_a_backup_is_due_when_none_has_ever_been_made():
    assert backup_due(None, at(24, 12), HALF_SIX)


def test_a_backup_made_since_the_latest_scheduled_time_is_not_due():
    assert not backup_due(at(24, 6, 31), at(24, 12), HALF_SIX)
    assert not backup_due(at(24, 6, 30), at(24, 12), HALF_SIX)  # on the dot counts


def test_a_backup_from_before_the_latest_scheduled_time_is_due():
    assert backup_due(at(24, 6, 29), at(24, 12), HALF_SIX)
    assert backup_due(at(23, 6, 31), at(24, 6, 30), HALF_SIX)  # yesterday's, the new slot has come


def test_before_todays_time_yesterdays_backup_is_still_current():
    assert not backup_due(at(23, 6, 40), at(24, 6, 29), HALF_SIX)


def test_a_backup_missed_while_the_computer_was_off_is_due_as_soon_as_it_is_on():
    """Off from the 23rd evening to the 25th afternoon: one backup is due, not one per day."""
    assert backup_due(at(23, 6, 31), at(25, 15), HALF_SIX)


def test_a_backup_tried_just_now_is_not_tried_again_for_half_an_hour():
    tried = at(24, 12)
    assert not backup_due(None, at(24, 12, 29), HALF_SIX, last_attempt=tried)
    assert backup_due(None, at(24, 12) + RETRY_AFTER, HALF_SIX, last_attempt=tried)


class BackupRecorder:
    """Stands in for run_backup: remembers what it was asked for, and says it worked."""

    def __init__(self, problems=()):
        self.calls = []
        self.problems = list(problems)

    def __call__(self, settings, *, local=True, copy=True, **kwargs):
        from runlog.backup import BackupReport

        self.calls.append((local, copy))
        return BackupReport(problems=list(self.problems))


def backups_scheduler(settings, recorder, **env):
    base = {"RUNLOG_DATA_DIR": str(settings.data_dir), **env}
    return Scheduler(load_settings(base), backup_up=recorder)


def make_backup_file(folder, moment):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"runlog-{moment:%Y%m%d-%H%M%S}.db").write_text("x", encoding="utf-8")


def test_the_first_look_makes_a_backup_when_there_is_none(conn, settings, utc):
    recorder = BackupRecorder()
    report = backups_scheduler(settings, recorder).backup_tick(at(24, 12))
    assert report is not None and recorder.calls == [(True, False)]  # no second folder: local only


def test_it_does_nothing_with_the_daily_backup_off_or_without_a_database(
    conn, settings, tmp_path, utc
):
    recorder = BackupRecorder()
    assert backups_scheduler(settings, recorder, RUNLOG_BACKUP_TIME="off").backup_tick() is None
    nothing = load_settings({"RUNLOG_DATA_DIR": str(tmp_path / "nothing-here")})
    assert Scheduler(nothing, backup_up=recorder).backup_tick() is None
    assert recorder.calls == []


def test_a_backup_made_today_after_the_slot_means_nothing_is_due(conn, settings, utc):
    make_backup_file(settings.backup_dir, datetime(2026, 11, 24, 6, 31))
    recorder = BackupRecorder()
    assert backups_scheduler(settings, recorder).backup_tick(at(24, 12)) is None
    assert recorder.calls == []


def test_yesterdays_backup_is_not_enough_once_todays_time_has_passed(conn, settings, utc):
    make_backup_file(settings.backup_dir, datetime(2026, 11, 23, 6, 31))
    recorder = BackupRecorder()
    assert backups_scheduler(settings, recorder).backup_tick(at(24, 6, 45)) is not None
    assert recorder.calls == [(True, False)]


def test_it_waits_while_a_sync_or_backfill_is_running(conn, settings, utc):
    runner.begin_run(conn)
    recorder = BackupRecorder()
    assert backups_scheduler(settings, recorder).backup_tick(at(24, 12)) is None
    assert recorder.calls == []


def test_a_second_folder_with_no_backup_in_it_gets_one_without_a_new_local_one(
    conn, settings, tmp_path, utc
):
    """Setting the second folder up for the first time: copy there, leave data/backups/ alone."""
    make_backup_file(settings.backup_dir, datetime(2026, 11, 24, 6, 31))
    recorder = BackupRecorder()
    scheduler = backups_scheduler(
        settings, recorder, RUNLOG_BACKUP_COPY_DIR=str(tmp_path / "second")
    )
    scheduler.backup_tick(at(24, 12))
    assert recorder.calls == [(False, True)]


def test_each_folder_is_judged_by_its_own_newest_backup(conn, settings, tmp_path, utc):
    second = tmp_path / "second"
    make_backup_file(second, datetime(2026, 11, 24, 6, 31))  # the copy is current, the local isn't
    recorder = BackupRecorder()
    backups_scheduler(settings, recorder, RUNLOG_BACKUP_COPY_DIR=str(second)).backup_tick(
        at(24, 12)
    )
    assert recorder.calls == [(True, False)]


def test_after_a_try_the_next_looks_find_nothing_to_do_for_half_an_hour(conn, settings, utc):
    recorder = BackupRecorder(problems=["the disk is full"])
    scheduler = backups_scheduler(settings, recorder)
    assert scheduler.backup_tick(at(24, 12)) is not None
    assert scheduler.backup_tick(at(24, 12, 1)) is None  # not every minute
    assert scheduler.backup_tick(at(24, 12, 29)) is None
    assert scheduler.backup_tick(at(24, 12) + RETRY_AFTER) is not None  # then it tries again
    assert len(recorder.calls) == 2


def test_problems_are_logged_as_errors(conn, settings, caplog, utc):
    recorder = BackupRecorder(problems=["the disk is full"])
    with caplog.at_level("ERROR"):
        backups_scheduler(settings, recorder).backup_tick(at(24, 12))
    assert "Backup problem: the disk is full" in caplog.text


def test_a_second_folder_that_is_not_there_never_piles_up_local_backups(
    conn, settings, tmp_path, utc
):
    """The real run_backup, a share that is not connected, and a look every half hour all day.

    Every try fails at the second folder. The backup in data/backups/ must be made once, not once
    a try: that would push 14 days of backups out in 7 hours.
    """
    in_the_way = tmp_path / "not-connected"
    in_the_way.write_text("a file where the folder should be", encoding="utf-8")
    now = datetime.now()
    at_time = (now - timedelta(hours=3)).time().replace(second=0, microsecond=0)
    scheduler = Scheduler(
        load_settings(
            {
                "RUNLOG_DATA_DIR": str(settings.data_dir),
                "RUNLOG_BACKUP_COPY_DIR": str(in_the_way),
                "RUNLOG_BACKUP_TIME": at_time.strftime("%H:%M"),
            }
        )
    )
    reports = [scheduler.backup_tick(now + timedelta(minutes=31 * tries)) for tries in range(6)]
    assert all(report is not None and not report.ok for report in reports)  # it kept trying
    assert len(list(settings.backup_dir.glob("runlog-*.db"))) == 1  # but made one local backup


def test_the_loop_makes_backups_too_and_survives_a_look_that_fails(conn, settings, monkeypatch):
    calls = []

    def boom(self, now=None):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("something odd")

    monkeypatch.setattr(Scheduler, "backup_tick", boom)
    scheduler = Scheduler(settings, check_every=0.01, start_delay=0)
    scheduler.start()
    deadline = clock.monotonic() + 5
    while len(calls) < 4 and clock.monotonic() < deadline:
        clock.sleep(0.01)
    scheduler.stop()
    assert len(calls) >= 4


def test_the_loop_runs_the_backup_check_beside_the_sync_check(conn, keyed):
    done = threading.Event()
    seen = {"sync": 0, "backup": 0}

    def sync(settings):
        seen["sync"] += 1
        return runner.SyncOutcome("ok", "x")

    recorder = BackupRecorder()

    def backup_it(settings, **kwargs):
        seen["backup"] += 1
        done.set()
        return recorder(settings, **kwargs)

    scheduler = Scheduler(keyed, sync=sync, backup_up=backup_it, check_every=0.01, start_delay=0)
    scheduler.start()
    assert done.wait(5)
    scheduler.stop()
    assert seen["sync"] >= 1 and seen["backup"] >= 1


def test_the_real_thing_backs_up_when_due_and_then_leaves_it_alone(conn, settings, utc):
    from runlog.backup import list_backups

    scheduler = Scheduler(settings)
    assert scheduler.backup_tick().ok
    assert len(list_backups(settings.backup_dir)) == 1
    assert scheduler.backup_tick() is None  # the one just made is after the latest slot
    assert len(list_backups(settings.backup_dir)) == 1
