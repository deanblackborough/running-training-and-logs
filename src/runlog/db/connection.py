"""Opening the SQLite database."""

import sqlite3
from pathlib import Path


def connect(db_path: Path) -> sqlite3.Connection:
    """Open (and create, if needed) the database file.

    Rows come back as sqlite3.Row, so you can write row["distance_m"] instead of row[3].
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # SQLite ignores foreign keys unless you ask for them on every connection.
    conn.execute("PRAGMA foreign_keys = ON")
    # We deliberately keep SQLite's default journal mode. WAL mode can misbehave when the
    # database sits on a Docker bind mount (see "SQLite caveat" in docs/PLAN.md).
    return conn
