"""The home page as a diary (plan M12, decisions D55 and D56): weeks as rows, activities as dots.

Each row is a Monday-to-Sunday week: seven days, each a dot when there was a run (its size is the
distance, its colour is the zone of the run's average heart rate), then the week's total and how
its time split between Easy, zone 3 and zones 4 and up. A side rail has this year, the years and
the last four weeks. The adding up is done by `rollups`, the same code as the Totals page and the
export pack, so a week here is the same week there. This module only picks the figures and turns
them into display text, and has the one new query: the activities of each day.

Anything that isn't a run (a walk, a ride, a gym session) is a small grey circle of its own.
A day's circles share one cell and are stacked biggest first, so the smaller ones sit on top of the
bigger ones. On a day with a run the grey circle is held to about half the run's size, so it is a
core in the run's dot and the zone colour still shows round it. A circle too close in size to the
one under it would vanish behind it, so it is not drawn at all (`stack`); the day's hover text still
names every activity.

A dot's colour is the zone of the run's average heart rate, in the zones that run's own file kept
(D22): a run without saved zones gets a grey dot, never today's zones. Zones 4 and 5 are one colour
here, like the Easy tables. Colour is never the only thing a dot says: each carries its figures as
text.
"""

import math
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from runlog import enrichment, profile, rollups, runs
from runlog.dashboard import first_run_day, runs_link, series_breaks, week_label
from runlog.formatting import (
    format_duration,
    format_km,
    format_pace,
    format_short_date,
    format_type,
)
from runlog.rollups import PeriodTotals
from runlog.zones import BOUNDARY_COLUMNS, ZoneRanges, ranges_from_boundaries

WEEKS_PER_PAGE = 12
MIX_TONES = ("zone-2", "zone-3", "zone-4")  # easy, zone 3, zones 4 and up
LAST_WEEKS_FOR_EFFORT = 4

# A dot's radius grows with the square root of the distance, so a 16 km run looks about twice a
# 4 km run. It stops growing at MAX_RADIUS, which with the ring still fits the cell.
DOT_CELL = 44
MAX_RADIUS = 17.0
RING_GAP = 4.0

# Other activities are small grey circles, from OTHER_MIN_RADIUS up to OTHER_MAX_RADIUS with the
# distance. One with no distance (a gym session, an indoor ride the watch counted none for) gets
# the minimum, which is the size most of them are, so it has to be big enough to notice by itself.
OTHER_MIN_RADIUS = 7.0
OTHER_MAX_RADIUS = 10.0
# On a day with a run the grey circle is the core of the run's dot, so the run's colour (its zone)
# still shows round it: at most this share of the run's size, and never under MIN_CORE_RADIUS.
OTHER_SHARE_OF_RUN = 0.55
MIN_CORE_RADIUS = 3.0

# Stacked circles: one less than MIN_STEP smaller than the circle under it would show as a hairline
# or not at all, so it is left out.
MIN_STEP = 2.0
OTHER_TONE = "other"

ZONE_WORDS = {
    "zone-2": "easy range",
    "zone-3": "zone 3",
    "zone-4": "zone 4 or higher",
    "none": "no zones saved for this run",
}


@dataclass
class Circle:
    """One circle in a day's cell: the day's runs together, or one other activity."""

    radius: float
    tone: str  # "zone-2", "zone-3", "zone-4" or "none" for the runs; "other" for anything else
    is_run: bool


@dataclass
class Day:
    """One day of a week: a rest day, a day still to come, or the day's activities as circles."""

    day: date
    runs: int = 0
    others: int = 0  # activities that aren't runs
    link: str = ""  # the activity itself, or the day's list when there were several
    circles: list[Circle] = field(default_factory=list)  # biggest first: draw them in this order
    radius: float = 0.0  # the runs' circle, as drawn: 0 when the day had no run
    ring_radius: float = 0.0
    tone: str = "none"  # "zone-2", "zone-3", "zone-4" or "none": the runs' colour class
    no_feel: bool = False  # no feel or effort yet: draws the dashed ring
    is_today: bool = False
    is_future: bool = False
    text: str = ""  # what a screen reader and a hover say


@dataclass
class Week:
    label: str  # "30 Nov – 6 Dec"
    so_far: bool
    days: list[Day]
    distance: str  # "22.5"
    runs: str  # "3 runs"
    other: str  # "2 other" for cross-training, or empty
    segments: list[tuple[float, str]]  # the mix bar: (share out of 100, colour class)
    mix: str  # "Easy 56%, zone 3 43%, zones 4 and up 1%": for a screen reader and a hover
    link: str  # the week's runs, or empty when there were none


@dataclass
class Month:
    heading: str  # "November", with the year when it isn't this year
    weeks: list[Week]  # newest first


@dataclass
class Latest:
    """The newest run, as the Latest entry card."""

    id: int
    date_label: str  # "Tue 1 Dec"
    distance: str
    details: str  # "46:27 · 6:11 /km · HR 134"
    easy: runs.EasyBreakdown | None
    feel: int | None
    feel_out_of: int


@dataclass
class YearBar:
    label: str
    distance: str
    kilometres: float
    link: str


@dataclass
class Rail:
    year_title: str  # "2026 so far"
    year_distance: str
    year_line: str  # "101 runs · 79:20:18"
    last_year_line: str  # "2025 in full: 603.2 km in 69 runs", or empty
    years: list[YearBar]
    longest_year_km: float
    zones_note: str  # says so when the zones moved this year, otherwise empty
    effort_segments: list[tuple[float, str]]  # the last four full weeks, by effort
    effort_text: str  # "Easy 57% · Zone 3 41% · Zone 4 and up 2%"


@dataclass
class Diary:
    months: list[Month]
    latest: Latest | None
    to_note_text: str  # "Thu 19 Nov, Fri 20 Nov and Sat 21 Nov": the runs with no feel or effort
    to_note_count: int
    note_link: str  # the newest of those runs, or empty
    rail: Rail
    newer_link: str  # the page of later weeks, or empty on the first page
    older_link: str  # the page of earlier weeks, or empty when there are none
    has_runs: bool = field(default=True)


def build(conn: sqlite3.Connection, today: date, *, before: date | None = None) -> Diary:
    """The home page for `today`: the last weeks, or the weeks before the one holding `before`."""
    first_run = first_run_day(conn)
    this_monday = rollups.monday_of(today)
    if before is None:
        last_monday = this_monday
    else:  # the weeks before the one that holds `before`, and never any still to come
        last_monday = min(rollups.monday_of(before) - timedelta(weeks=1), this_monday)
    end = min(last_monday + timedelta(days=6), today)
    start = last_monday - timedelta(weeks=WEEKS_PER_PAGE - 1)

    rows = rollups.load_activities(conn, start, end)
    weeks = rollups.weeks(rows, start, end)
    needing = runs.without_feel_or_effort(conn, start=profile.get_enrichment_start_date(conn))
    needing_ids = {row["garmin_activity_id"] for row in needing}
    days = _activities_by_day(conn, start, end)

    return Diary(
        months=_months(weeks, days, needing_ids, today),
        latest=_latest(conn) if before is None else None,
        to_note_text=_dates_in_words([row["local_date"] for row in needing]),
        to_note_count=len(needing),
        note_link=f"/activities/{needing[0]['garmin_activity_id']}" if needing else "",
        rail=_rail(conn, today),
        newer_link=_newer_link(before, last_monday, this_monday),
        older_link=(
            f"/?before={start.isoformat()}" if first_run is not None and first_run < start else ""
        ),
        has_runs=first_run is not None,
    )


def _runs(count: int) -> str:
    return f"{count} {'run' if count == 1 else 'runs'}"


def _dates_in_words(newest_first: list[str], most: int = 5) -> str:
    """The newest few dates, oldest first, in words: 'Thu 19 Nov and Fri 20 Nov'."""
    shown = [format_short_date(day) for day in reversed(newest_first[:most])]
    if len(newest_first) > most:
        return f"{', '.join(shown)} and {len(newest_first) - most} earlier"
    if len(shown) < 2:
        return "".join(shown)
    return f"{', '.join(shown[:-1])} and {shown[-1]}"


def _newer_link(before: date | None, last_monday: date, this_monday: date) -> str:
    """The page that follows this one in time: the first page when it would reach this week."""
    if before is None:
        return ""
    if last_monday + timedelta(weeks=WEEKS_PER_PAGE) >= this_monday:
        return "/"
    return f"/?before={(last_monday + timedelta(weeks=WEEKS_PER_PAGE + 1)).isoformat()}"


# ---------------------------------------------------------------- the calendar


@dataclass
class _Activity:
    id: int
    is_run: bool
    kind: str  # "walking", "indoor cycling": for the words a screen reader and a hover say
    km: float
    duration_s: float | None
    avg_hr: int | None
    ranges: ZoneRanges | None


def _activities_by_day(
    conn: sqlite3.Connection, start: date, end: date
) -> dict[date, list[_Activity]]:
    """The activities of each day from `start` to `end`, runs or not, with the zones of each run."""
    boundaries = ", ".join(BOUNDARY_COLUMNS)
    found: dict[date, list[_Activity]] = {}
    for row in conn.execute(
        "SELECT garmin_activity_id, local_date, is_run, type, distance_m, duration_s, avg_hr,"
        f" {boundaries} FROM activities WHERE local_date BETWEEN ? AND ?"
        " ORDER BY start_time_utc",
        (start.isoformat(), end.isoformat()),
    ):
        found.setdefault(date.fromisoformat(row["local_date"]), []).append(
            _Activity(
                row["garmin_activity_id"],
                bool(row["is_run"]),
                format_type(row["type"]).lower(),
                (row["distance_m"] or 0) / 1000,
                row["duration_s"],
                row["avg_hr"],
                ranges_from_boundaries([row[column] for column in BOUNDARY_COLUMNS])
                if row["is_run"]
                else None,
            )
        )
    return found


def zone_tone(avg_hr: int | None, ranges: ZoneRanges | None) -> str:
    """Easy, zone 3 or zone 4 and up, from the run's average heart rate and its own zones."""
    if avg_hr is None or ranges is None:
        return "none"
    zone = sum(avg_hr >= one.low_bpm for one in ranges.zones)  # 0 is below zone 1
    return MIX_TONES[0] if zone <= 2 else MIX_TONES[1] if zone == 3 else MIX_TONES[2]


def dot_radius(km: float) -> float:
    """A run's dot: its radius grows with the square root of the distance, up to MAX_RADIUS."""
    return min(3 + math.sqrt(km) * 3.0, MAX_RADIUS)


def other_radius(km: float) -> float:
    """An activity that isn't a run, on its own: the minimum, growing slowly with the distance."""
    return min(OTHER_MIN_RADIUS + math.sqrt(km) * 1.2, OTHER_MAX_RADIUS)


def stack(circles: list[Circle]) -> list[Circle]:
    """The day's circles in the order to draw them: biggest first, so smaller ones sit on top.

    A circle that is less than MIN_STEP smaller than the one under it would hide behind it, so it
    is left out: at the same size the run is kept and the other activity is not drawn. The run is
    never the one left out: a run that nearly matches a bigger grey circle takes its place.
    """
    stacked: list[Circle] = []
    for circle in sorted(circles, key=lambda one: (-one.radius, not one.is_run)):
        if stacked and circle.radius > stacked[-1].radius - MIN_STEP:
            if not (circle.is_run and not stacked[-1].is_run):
                continue
            stacked.pop()  # the run stays and the grey circle it nearly matches goes
        stacked.append(circle)
    return stacked


def _other_words(one: _Activity) -> str:
    """ "walking 3.5 km", or "strength training 45:12" when it had no distance, or just the kind."""
    if one.km > 0:
        return f"{one.kind} {one.km:.1f} km"
    if one.duration_s:
        return f"{one.kind} {format_duration(one.duration_s)}"
    return one.kind


def _day(day: date, found: list[_Activity], needing_ids: set[int], today: date) -> Day:
    if day > today:
        return Day(day, is_future=True)
    name = f"{format_short_date(day.isoformat())}{' (today)' if day == today else ''}"
    if not found:
        return Day(day, is_today=day == today, text=f"{name}: no run")
    the_runs = [one for one in found if one.is_run]
    others = [one for one in found if not one.is_run]

    circles = [Circle(other_radius(one.km), OTHER_TONE, is_run=False) for one in others]
    parts = []
    tone, no_feel = "none", False
    if the_runs:
        km = sum(one.km for one in the_runs)
        longest = max(the_runs, key=lambda one: one.km)
        measured = [one for one in the_runs if one.avg_hr is not None and one.km > 0]
        avg_hr = (
            round(sum(one.avg_hr * one.km for one in measured) / sum(one.km for one in measured))
            if measured
            else None
        )
        tone = zone_tone(avg_hr, longest.ranges)
        no_feel = any(one.id in needing_ids for one in the_runs)
        run_radius = dot_radius(km)
        core = max(run_radius * OTHER_SHARE_OF_RUN, MIN_CORE_RADIUS)
        circles = [
            circle if circle.is_run else replace(circle, radius=min(circle.radius, core))
            for circle in circles
        ]
        circles.append(Circle(run_radius, tone, is_run=True))
        pieces = [f"{km:.1f} km"]
        if len(the_runs) > 1:
            pieces.append(f"{len(the_runs)} runs")
        pieces.append(
            f"average heart rate {avg_hr} ({ZONE_WORDS[tone]})" if avg_hr else "no heart rate"
        )
        if no_feel:
            pieces.append("no feel or effort yet")
        parts.append(", ".join(pieces))
    else:
        parts.append("no run")
    parts.extend(_other_words(one) for one in others)

    circles = stack(circles)
    run_circle = next((circle for circle in circles if circle.is_run), None)
    radius = run_circle.radius if run_circle else 0.0
    if len(found) == 1:
        link = f"/activities/{found[0].id}"
    elif others:  # the day's list shows only runs unless it is asked for all of them
        link = f"{runs_link(day, day)}&show=all"
    else:
        link = runs_link(day, day)
    return Day(
        day=day,
        runs=len(the_runs),
        others=len(others),
        link=link,
        circles=circles,
        radius=radius,
        ring_radius=radius + RING_GAP if run_circle else 0.0,
        tone=tone,
        no_feel=no_feel,
        is_today=day == today,
        text=f"{name}: {'; '.join(parts)}",
    )


def _mix(period: PeriodTotals) -> tuple[list[tuple[float, str]], str]:
    """The week's split into Easy, zone 3 and zones 4 and up, as a bar and in words."""
    if not period.has_zones or period.zone_measured_s <= 0:
        return [], "no zone times"
    shares = [
        period.zone_percent(period.easy_s) or 0.0,
        period.zone_percent(period.zone_s[2]) or 0.0,
        period.zone_percent(period.zone_s[3] + period.zone_s[4]) or 0.0,
    ]
    words = f"Easy {shares[0]:.0f}%, zone 3 {shares[1]:.0f}%, zones 4 and up {shares[2]:.0f}%"
    return [(share, tone) for share, tone in zip(shares, MIX_TONES, strict=True)], words


def _months(
    weeks: list[PeriodTotals],
    days: dict[date, list[_Activity]],
    needing_ids: set[int],
    today: date,
) -> list[Month]:
    months: list[Month] = []
    for period in reversed(weeks):
        thursday = period.first_day + timedelta(
            days=3
        )  # a week belongs to the month of its Thursday
        heading = f"{thursday:%B}" + ("" if thursday.year == today.year else f" {thursday.year}")
        if not months or months[-1].heading != heading:
            months.append(Month(heading, []))
        segments, mix = _mix(period)
        week_days = []
        for offset in range(7):
            day = period.first_day + timedelta(days=offset)
            week_days.append(_day(day, days.get(day, []), needing_ids, today))
        months[-1].weeks.append(
            Week(
                label=week_label(period),
                so_far=period.cut_end,
                days=week_days,
                distance=f"{period.distance_m / 1000:.1f}",
                runs=_runs(period.runs),
                other=f"{period.other_activities} other" if period.other_activities else "",
                segments=segments,
                mix=mix,
                link=runs_link(period.counted_from, period.counted_to) if period.runs else "",
            )
        )
    return months


# ---------------------------------------------------------------- the newest run


def _latest(conn: sqlite3.Connection) -> Latest | None:
    row = conn.execute(
        "SELECT * FROM activities WHERE is_run = 1 ORDER BY start_time_utc DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    feel = conn.execute(
        "SELECT e.value_num, t.scale_max FROM enrichments e"
        " JOIN enrichment_types t ON t.id = e.type_id WHERE e.activity_id = ? AND t.key = ?",
        (row["garmin_activity_id"], enrichment.WATCH_FEEL),
    ).fetchone()
    details = [
        format_duration(row["duration_s"]),
        format_pace(row["distance_m"], row["duration_s"]),
    ]
    if row["avg_hr"] is not None:
        details.append(f"HR {row['avg_hr']}")
    return Latest(
        id=row["garmin_activity_id"],
        date_label=format_short_date(row["local_date"]),
        distance=format_km(row["distance_m"]),
        details=" · ".join(piece for piece in details if piece != "–"),
        easy=runs.easy_breakdown(row),
        feel=int(feel["value_num"]) if feel and feel["value_num"] is not None else None,
        feel_out_of=int(feel["scale_max"]) if feel and feel["scale_max"] else 5,
    )


# ---------------------------------------------------------------- the side rail


def _rail(conn: sqlite3.Connection, today: date) -> Rail:
    first_run = first_run_day(conn)
    first_year = (first_run or today).year
    this_monday = rollups.monday_of(today)
    effort_start = this_monday - timedelta(weeks=LAST_WEEKS_FOR_EFFORT)
    rows = rollups.load_activities(conn, date(first_year, 1, 1), today)
    years = rollups.years(rows, date(first_year, 1, 1), today)
    this_year = years[-1]
    last_year = years[-2] if len(years) > 1 else None
    effort_end = this_monday - timedelta(days=1)
    effort = rollups.totals(
        [
            row
            for row in rows
            if effort_start.isoformat() <= row["local_date"] <= effort_end.isoformat()
        ],
        effort_start,
        effort_end,
    )
    segments, _ = _mix(effort)
    shares = [share for share, _ in segments]
    moved = [one for one in series_breaks(conn) if one.day.year == today.year]
    return Rail(
        year_title=f"{today.year} so far",
        year_distance=f"{this_year.distance_m / 1000:.1f}",
        year_line=f"{_runs(this_year.runs)} · {format_duration(this_year.duration_s)}",
        last_year_line=(
            f"{last_year.first_day.year} in full: {last_year.distance_m / 1000:.1f} km "
            f"in {_runs(last_year.runs)}"
            if last_year is not None and last_year.runs
            else ""
        ),
        years=[
            YearBar(
                label=str(one.first_day.year),
                distance=f"{one.distance_m / 1000:.0f}",
                kilometres=one.distance_m / 1000,
                link=runs_link(one.counted_from, one.counted_to) if one.runs else "",
            )
            for one in reversed(years)
            if one.runs
        ],
        longest_year_km=max([one.distance_m / 1000 for one in years] + [1.0]),
        zones_note=(
            f"The zones moved {len(moved)} {'time' if len(moved) == 1 else 'times'} this year, "
            "so shares of easy either side of a move aren't directly comparable."
            if moved
            else ""
        ),
        effort_segments=segments,
        effort_text=(
            f"Easy {shares[0]:.0f}% · Zone 3 {shares[1]:.0f}% · Zone 4 and up {shares[2]:.0f}%"
            if shares
            else ""
        ),
    )
