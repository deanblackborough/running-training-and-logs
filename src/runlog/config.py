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
from urllib.parse import urlsplit

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1")
DEFAULT_SYNC_TIME = time(6, 0)  # the daily sync, in local time (the TZ the container runs in)
DEFAULT_BACKUP_TIME = time(6, 30)  # the daily backup: after the sync, so it holds the new runs
DEFAULT_BACKUP_KEEP = 14  # how many backups are kept in each folder
MAX_BACKUP_KEEP = 365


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
    # A second place for the backups and a copy of data/raw/, ideally on another disk. In Docker
    # it must be a folder you have mounted into the container (see compose.yaml), or it only
    # exists inside the container.
    backup_copy_dir: Path | None = None
    # The folder the backup service writes its backups and status.json to, mounted read-only into
    # the app (RUNLOG_BACKUPS_DIR=/backups in compose.yaml). When it is set the app only reads it,
    # for the warnings and the Settings page. Unset, the app still shows its own backups, until
    # they are removed (docs/backup-service-plan.md).
    backups_dir: Path | None = None
    # When the app syncs by itself each day, local time. None means it doesn't sync by itself at
    # all (RUNLOG_SYNC_TIME=off): then only the Sync now button and `runlog sync` do.
    sync_time: time | None = DEFAULT_SYNC_TIME
    # When the app backs up by itself each day, local time. None means it never does
    # (RUNLOG_BACKUP_TIME=off): then only `runlog backup` does.
    backup_time: time | None = DEFAULT_BACKUP_TIME
    # How many backups are kept in each folder, for the daily backup and `runlog backup`.
    backup_keep: int = DEFAULT_BACKUP_KEEP
    # Addresses a browser may say a form came from, besides the app's own (RUNLOG_TRUSTED_ORIGINS),
    # for when a proxy such as `tailscale serve` adds https in front. Each is scheme://host[:port],
    # in lower case. Their host names are also in allowed_hosts.
    trusted_origins: tuple[str, ...] = ()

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
    origins = _parse_origins(env.get("RUNLOG_TRUSTED_ORIGINS", ""))
    # Naming an address as trusted also says the app is served under that name, so one setting is
    # enough: the same host name is let through the Host check too.
    for origin in origins:
        name = urlsplit(origin).hostname
        if name and name not in hosts:
            hosts += (name,)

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
    backups_text = env.get("RUNLOG_BACKUPS_DIR", "").strip()

    sync_time = _parse_time(env.get("RUNLOG_SYNC_TIME", ""), "RUNLOG_SYNC_TIME", DEFAULT_SYNC_TIME)
    backup_time = _parse_time(
        env.get("RUNLOG_BACKUP_TIME", ""), "RUNLOG_BACKUP_TIME", DEFAULT_BACKUP_TIME
    )

    keep_text = env.get("RUNLOG_BACKUP_KEEP", "").strip()
    if keep_text and not (keep_text.isdecimal() and 1 <= int(keep_text) <= MAX_BACKUP_KEEP):
        raise SettingsError(
            f"RUNLOG_BACKUP_KEEP must be a whole number from 1 to {MAX_BACKUP_KEEP}, "
            f"got {keep_text!r}"
        )

    return Settings(
        data_dir=Path(env.get("RUNLOG_DATA_DIR", "").strip() or "data"),
        log_level=log_level,
        allowed_hosts=hosts,
        trusted_origins=origins,
        # A blank line in .env (KEY=) means "not set".
        garmin_api_key=env.get("GARMIN_PERSONAL_API_KEY", "").strip() or None,
        garmin_key_expires=expires,
        garmin_throttle_seconds=throttle,
        backup_copy_dir=Path(copy_text) if copy_text else None,
        backups_dir=Path(backups_text) if backups_text else None,
        sync_time=sync_time,
        backup_time=backup_time,
        backup_keep=int(keep_text) if keep_text else DEFAULT_BACKUP_KEEP,
    )


def _parse_time(text: str, name: str, default: time) -> time | None:
    """A time like 06:30, "off" for never, or blank for the default. `name` is for the message."""
    text = text.strip().lower()
    if not text:
        return default
    if text in ("off", "no", "none", "never"):
        return None
    found = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if found and int(found.group(1)) <= 23 and int(found.group(2)) <= 59:
        return time(int(found.group(1)), int(found.group(2)))
    raise SettingsError(f"{name} must look like 06:30, or be 'off', got {text!r}")


def _parse_origins(text: str) -> tuple[str, ...]:
    """Addresses like https://nas.example.ts.net, comma separated, as lower-case origins.

    Strict on purpose: this setting lets a page on that address change things, so a typo that
    would widen it (a wildcard, a path, a missing scheme) is an error, not a guess.
    """
    origins: list[str] = []
    for item in (part.strip() for part in text.split(",")):
        if not item:
            continue
        parts = urlsplit(item.rstrip("/"))
        try:
            port_ok = parts.port is None or parts.port > 0
        except ValueError:
            port_ok = False
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or "*" in parts.netloc
            or "@" in parts.netloc
            or parts.path
            or parts.query
            or parts.fragment
            or not port_ok
        ):
            raise SettingsError(
                "RUNLOG_TRUSTED_ORIGINS must list addresses like https://nas.example.ts.net "
                f"(a scheme, a host name and optionally a port, nothing else), got {item!r}"
            )
        origin = f"{parts.scheme}://{parts.netloc.lower()}"
        if origin not in origins:
            origins.append(origin)
    return tuple(origins)
