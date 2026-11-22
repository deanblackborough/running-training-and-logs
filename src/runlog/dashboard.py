"""The totals at the top of the main page: this week, last week, this month, last month, and
tables of the recent weeks and months, with how much of the running was in each heart rate zone.

The adding up is done by `rollups`, the same code the export pack uses for its weeks, so a week's
totals are the same in both places. Months are added up from each run's own date, never from the
weeks: a week such as 26 Oct to 1 Nov straddles two months. Only runs are counted (D21). Other
activities (cross-training) are left out of every total here, so cycling, which sits in zone 1,
can't dilute a share. This module only turns the figures into display text.

A period before the first activity we have is "no data", which is not the same as a week in which
nothing was run ("no runs"): history that hasn't been fetched yet is unknown, not empty.
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from runlog import rollups
from runlog.formatting import format_duration, format_pace
from runlog.rollups import PeriodTotals
from runlog.zones import (
    BOUNDARY_COLUMNS,
    SeriesBreak,
    ZoneRange,
    find_series_breaks,
    ranges_from_boundaries,
)

WEEKS_SHOWN = 12  # the same number of rows as the months table, so the two line up
MONTHS_SHOWN = 12


@dataclass
class Row:
    """One week or month, as display text, with its distance as a number for the bar."""

    label: str  # "16–22 Nov", or "November 2026"
    note: str  # "so far", "no data" or "from 27 Sep" (where our data starts), otherwise empty
    runs: str
    distance: str
    kilometres: float
    time: str
    pace: str
    climb: str
    other: str  # cross-training, like "2 other · 1:10:00"
    no_data: bool = False  # before the first activity we have: unknown, not "no runs"


@dataclass
class Table:
    title: str
    first_column: str
    rows: list[Row]  # newest first
    longest_km: float  # what a full bar means


@dataclass
class Zone2Row:
    """One week or month of the zone 2 tables: the running, and how the time split by zone."""

    label: str  # "16–22 Nov", or "November 2026"
    note: str  # "so far", "no data" or "from 27 Sep" (where our data starts), otherwise empty
    runs: str
    distance: str
    run_time: str  # the time of the runs only: cross-training is never in it
    zone2: str  # time in zone 2, or a dash
    zone2_share: str  # "42%", or a dash
    easy: str  # zones 1 and 2 together, as a share
    zone3: str  # zone 3 as a share
    zone4_up: str  # zones 4 and 5 together, as a share
    # The stacked bar: (share of the bar from 0 to 100, colour class) for zone 1, 2, 3 and 4+.
    # Empty when the period has no zone times.
    segments: list[tuple[float, str]]
    bar_label: str  # what a screen reader says for the bar
    coverage: str  # "11 of 13 runs" when only some runs have zone times, otherwise empty
    series_break: str  # says so when the zones moved during this period, otherwise empty
    no_data: bool = False


@dataclass
class Zone2Table:
    title: str
    first_column: str
    rows: list[Zone2Row]  # newest first


@dataclass
class MetricTile:
    """One figure on its own: time in zone 2, or the climb, for a month."""

    title: str  # "Zone 2, this month"
    note: str  # "so far" while the month is still going
    value: str  # "5:42:10" or "1017 m", or a dash when there is nothing to show
    detail: str  # a short line under it


@dataclass
class Dashboard:
    tiles: list[tuple[str, Row]]  # "This week", "Last week", "This month", "Last month"
    metric_tiles: list[MetricTile]  # zone 2 and climb, this month and last: eight tiles in all
    weeks: Table
    months: Table
    zone2_weeks: Zone2Table  # how each of the last 12 weeks split between the zones
    zone2_months: Zone2Table  # and each of the last 12 months
    has_runs: bool  # false when there is nothing to show yet


def build(conn: sqlite3.Connection, today: date) -> Dashboard:
    week_start = rollups.monday_of(today) - timedelta(weeks=WEEKS_SHOWN - 1)
    month_start = _months_back(today.replace(day=1), MONTHS_SHOWN - 1)
    rows = rollups.load_activities(conn, min(week_start, month_start), today)
    weeks = rollups.weeks(rows, week_start, today)
    months = rollups.months(rows, month_start, today)
    first_day = _first_activity_day(conn)
    breaks = _series_breaks(conn)

    def label_of_month(period: PeriodTotals) -> str:
        return f"{period.first_day:%B %Y}"

    week_rows = [_row(period, _week_label(period), first_day) for period in reversed(weeks)]
    month_rows = [_row(period, label_of_month(period), first_day) for period in reversed(months)]
    return Dashboard(
        tiles=[
            ("This week", week_rows[0]),
            ("Last week", week_rows[1]),
            ("This month", month_rows[0]),
            ("Last month", month_rows[1]),
        ],
        metric_tiles=[
            _zone2_tile("Zone 2, this month", months[-1], first_day),
            _zone2_tile("Zone 2, last month", months[-2], first_day),
            _climb_tile("Climb, this month", months[-1], first_day),
            _climb_tile("Climb, last month", months[-2], first_day),
        ],
        weeks=Table("Weeks", "Week", week_rows, _longest(week_rows)),
        months=Table("Months", "Month", month_rows, _longest(month_rows)),
        zone2_weeks=Zone2Table(
            f"Zone 2, last {WEEKS_SHOWN} weeks",
            "Week",
            [_zone2_row(p, _week_label(p), first_day, breaks) for p in reversed(weeks)],
        ),
        zone2_months=Zone2Table(
            f"Zone 2, last {MONTHS_SHOWN} months",
            "Month",
            [_zone2_row(p, label_of_month(p), first_day, breaks) for p in reversed(months)],
        ),
        has_runs=any(period.runs for period in [*weeks, *months]),
    )


# ---------------------------------------------------------------- what we have data for


def _first_activity_day(conn: sqlite3.Connection) -> date | None:
    """The date of the earliest activity we hold: before it, we know nothing, not even "no runs"."""
    first = conn.execute("SELECT MIN(local_date) FROM activities").fetchone()[0]
    return date.fromisoformat(first) if first else None


def _no_data(period: PeriodTotals, first_day: date | None) -> bool:
    """Is this period entirely before the first activity we hold?"""
    return first_day is not None and period.last_day < first_day


def _note(period: PeriodTotals, first_day: date | None) -> str:
    """The small note beside a period's name: no data, where our data starts, or so far."""
    if _no_data(period, first_day):
        return "no data"
    parts = []
    if first_day is not None and period.first_day < first_day <= period.last_day:
        parts.append(f"from {first_day.day} {first_day:%b}")  # the start of what we hold
    if period.cut_end:
        parts.append("so far")
    return ", ".join(parts)


def _series_breaks(conn: sqlite3.Connection) -> list[SeriesBreak]:
    """Where the heart rate zones moved between runs, found from the boundaries each run kept."""
    rows = conn.execute(
        f"SELECT local_date, {', '.join(BOUNDARY_COLUMNS)} FROM activities"
        f" WHERE is_run = 1 AND {BOUNDARY_COLUMNS[0]} IS NOT NULL ORDER BY start_time_utc"
    )
    runs = []
    for row in rows:
        ranges = ranges_from_boundaries([row[column] for column in BOUNDARY_COLUMNS])
        if ranges is not None:
            runs.append((date.fromisoformat(row["local_date"]), ranges))
    return find_series_breaks(runs)


# ---------------------------------------------------------------- the weeks and months tables


def _row(period: PeriodTotals, label: str, first_day: date | None) -> Row:
    note = _note(period, first_day)
    if _no_data(period, first_day):
        return Row(label, note, "–", "–", 0.0, "–", "–", "–", "", no_data=True)
    other = (
        f"{period.other_activities} other · {format_duration(period.other_duration_s)}"
        if period.other_activities
        else ""
    )
    return Row(
        label=label,
        note=note,
        runs=str(period.runs),
        distance=f"{period.distance_m / 1000:.1f} km",
        kilometres=round(period.distance_m / 1000, 1),
        time=format_duration(period.duration_s) if period.runs else "–",
        pace=format_pace(period.distance_m, period.duration_s) if period.runs else "–",
        climb=f"{period.climb_m:.0f} m" if period.climb_m else "–",
        other=other,
    )


# ---------------------------------------------------------------- time in the zones


def _zone_base(period: PeriodTotals) -> float | None:
    """The time that a share of zone time is a share of: the runs that have zone times.

    A run with no zone times is left out of both sides, so it can't pull a share down. None when
    no run of the period has zone times. Never less than the time in the five zones, so the
    shares can't add up to more than 100%.
    """
    if not period.has_zones:
        return None
    base = max(period.zone_run_s, sum(period.zone_s))
    return base or None


def _zone2_percent(period: PeriodTotals) -> float | None:
    """Time in zone 2 as a share of the time of the runs that have zone times, 0 to 100."""
    base = _zone_base(period)
    return None if base is None else period.zone_s[1] / base * 100


def _zone2_row(
    period: PeriodTotals, label: str, first_day: date | None, breaks: list[SeriesBreak]
) -> Zone2Row:
    """A week or month for the zone 2 tables.

    Beside the time in zone 2 it shows easy running (zones 1 and 2 together), zone 3 and zones 4
    and up, as shares of run time, because zone 3 is useful base work too and zone 2 on its own is
    not a target. The run time is the runs only. Shares are worked out over the runs that have zone
    times, and the row says how many that was when it isn't all of them.
    """
    note = _note(period, first_day)
    if _no_data(period, first_day):
        return Zone2Row(label, note, "–", "–", "–", "–", "–", "–", "–", "–", [], "", "", "", True)

    base = _zone_base(period)
    if period.runs and not period.has_zones:
        coverage = "no zone times"
    elif period.has_zones and period.zone_runs < period.runs:
        coverage = f"{period.zone_runs} of {period.runs} runs"
    else:
        coverage = ""

    zone1, zone2, zone3, zone4, zone5 = period.zone_s
    segments: list[tuple[float, str]] = []
    easy = zone3_share = zone4_up = zone2_share = "–"
    bar_label = ""
    if base is not None:
        percent = {name: seconds / base * 100 for name, seconds in (
            ("z1", zone1), ("z2", zone2), ("z3", zone3), ("z45", zone4 + zone5)
        )}  # fmt: skip
        zone2_share = f"{percent['z2']:.0f}%"
        easy = f"{percent['z1'] + percent['z2']:.0f}%"
        zone3_share = f"{percent['z3']:.0f}%"
        zone4_up = f"{percent['z45']:.0f}%"
        segments = [
            (percent["z1"], "zone-1"),
            (percent["z2"], "zone-2"),
            (percent["z3"], "zone-3"),
            (percent["z45"], "zone-4"),
        ]
        bar_label = (
            f"Easy {easy} (zone 2 {zone2_share}), zone 3 {zone3_share}, zones 4 and 5 {zone4_up}"
        )

    return Zone2Row(
        label=label,
        note=note,
        runs=str(period.runs),
        distance=f"{period.distance_m / 1000:.1f} km",
        run_time=format_duration(period.duration_s) if period.runs else "–",
        zone2=format_duration(zone2) if base is not None else "–",
        zone2_share=zone2_share,
        easy=easy,
        zone3=zone3_share,
        zone4_up=zone4_up,
        segments=segments,
        bar_label=bar_label,
        coverage=coverage,
        series_break="; ".join(
            _describe_break(found)
            for found in breaks
            if period.counted_from <= found.day <= period.counted_to
        ),
    )


def _describe_break(found: SeriesBreak) -> str:
    return (
        f"Zones changed {found.day.day} {found.day:%b}: zone 2 was "
        f"{_span(found.zone2_before)}, now {_span(found.zone2_after)}. "
        "Shares either side of this line use different zones."
    )


def _span(zone: ZoneRange) -> str:
    return f"{zone.low_bpm}–{zone.high_bpm} bpm"


def _zone2_tile(title: str, period: PeriodTotals, first_day: date | None) -> MetricTile:
    """Time in zone 2, added up over the month's runs that have zone times.

    A run with no zone times is left out, never counted as none, and the tile says how many runs
    that was. Its share is of the time of the runs that have zone times.
    """
    note = _note(period, first_day)
    if _no_data(period, first_day):
        return MetricTile(title, note, "–", "no data")
    if not period.has_zones:
        return MetricTile(title, note, "–", "no zone times" if period.runs else "no runs")
    zone2 = period.zone_s[1]
    percent = _zone2_percent(period)
    detail = f"{percent:.0f}% of run time" if percent is not None else ""
    if period.zone_runs < period.runs:
        detail += f" · {period.zone_runs} of {period.runs} runs"
    return MetricTile(title, note, format_duration(zone2), detail)


def _climb_tile(title: str, period: PeriodTotals, first_day: date | None) -> MetricTile:
    note = _note(period, first_day)
    if _no_data(period, first_day):
        return MetricTile(title, note, "–", "no data")
    if not period.climb_m:
        return MetricTile(title, note, "–", "no climb recorded" if period.runs else "no runs")
    return MetricTile(
        title, note, f"{period.climb_m:.0f} m", f"over {period.distance_m / 1000:.1f} km"
    )


def _week_label(period: PeriodTotals) -> str:
    first, last = period.first_day, period.last_day
    if first.month == last.month:
        return f"{first.day}–{last.day} {last:%b}"
    return f"{first.day} {first:%b} – {last.day} {last:%b}"


def _longest(rows: list[Row]) -> float:
    return max([row.kilometres for row in rows] + [1.0])  # never a bar of zero length to scale by


def _months_back(first_of_month: date, months: int) -> date:
    year, month = divmod(first_of_month.year * 12 + first_of_month.month - 1 - months, 12)
    return date(year, month + 1, 1)
