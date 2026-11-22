"""Apply the numbered .sql files in runlog/db/migrations, in order.

How it works:
  * Each file is named like 0001_initial_schema.sql. The name without ".sql" is its version.
  * A table called schema_migrations remembers which versions have been applied.
  * Each new file runs inside one transaction, so a migration either fully applies or not at all.
  * To change the schema later, add a new numbered file. Never edit one that has been applied.
"""

import re
import sqlite3
from importlib import resources
from importlib.resources.abc import Traversable

FILENAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


class MigrationError(RuntimeError):
    """A migration file is badly named, or a migration failed."""


def load_migrations(source: Traversable | None = None) -> list[tuple[str, str]]:
    """Return (version, sql) pairs sorted by version.

    `source` is a folder to read from. Leave it out to use the real migrations folder; the
    tests pass a temporary folder instead.
    """
    if source is None:
        source = resources.files("runlog.db") / "migrations"

    found: dict[str, tuple[str, str]] = {}  # number -> (version, sql)
    for entry in source.iterdir():
        if not entry.name.endswith(".sql"):
            continue  # ignore anything else in the folder, such as __pycache__
        match = FILENAME.match(entry.name)
        if match is None:
            raise MigrationError(
                f"{entry.name}: migration files must be named like 0001_some_name.sql"
            )
        number = match.group(1)
        if number in found:
            raise MigrationError(f"two migrations share the number {number}")
        version = entry.name.removesuffix(".sql")
        found[number] = (version, entry.read_text(encoding="utf-8"))
    return [found[number] for number in sorted(found)]


def pending_versions(conn: sqlite3.Connection, source: Traversable | None = None) -> list[str]:
    """The migrations that have not been applied yet. Changes nothing."""
    try:
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    except sqlite3.OperationalError:  # no schema_migrations table yet: nothing has been applied
        applied = set()
    return [version for version, _ in load_migrations(source) if version not in applied]


def migrate(conn: sqlite3.Connection, source: Traversable | None = None) -> list[str]:
    """Apply every migration that has not been applied yet. Returns the versions it applied."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY,"
        " applied_at TEXT NOT NULL)"
    )
    conn.commit()

    migrations = load_migrations(source)
    known = {version for version, _ in migrations}
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}

    unknown = applied - known
    if unknown:
        raise MigrationError(
            f"the database has migrations this code doesn't have: {', '.join(sorted(unknown))}. "
            "It is probably newer than the code."
        )

    newly_applied = []
    for version, sql in migrations:
        if version in applied:
            continue
        # The version only contains letters, digits and underscores (see FILENAME), so it is
        # safe to put in the script. executescript() can't take parameters.
        record = (
            "INSERT INTO schema_migrations (version, applied_at) "
            f"VALUES ('{version}', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));"
        )
        try:
            conn.executescript(f"BEGIN;\n{sql}\n{record}\nCOMMIT;")
        except sqlite3.Error as error:
            if conn.in_transaction:
                conn.rollback()
            raise MigrationError(f"migration {version} failed: {error}") from error
        newly_applied.append(version)
    return newly_applied
