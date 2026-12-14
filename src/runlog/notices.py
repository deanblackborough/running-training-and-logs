"""The notices at the top of every page: the Garmin key running out, syncing going wrong (M7), and
backups stopping (M9).

Four things are worth interrupting a page for:

  * **key**: the Garmin key expires in 14 days or less, or already has. The expiry date is set in
    `.env` as GARMIN_KEY_EXPIRES, because Garmin's Personal API gives no way to ask for it. With no
    date set there is nothing to warn about, and Settings says so.
  * **failed**: the last sync failed. It says why, and when the last good one was.
  * **stale**: no sync has gone fine for over 36 hours, though the last one didn't fail (for
    example the computer was off, or the app wasn't running). A daily sync plus a day and a half
    of slack means this only appears when something has really stopped.

  * **backup**: the newest backup is over two days old although one is meant to be made every
    day, or the second folder (a disk or share) is no longer getting them. A backup that quietly
    stopped would only be found out on the day it was needed. With RUNLOG_BACKUPS_DIR set, the
    backups are the backup service's, and this reads what it says about them instead: that its last
    run failed, or the data shrank, or it could not restore its newest backup.

Nothing here changes anything. It reads `sync_runs` and the settings, and never raises: a page
must still show when the notices can't be worked out.
"""

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from runlog import backup
from runlog.config import Settings
from runlog.db import connect, read_status
from runlog.formatting import format_date, format_when
from runlog.sync import runner

log = logging.getLogger(__name__)

KEY_WARNING_DAYS = 14
STALE_AFTER = timedelta(hours=36)
BACKUP_STALE_AFTER = timedelta(hours=48)  # a daily backup plus a day of slack
MOST_WARNINGS_SHOWN = 3  # of the backup service's, so a bad day cannot fill the top of every page

KEY, FAILED, STALE, BACKUP = "key", "failed", "stale", "backup"


@dataclass(frozen=True)
class Notice:
    kind: str  # "key", "failed", "stale" or "backup"
    level: str  # "error" or "warn"
    text: str


def collect(
    settings: Settings, *, today: date | None = None, now: datetime | None = None
) -> list[Notice]:
    """Every notice that applies right now, most urgent first. Never raises."""
    today = today or date.today()
    now = now or datetime.now(UTC)
    found: list[Notice] = []
    try:
        if settings.garmin_api_key:  # without a key the app isn't syncing, and Sync now says so
            found += _key_notices(settings, today)
            found += _sync_notices(settings, now)
        found += backup_notices(settings, now)
    except Exception:  # a notice is a courtesy: never let it take a page down
        log.exception("The notices could not be worked out")
    return sorted(found, key=lambda notice: notice.level != "error")


def key_notice(settings: Settings, today: date) -> Notice | None:
    """The warning about the key's expiry, or None when it is not close or no date is set."""
    expires = settings.garmin_key_expires
    if expires is None:
        return None
    days_left = (expires - today).days
    on = format_date(expires.isoformat())
    renew = (
        "Make a new key in your Garmin Connect settings, put it in .env as GARMIN_PERSONAL_API_KEY "
        "with its new expiry date in GARMIN_KEY_EXPIRES, and restart the app."
    )
    if days_left < 0:
        return Notice(
            KEY, "error", f"Your Garmin key expired on {on}, so syncing will fail. {renew}"
        )
    if days_left <= KEY_WARNING_DAYS:
        when = {0: "today", 1: "tomorrow"}.get(days_left, f"in {days_left} days")
        return Notice(KEY, "warn", f"Your Garmin key expires {when} ({on}). {renew}")
    return None


def _key_notices(settings: Settings, today: date) -> list[Notice]:
    notice = key_notice(settings, today)
    return [notice] if notice else []


def _sync_notices(settings: Settings, now: datetime) -> list[Notice]:
    status = read_status(settings.db_path)
    if status is None or status["pending_migrations"]:
        return []
    with closing(connect(settings.db_path)) as conn:
        return sync_notices(conn, settings, now)


def sync_notices(conn: sqlite3.Connection, settings: Settings, now: datetime) -> list[Notice]:
    """The failed-sync and out-of-date notices, from what `sync_runs` says."""
    last, last_ok = runner.latest_runs(conn)
    good_at = runner.last_good_sync_at(conn)
    if last is not None and last.status == "failed":
        text = f"The last sync failed ({format_when(last.started_at)}): {last.message}"
        if last_ok is not None:
            text += f" The last good sync was {format_when(last_ok.started_at)}."
        else:
            text += " There has not been a good sync yet."
        return [Notice(FAILED, "error", text)]
    if good_at is not None and now - good_at > STALE_AFTER:
        how = (
            "It syncs by itself every day at "
            f"{settings.sync_time:%H:%M} while the app is running, or press Sync now."
            if settings.sync_time
            else "Press Sync now to bring it up to date."
        )
        return [
            Notice(
                STALE,
                "warn",
                f"Your data may be out of date: the last good sync was {_ago(now - good_at)} "
                f"({format_when(_stamp(good_at))}). {how}",
            )
        ]
    return []


def _ago(gap: timedelta) -> str:
    hours = int(gap.total_seconds() // 3600)
    return f"{hours} hours ago" if hours < 48 else f"{hours // 24} days ago"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def backup_notices(settings: Settings, now: datetime) -> list[Notice]:
    """The warnings about backups. Nothing for an install with no backup yet or with them off."""
    if settings.backups_dir is not None:
        return service_notices(settings.backups_dir, now)
    if settings.backup_time is None:
        return []
    newest = backup.latest_backup_time(settings.backup_dir)
    if newest is None:
        return []  # nothing made yet: Settings says so, and the app makes the first one soon
    found = []
    if now - newest > BACKUP_STALE_AFTER:
        found.append(
            Notice(
                BACKUP,
                "warn",
                f"Your newest backup is {_ago(now - newest)} ({format_when(_stamp(newest))}). "
                f"The app makes one every day at {settings.backup_time:%H:%M} while it is "
                "running: check that it is, or run `runlog backup` to make one now.",
            )
        )
    if settings.backup_copy_dir is not None:
        copied = backup.latest_backup_time(settings.backup_copy_dir)
        if copied is None or now - copied > BACKUP_STALE_AFTER:
            state = (
                "there is none there yet"
                if copied is None
                else f"the newest is {_ago(now - copied)}"
            )
            found.append(
                Notice(
                    BACKUP,
                    "warn",
                    f"Your backups are not reaching the second folder: {state}. Is the disk or "
                    "share it is on connected?",
                )
            )
    return found


def service_notices(folder: Path, now: datetime) -> list[Notice]:
    """The warnings about the backup service's backups, from its folder: how old the newest is, and
    what its status.json says about the last run and the last check that it can restore.

    A folder with nothing in it says nothing: the service has not run yet, and Settings says so.
    The service's own words are used as they are written, because it knows what went wrong.
    """
    found: list[Notice] = []
    newest = backup.latest_backup_time(folder)
    if newest is not None and now - newest > BACKUP_STALE_AFTER:
        found.append(
            Notice(
                BACKUP,
                "warn",
                f"Your newest backup is {_ago(now - newest)} ({format_when(_stamp(newest))}). "
                "The backup service makes one every day: check that it is running "
                "(`docker compose ps`, then `docker compose logs backup`).",
            )
        )
    status = backup.read_status(folder)
    if status is None:
        return found
    if not status.readable:
        found.append(
            Notice(
                BACKUP,
                "warn",
                f"The backup service's {backup.STATUS_FILE} cannot be read "
                f"({status.why_unreadable}), so what it says about the last backup is not shown.",
            )
        )
        return found

    when = format_when(_stamp(status.finished)) if status.finished else "at an unknown time"
    if status.ok is False:
        why = " ".join(status.problems) or "it did not say why."
        found.append(Notice(BACKUP, "error", f"The last backup failed ({when}): {why}"))
    for warning in status.warnings[:MOST_WARNINGS_SHOWN]:
        found.append(Notice(BACKUP, "warn", f"The backup service says ({when}): {warning}"))
    if len(status.warnings) > MOST_WARNINGS_SHOWN:
        more = len(status.warnings) - MOST_WARNINGS_SHOWN
        found.append(
            Notice(
                BACKUP,
                "warn",
                f"The backup service had {more} more to say: `docker compose logs backup`.",
            )
        )
    check = status.verify
    if check is not None and check.ok is False:
        at = format_when(_stamp(check.finished)) if check.finished else "at an unknown time"
        found.append(
            Notice(
                BACKUP,
                "error",
                f"The backup service could not restore its newest backup ({at}): "
                f"{check.problem or 'it did not say why.'} A backup that cannot be restored is "
                "not one: `docker compose run --rm backup verify` tries again.",
            )
        )
    return found
