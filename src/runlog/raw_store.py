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
from datetime import date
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

    # ------------------------------------------------------------ wellness

    def wellness_path(self, day: date) -> Path:
        return self.root / "wellness" / f"{day.isoformat()}.json"

    def save_wellness_day(self, day: date, data: dict[str, Any]) -> None:
        self._write_json(self.wellness_path(day), data)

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
