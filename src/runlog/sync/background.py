"""Starting a sync from the Sync now button, without making the page wait for it (plan M5d).

A sync takes a minute or so: it asks Garmin a few dozen questions, one second apart. The button
starts it on a background thread and the page polls for the result. One at a time: a second click
while one is running is refused politely, and so is a click while a `runlog sync` started in a
terminal is running (`runner.is_running` reads the shared `sync_runs` table).
"""

import logging
import sqlite3
import threading

from runlog.config import Settings
from runlog.sync import runner

log = logging.getLogger(__name__)

STARTED = "started"
BUSY = "busy"
NO_KEY = "no_key"


class BackgroundSync:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # The tests turn this off, so that a sync has finished by the time start() returns.
        self.threaded = True
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        """Start a sync. Gives STARTED, BUSY (one is already running) or NO_KEY."""
        if not self.settings.garmin_api_key:
            return NO_KEY
        with self._lock:  # two quick clicks arrive on two threads: only one gets past here
            if self._thread is not None and self._thread.is_alive():
                return BUSY
            if not self.threaded:
                return BUSY if runner.run_sync(self.settings).status == "busy" else STARTED
            self._thread = threading.Thread(target=self._run, name="sync", daemon=True)
            self._thread.start()
            return STARTED

    def is_running(self, conn: sqlite3.Connection) -> bool:
        """Is a sync running, started here or by `runlog sync` in another process?"""
        with self._lock:
            started_here = self._thread is not None and self._thread.is_alive()
        return started_here or runner.is_running(conn)

    def wait(self, timeout: float = 30.0) -> None:
        """Wait for a sync started here to finish. For the tests."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        try:
            runner.run_sync(self.settings)
        except Exception:  # run_sync reports its own failures, so this is only a last resort
            log.exception("The background sync crashed")
