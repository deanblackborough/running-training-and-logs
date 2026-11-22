"""Building the export pack: one structured object that both output formats are rendered from.

The pack is what you paste into Claude. It holds Garmin's numbers for your recent runs, your own
ratings and notes, and the context Claude needs to read them correctly.

Privacy rules (plan, milestone M5). The pack never contains GPS coordinates, the owner's name,
Garmin ids or image links, or Garmin's own activity names, which usually contain a place
("<Town> Running"). Every query below names its columns, instead of using SELECT *, so a field
like that can't get in by accident. The only free text is what the owner typed: titles, notes
and the data notes. Those go in exactly as typed, so the export page tells you to check them.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from runlog import enrichment, profile
from runlog.enrichment import EnrichmentType

SCHEMA_VERSION = 1
MAX_WEEKS = 104

# The leftover final lap of a run is left out when it is shorter than this: a few metres.
MIN_LEFTOVER_LAP_M = 100
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # not locale dependent

# What the "pace" of a lap or a run means, below this distance it is not worked out.
MIN_DISTANCE_FOR_PACE_M = 100

READING_GUIDE = (
    "This pack comes from a runner's own training log: numbers recorded by a Garmin watch, "
    "plus the runner's own ratings and notes in their own words.",
    'A missing value means "not recorded". It never means zero. A recorded 0 is a real answer '
    "(for example 0 = no pain).",
    "Pace is minutes per kilometre. Laps show each lap's pace with its average heart rate in "
    "brackets. A lap marked + is the shorter leftover at the end of the run and is not "
    "comparable with the full laps.",
    "A value marked (watch) was recorded by the watch's own questions after the run and has "
    "not been confirmed by the runner.",
    "A run with no line of ratings under its heading is from before the runner started "
    "recording them (see the data notes).",
    "Names and places are deliberately left out of this pack.",
)


@dataclass
class LapLine:
    number: int
    distance_km: float | None
    duration_s: float | None
    duration: str
    pace: str | None  # minutes per kilometre, like "5:59"
    avg_hr: int | None
    partial: bool  # the leftover final lap


@dataclass
class Rating:
    """One saved value for a run: a rating, a number, a yes or no, or some text."""

    key: str
    kind: str  # scale, number, bool or text
    value: float | int | bool | str
    note: str | None = None


@dataclass
class RunEntry:
    date: str
    weekday: str
    title: str | None  # a title the owner typed. Never Garmin's own name for the activity
    distance_km: float | None
    duration_s: float | None
    duration: str
    pace: str | None
    avg_hr: int | None
    max_hr: int | None
    cadence_spm: int | None
    elevation_gain_m: int | None
    aerobic_training_effect: float | None
    anaerobic_training_effect: float | None
    training_load: float | None
    # "recorded": the run has notes. "not_recorded": it should have, but has none (not the same as
    # zero). "before_notes_started": from before the runner began recording notes.
    notes_status: str
    entries: list[Rating] = field(default_factory=list)
    # The watch's own answers for feel and effort, only where the owner hasn't saved their own.
    watch_suggestions: dict[str, int] = field(default_factory=dict)
    laps: list[LapLine] = field(default_factory=list)


@dataclass
class OtherActivity:
    date: str
    weekday: str
    type: str
    duration_s: float | None
    duration: str
    avg_hr: int | None
    distance_km: float | None


@dataclass
class LegendItem:
    key: str
    label: str
    kind: str
    scale_min: int | None
    scale_max: int | None
    hint: str | None
    retired: bool


@dataclass
class Totals:
    runs: int
    distance_km: float
    duration_s: float
    duration: str
    runs_with_notes: int
    other_activities: int


@dataclass
class Pack:
    generated_on: str
    window_start: str
    window_end: str
    weeks: int
    athlete: dict[str, Any]
    reading_guide: list[str]
    data_notes: list[str]
    legend: list[LegendItem]
    totals: Totals
    runs: list[RunEntry]
    other_activities: list[OtherActivity]
    schema_version: int = SCHEMA_VERSION


def build_pack(conn: sqlite3.Connection, *, weeks: int, today: date) -> Pack:
    """Everything in the pack for the last `weeks` weeks, today included."""
    if not 1 <= weeks <= MAX_WEEKS:
        raise ValueError(f"weeks must be from 1 to {MAX_WEEKS}")
    start = today - timedelta(days=weeks * 7 - 1)
    notes_start = profile.get_enrichment_start_date(conn)

    run_rows = conn.execute(
        "SELECT garmin_activity_id, local_date, distance_m, duration_s, avg_hr, max_hr,"
        " avg_cadence, elev_gain_m, aerobic_training_effect, anaerobic_training_effect,"
        " training_load, watch_feel, watch_rpe"
        " FROM activities WHERE is_run = 1 AND local_date BETWEEN ? AND ?"
        " ORDER BY start_time_utc",
        (start.isoformat(), today.isoformat()),
    ).fetchall()
    run_ids = [row["garmin_activity_id"] for row in run_rows]
    saved = _saved_entries(conn, run_ids)
    laps = _laps(conn, run_ids)

    runs = []
    for row in run_rows:
        activity_id = row["garmin_activity_id"]
        title, entries = saved.get(activity_id, (None, []))
        watch = _watch_suggestions(row, {entry.key for entry in entries})
        runs.append(
            RunEntry(
                date=row["local_date"],
                weekday=_weekday(row["local_date"]),
                title=title,
                distance_km=_km(row["distance_m"]),
                duration_s=row["duration_s"],
                duration=_clock(row["duration_s"]),
                pace=_pace(row["distance_m"], row["duration_s"]),
                avg_hr=row["avg_hr"],
                max_hr=row["max_hr"],
                cadence_spm=_whole(row["avg_cadence"]),
                elevation_gain_m=_whole(row["elev_gain_m"]),
                aerobic_training_effect=_one_decimal(row["aerobic_training_effect"]),
                anaerobic_training_effect=_one_decimal(row["anaerobic_training_effect"]),
                training_load=_whole(row["training_load"]),
                notes_status=_notes_status(bool(title or entries), row["local_date"], notes_start),
                entries=entries,
                watch_suggestions=watch,
                laps=laps.get(activity_id, []),
            )
        )

    other = [
        OtherActivity(
            date=row["local_date"],
            weekday=_weekday(row["local_date"]),
            type=row["type"],
            duration_s=row["duration_s"],
            duration=_clock(row["duration_s"]),
            avg_hr=row["avg_hr"],
            distance_km=_km(row["distance_m"]),
        )
        for row in conn.execute(
            "SELECT local_date, type, duration_s, avg_hr, distance_m FROM activities"
            " WHERE is_run = 0 AND local_date BETWEEN ? AND ? ORDER BY start_time_utc",
            (start.isoformat(), today.isoformat()),
        )
    ]

    used_type_keys = {entry.key for run in runs for entry in run.entries}
    total_seconds = sum(run.duration_s or 0 for run in runs)
    return Pack(
        generated_on=today.isoformat(),
        window_start=start.isoformat(),
        window_end=today.isoformat(),
        weeks=weeks,
        athlete=_athlete(profile.all_values(conn)),
        reading_guide=list(READING_GUIDE),
        data_notes=_data_notes(profile.all_values(conn), notes_start),
        legend=_legend(enrichment.list_types(conn), used_type_keys),
        totals=Totals(
            runs=len(runs),
            distance_km=round(sum(run.distance_km or 0 for run in runs), 1),
            duration_s=total_seconds,
            duration=_clock(total_seconds),
            runs_with_notes=sum(1 for run in runs if run.notes_status == "recorded"),
            other_activities=len(other),
        ),
        runs=runs,
        other_activities=other,
    )


# ---------------------------------------------------------------- what goes in each part


def _saved_entries(
    conn: sqlite3.Connection, activity_ids: list[int]
) -> dict[int, tuple[str | None, list[Rating]]]:
    """For each run with saved values: the owner's title, and the other values in type order."""
    if not activity_ids:
        return {}
    marks = ", ".join("?" for _ in activity_ids)
    rows = conn.execute(
        "SELECT e.activity_id, t.key, t.value_kind, e.value_num, e.value_text, e.note"
        " FROM enrichments e JOIN enrichment_types t ON t.id = e.type_id"
        f" WHERE e.activity_id IN ({marks}) ORDER BY t.sort_order, t.id",
        activity_ids,
    )
    result: dict[int, tuple[str | None, list[Rating]]] = {}
    for row in rows:
        title, entries = result.setdefault(row["activity_id"], (None, []))
        if row["key"] == "title":
            result[row["activity_id"]] = (row["value_text"], entries)
            continue
        kind = row["value_kind"]
        if kind == "text":
            value: float | int | bool | str = row["value_text"]
        elif kind == "bool":
            value = bool(row["value_num"])
        else:
            value = _plain_number(row["value_num"])
        entries.append(Rating(key=row["key"], kind=kind, value=value, note=row["note"]))
    return result


def _laps(conn: sqlite3.Connection, activity_ids: list[int]) -> dict[int, list[LapLine]]:
    if not activity_ids:
        return {}
    marks = ", ".join("?" for _ in activity_ids)
    rows = conn.execute(
        "SELECT activity_id, lap_index, distance_m, duration_s, avg_hr, is_partial FROM laps"
        f" WHERE activity_id IN ({marks}) ORDER BY activity_id, lap_index",
        activity_ids,
    )
    result: dict[int, list[LapLine]] = {}
    for row in rows:
        if row["is_partial"] and (row["distance_m"] or 0) < MIN_LEFTOVER_LAP_M:
            continue
        result.setdefault(row["activity_id"], []).append(
            LapLine(
                number=row["lap_index"] + 1,
                distance_km=_km(row["distance_m"], decimals=3),
                duration_s=row["duration_s"],
                duration=_clock(row["duration_s"]),
                pace=_pace(row["distance_m"], row["duration_s"]),
                avg_hr=row["avg_hr"],
                partial=bool(row["is_partial"]),
            )
        )
    return result


def _notes_status(has_notes: bool, local_date: str, notes_start: date | None) -> str:
    if has_notes:
        return "recorded"
    if notes_start is None or local_date < notes_start.isoformat():
        return "before_notes_started"
    return "not_recorded"


def _watch_suggestions(row: sqlite3.Row, saved_keys: set[str]) -> dict[str, int]:
    """The watch's own answers, but only where the owner hasn't saved a value of their own."""
    suggestions = {
        "feel": enrichment.watch_feel_to_scale(row["watch_feel"]),
        "rpe": enrichment.watch_rpe_to_scale(row["watch_rpe"]),
    }
    return {
        key: value
        for key, value in suggestions.items()
        if value is not None and key not in saved_keys
    }


def _athlete(values: dict[str, str]) -> dict[str, Any]:
    """Heart rate details, only the ones that are set."""
    athlete: dict[str, Any] = {}
    for key, name in (
        ("max_hr", "max_hr_bpm"),
        ("lthr", "lactate_threshold_hr_bpm"),
        ("resting_hr", "resting_hr_bpm"),
    ):
        if key in values:
            athlete[name] = int(values[key])
    zones = [
        {"zone": number, "starts_at_bpm": int(values[f"hr_zone{number}_floor"])}
        for number in range(1, 6)
        if f"hr_zone{number}_floor" in values
    ]
    if zones:
        athlete["heart_rate_zones"] = zones
        if values.get(profile.HR_ZONE_METHOD):
            athlete["heart_rate_zone_method"] = values[profile.HR_ZONE_METHOD]
    return athlete


def _data_notes(values: dict[str, str], notes_start: date | None) -> list[str]:
    """Notes that change how the numbers should be read: automatic ones, then the owner's."""
    if notes_start is None:
        notes = ["The runner has not recorded ratings or notes for any run yet."]
    else:
        started = notes_start.isoformat()
        notes = [
            f"The runner started recording ratings and notes on {started}, so earlier runs "
            'mostly have none. A run with none means "not recorded", not zero.'
        ]
    custom = values.get(profile.DATA_NOTES, "")
    notes += [" ".join(line.split()) for line in custom.splitlines() if line.strip()]
    return notes


def _legend(types: list[EnrichmentType], used_keys: set[str]) -> list[LegendItem]:
    """What each rating means: active types, plus retired ones that still appear in the runs."""
    return [
        LegendItem(
            key=t.key,
            label=t.label,
            kind=t.value_kind,
            scale_min=t.scale_min,
            scale_max=t.scale_max,
            hint=t.scale_hint,
            retired=not t.active,
        )
        for t in types
        if t.key != "title" and (t.active or t.key in used_keys)
    ]


# ---------------------------------------------------------------- small helpers


def _weekday(iso_date: str) -> str:
    return WEEKDAYS[date.fromisoformat(iso_date).weekday()]


def _km(distance_m: float | None, decimals: int = 2) -> float | None:
    return None if not distance_m or distance_m <= 0 else round(distance_m / 1000, decimals)


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return ""
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _pace(distance_m: float | None, seconds: float | None) -> str | None:
    if not distance_m or not seconds or distance_m < MIN_DISTANCE_FOR_PACE_M or seconds <= 0:
        return None
    per_km = round(seconds / (distance_m / 1000))
    return f"{per_km // 60}:{per_km % 60:02d}"


def _whole(value: float | None) -> int | None:
    return None if value is None else round(value)


def _one_decimal(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _plain_number(value: float) -> float | int:
    """3.0 -> 3, so a rating reads as 3 and not 3.0."""
    return int(value) if float(value).is_integer() else round(value, 3)
