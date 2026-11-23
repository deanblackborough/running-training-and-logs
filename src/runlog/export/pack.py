"""Building the export pack: one structured object that both output formats are rendered from.

The pack is what you paste into Claude. It holds Garmin's numbers for your recent runs, your own
ratings and notes, and the context Claude needs to read them correctly.

Privacy rules (plan, milestone M5). The pack never contains GPS coordinates, the owner's name,
Garmin ids or image links, or Garmin's own activity names, which usually contain a place
("<Town> Running"). Every query below names its columns, instead of using SELECT *, so a field
like that can't get in by accident. The only free text is what the owner typed: titles, notes,
the data notes, and what they wrote under About you and your training. Those go in exactly as
typed, so the export page tells you to check them.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from runlog import enrichment, profile, rollups
from runlog.enrichment import EnrichmentType
from runlog.rollups import MIN_STANDING_S, PeriodTotals
from runlog.zones import BOUNDARY_COLUMNS, ZoneRanges, ranges_of, run_zone_times_of

SCHEMA_VERSION = 2  # 2: runs are nested under their week (M5b)
MAX_WEEKS = 104
MAX_RUNS = 500  # the most `last` can ask for: 104 weeks at 4 runs a week, rounded up

# The leftover final lap of a run is left out when it is shorter than this: a few metres.
MIN_LEFTOVER_LAP_M = 100
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # not locale dependent

# What the "pace" of a lap or a run means, below this distance it is not worked out.
MIN_DISTANCE_FOR_PACE_M = 100


def reading_guide(note_keys: list[str]) -> list[str]:
    """How to read the pack. It names the types that count as notes, so a type you add appears."""
    notes = ", ".join(note_keys) if note_keys else "none set up"
    return [
        "This pack comes from a runner's own training log: numbers recorded by a Garmin watch, "
        "plus notes the runner added in their own words (what counts as notes is explained below).",
        'A missing value means "not recorded". It never means zero. A recorded 0 is a real answer '
        "(for example 0 = no pain).",
        "Pace is minutes per kilometre. Laps show each lap's pace, then in brackets its average "
        "heart rate and the metres climbed (for example 5:41 (149, ↑12 m)). A lap that is not a "
        "whole kilometre also gives its distance and time before its pace (for example "
        "0.40 km in 1:30 = 3:45/km). A lap marked + is the shorter leftover at the end of the run, "
        "after the last full lap. It can include a slow cool-down or walking, so its pace can be "
        "much slower than the rest and is not comparable with the full laps.",
        "Running, walking and standing are the watch's own split of a run's time. The pace beside "
        "the running time leaves the walking out, so it is faster than the run's average pace. "
        f"Standing is only listed when it is {MIN_STANDING_S} seconds or more.",
        "Zones (Z1 to Z5) shows the time spent in each of the watch's five heart rate zones, with "
        "the heart rates each zone covered in brackets (for example Z2 14:20 (123-138)). Both are "
        "as the watch had them set on that run's day. The limits move a few beats over time, so "
        "keep that in mind when comparing zone times between runs. A run with no brackets has no "
        "saved ranges. The zone boundaries under Athlete are today's. Below Z1 is the time under "
        "the lowest heart rate of zone 1. Time with no heart rate reading at all (a strap that "
        "lost contact) is in no zone, and is listed apart where a run has any.",
        "Weeks run Monday to Sunday. A week marked so far, or that starts part-way through, counts "
        "only the days in this pack.",
        f"Notes means everything the runner adds themselves: {notes}. Feel and effort "
        f"({', '.join(enrichment.WATCH_KEYS)}) are not notes: they are the watch's own questions "
        "after a run, which the runner can confirm or change. The Data notes section is something "
        "else: remarks about how to read the data.",
        "A value marked (watch) was recorded by the watch's own questions after the run and has "
        "not been confirmed by the runner.",
        'A run that says "Notes ...: not recorded" has no notes although it should have. A run '
        "from before the runner started recording notes says nothing about them (see the data "
        "notes).",
        "Garmin's own names for the runs, places, coordinates and ids are left out of this pack. "
        "The text the runner typed (About the runner, Training phase, Data notes, titles and "
        "notes) is exactly as they typed it.",
    ]


@dataclass
class LapLine:
    number: int
    distance_km: float | None
    duration_s: float | None
    duration: str
    pace: str | None  # minutes per kilometre, like "5:59"
    avg_hr: int | None
    climb_m: int | None  # metres climbed during the lap
    partial: bool  # the leftover final lap


@dataclass
class ZoneTime:
    """Time spent in one heart rate zone."""

    zone: int  # 1 to 5
    seconds: int
    time: str
    # The heart rates the zone covered on the day of the run. None for totals, which add up time
    # only, and for a run with no saved ranges (never filled in from today's zones, D22).
    low_bpm: int | None = None
    high_bpm: int | None = None


@dataclass
class RunWalk:
    """The watch's split of a run, or of several runs added up: running, walking and standing."""

    running_s: int
    running: str
    running_km: float | None
    running_pace: str | None  # leaves the walking out
    walking_s: int
    walking: str
    walking_km: float | None
    standing_s: int
    standing: str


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
    run_walk: RunWalk | None  # None when the watch gave no split for this run
    zones: list[ZoneTime]  # empty when the watch gave no zone times
    below_zone1_s: int | None  # the time under the lowest heart rate of zone 1
    below_zone1: str | None
    no_reading_s: int | None  # time with no heart rate reading at all, in no zone
    no_reading: str | None
    below_zone1_under_bpm: int | None  # the heart rate zone 1 started at that day, if known
    # "recorded": the run has notes (anything but the watch's feel and effort, D25). "not_recorded":
    # it should have, but has none (not the same as zero). "before_notes_started": from before the
    # runner began recording notes.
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
    source: str  # "watch" for feel and effort, which are not notes; "runner" for the rest


@dataclass
class Totals:
    """Added-up figures for a whole pack or for one week of it (the same code works out both)."""

    runs: int
    distance_km: float
    duration_s: float
    duration: str
    avg_pace: str | None
    climb_m: int
    avg_hr: int | None
    run_walk: RunWalk | None  # only over the runs that have a split
    run_walk_runs: int  # how many runs that was
    zones: list[ZoneTime]  # only over the runs that have zone times
    zones_runs: int
    runs_with_notes: int
    other_activities: int
    other_duration_s: int
    other_duration: str


@dataclass
class WeekEntry:
    """One Monday-to-Sunday week of the pack, with its own totals."""

    week_start: str  # the Monday
    week_end: str  # the Sunday
    counted_from: str  # the part of the week inside the pack
    counted_to: str
    partial: str | None  # "so far", "from Thu 2026-10-29" and so on; None for a whole week
    totals: Totals
    runs: list[RunEntry]
    other_activities: list[OtherActivity]


@dataclass
class TrainingPhase:
    """Which phase the runner is in, and what each phase looks like for them (D24)."""

    current: str  # "base" or "block"
    statement: str  # "Right now the runner is in a training block."
    base_building: list[str]  # the runner's own description, one entry per line. Empty: none
    training_block: list[str]


@dataclass
class Selection:
    """What was asked for: the last N runs, the last N weeks, or everything since a date."""

    kind: str  # "last_runs", "weeks" or "since"
    label: str  # for example "last 2 runs"


@dataclass
class Pack:
    generated_on: str
    window_start: str
    window_end: str
    selection: Selection
    about_runner: list[str]  # what the runner wrote about themselves and their goals, per line
    training_phase: TrainingPhase | None  # None until the runner has said which phase they are in
    athlete: dict[str, Any]
    reading_guide: list[str]
    data_notes: list[str]
    notes_types: list[str]  # the keys that count as notes: everything but feel and effort (D25)
    legend: list[LegendItem]
    totals: Totals
    weeks: list[WeekEntry]
    schema_version: int = SCHEMA_VERSION

    @property
    def runs(self) -> list[RunEntry]:
        """Every run, oldest first, whichever week it is in."""
        return [run for week in self.weeks for run in week.runs]

    @property
    def other_activities(self) -> list[OtherActivity]:
        return [activity for week in self.weeks for activity in week.other_activities]


def check_choice(
    *, today: date, weeks: int | None = None, last: int | None = None, since: date | None = None
) -> None:
    """Raise ValueError, with a message for the person, unless exactly one valid choice was made.

    This needs no database, so a command or a page can check before it opens one.
    """
    if len([value for value in (weeks, last, since) if value is not None]) != 1:
        raise ValueError("choose exactly one of weeks, last or since")
    if weeks is not None and not 1 <= weeks <= MAX_WEEKS:
        raise ValueError(f"weeks must be from 1 to {MAX_WEEKS}")
    if last is not None and not 1 <= last <= MAX_RUNS:
        raise ValueError(f"last must be from 1 to {MAX_RUNS}")
    if since is not None and since > today:
        raise ValueError("since must not be in the future")
    if since is not None and (today - since).days >= MAX_WEEKS * 7:
        raise ValueError(f"since must be within the last {MAX_WEEKS} weeks")


def build_pack(
    conn: sqlite3.Connection,
    *,
    today: date,
    weeks: int | None = None,
    last: int | None = None,
    since: date | None = None,
) -> Pack:
    """The pack for exactly one of: the last `weeks` weeks, the last `last` runs, or `since` a date.

    Every choice ends today. The last runs also bring in the cross-training done since the oldest
    of them, so the load in between is complete.
    """
    check_choice(today=today, weeks=weeks, last=last, since=since)

    run_ids: list[int] | None = None  # set when the pack is "the last N runs"
    if weeks is not None:
        start = today - timedelta(days=weeks * 7 - 1)
        selection = Selection("weeks", f"last {_count(weeks, 'week')}")
    elif last is not None:
        picked = conn.execute(
            "SELECT garmin_activity_id, local_date FROM activities"
            " WHERE is_run = 1 AND local_date <= ? ORDER BY start_time_utc DESC LIMIT ?",
            (today.isoformat(), last),
        ).fetchall()
        run_ids = [row["garmin_activity_id"] for row in picked]
        start = date.fromisoformat(min(row["local_date"] for row in picked)) if picked else today
        label = "last run" if len(picked) == 1 else f"last {len(picked)} runs"
        selection = Selection("last_runs", label)
    else:
        assert since is not None
        start = since
        selection = Selection("since", f"since {since.isoformat()}")

    notes_start = profile.get_enrichment_start_date(conn)
    types = enrichment.list_types(conn)
    note_keys = enrichment.note_type_keys(types)

    if run_ids is None:
        run_filter, run_args = "local_date BETWEEN ? AND ?", (start.isoformat(), today.isoformat())
    else:
        marks = ", ".join("?" for _ in run_ids) or "NULL"
        run_filter, run_args = f"garmin_activity_id IN ({marks})", tuple(run_ids)
    run_rows = conn.execute(
        "SELECT garmin_activity_id, local_date, distance_m, duration_s, avg_hr, max_hr,"
        " avg_cadence, elev_gain_m, aerobic_training_effect, anaerobic_training_effect,"
        " training_load, watch_feel, watch_rpe, zone1_s, zone2_s, zone3_s, zone4_s, zone5_s,"
        " below_zone1_s,"
        " run_s, walk_s, stand_s, run_distance_m, walk_distance_m,"
        f" {', '.join(BOUNDARY_COLUMNS)}"
        f" FROM activities WHERE is_run = 1 AND {run_filter} ORDER BY start_time_utc",
        run_args,
    ).fetchall()
    run_ids_in_pack = [row["garmin_activity_id"] for row in run_rows]
    saved = _saved_entries(conn, run_ids_in_pack)
    laps = _laps(conn, run_ids_in_pack)

    runs = []
    for row in run_rows:
        activity_id = row["garmin_activity_id"]
        title, entries = saved.get(activity_id, (None, []))
        watch = _watch_suggestions(row, {entry.key for entry in entries})
        ranges = ranges_of(row)
        zone_times = _zone_times([row[f"zone{number}_s"] for number in range(1, 6)], ranges)
        times = run_zone_times_of(row)
        below_zone1_s = _at_least_a_second(times.below_s if times else None)
        no_reading_s = _at_least_a_second(times.no_reading_s if times else None)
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
                run_walk=_run_walk(row),
                zones=zone_times,
                below_zone1_s=below_zone1_s,
                below_zone1=None if below_zone1_s is None else _clock(below_zone1_s),
                no_reading_s=no_reading_s,
                no_reading=None if no_reading_s is None else _clock(no_reading_s),
                below_zone1_under_bpm=ranges.below_zone1_under_bpm if ranges else None,
                notes_status=_notes_status(
                    bool(title) or any(enrichment.is_note_key(entry.key) for entry in entries),
                    row["local_date"],
                    notes_start,
                ),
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

    # The totals come from the same rows the runs and other activities above came from, so a
    # week's total always matches the runs listed under it, and always matches the main page.
    pack_run_ids = set(run_ids_in_pack)
    rows = [
        row
        for row in rollups.load_activities(conn, start, today)
        if not row["is_run"] or row["garmin_activity_id"] in pack_run_ids
    ]
    week_entries = []
    for period in rollups.weeks(rows, start, today):
        first, last_day = period.counted_from.isoformat(), period.counted_to.isoformat()
        week_runs = [run for run in runs if first <= run.date <= last_day]
        week_entries.append(
            WeekEntry(
                week_start=period.first_day.isoformat(),
                week_end=period.last_day.isoformat(),
                counted_from=first,
                counted_to=last_day,
                partial=_partial_note(period),
                totals=_totals(period, week_runs),
                runs=week_runs,
                other_activities=[a for a in other if first <= a.date <= last_day],
            )
        )

    used_type_keys = {entry.key for run in runs for entry in run.entries}
    return Pack(
        generated_on=today.isoformat(),
        window_start=start.isoformat(),
        window_end=today.isoformat(),
        selection=selection,
        about_runner=_typed_lines(profile.all_values(conn).get(profile.ABOUT_ME, "")),
        training_phase=_training_phase(profile.all_values(conn)),
        athlete=_athlete(profile.all_values(conn)),
        reading_guide=reading_guide(note_keys),
        data_notes=_data_notes(profile.all_values(conn), notes_start, note_keys),
        notes_types=note_keys,
        legend=_legend(types, used_type_keys),
        totals=_totals(rollups.totals(rows, start, today), runs),
        weeks=week_entries,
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
        "SELECT activity_id, lap_index, distance_m, duration_s, avg_hr, elev_gain_m, is_partial"
        " FROM laps"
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
                climb_m=_whole(row["elev_gain_m"]),
                partial=bool(row["is_partial"]),
            )
        )
    return result


def _zone_times(seconds: list[float | None], ranges: ZoneRanges | None = None) -> list[ZoneTime]:
    """Zones 1 to 5, or nothing at all when the watch gave no times (never five zeros).

    Pass the run's zone ranges to say which heart rates each zone covered that day. Totals pass
    none, because they add up time only.
    """
    if any(value is None for value in seconds):
        return []
    return [
        ZoneTime(
            zone=number,
            seconds=round(value),
            time=_clock(value),
            low_bpm=ranges.of(number).low_bpm if ranges else None,
            high_bpm=ranges.of(number).high_bpm if ranges else None,
        )
        for number, value in enumerate(seconds, start=1)
    ]


def _at_least_a_second(seconds: float | None) -> int | None:
    """Whole seconds, or None when there is nothing to say: unknown, or under a second."""
    if seconds is None:
        return None
    whole = round(seconds)
    return whole if whole >= 1 else None


def _run_walk(row: sqlite3.Row | PeriodTotals) -> RunWalk | None:
    """The split for one run (a database row) or for a week (rollup totals)."""
    if isinstance(row, PeriodTotals):
        if not row.has_split:
            return None
        values = (row.run_s, row.walk_s, row.stand_s, row.run_distance_m, row.walk_distance_m)
    else:
        if row["run_s"] is None:
            return None
        values = (
            row["run_s"],
            row["walk_s"],
            row["stand_s"],
            row["run_distance_m"],
            row["walk_distance_m"],
        )
    running, walking, standing, running_m, walking_m = (value or 0 for value in values)
    return RunWalk(
        running_s=round(running),
        running=_clock(running),
        running_km=_km(running_m),
        running_pace=_pace(running_m, running),
        walking_s=round(walking),
        walking=_clock(walking),
        walking_km=_km(walking_m),
        standing_s=round(standing),
        standing=_clock(standing),
    )


def _totals(period: PeriodTotals, runs: list[RunEntry]) -> Totals:
    return Totals(
        runs=period.runs,
        distance_km=round(period.distance_m / 1000, 1),
        duration_s=period.duration_s,
        duration=_clock(period.duration_s),
        avg_pace=_pace(period.distance_m, period.duration_s),
        climb_m=round(period.climb_m),
        avg_hr=period.avg_hr,
        run_walk=_run_walk(period),
        run_walk_runs=period.split_runs,
        zones=_zone_times(list(period.zone_s)) if period.has_zones else [],
        zones_runs=period.zone_runs,
        runs_with_notes=sum(1 for run in runs if run.notes_status == "recorded"),
        other_activities=period.other_activities,
        other_duration_s=round(period.other_duration_s),
        other_duration=_clock(period.other_duration_s),
    )


def _partial_note(period: PeriodTotals) -> str | None:
    """Says so when a week is cut short: still in progress, or started part-way through."""
    if period.cut_start and period.cut_end:
        return f"{_day(period.counted_from)} to {_day(period.counted_to)}"
    if period.cut_end:
        return "so far"
    if period.cut_start:
        return f"from {_day(period.counted_from)}"
    return None


def _day(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.isoformat()}"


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


def _typed_lines(text: str) -> list[str]:
    """Text the runner typed, as one entry per line: line breaks and runs of spaces are squeezed."""
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def _training_phase(values: dict[str, str]) -> TrainingPhase | None:
    """Which phase the runner is in, and what each looks like. None until they have said.

    Until the Settings form has first been saved there is no phase, and the pack says nothing
    about one rather than guess.
    """
    current = values.get(profile.CURRENT_PHASE)
    if current not in (profile.BASE, profile.BLOCK):
        return None
    statement = (
        "Right now the runner is in a training block."
        if current == profile.BLOCK
        else "Right now the runner is in base building."
    )
    return TrainingPhase(
        current=current,
        statement=statement,
        base_building=_typed_lines(values.get(profile.PHASE_BASE, "")),
        training_block=_typed_lines(values.get(profile.PHASE_BLOCK, "")),
    )


def _data_notes(
    values: dict[str, str], notes_start: date | None, note_keys: list[str]
) -> list[str]:
    """Notes that change how the numbers should be read: automatic ones, then the owner's.

    Wherever this says "notes" it spells out what that covers (plan D25).
    """
    covers = f" ({', '.join(note_keys)})" if note_keys else ""
    if notes_start is None:
        notes = [f"The runner has not recorded any notes{covers} for any run yet."]
    else:
        started = notes_start.isoformat()
        notes = [
            f"The runner started recording notes{covers} on {started}, so earlier runs mostly "
            'have none. A run with none means "not recorded", not zero.'
        ]
    custom = values.get(profile.DATA_NOTES, "")
    notes += _typed_lines(custom)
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
            source="runner" if enrichment.is_note_key(t.key) else "watch",
        )
        for t in types
        if t.key != "title" and (t.active or t.key in used_keys)
    ]


# ---------------------------------------------------------------- small helpers


def _count(number: int, singular: str) -> str:
    return f"{number} {singular}" + ("" if number == 1 else "s")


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
