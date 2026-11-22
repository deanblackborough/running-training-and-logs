"""Reading activities for the pages: the list, one run's detail, and its laps."""

import sqlite3
from dataclasses import dataclass
from datetime import date

from runlog import enrichment, zones
from runlog.formatting import (
    format_date,
    format_duration,
    format_km,
    format_pace,
    format_type,
)
from runlog.rollups import MIN_STANDING_S

PAGE_SIZE = 40


@dataclass
class RunRow:
    """One line of the run list, with everything already turned into display text."""

    id: int
    date_label: str
    title: str  # the `title` enrichment if the run has one, otherwise Garmin's name
    garmin_name: str | None  # shown beneath the title when a title replaces it
    type_label: str
    is_run: bool
    distance: str
    time: str
    pace: str
    avg_hr: str
    chips: list[str]  # short summaries of the saved ratings, like 'feel 3'
    needs_notes: bool  # no notes yet: feel and effort from the watch don't count (plan D25)


@dataclass
class ZoneRow:
    """One line of a run's time in heart rate zones."""

    key: str  # "below", or "1" to "5": picks the bar's colour
    label: str  # "Zone 3", or "Below zone 1"
    heart_rate: str  # "123 to 138 bpm" as set on the day of the run, or "" when not recorded
    time: str
    share: str  # "34%" of the run
    seconds: int  # for the bar
    total: int  # what a full bar means: the whole run


@dataclass
class RunPage:
    rows: list[RunRow]
    page: int
    has_newer: bool
    has_older: bool


@dataclass
class LapRow:
    number: int
    distance: str
    time: str
    pace: str
    avg_hr: str
    cadence: str
    elevation: str
    is_partial: bool


# SQL for "not one of the watch's own answers": the types that count as notes (plan D25).
_NOT_WATCH = f"t.key NOT IN ({', '.join('?' for _ in enrichment.WATCH_KEYS)})"


def needs_notes(is_run: bool, local_date: str, has_notes: bool, start: date | None) -> bool:
    """Should this run show the "needs notes" badge?

    Only runs on or after enrichment_start_date, and only while they have no notes. Notes is
    anything the runner adds: a title, the text notes, back, Achilles, or any type added later.
    The watch's own feel and effort don't count, so a run with only those still needs notes.
    Older runs are history and are never nagged. Before the form has first been used there is no
    start date, so nothing is flagged yet.
    """
    return bool(is_run and start is not None and local_date >= start.isoformat() and not has_notes)


def list_page(
    conn: sqlite3.Connection, *, page: int, runs_only: bool, start: date | None
) -> RunPage:
    """One page of activities, newest first."""
    page = max(1, page)
    where = "WHERE a.is_run = 1" if runs_only else ""
    activities = conn.execute(
        f"SELECT a.* FROM activities a {where} ORDER BY a.start_time_utc DESC LIMIT ? OFFSET ?",
        (PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),  # one extra row tells us whether there is more
    ).fetchall()
    has_older = len(activities) > PAGE_SIZE
    activities = activities[:PAGE_SIZE]

    saved = _saved_summaries(conn, [row["garmin_activity_id"] for row in activities])
    rows = []
    for row in activities:
        found = saved.get(row["garmin_activity_id"])
        title, chips = (found.title, found.chips) if found else (None, [])
        is_run = bool(row["is_run"])
        rows.append(
            RunRow(
                id=row["garmin_activity_id"],
                date_label=format_date(row["local_date"]),
                title=title or row["garmin_name"] or format_type(row["type"]),
                garmin_name=row["garmin_name"] if title else None,
                type_label=format_type(row["type"]),
                is_run=is_run,
                distance=format_km(row["distance_m"]),
                time=format_duration(row["duration_s"]),
                pace=format_pace(row["distance_m"], row["duration_s"]) if is_run else "–",
                avg_hr="–" if row["avg_hr"] is None else str(row["avg_hr"]),
                chips=chips,
                needs_notes=needs_notes(
                    is_run,
                    row["local_date"],
                    bool(found and found.has_notes),
                    start,
                ),
            )
        )
    return RunPage(rows=rows, page=page, has_newer=page > 1, has_older=has_older)


@dataclass
class SavedSummary:
    """What a run's saved values look like in the list."""

    title: str | None
    chips: list[str]
    has_notes: bool  # at least one value that counts as a note (not just the watch's feel/effort)


def _saved_summaries(conn: sqlite3.Connection, activity_ids: list[int]) -> dict[int, SavedSummary]:
    """For each activity that has any saved values: its title, short chips for the rest, and
    whether any of them counts as a note.

    Activities with no saved values are not in the result at all.
    """
    if not activity_ids:
        return {}
    marks = ", ".join("?" for _ in activity_ids)
    rows = conn.execute(
        "SELECT e.activity_id, t.key, t.value_kind, e.value_num, e.value_text"
        " FROM enrichments e JOIN enrichment_types t ON t.id = e.type_id"
        f" WHERE e.activity_id IN ({marks}) ORDER BY t.sort_order, t.id",
        activity_ids,
    )
    result: dict[int, SavedSummary] = {}
    for row in rows:
        summary = result.setdefault(row["activity_id"], SavedSummary(None, [], False))
        chips = summary.chips
        summary.has_notes = summary.has_notes or enrichment.is_note_key(row["key"])
        if row["key"] == "title":
            summary.title = row["value_text"]
        elif row["value_kind"] == "text":
            chips.append(row["key"])  # for example 'notes': the text itself is on the run's page
        elif row["value_kind"] == "bool":
            chips.append(f"{row['key']} {'yes' if row['value_num'] else 'no'}")
        else:
            chips.append(f"{row['key']} {row['value_num']:g}")
    return result


def get_activity(conn: sqlite3.Connection, activity_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()


def get_title(conn: sqlite3.Connection, activity_id: int) -> str | None:
    """The `title` enrichment, if the run has one."""
    row = conn.execute(
        "SELECT e.value_text FROM enrichments e JOIN enrichment_types t ON t.id = e.type_id"
        " WHERE e.activity_id = ? AND t.key = 'title'",
        (activity_id,),
    ).fetchone()
    return row["value_text"] if row else None


def has_notes(conn: sqlite3.Connection, activity_id: int) -> bool:
    """Does the run have any saved value that counts as a note (anything but feel and effort)?"""
    return (
        conn.execute(
            "SELECT 1 FROM enrichments e JOIN enrichment_types t ON t.id = e.type_id"
            f" WHERE e.activity_id = ? AND {_NOT_WATCH} LIMIT 1",
            (activity_id, *enrichment.WATCH_KEYS),
        ).fetchone()
        is not None
    )


def zone_rows(activity: sqlite3.Row) -> list[ZoneRow]:
    """The rest of the run (below zone 1) first, then each zone from 1 to 5, lowest to highest.

    Nothing at all when the watch gave no zones. Each zone also gives the heart rates it covered
    on that day, when the run has them saved. A run without them shows no range: today's zones
    are never substituted (plan D22).
    """
    seconds = [activity[f"zone{number}_s"] for number in range(1, 6)]
    if any(value is None for value in seconds):
        return []
    in_zones = sum(seconds)
    duration = activity["duration_s"] or 0
    total = max(duration, in_zones)  # never a bar longer than the whole
    if total <= 0:
        return []
    ranges = zones.ranges_of(activity)
    rows = []
    if duration - in_zones >= 1:  # the rest: below zone 1, or with no heart rate reading
        under = f"under {ranges.below_zone1_under_bpm} bpm" if ranges else ""
        rows.append(("below", "Below zone 1", under, duration - in_zones))
    rows += [
        (
            str(number),
            f"Zone {number}",
            f"{ranges.of(number).low_bpm} to {ranges.of(number).high_bpm} bpm" if ranges else "",
            value,
        )
        for number, value in enumerate(seconds, start=1)
    ]
    return [
        ZoneRow(
            key=key,
            label=label,
            heart_rate=heart_rate,
            time=format_duration(value),
            share=f"{value / total * 100:.0f}%",
            seconds=round(value),
            total=round(total),
        )
        for key, label, heart_rate, value in rows
    ]


def zone2_stat(activity: sqlite3.Row) -> list[tuple[str, str]]:
    """Time in zone 2 and its share of the run, for the stats at the top of a run's page.

    Nothing when the watch gave no zone times. It reads the same rows as the zones table, so the
    two can't disagree.
    """
    for row in zone_rows(activity):
        if row.key == "2":
            return [("Time in zone 2", f"{row.time} ({row.share})")]
    return []


def run_walk_stats(activity: sqlite3.Row) -> list[tuple[str, str]]:
    """Running, walking and standing time (with its share of the run), for the run's stats."""
    if activity["run_s"] is None:
        return []
    running, walking, standing = (activity[c] or 0 for c in ("run_s", "walk_s", "stand_s"))
    total = running + walking + standing
    if total <= 0:
        return []

    def share(seconds: float) -> str:
        return f"{format_duration(seconds)} ({seconds / total * 100:.0f}%)"

    stats = [("Running time", share(running)), ("Walking time", share(walking))]
    if standing >= MIN_STANDING_S:
        stats.append(("Standing time", share(standing)))
    if activity["run_distance_m"]:
        stats.append(
            ("Running pace", format_pace(activity["run_distance_m"], running) + " (no walking)")
        )
    return stats


def get_laps(conn: sqlite3.Connection, activity_id: int) -> list[LapRow]:
    rows = conn.execute(
        "SELECT * FROM laps WHERE activity_id = ? ORDER BY lap_index", (activity_id,)
    )
    return [
        LapRow(
            number=row["lap_index"] + 1,
            distance=format_km(row["distance_m"]),
            time=format_duration(row["duration_s"]),
            pace=format_pace(row["distance_m"], row["duration_s"]),
            avg_hr="–" if row["avg_hr"] is None else str(row["avg_hr"]),
            cadence="–" if row["avg_cadence"] is None else f"{row['avg_cadence']:.0f}",
            elevation="–" if row["elev_gain_m"] is None else f"{row['elev_gain_m']:.0f} m",
            is_partial=bool(row["is_partial"]),
        )
        for row in rows
    ]


def next_needing_notes(
    conn: sqlite3.Connection, *, before_start_time: str, start: date | None
) -> int | None:
    """The next older run that still needs notes, for the "next run" shortcut after saving.

    The same rule as the "Needs notes" badge: the watch's feel and effort don't count as notes.
    """
    if start is None:
        return None
    row = conn.execute(
        "SELECT a.garmin_activity_id FROM activities a"
        " WHERE a.is_run = 1 AND a.local_date >= ? AND a.start_time_utc < ?"
        " AND NOT EXISTS (SELECT 1 FROM enrichments e JOIN enrichment_types t ON t.id = e.type_id"
        f" WHERE e.activity_id = a.garmin_activity_id AND {_NOT_WATCH})"
        " ORDER BY a.start_time_utc DESC LIMIT 1",
        (start.isoformat(), before_start_time, *enrichment.WATCH_KEYS),
    ).fetchone()
    return row["garmin_activity_id"] if row else None
