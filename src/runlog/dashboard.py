"""The totals at the top of the main page: this week, last week, this month, last month, and a
table of the recent weeks and months.

The adding up is done by `rollups`, the same code the export pack uses for its weeks, so a week's
totals are the same in both places. Only runs are counted (D21). Other activities (cross-training)
show as a separate time beside them. This module only turns the figures into display text.
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from runlog import rollups
from runlog.formatting import format_duration, format_pace
from runlog.rollups import PeriodTotals

WEEKS_SHOWN = 12  # the same number of rows as the months table, so the two line up
MONTHS_SHOWN = 12


@dataclass
class Row:
    """One week or month, as display text, with its distance as a number for the bar."""

    label: str  # "16–22 Nov", or "November 2026"
    note: str  # "so far" while the period is still going, otherwise empty
    runs: str
    distance: str
    kilometres: float
    time: str
    pace: str
    climb: str
    other: str  # cross-training, like "2 other · 1:10:00"


@dataclass
class Table:
    title: str
    first_column: str
    rows: list[Row]  # newest first
    longest_km: float  # what a full bar means


@dataclass
class Zone2Row:
    """One week or month of the zone 2 tables: time in zone 2, the total, and the share."""

    label: str  # "16–22 Nov", or "November 2026"
    note: str  # "so far" while the period is still going, otherwise empty
    zone2: str  # time in zone 2, or a dash
    total: str  # all the period's running time, or a dash when there were no runs
    share: str  # "43%", or a dash when there is nothing to work it out from
    percent: float  # the share as a number from 0 to 100, for the bar
    coverage: str  # "11 of 13 runs" when only some runs have zone times, otherwise empty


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
    zone2_weeks: Zone2Table  # time in zone 2 for each of the last 12 weeks
    zone2_months: Zone2Table  # and for each of the last 12 months
    has_runs: bool  # false when there is nothing to show yet


def build(conn: sqlite3.Connection, today: date) -> Dashboard:
    week_start = rollups.monday_of(today) - timedelta(weeks=WEEKS_SHOWN - 1)
    month_start = _months_back(today.replace(day=1), MONTHS_SHOWN - 1)
    rows = rollups.load_activities(conn, min(week_start, month_start), today)
    weeks = rollups.weeks(rows, week_start, today)
    months = rollups.months(rows, month_start, today)

    week_rows = [_row(period, _week_label(period)) for period in reversed(weeks)]
    month_rows = [_row(period, f"{period.first_day:%B %Y}") for period in reversed(months)]
    return Dashboard(
        tiles=[
            ("This week", week_rows[0]),
            ("Last week", week_rows[1]),
            ("This month", month_rows[0]),
            ("Last month", month_rows[1]),
        ],
        metric_tiles=[
            _zone2_tile("Zone 2, this month", months[-1]),
            _zone2_tile("Zone 2, last month", months[-2]),
            _climb_tile("Climb, this month", months[-1]),
            _climb_tile("Climb, last month", months[-2]),
        ],
        weeks=Table("Weeks", "Week", week_rows, _longest(week_rows)),
        months=Table("Months", "Month", month_rows, _longest(month_rows)),
        zone2_weeks=Zone2Table(
            f"Zone 2, last {WEEKS_SHOWN} weeks",
            "Week",
            [_zone2_row(period, _week_label(period)) for period in reversed(weeks)],
        ),
        zone2_months=Zone2Table(
            f"Zone 2, last {MONTHS_SHOWN} months",
            "Month",
            [_zone2_row(period, f"{period.first_day:%B %Y}") for period in reversed(months)],
        ),
        has_runs=any(period.runs for period in [*weeks, *months]),
    )


def _row(period: PeriodTotals, label: str) -> Row:
    other = (
        f"{period.other_activities} other · {format_duration(period.other_duration_s)}"
        if period.other_activities
        else ""
    )
    return Row(
        label=label,
        note="so far" if period.cut_end else "",
        runs=str(period.runs),
        distance=f"{period.distance_m / 1000:.1f} km",
        kilometres=round(period.distance_m / 1000, 1),
        time=format_duration(period.duration_s) if period.runs else "–",
        pace=format_pace(period.distance_m, period.duration_s) if period.runs else "–",
        climb=f"{period.climb_m:.0f} m" if period.climb_m else "–",
        other=other,
    )


def _zone2_percent(period: PeriodTotals) -> float | None:
    """Time in zone 2 as a share of the time of the runs that have zone times, 0 to 100.

    A run with no zone times is left out of both sides, so it can't pull the share down. None
    when no run of the period has zone times.
    """
    if not period.has_zones or not period.zone_run_s:
        return None
    return period.zone_s[1] / period.zone_run_s * 100


def _zone2_row(period: PeriodTotals, label: str) -> Zone2Row:
    """A week or month for the zone 2 tables.

    The total is all of the period's running time, as in the other tables. The share is worked
    out over the runs that have zone times, and the row says how many that was when it isn't all
    of them.
    """
    percent = _zone2_percent(period)
    if period.runs and not period.has_zones:
        coverage = "no zone times"
    elif period.has_zones and period.zone_runs < period.runs:
        coverage = f"{period.zone_runs} of {period.runs} runs"
    else:
        coverage = ""
    return Zone2Row(
        label=label,
        note="so far" if period.cut_end else "",
        zone2=format_duration(period.zone_s[1]) if period.has_zones else "–",
        total=format_duration(period.duration_s) if period.runs else "–",
        share="–" if percent is None else f"{percent:.0f}%",
        percent=percent or 0.0,
        coverage=coverage,
    )


def _zone2_tile(title: str, period: PeriodTotals) -> MetricTile:
    """Time in zone 2, added up over the month's runs that have zone times.

    A run with no zone times is left out, never counted as none, and the tile says how many runs
    that was. Its share is of the time of the runs that have zone times.
    """
    note = "so far" if period.cut_end else ""
    if not period.has_zones:
        return MetricTile(title, note, "–", "no zone times" if period.runs else "no runs")
    zone2 = period.zone_s[1]
    percent = _zone2_percent(period)
    detail = f"{percent:.0f}% of run time" if percent is not None else ""
    if period.zone_runs < period.runs:
        detail += f" · {period.zone_runs} of {period.runs} runs"
    return MetricTile(title, note, format_duration(zone2), detail)


def _climb_tile(title: str, period: PeriodTotals) -> MetricTile:
    note = "so far" if period.cut_end else ""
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
