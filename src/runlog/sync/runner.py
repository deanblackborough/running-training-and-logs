"""Sync: bring the recent days from Garmin into the database (plan M5d and M7, decision D23).

`runlog sync`, the Sync now button and the daily schedule all call `run_sync`, so there is one
piece of code for all three. A sync is a fetch followed by a parse:

  * fetch the activities from 14 days before the last good sync (and never less than the last 14
    days), downloading each one's detail again (a run's "how it felt" answers are only in the
    detail and can be given on the watch after the first fetch), and the wellness data of the last
    7 days or since the last good sync, whichever is longer, so a few days with the computer off
    are caught up on the next sync;
  * parse what was fetched into the database;
  * flag the activities in that window that Garmin no longer lists (`missing_from_garmin_at`), and
    clear the flag on any that are back.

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
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from runlog import shoes
from runlog.config import Settings
from runlog.db import connect, pending_versions
from runlog.raw_store import RawStore
from runlog.sync.fetch import fetch_recent
from runlog.sync.parse import ACTIVITY_COLUMNS, parse_all
from runlog.zones import BOUNDARY_COLUMNS

log = logging.getLogger(__name__)

SYNC_ACTIVITY_DAYS = 14  # the least a sync looks back
SYNC_OVERLAP_DAYS = 14  # and it starts this long before the last good sync: late watch syncs
SYNC_WELLNESS_DAYS = 7  # the least wellness data it fetches
MAX_SYNC_DAYS = 90  # a longer gap than this is what `runlog backfill` is for
MAX_WELLNESS_DAYS = 30  # Garmin takes at most 30 days of sleep summaries a time
CATCH_UP_NOTICE_DAYS = 3  # the message says it caught up when the last good sync was this long ago
MISSING_ALWAYS_BELIEVED = 2  # this few missing activities are always believed, however few we hold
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
    missing: int = 0  # activities Garmin stopped listing, flagged and kept (D16)
    restored: int = 0  # activities that were flagged and are listed again
    suppressed: int = 0  # looked missing, but too many at once to believe: not flagged
    days: int = SYNC_ACTIVITY_DAYS  # how many days of activities were asked for
    away_days: int = 0  # how long since the last good sync, when there was one
    capped: bool = False  # the gap was longer than MAX_SYNC_DAYS, so the window was cut short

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

    window = sync_window(last_good_sync_day(conn), today)
    window_start = today - timedelta(days=window.days - 1)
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
                days=window.days,
                wellness_days=window.wellness_days,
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
    # The first day of the window is left out: a day's activities at the very edge of what Garmin
    # was asked for are not worth a doubt.
    gone = update_missing(conn, window_start + timedelta(days=1), today, fetched.seen_ids)
    after = snapshot(conn, window_start)

    new_ids = after.keys() - before.keys()
    # The default shoe goes to the runs this sync brought in, and only to them: parse, fetch and
    # backfill never choose a shoe, and a shoe the runner already picked is never replaced.
    shoes.give_default_to_new_runs(
        conn, [activity_id for activity_id in new_ids if after[activity_id][0]]
    )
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
        missing=gone.flagged,
        restored=gone.restored,
        suppressed=gone.suppressed,
        days=window.days,
        away_days=window.away_days,
        capped=window.capped,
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
    if outcome.missing:
        parts.append(f"{outcome.missing} no longer on Garmin (kept)")
    if outcome.restored:
        parts.append(f"{outcome.restored} back on Garmin")
    if outcome.suppressed:
        parts.append(
            f"Garmin lists {outcome.suppressed} fewer activities than you have, "
            "which is too many to believe, so none was flagged"
        )
    if outcome.away_days >= CATCH_UP_NOTICE_DAYS:
        parts.append(f"caught up after {outcome.away_days} days away")
    if not problems:
        parts.append("wellness up to date")
        text = ", ".join(parts)
    else:
        count = len(problems)
        text = (
            f"{', '.join(parts)}. But {count} thing{'s' if count != 1 else ''} could not be "
            f"downloaded or read, so try again ({problems[0]})."
        )
    if outcome.capped:
        text += "" if text.endswith(".") else "."
        text += (
            f" It has been longer than {MAX_SYNC_DAYS} days, so only the last {MAX_SYNC_DAYS} "
            "days were fetched: run `runlog backfill` for the rest."
        )
    return text


# ---------------------------------------------------------------- how far back a sync looks


@dataclass(frozen=True)
class SyncWindow:
    days: int  # days of activities to ask for, today included
    wellness_days: int  # days of wellness data to ask for, today included
    away_days: int  # days since the last good sync (0 when there has been none)
    capped: bool  # the gap was longer than MAX_SYNC_DAYS


def sync_window(last_good: date | None, today: date) -> SyncWindow:
    """How far back to ask Garmin, from the day of the last good sync (local date) or None.

    Activities start 14 days before the last good sync, so a run synced late from the watch, a
    renamed run or a run answered later is picked up again. It is never less than the last 14
    days. Wellness starts the day before the last good sync, never less than the last 7 days. When
    the computer was off for a while the window is simply longer, so the next sync catches up. A
    gap beyond MAX_SYNC_DAYS is cut short (the backfill command is for that).
    """
    if last_good is None:
        return SyncWindow(SYNC_ACTIVITY_DAYS, SYNC_WELLNESS_DAYS, 0, False)
    start = min(
        today - timedelta(days=SYNC_ACTIVITY_DAYS - 1),
        last_good - timedelta(days=SYNC_OVERLAP_DAYS),
    )
    wellness_start = min(
        today - timedelta(days=SYNC_WELLNESS_DAYS - 1), last_good - timedelta(days=1)
    )
    days = (today - start).days + 1
    return SyncWindow(
        days=min(days, MAX_SYNC_DAYS),
        wellness_days=min((today - wellness_start).days + 1, MAX_WELLNESS_DAYS),
        away_days=max((today - last_good).days, 0),
        capped=days > MAX_SYNC_DAYS,
    )


def last_good_sync_at(conn: sqlite3.Connection) -> datetime | None:
    """When the last sync or backfill that went fine started (UTC), or None if there never was one.

    A backfill counts: it brings in everything, so what came before it is not missing.
    """
    marks = ", ".join("?" for _ in LOCK_KINDS)
    row = conn.execute(
        f"SELECT started_at FROM sync_runs WHERE kind IN ({marks}) AND status = 'ok'"
        " ORDER BY started_at DESC LIMIT 1",
        LOCK_KINDS,
    ).fetchone()
    return from_stamp(row["started_at"]) if row else None


def last_good_sync_day(conn: sqlite3.Connection) -> date | None:
    """The local date of the last good sync, which is what the window is counted from."""
    moment = last_good_sync_at(conn)
    return moment.astimezone().date() if moment else None


# ---------------------------------------------------------------- activities Garmin stopped listing


@dataclass
class MissingResult:
    flagged: int = 0
    restored: int = 0
    suppressed: int = 0


def update_missing(
    conn: sqlite3.Connection,
    first_day: date,
    today: date,
    seen_ids: Iterable[int],
    now: datetime | None = None,
) -> MissingResult:
    """Flag the activities Garmin didn't list this time, and un-flag any that are back (D16).

    Only activities we hold from `first_day` to `today` are looked at, because that is the part
    of the history Garmin was just asked about. Nothing is deleted and nothing else changes: the
    activity stays, with its notes, and says when it was noticed. An activity that is listed
    again gets its flag cleared.

    A list that comes back empty or short because Garmin had a hiccup must not flag a whole
    fortnight of runs, so when more than half of the activities we hold in the window (and more
    than two) look missing at once, none is flagged and the count is reported instead.
    """
    seen = set(seen_ids)
    stamp = _stamp(now or _now())
    result = MissingResult()
    inside = conn.execute(
        "SELECT garmin_activity_id AS id, missing_from_garmin_at AS missing FROM activities"
        " WHERE local_date BETWEEN ? AND ?",
        (first_day.isoformat(), today.isoformat()),
    ).fetchall()
    absent = [row["id"] for row in inside if row["id"] not in seen and row["missing"] is None]
    believable = len(absent) <= max(MISSING_ALWAYS_BELIEVED, len(inside) // 2)
    with conn:
        listed = sorted(seen)
        for start in range(0, len(listed), 500):  # SQLite allows a limited number of ? marks
            chunk = listed[start : start + 500]
            marks = ", ".join("?" for _ in chunk)
            result.restored += conn.execute(
                "UPDATE activities SET missing_from_garmin_at = NULL"
                f" WHERE missing_from_garmin_at IS NOT NULL AND garmin_activity_id IN ({marks})",
                chunk,
            ).rowcount
        if believable:
            for activity_id in absent:
                conn.execute(
                    "UPDATE activities SET missing_from_garmin_at = ? WHERE garmin_activity_id = ?",
                    (stamp, activity_id),
                )
            result.flagged = len(absent)
        else:
            result.suppressed = len(absent)
            log.warning(
                "Garmin did not list %d of the %d activities we hold in the window: not flagged",
                len(absent),
                len(inside),
            )
    return result


# ---------------------------------------------------------------- the sync_runs table


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def from_stamp(text: str) -> datetime:
    """The UTC moment a stamp like 2026-11-22T14:05:00Z stands for."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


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
