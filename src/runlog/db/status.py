"""A quick read-only summary of the database, for the placeholder web page."""

import sqlite3
from contextlib import closing
from pathlib import Path

from runlog.db.migrate import pending_versions


def read_status(db_path: Path) -> dict[str, int | str] | None:
    """Return a few counts, or None if the database doesn't exist or isn't set up yet.

    The database is opened read-only, so looking at the status can never create the file.
    """
    if not db_path.exists():
        return None
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            activities, runs = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(is_run), 0) FROM activities"
            ).fetchone()
            pending = len(pending_versions(conn))
            types = conn.execute(
                "SELECT COUNT(*) FROM enrichment_types WHERE active = 1"
            ).fetchone()[0]
    except sqlite3.Error:
        return None  # a file exists, but the tables aren't there: run `runlog init-db`
    return {
        "schema_version": version or "none",
        "activities": activities,
        "runs": runs,
        "enrichment_types": types,
        "pending_migrations": pending,
    }
