"""What the app reads about your backups: their file names, and the backup service's status.json.

The backups are made, checked and restored by a separate program, backup/ (docs/backups.md). The
app only looks, through a folder it has read-only (RUNLOG_BACKUPS_DIR), for the warning at the top
of every page (runlog.notices) and for the Settings page. Nothing here writes anything.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

BACKUP_PATTERN = "runlog-????????-??????.db"
BACKUP_STAMP = "runlog-%Y%m%d-%H%M%S"
STATUS_FILE = "status.json"


# ---------------------------------------------------------------- the backup files


def list_backups(folder: Path) -> list[Path]:
    """The backups in a folder, newest first. Empty when the folder isn't there or can't be read."""
    try:
        return sorted(folder.glob(BACKUP_PATTERN), reverse=True)
    except OSError:
        return []


def backup_moment(path: Path) -> datetime | None:
    """When a backup was made (UTC), from its name, or None for a file not named like ours."""
    try:
        return datetime.strptime(path.stem, BACKUP_STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def latest_backup_time(folder: Path) -> datetime | None:
    """When the newest backup in a folder was made, or None when there is none."""
    for path in list_backups(folder):
        moment = backup_moment(path)
        if moment is not None:
            return moment
    return None


# ---------------------------------------------------------------- what the backup service says


@dataclass(frozen=True)
class VerifyResult:
    """The backup service's last check that it can restore its newest backup."""

    finished: datetime | None = None
    ok: bool | None = None
    backup: str = ""
    problem: str = ""


@dataclass(frozen=True)
class ServiceStatus:
    """What the backup service wrote in status.json after its last run.

    The service is a separate program (docs/backup-service-plan.md), and this is the whole of what
    the app knows of it besides the file names. Every field is optional: one that is missing, or
    is the wrong kind of thing, is left at its blank value here, so a newer service that adds
    fields, or an older one that lacks some, never takes a page down. `readable` is False when
    the file is there but cannot be made sense of at all.
    """

    readable: bool = True
    why_unreadable: str = ""
    finished: datetime | None = None
    ok: bool | None = None  # None: the file does not say
    backup: str = ""
    rows: dict[str, int] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    verify: VerifyResult | None = None


def read_status(folder: Path) -> ServiceStatus | None:
    """The backup service's status.json in `folder`, or None when there is not one (it has not run
    yet, or the folder is not there). Never raises."""
    path = folder / STATUS_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError) as error:
        return ServiceStatus(readable=False, why_unreadable=str(error))
    try:
        data = json.loads(text)
    except ValueError as error:
        return ServiceStatus(readable=False, why_unreadable=f"it is not valid JSON ({error})")
    if not isinstance(data, dict):
        return ServiceStatus(readable=False, why_unreadable="it is not a JSON object")

    verify = data.get("verify")
    rows = data.get("rows")
    return ServiceStatus(
        finished=_when(data.get("finished")),
        ok=data["ok"] if isinstance(data.get("ok"), bool) else None,
        backup=_text(data.get("backup")),
        rows={k: v for k, v in rows.items() if isinstance(v, int)}
        if isinstance(rows, dict)
        else {},
        warnings=_texts(data.get("warnings")),
        problems=_texts(data.get("problems")),
        verify=(
            VerifyResult(
                finished=_when(verify.get("finished")),
                ok=verify["ok"] if isinstance(verify.get("ok"), bool) else None,
                backup=_text(verify.get("backup")),
                problem=_text(verify.get("problem")),
            )
            if isinstance(verify, dict)
            else None
        ),
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _texts(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def _when(value: object) -> datetime | None:
    """A time the service wrote (2026-12-15T06:30:07Z), as UTC, or None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
