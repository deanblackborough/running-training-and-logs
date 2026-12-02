"""Opening the SQLite database."""

import sqlite3
from pathlib import Path

# A folder the app makes to hold health data is private to its owner. A folder that already exists
# is never changed: that is the owner's to decide, and on a NAS it may carry ACLs that chmod resets.
PRIVATE_FOLDER = 0o700

# SQLite integers are 64-bit. Handing it a bigger number (a typo in an address, or someone trying)
# raises OverflowError, which would be a 500 error page. Such a number can't be an id, so a lookup
# that asks `is_row_id` first answers "no such thing", like any other id that doesn't exist.
SQLITE_MAX_INT = 2**63 - 1


def is_row_id(value: int) -> bool:
    """Could this number be the id of a row? False for zero, negatives and anything over 64 bits."""
    return 0 < value <= SQLITE_MAX_INT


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
