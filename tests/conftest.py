"""Shared test setup. Everything uses a temporary folder, never the real data/ folder."""

from contextlib import closing

import pytest

from runlog.config import Settings, load_settings
from runlog.db import connect, migrate


@pytest.fixture
def settings(tmp_path) -> Settings:
    """Settings that point at a temporary data folder."""
    return load_settings({"RUNLOG_DATA_DIR": str(tmp_path / "data")})


@pytest.fixture
def conn(settings):
    """A connection to a fully migrated database in the temporary folder."""
    with closing(connect(settings.db_path)) as connection:
        migrate(connection)
        yield connection


def add_activity(conn, activity_id=1, is_run=1) -> int:
    """Insert a minimal activity (made-up values) and return its id."""
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
        " VALUES (?, '2026-01-01T07:00:00Z', '2026-01-01', 'running', ?)",
        (activity_id, is_run),
    )
    conn.commit()
    return activity_id


def type_id(conn, key) -> int:
    return conn.execute("SELECT id FROM enrichment_types WHERE key = ?", (key,)).fetchone()["id"]
