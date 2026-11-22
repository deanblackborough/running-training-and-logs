"""Weekly and monthly totals. One place, so the export pack and the main page always agree (D19).

Weeks run Monday to Sunday and months are calendar months, both by each activity's local date.
A period that is cut short is never padded or scaled up: the week still in progress, or the first
week of an export that starts mid-week, counts only the days in the range asked for, and says so
(`cut_start` and `cut_end`).

Everything here is plain arithmetic over rows already read from the database, so the functions
that add things up can be tested without one. A missing value (NULL) is skipped, never counted
as zero. The run/walk split and the zone times are only added up over the runs that have them,
and the totals say how many that was (`split_runs` and `zone_runs`), so a total that covers only
some of the runs can be shown as such.
"""

import calendar
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

ZONES = 5

# Standing still for less than this is left out of the text. Every run has a few seconds of it.
MIN_STANDING_S = 15

# Every column the totals need. Named, never SELECT *, like the rest of the export code.
_COLUMNS = (
    "garmin_activity_id, local_date, is_run, distance_m, duration_s, elev_gain_m, avg_hr,"
    " zone1_s, zone2_s, zone3_s, zone4_s, zone5_s, run_s, walk_s, stand_s,"
    " run_distance_m, walk_distance_m"
)


@dataclass(frozen=True)
class PeriodTotals:
    first_day: date  # the period's own first day: a Monday, or the 1st of a month
    last_day: date  # and its last: a Sunday, or the last day of the month
    counted_from: date  # the part of it that was asked for
    counted_to: date
    runs: int
    distance_m: float
    duration_s: float
    climb_m: float
    avg_hr: int | None  # the runs' average heart rates, weighted by how long each run was
    split_runs: int  # runs that have the run/walk split
    run_s: float  # time running, walking and standing: only over the runs that have the split
    walk_s: float
    stand_s: float
    run_distance_m: float
    walk_distance_m: float
    zone_runs: int  # runs that have their time in zones
    zone_s: tuple[float, ...]  # seconds in zones 1 to 5, only over the runs that have them
    zone_run_s: float  # how long those runs lasted in all, for a zone's share of their time
    other_activities: int  # cross-training: anything that isn't a run
    other_duration_s: float

    @property
    def cut_start(self) -> bool:
        return self.counted_from > self.first_day

    @property
    def cut_end(self) -> bool:
        return self.counted_to < self.last_day

    @property
    def has_split(self) -> bool:
        return self.split_runs > 0

    @property
    def has_zones(self) -> bool:
        return self.zone_runs > 0


def load_activities(conn: sqlite3.Connection, start: date, end: date) -> list[sqlite3.Row]:
    """Every activity (runs and others) from `start` to `end`, oldest first."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM activities WHERE local_date BETWEEN ? AND ?"
        " ORDER BY start_time_utc",
        (start.isoformat(), end.isoformat()),
    ).fetchall()


def weeks(rows: Iterable[sqlite3.Row], start: date, end: date) -> list[PeriodTotals]:
    """Each Monday-to-Sunday week that touches `start` to `end`, oldest first, empty ones too."""
    return _periods(rows, start, end, week_bounds)


def months(rows: Iterable[sqlite3.Row], start: date, end: date) -> list[PeriodTotals]:
    """Each calendar month that touches `start` to `end`, oldest first, empty ones too."""
    return _periods(rows, start, end, month_bounds)


def totals(rows: Iterable[sqlite3.Row], start: date, end: date) -> PeriodTotals:
    """One total for the whole of `start` to `end`, however many weeks that covers."""
    return _summarise(start, end, start, end, list(rows))


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_bounds(day: date) -> tuple[date, date]:
    monday = monday_of(day)
    return monday, monday + timedelta(days=6)


def month_bounds(day: date) -> tuple[date, date]:
    return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])


# ---------------------------------------------------------------- working it out


def _periods(
    rows: Iterable[sqlite3.Row],
    start: date,
    end: date,
    bounds: Callable[[date], tuple[date, date]],
) -> list[PeriodTotals]:
    rows = list(rows)
    result = []
    first, last = bounds(start)
    while first <= end:
        counted_from, counted_to = max(first, start), min(last, end)
        inside = [
            row
            for row in rows
            if counted_from.isoformat() <= row["local_date"] <= counted_to.isoformat()
        ]
        result.append(_summarise(first, last, counted_from, counted_to, inside))
        first, last = bounds(last + timedelta(days=1))
    return result


def _summarise(
    first_day: date, last_day: date, counted_from: date, counted_to: date, rows: list[sqlite3.Row]
) -> PeriodTotals:
    runs = [row for row in rows if row["is_run"]]
    others = [row for row in rows if not row["is_run"]]
    with_split = [row for row in runs if row["run_s"] is not None]
    with_zones = [row for row in runs if row["zone1_s"] is not None]
    return PeriodTotals(
        first_day=first_day,
        last_day=last_day,
        counted_from=counted_from,
        counted_to=counted_to,
        runs=len(runs),
        distance_m=_sum(runs, "distance_m"),
        duration_s=_sum(runs, "duration_s"),
        climb_m=_sum(runs, "elev_gain_m"),
        avg_hr=_weighted_heart_rate(runs),
        split_runs=len(with_split),
        run_s=_sum(with_split, "run_s"),
        walk_s=_sum(with_split, "walk_s"),
        stand_s=_sum(with_split, "stand_s"),
        run_distance_m=_sum(with_split, "run_distance_m"),
        walk_distance_m=_sum(with_split, "walk_distance_m"),
        zone_runs=len(with_zones),
        zone_s=tuple(_sum(with_zones, f"zone{number}_s") for number in range(1, ZONES + 1)),
        zone_run_s=_sum(with_zones, "duration_s"),
        other_activities=len(others),
        other_duration_s=_sum(others, "duration_s"),
    )


def _sum(rows: list[sqlite3.Row], column: str) -> float:
    return sum(row[column] or 0 for row in rows)


def _weighted_heart_rate(runs: list[sqlite3.Row]) -> int | None:
    """The average of the runs' average heart rates, each counted for as long as the run lasted."""
    measured = [row for row in runs if row["avg_hr"] is not None and (row["duration_s"] or 0) > 0]
    seconds = sum(row["duration_s"] for row in measured)
    if not measured or seconds <= 0:
        return None
    return round(sum(row["avg_hr"] * row["duration_s"] for row in measured) / seconds)
