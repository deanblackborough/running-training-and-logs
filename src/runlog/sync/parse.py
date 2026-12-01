"""Turn the raw files in data/raw/ into database rows (the `runlog parse` command).

This only ever writes the Garmin-sourced tables: activities, laps, workouts, workout_steps and
wellness_daily. It never touches enrichments (plan decision D5), so parsing again can't change a
note or a rating.

Parsing is safe to repeat. Activities and wellness days are upserted by their Garmin id or date,
and an activity's laps are replaced as a whole inside the same transaction. Fields Garmin didn't
send become NULL instead of an error. Each activity is saved on its own, so one broken file
doesn't stop the rest.
"""

import logging
import re
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from runlog import profile
from runlog.garmin.fit import FitError, FitSummary, Lap, Workout, fit_from_zip, read_fit
from runlog.raw_store import RawStore
from runlog.run_types import is_run_type
from runlog.zones import BOUNDARY_COLUMNS

log = logging.getLogger(__name__)

# Every column parse fills in (the id, source and timestamps are handled separately).
ACTIVITY_COLUMNS = (
    "start_time_utc",
    "local_date",
    "type",
    "is_run",
    "garmin_name",
    "distance_m",
    "duration_s",
    "elapsed_s",
    "avg_hr",
    "max_hr",
    "avg_cadence",
    "elev_gain_m",
    "aerobic_training_effect",
    "anaerobic_training_effect",
    "training_load",
    "training_effect_label",
    "watch_feel",
    "watch_rpe",
    "zone1_s",
    "zone2_s",
    "zone3_s",
    "zone4_s",
    "zone5_s",
    "run_s",
    "walk_s",
    "stand_s",
    "run_distance_m",
    "walk_distance_m",
    "workout_compliance",
)

# Garmin's run, walk and stand split of an activity, as it names the parts in the detail JSON.
SPLIT_PARTS = {"RWD_RUN": "run", "RWD_WALK": "walk", "RWD_STAND": "stand"}

WELLNESS_COLUMNS = (
    "resting_hr",
    "hrv_last_night",
    "hrv_weekly_avg",
    "hrv_status",
    "sleep_duration_s",
    "sleep_score",
    "body_battery_high",
    "body_battery_low",
    "stress_avg",
    "vo2max",
    "steps",
)


def _upsert_sql(table: str, key: str, columns: tuple[str, ...]) -> str:
    """SQL that inserts a row, or updates it if the key already exists.

    The names all come from the constants above, never from data. Columns that are not listed
    are left alone when a row is updated: first_seen_at and missing_from_garmin_at for activities,
    and `source`, which defaults to 'api' on insert.
    """
    names = [key, *columns, "last_synced_at"]
    placeholders = ", ".join(f":{name}" for name in names)
    updates = ", ".join(f"{name} = excluded.{name}" for name in [*columns, "last_synced_at"])
    return (
        f"INSERT INTO {table} ({', '.join(names)}) VALUES ({placeholders})"
        f" ON CONFLICT ({key}) DO UPDATE SET {updates}"
    )


_UPSERT_ACTIVITY = _upsert_sql("activities", "garmin_activity_id", ACTIVITY_COLUMNS)
_UPSERT_WELLNESS = _upsert_sql("wellness_daily", "date", WELLNESS_COLUMNS)

_TIMESTAMP = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")


class ParseError(ValueError):
    """A raw file is missing something the database can't do without."""


@dataclass
class ParseResult:
    activities: int = 0
    runs: int = 0
    runs_with_laps: int = 0  # runs whose laps were read from the FIT file
    runs_without_file: int = 0
    workouts: int = 0  # activities with a planned workout read from the FIT file
    wellness_days: int = 0
    profile_values: int = 0  # profile values written from Garmin's heart rate zones
    failures: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- activities


def activity_row(summary: dict[str, Any], detail: dict[str, Any] | None = None) -> dict[str, Any]:
    """Map one activity's raw JSON to database columns.

    The summary (Garmin's list entry) is used first. The detail JSON fills any gaps. Anything
    missing becomes None. Only an id, a start time and a type are required.
    """
    activity_id = summary.get("activityId")
    if not isinstance(activity_id, int) or isinstance(activity_id, bool):
        raise ParseError("the summary has no numeric activityId")
    detail = detail or {}
    inner = detail.get("summaryDTO") or {}

    def pick(summary_key: str, detail_key: str | None = None) -> Any:
        value = summary.get(summary_key)
        return value if value is not None else inner.get(detail_key or summary_key)

    start = _parse_timestamp(pick("startTimeGMT"))
    local = _parse_timestamp(pick("startTimeLocal"))
    if start is None or local is None:
        raise ParseError("the activity has no usable start time")
    type_key = (summary.get("activityType") or detail.get("activityTypeDTO") or {}).get("typeKey")
    if not isinstance(type_key, str) or not type_key:
        raise ParseError("the activity has no type")

    name = summary.get("activityName")
    return {
        "garmin_activity_id": activity_id,
        "start_time_utc": f"{start[0]}T{start[1]}Z",
        "local_date": local[0],
        "type": type_key,
        "is_run": int(is_run_type(type_key)),
        "garmin_name": name if isinstance(name, str) else None,
        "distance_m": _number(pick("distance")),
        "duration_s": _number(pick("duration")),
        "elapsed_s": _number(pick("elapsedDuration")),
        "avg_hr": _whole(pick("averageHR")),
        "max_hr": _whole(pick("maxHR")),
        # Steps per minute, both feet. Only runs have it under this name.
        "avg_cadence": _number(pick("averageRunningCadenceInStepsPerMinute", "averageRunCadence")),
        "elev_gain_m": _number(pick("elevationGain")),
        "aerobic_training_effect": _number(pick("aerobicTrainingEffect", "trainingEffect")),
        "anaerobic_training_effect": _number(pick("anaerobicTrainingEffect")),
        "training_load": _number(pick("activityTrainingLoad")),
        "training_effect_label": _training_label(pick("trainingEffectLabel")),
        # The watch's own self evaluation. Only the detail JSON has it, and only for runs
        # recorded after the setting was turned on and answered.
        "watch_feel": _whole(pick("directWorkoutFeel")),
        "watch_rpe": _whole(pick("directWorkoutRpe")),
        # Garmin's own score for how closely a planned workout was followed. Only the detail JSON
        # has it, and only for an activity that was done against a workout.
        "workout_compliance": _compliance(pick("directWorkoutComplianceScore")),
        **_zone_times(summary, inner),
        **_run_walk_split(detail),
    }


_LABEL_SHAPE = re.compile(r"[A-Z0-9_]{1,40}")


def _training_label(value: Any) -> str | None:
    """Garmin's label for an activity, like AEROBIC_BASE or TEMPO, or None.

    None when Garmin gave none or said UNKNOWN. Only upper case letters, digits and underscores
    are kept: this goes into the export pack, so nothing that looks like free text can get in.
    """
    if not isinstance(value, str):
        return None
    label = value.strip()
    if label == "UNKNOWN" or not _LABEL_SHAPE.fullmatch(label):
        return None
    return label


def _compliance(value: Any) -> int | None:
    """Garmin's compliance score: a whole number from 0 to 100, or None when it isn't one."""
    score = _whole(value)
    return score if score is not None and 0 <= score <= 100 else None


def _zone_times(summary: dict[str, Any], inner: dict[str, Any]) -> dict[str, float | None]:
    """Seconds in each of the five heart rate zones, from the list entry's hrTimeInZone_1 to _5.

    All five or none: a run with only some of them would make the zone totals misleading.
    """
    keys = [f"hrTimeInZone_{number}" for number in range(1, 6)]
    seconds = [_seconds(_first(summary.get(key), inner.get(key))) for key in keys]
    if any(value is None for value in seconds):
        seconds = [None] * 5
    return {f"zone{number}_s": value for number, value in enumerate(seconds, start=1)}


def _run_walk_split(detail: dict[str, Any]) -> dict[str, float | None]:
    """Time spent running, walking and standing, and the distance run and walked.

    These are Garmin's own RWD_RUN, RWD_WALK and RWD_STAND entries in the detail JSON. When Garmin
    gave any of them, a part it left out really was zero (a run with no walking has no walking
    entry). When it gave none, everything is NULL: not recorded, which is not the same as zero.
    """
    found: dict[str, dict[str, Any]] = {}
    splits = detail.get("splitSummaries")
    for split in splits if isinstance(splits, list) else []:
        part = SPLIT_PARTS.get(split.get("splitType")) if isinstance(split, dict) else None
        if part:
            found[part] = split

    def measured(part: str, key: str) -> float | None:
        return _seconds(found[part].get(key)) if part in found else 0.0

    if not found:
        return {
            "run_s": None,
            "walk_s": None,
            "stand_s": None,
            "run_distance_m": None,
            "walk_distance_m": None,
        }
    return {
        "run_s": measured("run", "duration"),
        "walk_s": measured("walk", "duration"),
        "stand_s": measured("stand", "duration"),
        "run_distance_m": measured("run", "distance"),
        "walk_distance_m": measured("walk", "distance"),
    }


def upsert_activity(conn: sqlite3.Connection, row: dict[str, Any], synced_at: datetime) -> None:
    """Insert the activity, or update it if we already have it. first_seen_at is never changed."""
    conn.execute(_UPSERT_ACTIVITY, {**row, "last_synced_at": _timestamp(synced_at)})


def set_zone_boundaries(
    conn: sqlite3.Connection, activity_id: int, boundaries: tuple[int, ...] | None
) -> None:
    """Save the heart rate zone boundaries that were in force on this run's day.

    They come from the run's FIT file, not from the JSON, so this is its own step beside the laps.
    Anything that isn't six plausible heart rates is saved as NULL (not recorded): a run is never
    given today's zones instead.
    """
    if boundaries is not None and not all(
        profile.MIN_BPM <= number <= profile.MAX_BPM for number in boundaries
    ):
        boundaries = None
    values = boundaries or (None,) * len(BOUNDARY_COLUMNS)
    assignments = ", ".join(f"{column} = ?" for column in BOUNDARY_COLUMNS)
    conn.execute(
        f"UPDATE activities SET {assignments} WHERE garmin_activity_id = ?",
        (*values, activity_id),
    )


# The FIT file's per-zone times and Garmin's list entry come from the same recording, so they
# agree to the second. Allow a little for rounding before trusting the file's figure for the time
# below zone 1.
ZONE_AGREEMENT_S = 2.0


def exact_below_zone1(row: dict[str, Any], time_in_zones: tuple[float, ...] | None) -> float | None:
    """The time below zone 1 from the FIT file, or None when it can't be trusted.

    The file's record lists the time below zone 1, then zones 1 to 5, then the time above zone 5.
    Garmin's list entry counts that last time as part of zone 5, so zone 5 there is the file's
    zone 5 plus its time above (found on four real runs). The five zones must agree with the zone
    times Garmin's list entry gave (`zone1_s` to `zone5_s`), otherwise the record is for something
    else and its first number is not used. A run with no zone times from Garmin has no use for
    the figure either, so it gets none.
    """
    if time_in_zones is None or len(time_in_zones) != 7:
        return None
    garmin = [row.get(f"zone{number}_s") for number in range(1, 6)]
    if any(value is None for value in garmin):
        return None
    file_zones = [*time_in_zones[1:5], time_in_zones[5] + time_in_zones[6]]
    if any(abs(a - b) > ZONE_AGREEMENT_S for a, b in zip(file_zones, garmin, strict=True)):
        return None
    return time_in_zones[0]


def set_below_zone1(conn: sqlite3.Connection, activity_id: int, seconds: float | None) -> None:
    """Save the exact time below zone 1, or NULL when there is no trustworthy figure."""
    conn.execute(
        "UPDATE activities SET below_zone1_s = ? WHERE garmin_activity_id = ?",
        (seconds, activity_id),
    )


def replace_laps(conn: sqlite3.Connection, activity_id: int, laps: list[Lap]) -> None:
    """Make an activity's saved laps match this list. Laps are derived data, so this is safe.

    Laps are updated in place by their number rather than deleted and re-inserted, so parsing
    the same file again leaves every row exactly as it was (including its internal id).
    Only laps beyond the end of the new list are deleted.
    """
    conn.execute(
        "DELETE FROM laps WHERE activity_id = ? AND lap_index >= ?", (activity_id, len(laps))
    )
    conn.executemany(
        "INSERT INTO laps (activity_id, lap_index, distance_m, duration_s, avg_hr, max_hr,"
        " avg_cadence, elev_gain_m, is_partial, planned_step, in_range_s, below_range_s,"
        " above_range_s) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (activity_id, lap_index) DO UPDATE SET"
        " distance_m = excluded.distance_m, duration_s = excluded.duration_s,"
        " avg_hr = excluded.avg_hr, max_hr = excluded.max_hr,"
        " avg_cadence = excluded.avg_cadence, elev_gain_m = excluded.elev_gain_m,"
        " is_partial = excluded.is_partial, planned_step = excluded.planned_step,"
        " in_range_s = excluded.in_range_s, below_range_s = excluded.below_range_s,"
        " above_range_s = excluded.above_range_s",
        [
            (
                activity_id,
                lap.lap_index,
                lap.distance_m,
                lap.duration_s,
                lap.avg_hr,
                lap.max_hr,
                lap.avg_cadence,
                lap.elev_gain_m,
                int(lap.is_partial),
                lap.planned_step,
                lap.in_range_s,
                lap.below_range_s,
                lap.above_range_s,
            )
            for lap in laps
        ],
    )


def set_workout(conn: sqlite3.Connection, activity_id: int, workout: Workout | None) -> None:
    """Make the activity's saved planned workout match this one (None: it has no plan).

    Like the laps, this is derived data, so it is safe to repeat: the steps are updated in place
    by their number, and a step the file no longer has is deleted.
    """
    if workout is None:
        conn.execute("DELETE FROM workouts WHERE activity_id = ?", (activity_id,))  # steps cascade
        return
    conn.execute(
        "INSERT INTO workouts (activity_id, name, sport) VALUES (?, ?, ?)"
        " ON CONFLICT (activity_id) DO UPDATE SET name = excluded.name, sport = excluded.sport",
        (activity_id, workout.name, workout.sport),
    )
    numbers = [step.step_index for step in workout.steps]
    conn.execute(
        f"DELETE FROM workout_steps WHERE activity_id = ? AND step_index NOT IN"
        f" ({', '.join('?' for _ in numbers)})",
        (activity_id, *numbers),
    )
    conn.executemany(
        "INSERT INTO workout_steps (activity_id, step_index, name, intensity, duration_type,"
        " duration_s, duration_m, repeat_from, repeat_times, target_type, target_zone,"
        " target_low, target_high) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (activity_id, step_index) DO UPDATE SET"
        " name = excluded.name, intensity = excluded.intensity,"
        " duration_type = excluded.duration_type, duration_s = excluded.duration_s,"
        " duration_m = excluded.duration_m, repeat_from = excluded.repeat_from,"
        " repeat_times = excluded.repeat_times, target_type = excluded.target_type,"
        " target_zone = excluded.target_zone, target_low = excluded.target_low,"
        " target_high = excluded.target_high",
        [
            (
                activity_id,
                step.step_index,
                step.name,
                step.intensity,
                step.duration_type,
                step.duration_s,
                step.duration_m,
                step.repeat_from,
                step.repeat_times,
                step.target_type,
                step.target_zone,
                step.target_low,
                step.target_high,
            )
            for step in workout.steps
        ],
    )


# ---------------------------------------------------------------- wellness


def wellness_row(day: date, data: dict[str, Any]) -> dict[str, Any]:
    """Map one day's raw wellness JSON (grouped by kind) to database columns.

    VO2 max is only reported on the days it changes, so most days have none. The value is stored
    as reported (NULL on the other days). Whoever reads it carries the last value forward.
    """
    return {
        "date": day.isoformat(),
        "resting_hr": _whole(_dig(data, "daily_summary", "heartRate", "restingValue")),
        "hrv_last_night": _whole(_dig(data, "hrv", "lastNightAvg")),
        "hrv_weekly_avg": _whole(_dig(data, "hrv", "weeklyAvg")),
        "hrv_status": _text(_dig(data, "hrv", "status")),
        "sleep_duration_s": _whole(_dig(data, "sleep", "sleepTimeSeconds")),
        "sleep_score": _whole(_dig(data, "sleep", "sleepScores", "overall", "value")),
        "body_battery_high": _whole(_dig(data, "daily_summary", "bodyBattery", "maxValue")),
        "body_battery_low": _whole(_dig(data, "daily_summary", "bodyBattery", "minValue")),
        "stress_avg": _whole(_dig(data, "daily_summary", "stress", "avgLevel")),
        "vo2max": _number(_dig(data, "vo2max", "generic", "vo2MaxValue")),
        "steps": _whole(_dig(data, "daily_summary", "movement", "steps", "value")),
    }


def upsert_wellness(conn: sqlite3.Connection, row: dict[str, Any], synced_at: datetime) -> None:
    conn.execute(_UPSERT_WELLNESS, {**row, "last_synced_at": _timestamp(synced_at)})


# ---------------------------------------------------------------- heart rate zones

# Our profile key -> the name Garmin uses in its heart rate zones reply.
ZONE_FIELDS = {
    "max_hr": "maxHeartRateUsed",
    "lthr": "lactateThresholdHeartRateUsed",
    "resting_hr": "restingHeartRateUsed",
    "hr_zone1_floor": "zone1Floor",
    "hr_zone2_floor": "zone2Floor",
    "hr_zone3_floor": "zone3Floor",
    "hr_zone4_floor": "zone4Floor",
    "hr_zone5_floor": "zone5Floor",
}


def profile_values(zones: dict[str, Any]) -> dict[str, str]:
    """Map Garmin's heart rate zones to profile values. Anything missing or absurd is left out."""
    values = {}
    for key, garmin_key in ZONE_FIELDS.items():
        number = _whole(zones.get(garmin_key))
        if number is not None and profile.MIN_BPM <= number <= profile.MAX_BPM:
            values[key] = str(number)
    method = _text(zones.get("trainingMethod"))
    if method:
        values[profile.HR_ZONE_METHOD] = method
    return values


def apply_heart_rate_zones(conn: sqlite3.Connection, store: RawStore) -> int:
    """Put Garmin's saved heart rate zones into the profile, except values you set yourself.

    Returns how many values were written (0 when nothing has changed).
    """
    zones = store.read_profile_data("heart_rate_zones")
    if zones is None:
        return 0
    written = 0
    with conn:
        for key, value in profile_values(zones).items():
            if profile.set_from_garmin(conn, key, value):
                written += 1
    return written


# ---------------------------------------------------------------- the whole raw store


def parse_all(
    conn: sqlite3.Connection,
    store: RawStore,
    *,
    activity_ids: Collection[int] | None = None,
    wellness_days: Collection[date] | None = None,
) -> ParseResult:
    """Parse every activity and wellness day in the raw store into the database.

    A sync passes the activities and days it has just fetched, so that it doesn't read every FIT
    file in the store again. Left out, everything is parsed, which is what `runlog parse` does.
    Garmin's heart rate zones are always applied: that is one small file.
    """
    result = ParseResult()

    wanted_activities = None if activity_ids is None else set(activity_ids)
    for activity_id in store.activity_ids():
        if wanted_activities is not None and activity_id not in wanted_activities:
            continue
        try:
            _parse_activity(conn, store, activity_id, result)
        except (ValueError, OSError, sqlite3.Error) as error:
            result.failures.append(f"activity {activity_id}: {error}")
            log.warning("Activity %s could not be parsed: %s", activity_id, error)

    wanted_days = None if wellness_days is None else set(wellness_days)
    for day in store.wellness_days():
        if wanted_days is not None and day not in wanted_days:
            continue
        try:
            row = wellness_row(day, store.read_wellness_day(day))
            with conn:
                upsert_wellness(conn, row, store.wellness_saved_at(day))
            result.wellness_days += 1
        except (ValueError, OSError, sqlite3.Error) as error:
            result.failures.append(f"wellness {day}: {error}")
            log.warning("Wellness day %s could not be parsed: %s", day, error)

    try:
        result.profile_values = apply_heart_rate_zones(conn, store)
    except (ValueError, OSError, sqlite3.Error) as error:
        result.failures.append(f"heart rate zones: {error}")
        log.warning("The heart rate zones could not be parsed: %s", error)

    return result


def _parse_activity(
    conn: sqlite3.Connection, store: RawStore, activity_id: int, result: ParseResult
) -> None:
    row = activity_row(
        store.read_activity_summary(activity_id), store.read_activity_detail(activity_id)
    )
    if row["garmin_activity_id"] != activity_id:
        raise ParseError(
            f"the summary is for activity {row['garmin_activity_id']}, not {activity_id}"
        )

    # None means "leave the laps, zones and plan already saved alone": no file, or one we can't read
    fit: FitSummary | None = None
    zip_bytes = store.read_activity_file(activity_id)
    if zip_bytes is None:
        result.runs_without_file += row["is_run"]
    else:
        try:
            fit = read_fit(fit_from_zip(zip_bytes))
        except FitError as error:
            # The activity itself is still saved. Only what is in the file is skipped.
            log.warning("Activity %s: could not read the FIT file: %s", activity_id, error)
            if row["is_run"]:
                result.failures.append(f"activity {activity_id} laps: {error}")
            # A file that isn't a run's is only read for a planned workout, which most don't have:
            # an unreadable one is logged but never makes a sync or a parse fail.

    with conn:  # one transaction: the activity, its laps and its zones are saved together
        upsert_activity(conn, row, store.activity_saved_at(activity_id))
        if fit is not None:
            if row["is_run"]:
                replace_laps(conn, activity_id, fit.laps)
                set_zone_boundaries(conn, activity_id, fit.zone_boundaries)
                set_below_zone1(conn, activity_id, exact_below_zone1(row, fit.time_in_zones))
            else:
                # Laps are kept for a ride only when it was done against a plan: they say which
                # step each was. Any other activity that isn't a run has none.
                replace_laps(conn, activity_id, fit.laps if fit.workout else [])
            set_workout(conn, activity_id, fit.workout)

    result.activities += 1
    result.runs += row["is_run"]
    result.runs_with_laps += fit is not None and bool(row["is_run"])
    result.workouts += fit is not None and fit.workout is not None


# ---------------------------------------------------------------- small helpers


def _parse_timestamp(value: Any) -> tuple[str, str] | None:
    """Split '2026-11-21 10:45:00' or '2026-11-21T10:45:00.0' into ('2026-11-21', '10:45:00')."""
    match = _TIMESTAMP.match(value) if isinstance(value, str) else None
    return (match.group(1), match.group(2)) if match else None


def _timestamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _dig(data: Any, *keys: str) -> Any:
    """Follow a path of keys through nested objects. Gives None if any step is missing."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _seconds(value: Any) -> float | None:
    """A time or distance: a number that is not negative."""
    number = _number(value)
    return number if number is not None and number >= 0 else None


def _first(*values: Any) -> Any:
    """The first value that is not None."""
    return next((value for value in values if value is not None), None)


def _whole(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else round(number)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None
