"""Opening the SQLite database."""

import sqlite3
from pathlib import Path

# A folder the app makes to hold health data is private to its owner. A folder that already exists
# is never changed: that is the owner's to decide, and on a NAS it may carry ACLs that chmod resets.
PRIVATE_FOLDER = 0o700


def connect(db_path: Path) -> sqlite3.Connection:
    """Open (and create, if needed) the database file.

    Rows come back as sqlite3.Row, so you can write row["distance_m"] instead of row[3].
    """
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=PRIVATE_FOLDER)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # SQLite ignores foreign keys unless you ask for them on every connection.
    conn.execute("PRAGMA foreign_keys = ON")
    # We deliberately keep SQLite's default journal mode. WAL mode can misbehave when the
    # database sits on a Docker bind mount (see "SQLite caveat" in docs/PLAN.md).
    return conn
