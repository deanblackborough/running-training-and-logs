"""The raw store: what Garmin sent us, saved as files under data/raw/ (plan decision D4).

    data/raw/activities/<id>/summary.json    the activity as it appears in Garmin's list
    data/raw/activities/<id>/detail.json     the activity's detail JSON
    data/raw/activities/<id>/original.zip    the original file (holds the FIT file), byte for byte
    data/raw/wellness/<date>.json            one day of wellness data, grouped by kind

The database is built from these files, so it can always be rebuilt. These files contain personal
details (name, coordinates, device serials). They live in data/, which git ignores. Never copy
them into tests or docs.
"""

import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any


class RawStore:
    def __init__(self, root: Path):
        self.root = root

    # ------------------------------------------------------------ activities

    def activity_dir(self, activity_id: int) -> Path:
        # int() makes sure the id is really a number, so it can't be used to escape the folder.
        number = int(activity_id)
        if number <= 0:
            raise ValueError(f"not a Garmin activity id: {activity_id!r}")
        return self.root / "activities" / str(number)

    def save_activity_summary(self, activity_id: int, summary: dict[str, Any]) -> None:
        self._write_json(self.activity_dir(activity_id) / "summary.json", summary)

    def save_activity_detail(self, activity_id: int, detail: dict[str, Any]) -> None:
        self._write_json(self.activity_dir(activity_id) / "detail.json", detail)

    def save_activity_file(self, activity_id: int, zip_bytes: bytes) -> None:
        self._write_bytes(self.activity_dir(activity_id) / "original.zip", zip_bytes)

    def has_activity_summary(self, activity_id: int) -> bool:
        return (self.activity_dir(activity_id) / "summary.json").exists()

    def has_activity_detail(self, activity_id: int) -> bool:
        return (self.activity_dir(activity_id) / "detail.json").exists()

    def has_activity_file(self, activity_id: int) -> bool:
        return (self.activity_dir(activity_id) / "original.zip").exists()

    def activity_ids(self) -> list[int]:
        """The ids of every activity with a saved summary, in ascending order."""
        folder = self.root / "activities"
        if not folder.is_dir():
            return []
        return sorted(
            int(entry.name)
            for entry in folder.iterdir()
            if entry.name.isdecimal() and (entry / "summary.json").exists()
        )

    def read_activity_summary(self, activity_id: int) -> dict[str, Any]:
        return self._read_json(self.activity_dir(activity_id) / "summary.json")

    def read_activity_detail(self, activity_id: int) -> dict[str, Any] | None:
        path = self.activity_dir(activity_id) / "detail.json"
        return self._read_json(path) if path.exists() else None

    def read_activity_file(self, activity_id: int) -> bytes | None:
        path = self.activity_dir(activity_id) / "original.zip"
        return path.read_bytes() if path.exists() else None

    def activity_saved_at(self, activity_id: int) -> datetime:
        """When Garmin last confirmed the activity: the summary file is rewritten on every fetch."""
        return self._modified(self.activity_dir(activity_id) / "summary.json")

    # ------------------------------------------------------------ wellness

    def wellness_path(self, day: date) -> Path:
        return self.root / "wellness" / f"{day.isoformat()}.json"

    def save_wellness_day(self, day: date, data: dict[str, Any]) -> None:
        self._write_json(self.wellness_path(day), data)

    def wellness_days(self) -> list[date]:
        """Every day with a saved wellness file, in ascending order."""
        folder = self.root / "wellness"
        if not folder.is_dir():
            return []
        return sorted(date.fromisoformat(entry.stem) for entry in folder.glob("????-??-??.json"))

    def read_wellness_day(self, day: date) -> dict[str, Any]:
        return self._read_json(self.wellness_path(day))

    def wellness_saved_at(self, day: date) -> datetime:
        return self._modified(self.wellness_path(day))

    # ------------------------------------------------------------ profile

    def profile_path(self, name: str) -> Path:
        if not name.isidentifier():
            raise ValueError(f"not a profile file name: {name!r}")
        return self.root / "profile" / f"{name}.json"

    def save_profile_data(self, name: str, data: dict[str, Any]) -> None:
        self._write_json(self.profile_path(name), data)

    def read_profile_data(self, name: str) -> dict[str, Any] | None:
        path = self.profile_path(name)
        return self._read_json(path) if path.exists() else None

    # ------------------------------------------------------------ reading

    def _read_json(self, path: Path) -> dict[str, Any]:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path.name} does not hold a JSON object")
        return data

    def _modified(self, path: Path) -> datetime:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).replace(microsecond=0)

    # ------------------------------------------------------------ writing

    def _write_json(self, path: Path, data: Any) -> None:
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        self._write_bytes(path, text.encode("utf-8"))

    def _write_bytes(self, path: Path, data: bytes) -> None:
        """Write to a temporary file, then rename it into place.

        The rename is atomic, so a crash or power cut leaves either the old file or the new one,
        never half of a file.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
