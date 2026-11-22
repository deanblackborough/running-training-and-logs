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

WEEKS_SHOWN = 8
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
class Dashboard:
    tiles: list[tuple[str, Row]]  # "This week", "Last week", "This month", "Last month"
    weeks: Table
    months: Table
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
        weeks=Table("Weeks", "Week", week_rows, _longest(week_rows)),
        months=Table("Months", "Month", month_rows, _longest(month_rows)),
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
