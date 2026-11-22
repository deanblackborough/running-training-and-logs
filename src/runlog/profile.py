"""Small settings stored in the database's `profile` table (key, value, where it came from)."""

import sqlite3
from datetime import date

ENRICHMENT_START_DATE = "enrichment_start_date"


def get_value(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM profile WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_value(conn: sqlite3.Connection, key: str, value: str, source: str) -> None:
    conn.execute(
        "INSERT INTO profile (key, value, source) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value, source = excluded.source,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
        (key, value, source),
    )


def set_if_unset(conn: sqlite3.Connection, key: str, value: str, source: str) -> bool:
    """Save the value only if there is none yet. Returns True if it was saved."""
    cursor = conn.execute(
        "INSERT INTO profile (key, value, source) VALUES (?, ?, ?) ON CONFLICT (key) DO NOTHING",
        (key, value, source),
    )
    return cursor.rowcount == 1


def get_enrichment_start_date(conn: sqlite3.Connection) -> date | None:
    """The first day runs should be asked for notes. None until the form is first used.

    Runs before this date are history: they can still be enriched by hand but are never flagged.
    """
    text = get_value(conn, ENRICHMENT_START_DATE)
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None
