"""Settings, read from environment variables.

There are no config files and no extra libraries. Locally, load your .env file with
`uv run --env-file .env runlog ...`. In Docker, Compose loads it for you.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1")
DEFAULT_SYNC_TIME = time(6, 0)  # the daily sync, in local time (the TZ the container runs in)


class SettingsError(ValueError):
    """An environment variable has a value we can't use."""


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    log_level: str
    allowed_hosts: tuple[str, ...]
    # repr=False keeps the key out of logs and tracebacks. Never log it yourself either.
    garmin_api_key: str | None = field(default=None, repr=False)
    garmin_key_expires: date | None = None
    # Minimum pause between Garmin requests. Garmin doesn't publish rate limits; this is polite.
    garmin_throttle_seconds: float = 1.0
    # A second place to put backups, ideally on another disk. In Docker it must be a folder you
    # have mounted into the container (see compose.yaml), or it only exists inside the container.
    backup_copy_dir: Path | None = None
    # When the app syncs by itself each day, local time. None means it doesn't sync by itself at
    # all (RUNLOG_SYNC_TIME=off): then only the Sync now button and `runlog sync` do.
    sync_time: time | None = DEFAULT_SYNC_TIME

    @property
    def db_path(self) -> Path:
        return self.data_dir / "runlog.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def bearer_token_file(self) -> Path:
        """Where the wrapper caches its 24-hour token. It is a credential, so it stays in data/."""
        return self.data_dir / "bearer-token.json"


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from environment variables (tests pass `env` instead of os.environ)."""
    if env is None:
        env = os.environ

    log_level = env.get("RUNLOG_LOG_LEVEL", "").strip().upper() or "INFO"
    if log_level not in LOG_LEVELS:
        raise SettingsError(
            f"RUNLOG_LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, got {log_level!r}"
        )

    hosts_text = env.get("RUNLOG_ALLOWED_HOSTS", "")
    hosts = tuple(h.strip() for h in hosts_text.split(",") if h.strip()) or DEFAULT_ALLOWED_HOSTS

    expires_text = env.get("GARMIN_KEY_EXPIRES", "").strip()
    try:
        expires = date.fromisoformat(expires_text) if expires_text else None
    except ValueError:
        raise SettingsError(
            f"GARMIN_KEY_EXPIRES must look like 2027-11-21, got {expires_text!r}"
        ) from None

    throttle_text = env.get("RUNLOG_GARMIN_THROTTLE_SECONDS", "").strip()
    try:
        throttle = float(throttle_text) if throttle_text else 1.0
    except ValueError:
        throttle = -1.0  # reported just below, together with negative values
    if not 0 <= throttle <= 60:
        raise SettingsError(
            f"RUNLOG_GARMIN_THROTTLE_SECONDS must be a number from 0 to 60, got {throttle_text!r}"
        )

    copy_text = env.get("RUNLOG_BACKUP_COPY_DIR", "").strip()

    sync_time = _parse_sync_time(env.get("RUNLOG_SYNC_TIME", ""))

    return Settings(
        data_dir=Path(env.get("RUNLOG_DATA_DIR", "").strip() or "data"),
        log_level=log_level,
        allowed_hosts=hosts,
        # A blank line in .env (KEY=) means "not set".
        garmin_api_key=env.get("GARMIN_PERSONAL_API_KEY", "").strip() or None,
        garmin_key_expires=expires,
        garmin_throttle_seconds=throttle,
        backup_copy_dir=Path(copy_text) if copy_text else None,
        sync_time=sync_time,
    )


def _parse_sync_time(text: str) -> time | None:
    """RUNLOG_SYNC_TIME: a time like 06:30, "off" for no automatic sync, or blank for 06:00."""
    text = text.strip().lower()
    if not text:
        return DEFAULT_SYNC_TIME
    if text in ("off", "no", "none", "never"):
        return None
    found = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if found and int(found.group(1)) <= 23 and int(found.group(2)) <= 59:
        return time(int(found.group(1)), int(found.group(2)))
    raise SettingsError(f"RUNLOG_SYNC_TIME must look like 06:30, or be 'off', got {text!r}")
