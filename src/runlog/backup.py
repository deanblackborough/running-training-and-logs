"""Backing up the database, and getting it back (the `runlog backup` and `restore` commands).

Your enrichment is the one thing that can't be fetched from Garmin again (plan decision D1), so
this exists from the first day you add notes. It uses SQLite's online backup, which makes a
consistent copy even while the web app is running. Copying the .db file with `cp` could catch it
half-written.

A backup is the database, written as runlog-YYYYMMDD-HHMMSS.db, in the data folder's backups/ and,
when a second folder is set (RUNLOG_BACKUP_COPY_DIR, ideally on another disk), there too. That
folder also gets a copy of data/raw/ (what Garmin sent, which the database can be rebuilt from).
The app makes one by itself every day (plan M9); `runlog backup` makes one when you ask.

Everything in a backup is personal: the database holds your health data and notes, and the raw
files hold Garmin's own details (your name, coordinates, device serials). Put the second folder
somewhere only you can read.
"""

import json
import logging
import os
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from runlog.config import Settings
from runlog.db.connection import PRIVATE_FOLDER

log = logging.getLogger(__name__)

BACKUP_PATTERN = "runlog-????????-??????.db"
BACKUP_STAMP = "runlog-%Y%m%d-%H%M%S"

# A copied file whose time differs by less than this from the original counts as the same file:
# some disks and network shares keep times to the nearest two seconds.
SAME_TIME_WITHIN_S = 2.0
# After this many files that could not be copied (a disk that isn't connected fails every one),
# the raw copy stops and says so, instead of trying thousands more.
MOST_RAW_FAILURES = 20

# The tables whose row counts are compared between the database and its backup.
COUNTED_TABLES = (
    "activities",
    "laps",
    "workouts",
    "workout_steps",
    "wellness_daily",
    "enrichment_types",
    "enrichments",
    "profile",
    "shoes",
    "activity_shoes",
    "plan_sessions",
    "plan_weeks",
    "plan_links",
)
# Tables added by a later migration. A backup made before it doesn't have them, and must still be
# readable and restorable (`runlog init-db` then adds them), so they are counted only when present.
ADDED_LATER = (
    "workouts",
    "workout_steps",
    "shoes",
    "activity_shoes",
    "plan_sessions",
    "plan_weeks",
    "plan_links",
)


class BackupError(RuntimeError):
    """The backup couldn't be made, or the copy didn't check out."""


def backup_database(
    db_path: Path, destination: Path, *, keep: int = 14, now: datetime | None = None
) -> Path:
    """Copy the database into `destination` as runlog-YYYYMMDD-HHMMSS.db and return its path.

    The copy is checked: it must pass SQLite's integrity check and hold exactly the same number of
    rows in every table. Afterwards only the newest `keep` backups in the folder are kept.
    """
    if not db_path.exists():
        raise BackupError(f"There is no database at {db_path}. Run `runlog init-db` first.")
    if keep < 1:
        raise BackupError("Keep at least one backup.")

    destination.mkdir(parents=True, exist_ok=True, mode=PRIVATE_FOLDER)
    moment = now or datetime.now(UTC)
    target = destination / f"runlog-{moment:%Y%m%d-%H%M%S}.db"
    if target.exists():
        raise BackupError(f"{target.name} already exists. Wait a second and try again.")

    source_uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(source_uri, uri=True)) as source:
            before = _row_counts(source)
            with closing(sqlite3.connect(target)) as copy:
                source.backup(copy)
            after = _row_counts(source)
        _check_copy(target, before, after)
    except (sqlite3.Error, BackupError):
        target.unlink(missing_ok=True)  # never leave a bad backup lying around looking real
        raise

    _prune(destination, keep)
    log.info("Backed up the database to %s", target)
    return target


def _row_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """How many rows each counted table has. A table a later migration adds is left out when the
    database predates it; any other missing table is an error, as it would not be our database."""
    present = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    counts = {}
    for table in COUNTED_TABLES:
        if table not in present and table in ADDED_LATER:
            continue
        counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return counts


def _check_copy(target: Path, before: dict[str, int], after: dict[str, int]) -> None:
    if before != after:
        raise BackupError("The database changed while it was being copied. Run the backup again.")
    with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as copy:
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise BackupError(f"The backup failed SQLite's integrity check: {result}")
        if _row_counts(copy) != before:
            raise BackupError("The backup does not hold the same rows as the database.")


def _prune(destination: Path, keep: int) -> None:
    """Delete the oldest backups beyond `keep`. Only files named like our backups are touched."""
    for old in list_backups(destination)[keep:]:
        old.unlink()
        log.info("Removed the old backup %s", old.name)


# ---------------------------------------------------------------- finding backups


def list_backups(folder: Path) -> list[Path]:
    """The backups in a folder, newest first. Empty when the folder isn't there or can't be read."""
    try:
        return sorted(folder.glob(BACKUP_PATTERN), reverse=True)
    except OSError:
        return []


def backup_moment(path: Path) -> datetime | None:
    """When a backup was made (UTC), from its name, or None for a file not named like ours."""
    try:
        return datetime.strptime(path.stem, BACKUP_STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def latest_backup_time(folder: Path) -> datetime | None:
    """When the newest backup in a folder was made, or None when there is none."""
    for path in list_backups(folder):
        moment = backup_moment(path)
        if moment is not None:
            return moment
    return None


# ---------------------------------------------------------------- what the backup service says

STATUS_FILE = "status.json"


@dataclass(frozen=True)
class VerifyResult:
    """The backup service's last check that it can restore its newest backup."""

    finished: datetime | None = None
    ok: bool | None = None
    backup: str = ""
    problem: str = ""


@dataclass(frozen=True)
class ServiceStatus:
    """What the backup service wrote in status.json after its last run.

    The service is a separate program (docs/backup-service-plan.md), and this is the whole of what
    the app knows of it besides the file names. Every field is optional: one that is missing, or
    is the wrong kind of thing, is left at its blank value here, so a newer service that adds
    fields, or an older one that lacks some, never takes a page down. `readable` is False when
    the file is there but cannot be made sense of at all.
    """

    readable: bool = True
    why_unreadable: str = ""
    finished: datetime | None = None
    ok: bool | None = None  # None: the file does not say
    backup: str = ""
    rows: dict[str, int] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    verify: VerifyResult | None = None


def read_status(folder: Path) -> ServiceStatus | None:
    """The backup service's status.json in `folder`, or None when there is not one (it has not run
    yet, or the folder is not there). Never raises."""
    path = folder / STATUS_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError) as error:
        return ServiceStatus(readable=False, why_unreadable=str(error))
    try:
        data = json.loads(text)
    except ValueError as error:
        return ServiceStatus(readable=False, why_unreadable=f"it is not valid JSON ({error})")
    if not isinstance(data, dict):
        return ServiceStatus(readable=False, why_unreadable="it is not a JSON object")

    verify = data.get("verify")
    rows = data.get("rows")
    return ServiceStatus(
        finished=_when(data.get("finished")),
        ok=data["ok"] if isinstance(data.get("ok"), bool) else None,
        backup=_text(data.get("backup")),
        rows={k: v for k, v in rows.items() if isinstance(v, int)}
        if isinstance(rows, dict)
        else {},
        warnings=_texts(data.get("warnings")),
        problems=_texts(data.get("problems")),
        verify=(
            VerifyResult(
                finished=_when(verify.get("finished")),
                ok=verify["ok"] if isinstance(verify.get("ok"), bool) else None,
                backup=_text(verify.get("backup")),
                problem=_text(verify.get("problem")),
            )
            if isinstance(verify, dict)
            else None
        ),
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _texts(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def _when(value: object) -> datetime | None:
    """A time the service wrote (2026-12-15T06:30:07Z), as UTC, or None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


# ---------------------------------------------------------------- the raw files


@dataclass
class RawCopy:
    """What copying data/raw/ did: files copied, files already there, and any that failed."""

    copied: int = 0
    unchanged: int = 0
    bytes_copied: int = 0
    failed: list[str] = field(default_factory=list)  # the first few, with the reason
    failures: int = 0  # how many in all
    stopped_early: bool = False


def copy_raw(source: Path, destination: Path) -> RawCopy:
    """Copy new and changed files from `source` (data/raw/) into `destination`, keeping the rest.

    Only what is missing or different is copied (same size and time means the same file), so
    after the first time this takes seconds. Nothing in `destination` is ever deleted, so a file
    that is later lost from data/raw/ is still in the copy. Each file is written under a
    temporary name and renamed when it is whole, so an interrupted copy leaves no half file.
    """
    result = RawCopy()
    if not source.is_dir():
        return result
    for folder, _, names in os.walk(source):  # os.walk does not follow links to other folders
        folder_path = Path(folder)
        target_folder = destination / folder_path.relative_to(source)
        for name in names:
            original = folder_path / name
            if original.is_symlink():
                continue
            try:
                info = original.stat()
                target = target_folder / name
                if _same_file(target, info):
                    result.unchanged += 1
                    continue
                target_folder.mkdir(parents=True, exist_ok=True)
                part = target_folder / f".{name}.part"
                try:
                    shutil.copy2(original, part)
                    os.replace(part, target)
                finally:
                    part.unlink(missing_ok=True)
                result.copied += 1
                result.bytes_copied += info.st_size
            except FileNotFoundError:
                if not original.exists():
                    continue  # the file went while we were looking: nothing to copy
                _note_failure(result, original.relative_to(source), "the copy folder is not there")
            except OSError as error:
                _note_failure(result, original.relative_to(source), error.strerror or str(error))
            if result.failures >= MOST_RAW_FAILURES:
                result.stopped_early = True
                return result
    return result


def _same_file(target: Path, original: os.stat_result) -> bool:
    try:
        copy = target.stat()
    except OSError:
        return False
    return (
        copy.st_size == original.st_size
        and abs(copy.st_mtime - original.st_mtime) < SAME_TIME_WITHIN_S
    )


def _note_failure(result: RawCopy, path: Path, reason: str) -> None:
    result.failures += 1
    if len(result.failed) < 5:
        result.failed.append(f"{path}: {reason}")


# ---------------------------------------------------------------- one backup, everywhere


@dataclass
class BackupReport:
    """What a backup did, in every place it goes. It never raises: problems are listed."""

    database: Path | None = None  # the backup in the data folder
    copy: Path | None = None  # the backup in the second folder, when one is set
    raw: RawCopy | None = None  # the copy of data/raw/ in the second folder
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def run_backup(
    settings: Settings,
    *,
    keep: int | None = None,
    now: datetime | None = None,
    local: bool = True,
    copy: bool = True,
) -> BackupReport:
    """Back up the database into data/backups/, and when a second folder is set, into it too,
    along with a copy of data/raw/. What goes wrong is in the report, not raised, so the daily
    backup in the app can't be taken down by a disk that isn't connected.

    The daily backup asks for each place only when that place is due (`local` and `copy`), so a
    second folder that is not connected can't make a new backup in data/backups/ every half hour
    and push the older ones out.
    """
    keep = keep if keep is not None else settings.backup_keep
    extra = {} if now is None else {"now": now}
    report = BackupReport()
    if local:
        try:
            report.database = backup_database(
                settings.db_path, settings.backup_dir, keep=keep, **extra
            )
        except (BackupError, sqlite3.Error, OSError) as error:
            report.problems.append(str(error))
    second = settings.backup_copy_dir
    if second is None or not copy:
        return report

    if _inside(second.resolve(), settings.raw_dir.resolve()) or _inside(
        settings.raw_dir.resolve(), second.resolve()
    ):
        report.problems.append(
            "The copy folder (RUNLOG_BACKUP_COPY_DIR) must be somewhere else: it is inside "
            "data/raw/ or holds it."
        )
        return report
    try:
        report.copy = backup_database(settings.db_path, second, keep=keep, **extra)
    except (BackupError, sqlite3.Error, OSError) as error:
        report.problems.append(f"The copy in {second}: {error}")
    try:
        report.raw = copy_raw(settings.raw_dir, second / "raw")
    except OSError as error:
        report.problems.append(f"The copy of the raw files in {second}: {error}")
        return report
    if report.raw.failures:
        shown = "; ".join(report.raw.failed)
        more = " It stopped there." if report.raw.stopped_early else ""
        report.problems.append(
            f"{report.raw.failures} raw files could not be copied to {second / 'raw'} "
            f"({shown}).{more}"
        )
    return report


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


# ---------------------------------------------------------------- getting it back


@dataclass
class Restored:
    database: Path
    counts: dict[str, int]
    raw: RawCopy | None


def find_backup(place: Path) -> tuple[Path, Path | None]:
    """The backup file to restore, and the raw folder that goes with it (or None).

    `place` is either a backup file, or a folder of backups (the newest one is used, and its raw/
    subfolder when there is one, which is what the second folder looks like).
    """
    if place.is_dir():
        newest = next(iter(list_backups(place)), None)
        if newest is None:
            raise BackupError(f"There is no backup (runlog-YYYYMMDD-HHMMSS.db) in {place}.")
        raw = place / "raw"
        return newest, raw if raw.is_dir() else None
    if not place.is_file():
        raise BackupError(f"There is no backup at {place}.")
    return place, None


def restore_database(backup: Path, data_dir: Path, *, raw_from: Path | None = None) -> Restored:
    """Put a backup in place as data/runlog.db, and fill in data/raw/ from a copy.

    It only ever restores into a data folder that has no database yet, so it can never replace
    a working one with an older copy: move the old database aside first if you really mean to.
    The backup is checked before anything is written, and the restored database after.
    """
    target = data_dir / "runlog.db"
    if target.exists():
        raise BackupError(
            f"There is already a database at {target}. Restore only fills an empty data folder: "
            "stop the app and move that file aside first if you want to replace it."
        )
    try:
        source = sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise BackupError(f"{backup.name} could not be opened ({error}).") from None
    with closing(source):
        try:
            integrity = source.execute("PRAGMA integrity_check").fetchone()[0]
            counts = _row_counts(source)
        except sqlite3.Error as error:
            raise BackupError(
                f"{backup.name} is not a database runlog can read ({error})."
            ) from None
        if integrity != "ok":
            raise BackupError(f"{backup.name} failed SQLite's integrity check, so it was not used.")
        try:
            data_dir.mkdir(parents=True, exist_ok=True, mode=PRIVATE_FOLDER)
            with closing(sqlite3.connect(target)) as copy:
                source.backup(copy)
        except (sqlite3.Error, OSError) as error:
            target.unlink(missing_ok=True)  # never leave half a database lying around
            raise BackupError(f"Could not write {target}: {error}") from None
    with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as copy:
        if _row_counts(copy) != counts:
            target.unlink(missing_ok=True)
            raise BackupError("The restored database does not hold the same rows as the backup.")
    raw = copy_raw(raw_from, data_dir / "raw") if raw_from is not None else None
    return Restored(target, counts, raw)
