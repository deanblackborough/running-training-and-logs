"""The totals at the top of the main page: this week, last week, this month, last month, this
year and last year, tables of the recent weeks and months, and Easy tables (the last weeks, the
last months and every year) that show how much of the running was easy and how the rest split
between the heart rate zones.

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
    link: str = ""  # the list of this period's runs, or empty when there are none to list


@dataclass
class Table:
    title: str
    first_column: str
    rows: list[Row]  # newest first
    longest_km: float  # what a full bar means


@dataclass
class EasyRow:
    """One week, month or year of the Easy tables: the running, and how the time split by zone."""

    label: str  # "16–22 Nov", or "November 2026"
    note: str  # "so far", "no data" or "from 27 Sep" (where our data starts), otherwise empty
    runs: str
    distance: str
    run_time: str  # the time of the runs only: cross-training is never in it
    easy: str  # time easy: everything below the top of zone 2 (D31), or a dash
    easy_share: str  # "56%", or a dash
    zone3: str  # zone 3 as a share
    zone4_up: str  # zones 4 and 5 together, as a share
    # The stacked bar: (share of the bar from 0 to 100, colour class) for below zone 1 and zone 1
    # together (grey), zone 2 (blue), zone 3 and zones 4 and up. The grey and the blue are easy.
    # Empty when the period has no zone times.
    segments: list[tuple[float, str]]
    bar_label: str  # what a screen reader says for the bar
    coverage: str  # "11 of 13 runs" when only some runs have zone times, otherwise empty
    series_break: str  # says so when the zones moved during this period, otherwise empty
    no_data: bool = False
    link: str = ""  # the list of this period's runs, or empty when there are none to list


@dataclass
class EasyTable:
    title: str
    first_column: str
    rows: list[EasyRow]  # newest first


@dataclass
class MetricTile:
    """One figure on its own: time easy, or the climb, for a month."""

    title: str  # "Easy, this month"
    note: str  # "so far" while the month is still going
    value: str  # "5:42:10" or "1017 m", or a dash when there is nothing to show
    detail: str  # a short line under it
    link: str = ""  # the month's runs, or empty when there are none


@dataclass
class Dashboard:
    # "This week", "Last week", "This month", "Last month", "This year" and "Last year"
    tiles: list[tuple[str, Row]]
    metric_tiles: list[MetricTile]  # time easy and climb, this month and last
    weeks: Table
    months: Table
    easy_weeks: EasyTable  # how each of the last 12 weeks split between the zones
    easy_months: EasyTable  # and each of the last 12 months
    easy_years: EasyTable  # and each calendar year from the first activity we hold
    has_runs: bool  # false when there is nothing to show yet


def build(conn: sqlite3.Connection, today: date) -> Dashboard:
    week_start = rollups.monday_of(today) - timedelta(weeks=WEEKS_SHOWN - 1)
    month_start = months_back(today.replace(day=1), MONTHS_SHOWN - 1)
    first_day = first_activity_day(conn)
    first_run = first_run_day(conn)
    # The by-year table starts with the year of the first run: the years before it hold no running,
    # and a row of zeros there would read as if running was missing. The two year boxes always
    # cover this year and last, so the rows are loaded from the start of last year at the latest.
    year_start = date((first_run or today).year, 1, 1)
    boxes_start = date(today.year - 1, 1, 1)
    rows = rollups.load_activities(
        conn, min(week_start, month_start, year_start, boxes_start), today
    )
    weeks = rollups.weeks(rows, week_start, today)
    months = rollups.months(rows, month_start, today)
    years = rollups.years(rows, year_start, today) if first_run else []  # no runs, no years
    last_year, this_year = rollups.years(rows, boxes_start, today)
    breaks = series_breaks(conn)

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
            ("This year", _row(this_year, str(today.year), first_day)),
            ("Last year", _row(last_year, str(today.year - 1), first_day)),
        ],
        metric_tiles=[
            _easy_tile("Easy, this month", months[-1], first_day),
            _easy_tile("Easy, last month", months[-2], first_day),
            _climb_tile("Climb, this month", months[-1], first_day),
            _climb_tile("Climb, last month", months[-2], first_day),
        ],
        weeks=Table("Weeks", "Week", week_rows, _longest(week_rows)),
        months=Table("Months", "Month", month_rows, _longest(month_rows)),
        easy_weeks=EasyTable(
            f"Easy, last {WEEKS_SHOWN} weeks",
            "Week",
            [_easy_row(p, _week_label(p), first_day, breaks) for p in reversed(weeks)],
        ),
        easy_months=EasyTable(
            f"Easy, last {MONTHS_SHOWN} months",
            "Month",
            [_easy_row(p, label_of_month(p), first_day, breaks) for p in reversed(months)],
        ),
        easy_years=EasyTable(  # from the year of the first run
            "Easy, by year",
            "Year",
            [_easy_row(p, str(p.first_day.year), first_day, breaks) for p in reversed(years)],
        ),
        has_runs=any(period.runs for period in [*weeks, *months, *years]),
    )


# ---------------------------------------------------------------- the list of runs behind a figure


def runs_link(first: date, last: date) -> str:
    """The address of the list of runs from `first` to `last`, both days included (local dates)."""
    return f"/runs?from={first.isoformat()}&to={last.isoformat()}"


def period_link(period: PeriodTotals, first_day: date | None) -> str:
    """The list of the runs the period's figures were added up from. Empty when there are none.

    It covers the days that were counted, so a week or month still in progress ends today, and
    a link's list always adds up to the same figures as the row or box it was opened from.
    """
    if _no_data(period, first_day) or not period.runs:
        return ""
    return runs_link(period.counted_from, period.counted_to)


def describe_range(first: date, last: date, today: date) -> str:
    """A name for a range of days: "October 2026", "2026", "16–22 Nov 2026", or the two dates.

    A whole calendar month, year or Monday-to-Sunday week gets its own name, and one that is
    still going (it ends today) gets the same name with "(so far)". Any other range is named by
    its two dates.
    """
    for kind, natural_end in _natural_periods(first):
        if last == natural_end or last == today < natural_end:
            name = {
                "month": f"{first:%B %Y}",
                "year": f"{first.year}",
                "week": f"{_week_label_of(first, natural_end)} {natural_end.year}",
            }[kind]
            return name if last == natural_end else f"{name} (so far)"
    if first == last:
        return f"{first.day} {first:%b %Y}"
    return f"{first.day} {first:%b %Y} to {last.day} {last:%b %Y}"


def range_heading(first: date, last: date, today: date) -> str:
    """The title of a list of runs: "Runs in October 2026", "Runs on 3 Nov 2026" and so on."""
    name = describe_range(first, last, today)
    if " to " in name:
        return f"Runs from {name}"
    if first == last and name == f"{first.day} {first:%b %Y}":
        return f"Runs on {name}"
    return f"Runs in {name}"


def _natural_periods(first: date) -> list[tuple[str, date]]:
    """The month, year and week a range starting on `first` could be, with the day each ends."""
    found = []
    if first.day == 1:
        found.append(("month", rollups.month_bounds(first)[1]))
    if (first.month, first.day) == (1, 1):
        found.append(("year", date(first.year, 12, 31)))
    if first.weekday() == 0:
        found.append(("week", first + timedelta(days=6)))
    return found


def _week_label_of(first: date, last: date) -> str:
    if first.month == last.month:
        return f"{first.day}–{last.day} {last:%b}"
    return f"{first.day} {first:%b} – {last.day} {last:%b}"


def range_row(conn: sqlite3.Connection, first: date, last: date, today: date) -> Row:
    """The totals of the runs from `first` to `last`, as the very same figures the tables show.

    It uses the same rollup and the same display code as a row of the weeks, months and years
    tables, so a list of runs opened from a table row always adds up to that row.
    """
    rows = rollups.load_activities(conn, first, last)
    return _row(rollups.totals(rows, first, last), describe_range(first, last, today), None)


# ---------------------------------------------------------------- what we have data for


def first_activity_day(conn: sqlite3.Connection) -> date | None:
    """The date of the earliest activity we hold: before it, we know nothing, not even "no runs"."""
    first = conn.execute("SELECT MIN(local_date) FROM activities").fetchone()[0]
    return date.fromisoformat(first) if first else None


def first_run_day(conn: sqlite3.Connection) -> date | None:
    """The date of the first run we hold. Before it there was no running, whatever else was done."""
    first = conn.execute("SELECT MIN(local_date) FROM activities WHERE is_run = 1").fetchone()[0]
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


def series_breaks(conn: sqlite3.Connection) -> list[SeriesBreak]:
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
        link=period_link(period, first_day),
    )


# ---------------------------------------------------------------- time in the zones


def _easy_percent(period: PeriodTotals) -> float | None:
    """Time easy as a share of the time with a heart rate reading, 0 to 100."""
    return period.zone_percent(period.easy_s)


def _easy_row(
    period: PeriodTotals, label: str, first_day: date | None, breaks: list[SeriesBreak]
) -> EasyRow:
    """A week, month or year for the Easy tables.

    It shows the time easy (everything below the top of zone 2) and its share, then zone 3 and
    zones 4 and up as shares, all of the time with a heart rate reading, because zone 3 is useful
    base work too and easy on its own is not a target. Easy, zone 3 and zones 4 and up add up to
    100%. The run time is the runs only. Shares are worked out over the runs that have zone times,
    and the row says how many that was when it isn't all of them.
    """
    note = _note(period, first_day)
    if _no_data(period, first_day):
        dash = "–"
        return EasyRow(
            label=label, note=note, runs=dash, distance=dash, run_time=dash, easy=dash,
            easy_share=dash, zone3=dash, zone4_up=dash, segments=[], bar_label="",
            coverage="", series_break="", no_data=True,
        )  # fmt: skip

    if period.runs and not period.has_zones:
        coverage = "no zone times"
    elif period.has_zones and period.zone_runs < period.runs:
        coverage = f"{period.zone_runs} of {period.runs} runs"
    else:
        coverage = ""

    zone1, zone2, zone3, zone4, zone5 = period.zone_s
    segments: list[tuple[float, str]] = []
    easy = easy_share = zone3_share = zone4_up = "–"
    bar_label = ""
    if period.has_zones and period.zone_measured_s > 0:
        percent = {name: period.zone_percent(seconds) or 0.0 for name, seconds in (
            ("below", period.zone_below_s), ("z1", zone1), ("z2", zone2), ("z3", zone3),
            ("z45", zone4 + zone5),
        )}  # fmt: skip
        easy = format_duration(period.easy_s)
        easy_share = f"{percent['below'] + percent['z1'] + percent['z2']:.0f}%"
        zone3_share = f"{percent['z3']:.0f}%"
        zone4_up = f"{percent['z45']:.0f}%"
        segments = [
            (percent["below"] + percent["z1"], "zone-1"),  # below zone 1 is grey like zone 1
            (percent["z2"], "zone-2"),  # and with it, the blue makes up the easy part
            (percent["z3"], "zone-3"),
            (percent["z45"], "zone-4"),
        ]
        bar_label = f"Easy {easy_share}, zone 3 {zone3_share}, zones 4 and 5 {zone4_up}"

    return EasyRow(
        label=label,
        note=note,
        runs=str(period.runs),
        distance=f"{period.distance_m / 1000:.1f} km",
        run_time=format_duration(period.duration_s) if period.runs else "–",
        easy=easy,
        easy_share=easy_share,
        zone3=zone3_share,
        zone4_up=zone4_up,
        segments=segments,
        bar_label=bar_label,
        coverage=coverage,
        series_break=_describe_breaks(
            [found for found in breaks if period.counted_from <= found.day <= period.counted_to]
        ),
        link=period_link(period, first_day),
    )


# A week or month rarely holds more than two moves of the zones, and each is told in full. A year
# can hold twenty (Garmin nudges the zones as its maximum heart rate changes), so a long list is
# summed up instead of swamping the table.
MOST_BREAKS_TOLD_IN_FULL = 2


def _describe_breaks(found: list[SeriesBreak]) -> str:
    """The note under a period in which the zones moved, or nothing when they didn't."""
    if len(found) <= MOST_BREAKS_TOLD_IN_FULL:
        return "; ".join(_describe_break(one) for one in found)
    tops = [
        zone.high_bpm for one in found for zone in (one.zone2_before, one.zone2_after)
    ]  # where easy ended before and after each move
    return (
        f"Zones changed {len(found)} times: easy ran up to between {min(tops)} and {max(tops)} "
        "bpm. Shares either side of a change use different zones."
    )


def _describe_break(found: SeriesBreak) -> str:
    """Where the zones moved. Easy ends at the top of zone 2, so that is the number that matters."""
    return (
        f"Zones changed {found.day.day} {found.day:%b}: easy ran up to "
        f"{found.zone2_before.high_bpm} bpm, now up to {found.zone2_after.high_bpm} bpm. "
        "Shares either side of this line use different zones."
    )


def _easy_tile(title: str, period: PeriodTotals, first_day: date | None) -> MetricTile:
    """Time easy, added up over the month's runs that have zone times.

    A run with no zone times is left out, never counted as none, and the tile says how many runs
    that was. Its share is of the time with a heart rate reading of the runs that have zone times.
    """
    note = _note(period, first_day)
    link = period_link(period, first_day)
    if _no_data(period, first_day):
        return MetricTile(title, note, "–", "no data")
    if not period.has_zones:
        return MetricTile(title, note, "–", "no zone times" if period.runs else "no runs", link)
    percent = _easy_percent(period)
    detail = f"{percent:.0f}% of run time" if percent is not None else ""
    if period.zone_runs < period.runs:
        detail += f" · {period.zone_runs} of {period.runs} runs"
    return MetricTile(title, note, format_duration(period.easy_s), detail, link)


def _climb_tile(title: str, period: PeriodTotals, first_day: date | None) -> MetricTile:
    note = _note(period, first_day)
    link = period_link(period, first_day)
    if _no_data(period, first_day):
        return MetricTile(title, note, "–", "no data")
    if not period.climb_m:
        return MetricTile(title, note, "–", "no climb recorded" if period.runs else "no runs", link)
    return MetricTile(
        title, note, f"{period.climb_m:.0f} m", f"over {period.distance_m / 1000:.1f} km", link
    )


def _week_label(period: PeriodTotals) -> str:
    first, last = period.first_day, period.last_day
    if first.month == last.month:
        return f"{first.day}–{last.day} {last:%b}"
    return f"{first.day} {first:%b} – {last.day} {last:%b}"


def _longest(rows: list[Row]) -> float:
    return max([row.kilometres for row in rows] + [1.0])  # never a bar of zero length to scale by


def months_back(first_of_month: date, months: int) -> date:
    year, month = divmod(first_of_month.year * 12 + first_of_month.month - 1 - months, 12)
    return date(year, month + 1, 1)
