"""Sync: bring the last two weeks from Garmin into the database (plan M5d, decision D23).

`runlog sync` and the Sync now button both call `run_sync`, so there is one piece of code for
both. A sync is a fetch followed by a parse:

  * fetch the last 14 days of activities, downloading each one's detail again (a run's "how it
    felt" answers are only in the detail and can be given on the watch after the first fetch),
    and the last 7 days of wellness data;
  * parse what was fetched into the database.

It never deletes anything (D16) and never touches enrichments (D5): parse only writes the
Garmin tables. If Garmin can't be reached or refuses the key, nothing is parsed, so the database
is not changed.

Only one sync runs at a time. The `sync_runs` table is the lock, so a `runlog sync` started in a
terminal and the button in the app can't run together: a row with status "running" means busy.
A history backfill (plan M6) takes the same lock, so a sync and a backfill can't run together
either. A running job touches its row's heartbeat every few seconds, and a row whose heartbeat is
ten minutes old is a job that died: it stops counting, however long the job was meant to take.
"""

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from runlog.config import Settings
from runlog.db import connect, pending_versions
from runlog.raw_store import RawStore
from runlog.sync.fetch import fetch_recent
from runlog.sync.parse import ACTIVITY_COLUMNS, parse_all
from runlog.zones import BOUNDARY_COLUMNS

log = logging.getLogger(__name__)

SYNC_ACTIVITY_DAYS = 14  # a fixed window for now. M7 makes it follow the last successful sync
SYNC_WELLNESS_DAYS = 7
STALE_AFTER = timedelta(minutes=10)  # a "running" row with no heartbeat for this long is dead

KIND = "sync"
BACKFILL_KIND = "backfill"
LOCK_KINDS = (KIND, BACKFILL_KIND)  # either of them running means "busy" to both

NO_KEY = "No Garmin key is set. Add GARMIN_PERSONAL_API_KEY to .env, then try again."
NO_DATABASE = "There is no database yet. Run: runlog init-db"
NEEDS_UPDATE = "The database needs updating first. Run: runlog init-db"
BUSY = "A sync is already running. It should finish in a minute or so."
BACKFILL_BUSY = (
    "A history backfill is running from the command line. Sync is off until it finishes."
)
KEY_REFUSED = "Garmin refused the key: it may have expired. Nothing was changed."


@dataclass
class SyncOutcome:
    """What a sync did. `status` is "ok", "failed" or "busy" (another sync was already running)."""

    status: str
    message: str  # plain words, for the page and the command
    error: str | None = None  # the technical reason, for the log and the sync_runs table
    seen: int = 0  # activities Garmin listed in the window
    new_runs: int = 0
    new_other: int = 0  # new activities that aren't runs: cross-training
    updated: int = 0  # activities we already had whose saved values changed
    wellness_days: int = 0

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def run_sync(settings: Settings, *, today: date | None = None) -> SyncOutcome:
    """Run one sync and say how it went. Never raises: a failure comes back as an outcome."""
    if not settings.garmin_api_key:
        return SyncOutcome("failed", NO_KEY)
    if not settings.db_path.exists():
        return SyncOutcome("failed", NO_DATABASE)

    with closing(connect(settings.db_path)) as conn:
        if pending_versions(conn):
            return SyncOutcome("failed", NEEDS_UPDATE)
        run_id = begin_run(conn)
        if run_id is None:
            return SyncOutcome("busy", busy_message(running_kind(conn)))
        try:
            outcome = _sync(conn, settings, today or date.today())
        except Exception as error:  # a sync must never leave its row saying "running"
            log.exception("The sync failed unexpectedly")
            outcome = SyncOutcome(
                "failed",
                "Something went wrong during the sync. Nothing more was changed.",
                error=f"{type(error).__name__}: {error}",
            )
        finish_run(conn, run_id, outcome)
        log.info("Sync %s: %s", outcome.status, outcome.message)
        return outcome


def _sync(conn: sqlite3.Connection, settings: Settings, today: date) -> SyncOutcome:
    # Imported here so the commands that don't sync don't need the Garmin libraries.
    from runlog.garmin import GarminAuthError, GarminError, open_source

    window_start = today - timedelta(days=SYNC_ACTIVITY_DAYS - 1)
    store = RawStore(settings.raw_dir)
    before = snapshot(conn, window_start)

    try:
        with open_source(
            settings.garmin_api_key,
            settings.bearer_token_file,
            throttle_s=settings.garmin_throttle_seconds,
        ) as source:
            fetched = fetch_recent(
                source,
                store,
                days=SYNC_ACTIVITY_DAYS,
                wellness_days=SYNC_WELLNESS_DAYS,
                refresh_details=True,
                today=today,
            )
    except GarminAuthError as error:
        return SyncOutcome("failed", KEY_REFUSED, error=str(error))
    except GarminError as error:
        return SyncOutcome(
            "failed",
            f"Could not get your data from Garmin ({error}). Nothing was changed.",
            error=str(error),
        )

    parsed = parse_all(
        conn,
        store,
        activity_ids=fetched.seen_ids,
        wellness_days=fetched.wellness_dates,
    )
    after = snapshot(conn, window_start)

    new_ids = after.keys() - before.keys()
    outcome = SyncOutcome(
        "ok",
        "",
        seen=fetched.activities_seen,
        new_runs=sum(1 for activity_id in new_ids if after[activity_id][0]),
        new_other=sum(1 for activity_id in new_ids if not after[activity_id][0]),
        updated=sum(
            1
            for activity_id in before.keys() & after.keys()
            if before[activity_id] != after[activity_id]
        ),
        wellness_days=fetched.wellness_days,
    )
    problems = [*fetched.failures, *parsed.failures]
    if problems:
        outcome.status = "failed"
        outcome.error = "; ".join(problems)
    outcome.message = describe(outcome, problems)
    return outcome


def describe(outcome: SyncOutcome, problems: list[str]) -> str:
    """The result in plain words: "2 new runs, 1 updated, wellness up to date"."""
    if outcome.new_runs:
        new = f"{outcome.new_runs} new run{'s' if outcome.new_runs != 1 else ''}"
        if outcome.new_other:
            others = f"{outcome.new_other} other activit{'ies' if outcome.new_other != 1 else 'y'}"
            new += f" and {others}"
    elif outcome.new_other:
        new = f"No new runs, {outcome.new_other} new other activit"
        new += "ies" if outcome.new_other != 1 else "y"
    else:
        new = "No new runs"
    parts = [new]
    if outcome.updated:
        parts.append(f"{outcome.updated} updated")
    if not problems:
        parts.append("wellness up to date")
        return ", ".join(parts)
    count = len(problems)
    return (
        f"{', '.join(parts)}. But {count} thing{'s' if count != 1 else ''} could not be "
        f"downloaded or read, so try again ({problems[0]})."
    )


# ---------------------------------------------------------------- the sync_runs table


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def busy_message(kind: str | None) -> str:
    """What to say when a sync can't start because a job of this kind is running."""
    return BACKFILL_BUSY if kind == BACKFILL_KIND else BUSY


def begin_run(
    conn: sqlite3.Connection, now: datetime | None = None, kind: str = KIND
) -> int | None:
    """Record that a job of this kind has started, or return None when one is already running.

    A sync and a backfill lock each other out. The check and the insert happen in one transaction
    that takes the database's write lock first, so two jobs starting at the same moment can't both
    get in. A row whose heartbeat is older than STALE_AFTER is a job that died: it is closed as
    failed and no longer counts.
    """
    now = now or _now()
    marks = ", ".join("?" for _ in LOCK_KINDS)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE sync_runs SET status = 'failed', finished_at = ?, error = 'interrupted',"
            " message = 'The earlier ' || kind || ' did not finish.'"
            f" WHERE kind IN ({marks}) AND status = 'running'"
            " AND COALESCE(heartbeat_at, started_at) < ?",
            (_stamp(now), *LOCK_KINDS, _stamp(now - STALE_AFTER)),
        )
        busy = conn.execute(
            f"SELECT 1 FROM sync_runs WHERE kind IN ({marks}) AND status = 'running' LIMIT 1",
            LOCK_KINDS,
        ).fetchone()
        if busy:
            conn.commit()  # keeps the clean-up above
            return None
        cursor = conn.execute(
            "INSERT INTO sync_runs (kind, started_at, heartbeat_at, status)"
            " VALUES (?, ?, ?, 'running')",
            (kind, _stamp(now), _stamp(now)),
        )
        conn.commit()
        return cursor.lastrowid
    except BaseException:
        conn.rollback()
        raise


def touch_run(conn: sqlite3.Connection, run_id: int, now: datetime | None = None) -> None:
    """Say a running job is still alive. A job that doesn't, for ten minutes, is called dead."""
    with conn:
        conn.execute(
            "UPDATE sync_runs SET heartbeat_at = ? WHERE id = ? AND status = 'running'",
            (_stamp(now or _now()), run_id),
        )


def finish_run(
    conn: sqlite3.Connection, run_id: int, outcome: SyncOutcome, now: datetime | None = None
) -> None:
    with conn:
        conn.execute(
            "UPDATE sync_runs SET finished_at = ?, status = ?, activities_seen = ?,"
            " activities_new = ?, activities_updated = ?, wellness_days = ?, error = ?,"
            " message = ? WHERE id = ?",
            (
                _stamp(now or _now()),
                outcome.status,
                outcome.seen,
                outcome.new_runs + outcome.new_other,
                outcome.updated,
                outcome.wellness_days,
                outcome.error,
                outcome.message,
                run_id,
            ),
        )


def running_kind(conn: sqlite3.Connection, now: datetime | None = None) -> str | None:
    """The kind of job running right now, in this process or any other: "sync", "backfill" or None.

    A row whose heartbeat is ten minutes old is a job that died, and doesn't count.
    """
    cutoff = _stamp((now or _now()) - STALE_AFTER)
    marks = ", ".join("?" for _ in LOCK_KINDS)
    row = conn.execute(
        f"SELECT kind FROM sync_runs WHERE kind IN ({marks}) AND status = 'running'"
        " AND COALESCE(heartbeat_at, started_at) >= ? ORDER BY id DESC LIMIT 1",
        (*LOCK_KINDS, cutoff),
    ).fetchone()
    return row["kind"] if row else None


def is_running(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    """Is a sync or a backfill running right now, in this process or any other?"""
    return running_kind(conn, now) is not None


@dataclass
class SyncRecord:
    """One finished (or running) sync, as the page shows it."""

    started_at: str  # UTC, like 2026-11-22T14:05:00Z
    status: str
    message: str


def latest_runs(conn: sqlite3.Connection) -> tuple[SyncRecord | None, SyncRecord | None]:
    """The most recent sync of any kind of ending, and the most recent one that went fine."""

    def newest(where: str) -> SyncRecord | None:
        row = conn.execute(
            "SELECT started_at, status, COALESCE(message, '') AS message FROM sync_runs"
            f" WHERE kind = ? AND {where} ORDER BY started_at DESC, id DESC LIMIT 1",
            (KIND,),
        ).fetchone()
        return SyncRecord(row["started_at"], row["status"], row["message"]) if row else None

    return newest("1 = 1"), newest("status = 'ok'")


# ---------------------------------------------------------------- what changed


def snapshot(conn: sqlite3.Connection, since: date) -> dict[int, tuple[bool, tuple]]:
    """Every activity from `since` on, with the values a sync can change, by Garmin id.

    Comparing a snapshot from before the sync with one from after tells it which activities are
    new and which were updated, for example because a run's feel and effort arrived late.
    """
    columns = ["garmin_activity_id", *ACTIVITY_COLUMNS, *BOUNDARY_COLUMNS]
    rows = conn.execute(
        f"SELECT {', '.join(columns)} FROM activities WHERE local_date >= ?", (since.isoformat(),)
    )
    # (is it a run, all the other values): two snapshots are equal only if nothing changed
    return {row["garmin_activity_id"]: (bool(row["is_run"]), tuple(row)[1:]) for row in rows}
