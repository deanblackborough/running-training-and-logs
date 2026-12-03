"""Where the login's password hash and cookie-signing key are kept: the `auth` table.

The web app only ever reads it (through a read-only connection, so looking can never create the
file). `runlog set-password` is the one thing that writes it.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from runlog.web import auth


class NotReady(RuntimeError):
    """There is no database yet, or it has not been updated to one that has the `auth` table."""


@dataclass(frozen=True)
class Credentials:
    password_hash: str = field(repr=False)
    signing_key: bytes = field(repr=False)


def read_credentials(db_path: Path) -> Credentials | None:
    """The password hash and signing key, or None when no password has been set.

    Raises NotReady when the database is missing or has no `auth` table (an upgrade that has not
    run `runlog init-db` yet). Any other database trouble is raised as it is: the caller must treat
    that as "no", never as "no password needed".
    """
    if not db_path.exists():
        raise NotReady("the database does not exist yet")
    uri = db_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'auth'"
        ).fetchone()
        if has_table is None:
            raise NotReady("the database has no auth table yet")
        row = conn.execute("SELECT password_hash, signing_key FROM auth WHERE id = 1").fetchone()
    return None if row is None else Credentials(row[0], bytes(row[1]))


def set_password(conn: sqlite3.Connection, password: str) -> None:
    """Keep this password (as a hash) and start a new signing key, so every login ends.

    Raises ValueError, with the reason in words, if the password is not allowed.
    """
    if problem := auth.password_problem(password):
        raise ValueError(problem)
    conn.execute(
        "INSERT INTO auth (id, password_hash, signing_key, changed_at) VALUES (1, ?, ?, ?)"
        " ON CONFLICT (id) DO UPDATE SET password_hash = excluded.password_hash,"
        " signing_key = excluded.signing_key, changed_at = excluded.changed_at",
        (
            auth.hash_password(password),
            auth.new_signing_key(),
            datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    )
    conn.commit()
