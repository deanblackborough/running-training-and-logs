"""Fakes and synthetic data for the Garmin tests. Every value in here is made up.

Never paste real Garmin responses into the tests: they hold names, coordinates and device serials.
"""

import io
import zipfile
from contextlib import contextmanager
from datetime import date
from typing import Any

from garmin_personal_api import HttpError

from runlog.garmin import GarminAuthError, GarminError, GarminHttpError, GarminNoFileError

# ---------------------------------------------------------------- synthetic Garmin data


def http_error(status: int) -> HttpError:
    return HttpError(
        status_code=status, method="GET", url="https://example.invalid/x", response_text=""
    )


def make_activity(activity_id: int, day: str = "2026-11-01", type_key: str = "running") -> dict:
    """One item as it appears in Garmin's activity list (only the fields we use)."""
    return {
        "activityId": activity_id,
        "activityName": "Synthetic run",
        "startTimeLocal": f"{day} 07:30:00",
        "activityType": {"typeKey": type_key},
        "distance": 8000.0,
        "duration": 2700.0,
    }


def make_detail(activity_id: int) -> dict:
    return {"activityId": activity_id, "summaryDTO": {"distance": 8000.0}, "splitSummaries": []}


def make_zip(content: bytes = b"not a real FIT file") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("activity.fit", content)
    return buffer.getvalue()


def make_full_summary(activity_id: int, type_key: str = "running", **overrides) -> dict:
    """A list entry with every field parse maps, made up. Pass overrides to change a field."""
    summary = {
        "activityId": activity_id,
        "activityName": "Synthetic run",
        "startTimeLocal": "2026-11-01 08:30:00",
        "startTimeGMT": "2026-11-01 07:30:00",
        "activityType": {"typeKey": type_key},
        "distance": 8123.4,
        "duration": 2700.5,
        "elapsedDuration": 2800.0,
        "movingDuration": 2690.0,
        "elevationGain": 55.0,
        "averageHR": 151.4,
        "maxHR": 172.0,
        "averageRunningCadenceInStepsPerMinute": 160.5,
        "aerobicTrainingEffect": 3.1,
        "anaerobicTrainingEffect": 0.4,
        "activityTrainingLoad": 120.0,
        "trainingEffectLabel": "AEROBIC_BASE",
    }
    summary.update(overrides)
    return summary


def make_full_wellness_day(day: str) -> dict:
    """One day of raw wellness data, grouped by kind as the raw store keeps it. All made up."""
    return {
        "sleep": {
            "calendarDate": day,
            "sleepTimeSeconds": 27000,
            "sleepScores": {"overall": {"value": 81, "qualifierKey": "GOOD"}},
        },
        "hrv": {"calendarDate": day, "lastNightAvg": 41, "weeklyAvg": 43, "status": "BALANCED"},
        "body_battery": {"date": day, "charged": 50, "drained": 45},
        "vo2max": {"generic": {"calendarDate": day, "vo2MaxValue": 51.0}, "cycling": None},
        "daily_summary": {
            "calendarDate": day,
            "heartRate": {"minValue": 44, "maxValue": 160, "restingValue": 49},
            "stress": {"avgLevel": 28},
            "bodyBattery": {"minValue": 12, "maxValue": 91},
            "movement": {"steps": {"value": 9876, "goal": 8000}},
        },
    }


def sleep_entry(day: str) -> dict:
    return {"calendarDate": day, "sleepTimeSeconds": 27000}


def hrv_entry(day: str) -> dict:
    return {"calendarDate": day, "lastNightAvg": 40}


def battery_entry(day: str) -> dict:
    return {"date": day, "charged": 50, "drained": 45}


def vo2_entry(day: str) -> dict:
    return {"generic": {"calendarDate": day, "vo2MaxValue": 50.0}, "cycling": None}


def summary_entry(day: str) -> dict:
    return {"calendarDate": day, "heartRate": {"restingValue": 50}}


# ---------------------------------------------------------------- fakes


class FakeClock:
    """A clock that only moves when something sleeps, so tests never really wait."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeWrapperClient:
    """Stands in for Garmin's GarminPersonalApiClient.

    Give it scripted replies, for example get_activity=[http_error(503), {"summaryDTO": {}}].
    Each call plays the next reply; the last reply repeats. A reply that is an exception is raised.
    """

    def __init__(self, **scripts: list[Any]) -> None:
        self._scripts = {name: list(replies) for name, replies in scripts.items()}
        self.calls: list[tuple[str, tuple, dict]] = []
        self.tokens: list[str] = []
        self.closed = False

    def __getattr__(self, name: str):
        if name.startswith("_") or name not in self._scripts:
            raise AttributeError(name)

        def reply(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            replies = self._scripts[name]
            item = replies.pop(0) if len(replies) > 1 else replies[0]
            if isinstance(item, BaseException):
                raise item
            return item

        return reply

    def __enter__(self):
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def update_bearer_token(self, token: str) -> None:
        self.tokens.append(token)

    def close(self) -> None:
        self.closed = True

    def calls_to(self, name: str) -> list[tuple[tuple, dict]]:
        return [(args, kwargs) for called, args, kwargs in self.calls if called == name]


class FakeSource:
    """A fake GarminSource for the fetch tests."""

    def __init__(self, activities=None, wellness=None) -> None:
        self.activities: list[dict] = activities or []
        self.wellness: dict[date, dict] = wellness or {}
        self.detail_fails: set[int] = set()
        self.no_file: set[int] = set()
        self.auth_fails = False
        self.wellness_error: GarminError | None = None
        self.zones: dict | None = None
        self.zones_error: GarminError | None = None
        self.list_error: GarminError | None = None  # raised when the activity list is asked for
        self.details: dict[int, dict] = {}  # what activity_detail gives, instead of the default
        self.files: dict[int, bytes] = {}  # what activity_file gives, instead of the default
        self.listed_window: tuple | None = None
        # When True the list only holds activities inside the window asked for, as Garmin's does.
        # Off by default, so older tests that pass a window don't need their dates to match.
        self.respect_window = False
        self.wellness_calls: list[tuple[date, date]] = []  # every wellness window asked for
        self.detail_calls: list[int] = []
        self.file_calls: list[int] = []

    def list_activities(self, *, start_date=None, end_date=None):
        self.listed_window = (start_date, end_date)
        if self.list_error:
            raise self.list_error
        for item in self.activities:
            day = (
                date.fromisoformat(item["startTimeLocal"][:10])
                if item.get("startTimeLocal")
                else None
            )
            if self.respect_window and day is not None:
                if (start_date and day < start_date) or (end_date and day > end_date):
                    continue
            yield item

    def activity_detail(self, activity_id: int) -> dict:
        self.detail_calls.append(activity_id)
        if self.auth_fails:
            raise GarminAuthError("refused")
        if activity_id in self.detail_fails:
            raise GarminHttpError("detail broke", 500)
        return self.details.get(activity_id) or make_detail(activity_id)

    def activity_file(self, activity_id: int) -> bytes:
        self.file_calls.append(activity_id)
        if activity_id in self.no_file:
            raise GarminNoFileError("no file")
        if activity_id in self.files:
            return self.files[activity_id]
        return make_zip(f"file for {activity_id}".encode())

    def heart_rate_zones(self) -> dict | None:
        if self.zones_error:
            raise self.zones_error
        return self.zones

    def wellness_days(self, start: date, end: date) -> dict[date, dict]:
        self.wellness_window = (start, end)
        self.wellness_calls.append((start, end))
        if self.wellness_error:
            raise self.wellness_error
        return self.wellness


@contextmanager
def fake_open_source(source: FakeSource):
    """Replaces runlog.garmin.open_source in the CLI tests."""
    yield source
