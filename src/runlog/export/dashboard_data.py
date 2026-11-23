"""The dashboard's tables as plain numbers, to take out of the app (plan M6b).

The main page shows twelve weeks, twelve months and every year as display text. Here the same
tables cover the whole history, as numbers: ISO dates, metres, seconds, counts and percentages,
nothing that needs reading back from text. Weeks and months come from `rollups`, the code that
adds up the main page and the export pack (D19), and the zone shares come from the same
`PeriodTotals` the dashboard uses, so a figure here is the figure on the page. A test says so.

Only totals leave the database: no names, places, ids, GPS, and nothing the runner typed (D14).

Periods before the first activity we hold are not listed at all (the page shows them as "no
data"). A period that is still going, or that our data starts part-way through, says so in its
flags instead of looking like a short week.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from runlog import dashboard, rollups
from runlog.formatting import MIN_DISTANCE_FOR_PACE_M
from runlog.rollups import PeriodTotals

SCHEMA_VERSION = 1
MAX_LAST = 1000  # "the last N" periods or zone changes: more than any history there will be

# The tables, in the order they are listed. The key is the name used in file names and on the
# command line, and the title is what the page calls it.
TABLES = {
    "weeks": "Weeks",
    "months": "Months",
    "years": "Years",
    "easy_weeks": "Easy by week",
    "easy_months": "Easy by month",
    "easy_years": "Easy by year",
    "zone_changes": "Zone changes",
}

# What each column holds, so a file explains itself. Units are in the name where they could be
# mistaken: _m is metres, _s is seconds, _pct is a percentage from 0 to 100.
COLUMNS: dict[str, str] = {
    "start": "first day of the period (a Monday, the 1st of a month, or 1 January)",
    "end": "last day of the period",
    "so_far": "true while the period is still going: only the days up to today are counted",
    "data_from": "set when the days counted start after the period does: our data begins on this "
    "date, or you asked for 'since' this date",
    "runs": "number of runs (other activities are never in these figures)",
    "distance_m": "distance of the runs, in metres",
    "duration_s": "time of the runs, in seconds",
    "pace_s_per_km": "average pace of the runs, in seconds per kilometre",
    "climb_m": "total climb of the runs, in metres",
    "avg_hr": "average heart rate of the runs, in beats per minute, weighted by run time",
    "other_activities": "cross-training: number of activities that are not runs",
    "other_duration_s": "cross-training: their time, in seconds",
    "zone_runs": "number of runs that have zone times (the zone figures cover only these)",
    "below_zone1_s": "seconds below zone 1, over the runs that have zone times",
    "zone1_s": "seconds in zone 1",
    "zone2_s": "seconds in zone 2",
    "zone3_s": "seconds in zone 3",
    "zone4_s": "seconds in zone 4",
    "zone5_s": "seconds in zone 5",
    "no_reading_s": "seconds with no heart rate reading, in no zone and in no percentage",
    "easy_s": "seconds easy: everything below the top of zone 2 (below zone 1, zone 1 and zone 2)",
    "easy_pct": "easy, as a percentage of the time with a heart rate reading",
    "zone2_pct": "zone 2, as a percentage of the time with a heart rate reading",
    "zone3_pct": "zone 3, as a percentage of the time with a heart rate reading",
    "zone4_up_pct": "zones 4 and 5 together, as a percentage of the time with a heart rate reading",
    "zone_changes": "how many times the heart rate zones moved during the period",
    "date": "the date of the first run with the new zones",
    "zone2_before_low_bpm": "lowest heart rate of zone 2 before the change",
    "zone2_before_high_bpm": "highest heart rate of zone 2 before the change",
    "zone2_after_low_bpm": "lowest heart rate of zone 2 after the change",
    "zone2_after_high_bpm": "highest heart rate of zone 2 after the change",
}

_PERIOD = ("start", "end", "so_far", "data_from")
_TOTALS_COLUMNS = (
    *_PERIOD,
    "runs",
    "distance_m",
    "duration_s",
    "pace_s_per_km",
    "climb_m",
    "avg_hr",
    "other_activities",
    "other_duration_s",
)
_ZONE_COLUMNS = (
    *_PERIOD,
    "runs",
    "distance_m",
    "duration_s",
    "zone_runs",
    "below_zone1_s",
    "zone1_s",
    "zone2_s",
    "zone3_s",
    "zone4_s",
    "zone5_s",
    "no_reading_s",
    "easy_s",
    "easy_pct",
    "zone2_pct",
    "zone3_pct",
    "zone4_up_pct",
    "zone_changes",
)
_CHANGE_COLUMNS = (
    "date",
    "zone2_before_low_bpm",
    "zone2_before_high_bpm",
    "zone2_after_low_bpm",
    "zone2_after_high_bpm",
)
TABLE_COLUMNS = {
    "weeks": _TOTALS_COLUMNS,
    "months": _TOTALS_COLUMNS,
    "years": _TOTALS_COLUMNS,
    "easy_weeks": _ZONE_COLUMNS,
    "easy_months": _ZONE_COLUMNS,
    "easy_years": _ZONE_COLUMNS,
    "zone_changes": _CHANGE_COLUMNS,
}


@dataclass(frozen=True)
class Scope:
    """How much history to take: all of it, everything since a date, or the last N periods."""

    kind: str = "all"  # "all", "since" or "last"
    since: date | None = None
    last: int | None = None

    def label(self) -> str:
        if self.kind == "since" and self.since:
            return f"since {self.since.isoformat()}"
        if self.kind == "last" and self.last:
            return f"the last {self.last} periods of each table"
        return "the whole history"


@dataclass
class DataTable:
    name: str
    title: str
    columns: tuple[str, ...]
    rows: list[dict[str, Any]] = field(default_factory=list)  # oldest first


@dataclass
class DashboardData:
    generated_on: date
    scope: Scope
    tables: list[DataTable]


def check_scope(scope: Scope, today: date) -> None:
    """Raises ValueError, in words for the person, when the scope makes no sense."""
    if scope.kind == "since":
        if scope.since is None:
            raise ValueError("Enter a date to start from, for example 2026-01-01.")
        if scope.since > today:
            raise ValueError("That date is in the future.")
    elif scope.kind == "last":
        if scope.last is None or not 1 <= scope.last <= MAX_LAST:
            raise ValueError(f"Choose a number from 1 to {MAX_LAST}.")
    elif scope.kind != "all":
        raise ValueError("Choose the whole history, a start date, or the last few.")


def check_tables(names: list[str]) -> list[str]:
    """The table names in their usual order, or ValueError for an unknown or empty choice."""
    unknown = [name for name in names if name not in TABLES]
    if unknown:
        raise ValueError(f"No such table: {unknown[0]}. The tables are: {', '.join(TABLES)}.")
    if not names:
        raise ValueError("Choose at least one table.")
    return [name for name in TABLES if name in names]


def build(
    conn: sqlite3.Connection, names: list[str], today: date, scope: Scope | None = None
) -> DashboardData:
    """The chosen tables over the chosen part of the history, as numbers."""
    scope = scope or Scope()
    check_scope(scope, today)
    names = check_tables(names)
    first_day = dashboard.first_activity_day(conn)
    tables = [_empty(name) for name in names]
    if first_day is None:
        return DashboardData(today, scope, tables)

    start = max(scope.since, first_day) if scope.kind == "since" and scope.since else first_day
    rows = rollups.load_activities(conn, start, today)
    breaks = dashboard.series_breaks(conn)
    for table in tables:
        if table.name == "zone_changes":
            table.rows = _zone_changes(breaks, scope)
            continue
        periods = _periods(table.name, rows, start, today)
        if scope.kind == "last" and scope.last:
            periods = periods[-scope.last :]
        with_breaks = table.name.startswith("easy_")
        table.rows = [
            (_zone_row if with_breaks else _totals_row)(period, first_day, breaks)
            for period in periods
        ]
    return DashboardData(today, scope, tables)


def _empty(name: str) -> DataTable:
    return DataTable(name, TABLES[name], TABLE_COLUMNS[name])


def _periods(name: str, rows: list, start: date, today: date) -> list[PeriodTotals]:
    if name.endswith("weeks"):
        return rollups.weeks(rows, start, today)
    if name.endswith("months"):
        return rollups.months(rows, start, today)
    return rollups.years(rows, start, today)


# ---------------------------------------------------------------- one row


def _period_fields(period: PeriodTotals, first_day: date) -> dict[str, Any]:
    """The dates and the flags that every period table starts with."""
    counted_from = max(period.counted_from, first_day)  # nothing before our first activity
    return {
        "start": period.first_day.isoformat(),
        "end": period.last_day.isoformat(),
        "so_far": period.cut_end,
        "data_from": counted_from.isoformat() if counted_from > period.first_day else None,
    }


def _totals_row(period: PeriodTotals, first_day: date, _breaks: list) -> dict[str, Any]:
    pace = None
    if period.runs and period.distance_m >= MIN_DISTANCE_FOR_PACE_M and period.duration_s > 0:
        pace = round(period.duration_s / (period.distance_m / 1000))
    return {
        **_period_fields(period, first_day),
        "runs": period.runs,
        "distance_m": round(float(period.distance_m), 1),
        "duration_s": round(period.duration_s),
        "pace_s_per_km": pace,
        "climb_m": round(period.climb_m),
        "avg_hr": period.avg_hr,
        "other_activities": period.other_activities,
        "other_duration_s": round(period.other_duration_s),
    }


def _zone_row(period: PeriodTotals, first_day: date, breaks: list) -> dict[str, Any]:
    row: dict[str, Any] = {
        **_period_fields(period, first_day),
        "runs": period.runs,
        "distance_m": round(float(period.distance_m), 1),
        "duration_s": round(period.duration_s),
        "zone_runs": period.zone_runs,
    }
    shares = dict.fromkeys(("easy_pct", "zone2_pct", "zone3_pct", "zone4_up_pct"))
    seconds: dict[str, Any] = dict.fromkeys(
        ("below_zone1_s", "zone1_s", "zone2_s", "zone3_s", "zone4_s", "zone5_s", "no_reading_s")
    )
    easy_s = None
    if period.has_zones and period.zone_measured_s > 0:
        seconds = {
            "below_zone1_s": round(period.zone_below_s),
            **{f"zone{n}_s": round(period.zone_s[n - 1]) for n in range(1, 6)},
            "no_reading_s": round(period.zone_no_reading_s),
        }
        easy_s = round(period.easy_s)
        shares = {
            "easy_pct": _percent(period, period.easy_s),
            "zone2_pct": _percent(period, period.zone_s[1]),
            "zone3_pct": _percent(period, period.zone_s[2]),
            "zone4_up_pct": _percent(period, period.zone_s[3] + period.zone_s[4]),
        }
    row.update(seconds)
    row["easy_s"] = easy_s
    row.update(shares)
    row["zone_changes"] = sum(
        1 for found in breaks if period.counted_from <= found.day <= period.counted_to
    )
    return {column: row[column] for column in _ZONE_COLUMNS}


def _percent(period: PeriodTotals, seconds: float) -> float | None:
    share = period.zone_percent(seconds)
    return None if share is None else round(share, 1)


def _zone_changes(breaks: list, scope: Scope) -> list[dict[str, Any]]:
    """Each time the zones moved, oldest first: where the shares either side can't be compared."""
    if scope.kind == "since" and scope.since:
        breaks = [found for found in breaks if found.day >= scope.since]
    if scope.kind == "last" and scope.last:
        breaks = breaks[-scope.last :]
    return [
        {
            "date": found.day.isoformat(),
            "zone2_before_low_bpm": found.zone2_before.low_bpm,
            "zone2_before_high_bpm": found.zone2_before.high_bpm,
            "zone2_after_low_bpm": found.zone2_after.low_bpm,
            "zone2_after_high_bpm": found.zone2_after.high_bpm,
        }
        for found in breaks
    ]
