"""The daily sync (plan M7) and the daily backup (plan M9): the app does both by itself.

A small loop in a background thread of the app (no extra library). Once a minute it looks at the
clock and at the `sync_runs` table and decides whether a sync is due:

  * **on start**: when the app starts (the container was started, or the Mac woke Docker up) it
    syncs, unless a sync was attempted in the last half hour, so restarting the app a few times in
    a row doesn't hammer Garmin;
  * **daily**: at the chosen time (RUNLOG_SYNC_TIME, 06:00 unless changed). If the computer was
    asleep or off at that moment, the sync is due as soon as the app is running again, because the
    rule is "no sync has been attempted since the latest scheduled time", not "it is exactly
    06:00". The sync's own window (`runner.sync_window`) reaches back to the last good sync, so
    the days in between are caught up on;
  * **retry**: a failed sync is tried again after half an hour, up to four more times, then left
    until the next scheduled time. A refused key is not retried: it can only be fixed by hand.

It runs the very same `runner.run_sync` as the Sync now button, which takes the one-at-a-time
lock, so a click and the schedule can't collide. Times are local (the container's TZ).

The same loop makes the daily **backup** (RUNLOG_BACKUP_TIME, 06:30 unless changed, so it holds
what the 06:00 sync brought in). It follows the same rule as the sync: a backup is due when none
has been made since the latest scheduled time, so a backup missed while the computer was off is
made as soon as the app runs again. What it knows about earlier backups is the file names in the
backups folder (a name says when it was made), so there is no state to lose. It waits while a
sync or a backfill is running, and after a failed backup it waits half an hour before trying again.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

from runlog import backup
from runlog.config import Settings
from runlog.db import connect, pending_versions
from runlog.sync import runner

log = logging.getLogger(__name__)

CHECK_EVERY_SECONDS = 60
START_DELAY_SECONDS = 20  # let the server come up before the first look
START_SKIP_WITHIN = timedelta(minutes=30)  # no start sync when one was attempted this recently
RETRY_AFTER = timedelta(minutes=30)
MAX_RETRIES = 4  # more tries after the first failure, then it waits for the next scheduled time

START = "start"
SCHEDULED = "scheduled"
RETRY = "retry"

# Failures that trying again can't fix: they need a person.
NO_RETRY = (runner.KEY_REFUSED, runner.NO_KEY, runner.NEEDS_UPDATE, runner.NO_DATABASE)


@dataclass(frozen=True)
class Attempt:
    """One finished sync, with its times in local time (no time zone attached)."""

    started: datetime
    finished: datetime | None
    status: str  # "ok" or "failed"
    message: str


def recent_attempts(conn: sqlite3.Connection, limit: int = 12) -> list[Attempt]:
    """The latest finished syncs, newest first. A backfill is not a sync and is left out."""
    rows = conn.execute(
        "SELECT started_at, finished_at, status, COALESCE(message, '') AS message FROM sync_runs"
        " WHERE kind = ? AND status IN ('ok', 'failed') ORDER BY started_at DESC, id DESC LIMIT ?",
        (runner.KIND, limit),
    ).fetchall()
    return [
        Attempt(
            _local(row["started_at"]),
            _local(row["finished_at"]) if row["finished_at"] else None,
            row["status"],
            row["message"],
        )
        for row in rows
    ]


def _local(stamp: str) -> datetime:
    """A stamp like 2026-11-22T14:05:00Z as local time without a zone, to compare with the clock."""
    return runner.from_stamp(stamp).astimezone().replace(tzinfo=None)


def latest_slot(now: datetime, at: time) -> datetime:
    """The most recent scheduled moment that has already passed (today's, or yesterday's)."""
    today_slot = datetime.combine(now.date(), at)
    return today_slot if now >= today_slot else today_slot - timedelta(days=1)


def decide(
    attempts: list[Attempt],
    now: datetime,
    sync_time: time,
    *,
    starting: bool = False,
    running: bool = False,
) -> str | None:
    """Is a sync due, and why: START, SCHEDULED, RETRY, or None. A pure rule, easy to test."""
    if running:
        return None
    last = attempts[0] if attempts else None
    if starting and (last is None or now - last.started >= START_SKIP_WITHIN):
        return START
    if last is None or last.started < latest_slot(now, sync_time):
        return SCHEDULED
    if last.status == "failed" and last.message not in NO_RETRY:
        in_a_row = 0
        for attempt in attempts:
            if attempt.status != "failed":
                break
            in_a_row += 1
        finished = last.finished or last.started
        if in_a_row <= MAX_RETRIES and now - finished >= RETRY_AFTER:
            return RETRY
    return None


def backup_due(
    newest: datetime | None,
    now: datetime,
    at: time,
    *,
    last_attempt: datetime | None = None,
) -> bool:
    """Is a backup due? `newest` is when the newest backup was made, in local time.

    One is due when none has been made since the latest scheduled time, unless one was tried in
    the last half hour (a failed one would otherwise be tried again every minute).
    """
    if newest is not None and newest >= latest_slot(now, at):
        return False
    return last_attempt is None or now - last_attempt >= RETRY_AFTER


class Scheduler:
    """Syncs and backs up by itself when one is due. `start()` runs it until `stop()`."""

    def __init__(
        self,
        settings: Settings,
        *,
        now: Callable[[], datetime] = datetime.now,
        sync: Callable[..., runner.SyncOutcome] = runner.run_sync,
        backup_up: Callable[..., backup.BackupReport] = backup.run_backup,
        check_every: float = CHECK_EVERY_SECONDS,
        start_delay: float = START_DELAY_SECONDS,
    ) -> None:
        self.settings = settings
        self._now = now
        self._sync = sync
        self._backup = backup_up
        self._last_backup_attempt: datetime | None = None
        self._check_every = check_every
        self._start_delay = start_delay
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._first_look = True

    def start(self) -> None:
        if self._thread is not None:
            return
        if self.settings.garmin_api_key and self.settings.sync_time is not None:
            log.info(
                "Syncing by itself when the app starts and every day at %s",
                self.settings.sync_time.strftime("%H:%M"),
            )
        if self.settings.backup_time is not None:
            log.info(
                "Backing up by itself every day at %s", self.settings.backup_time.strftime("%H:%M")
            )
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def tick(self, now: datetime | None = None) -> runner.SyncOutcome | None:
        """One look at the clock: run a sync if one is due, and say what it did. Never raises."""
        sync_time = self.settings.sync_time
        if not self.settings.garmin_api_key or sync_time is None:
            return None
        starting, self._first_look = self._first_look, False
        now = now or self._now()
        try:
            if not self.settings.db_path.exists():
                return None
            with closing(connect(self.settings.db_path)) as conn:
                if pending_versions(conn):
                    return None
                running = runner.is_running(conn)
                attempts = recent_attempts(conn)
        except sqlite3.Error:
            log.exception("The scheduler could not read the database")
            return None
        reason = decide(attempts, now, sync_time, starting=starting, running=running)
        if reason is None:
            return None
        log.info("Running a %s sync", reason)
        return self._sync(self.settings)  # run_sync never raises: a failure is an outcome

    def backup_tick(self, now: datetime | None = None) -> backup.BackupReport | None:
        """One look at the clock for the backup: make one if it is due. Never raises."""
        at = self.settings.backup_time
        if at is None or not self.settings.db_path.exists():
            return None
        now = now or self._now()
        try:
            with closing(connect(self.settings.db_path)) as conn:
                if runner.is_running(conn):
                    return None  # a sync is writing: the backup waits for the next look
        except sqlite3.Error:
            log.exception("The scheduler could not read the database")
            return None
        local_due = self._backup_due_in(self.settings.backup_dir, now, at)
        second = self.settings.backup_copy_dir
        copy_due = second is not None and self._backup_due_in(second, now, at)
        if not local_due and not copy_due:
            return None
        self._last_backup_attempt = now
        log.info("Making the daily backup")
        # run_backup never raises: a problem is in the report
        report = self._backup(self.settings, local=local_due, copy=copy_due)
        for problem in report.problems:
            log.error("Backup problem: %s", problem)
        return report

    def _backup_due_in(self, folder: Path, now: datetime, at: time) -> bool:
        """Is a backup due in this folder: none since the latest slot, and none tried just now."""
        made = backup.latest_backup_time(folder)
        newest = made.astimezone().replace(tzinfo=None) if made else None
        return backup_due(newest, now, at, last_attempt=self._last_backup_attempt)

    def _loop(self) -> None:
        if self._stop.wait(self._start_delay):
            return
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # the loop must outlive anything one look does
                log.exception("The scheduler's look at the clock failed")
            try:
                self.backup_tick()
            except Exception:
                log.exception("The scheduler's look at the backups failed")
            if self._stop.wait(self._check_every):
                return
