"""Shared test setup. Everything uses a temporary folder, never the real data/ folder."""

import logging
from contextlib import closing

import pytest

from runlog.config import Settings, load_settings
from runlog.db import connect, migrate


@pytest.fixture(autouse=True)
def isolate_from_real_data(monkeypatch, tmp_path_factory):
    """Every test gets its own empty data folder and no Garmin key, whatever the shell has set.

    Without this, a test that runs a command but forgets to set RUNLOG_DATA_DIR would read and
    write the real data/ folder, and `uv run --env-file .env pytest` would put the real API key
    in the tests' environment. A test that needs different settings just sets them itself.
    """
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(tmp_path_factory.mktemp("isolated-data")))
    for name in (
        "GARMIN_PERSONAL_API_KEY",
        "GARMIN_KEY_EXPIRES",
        "RUNLOG_BACKUP_COPY_DIR",
        "RUNLOG_BACKUPS_DIR",
        "RUNLOG_GARMIN_THROTTLE_SECONDS",
        "RUNLOG_ALLOWED_HOSTS",
        "RUNLOG_TRUSTED_ORIGINS",
        "RUNLOG_LOG_LEVEL",
    ):
        monkeypatch.delenv(name, raising=False)
    # `runlog` commands install a log handler on the terminal pytest is capturing. Put the logging
    # set-up back afterwards, or the next test logs into a closed stream.
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture(autouse=True)
def login_gate_off(monkeypatch):
    """Switch the login gate off, so the many tests that are about something else need no login.

    This is the only way to turn it off: there is no setting or environment variable for it.
    test_login.py turns it back on, and checks that nothing is open when it is.
    """
    monkeypatch.setattr("runlog.web.gate.ENFORCED", False)


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    """Settings that point at a temporary data folder.

    The environment is pointed there too, because commands such as `runlog backup` read their
    settings from the environment rather than from this object.
    """
    data_dir = tmp_path / "data"
    monkeypatch.setenv("RUNLOG_DATA_DIR", str(data_dir))
    return load_settings({"RUNLOG_DATA_DIR": str(data_dir)})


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


@pytest.fixture
def keyed(settings, monkeypatch) -> Settings:
    """Settings with a made-up Garmin key, pointing at the temporary data folder."""
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "made-up-key")
    return load_settings(
        {"RUNLOG_DATA_DIR": str(settings.data_dir), "GARMIN_PERSONAL_API_KEY": "made-up-key"}
    )


@pytest.fixture
def garmin(monkeypatch):
    """Make a sync talk to a fake Garmin. Give it a source with garmin(source)."""
    from fakes import fake_open_source

    def use(source):
        opened = []

        def open_fake(api_key, token_file, *, throttle_s=1.0, **kwargs):
            opened.append((api_key, token_file, throttle_s))
            return fake_open_source(source)

        monkeypatch.setattr("runlog.garmin.open_source", open_fake)
        return opened

    return use


@pytest.fixture
def utc():
    """Run the test with the computer's clock set to UTC, so local dates are the dates written."""
    import os
    import time

    old = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()
