"""Backing up the database (the `runlog backup` command).

Your enrichment is the one thing that can't be fetched from Garmin again (plan decision D1), so
this exists from the first day you add notes. It uses SQLite's online backup, which makes a
consistent copy even while the web app is running. Copying the .db file with `cp` could catch it
half-written.
"""

import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

# The tables whose row counts are compared between the database and its backup.
COUNTED_TABLES = (
    "activities",
    "laps",
    "wellness_daily",
    "enrichment_types",
    "enrichments",
    "profile",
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

    destination.mkdir(parents=True, exist_ok=True)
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
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in COUNTED_TABLES
    }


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
    backups = sorted(destination.glob("runlog-????????-??????.db"), reverse=True)
    for old in backups[keep:]:
        old.unlink()
        log.info("Removed the old backup %s", old.name)
