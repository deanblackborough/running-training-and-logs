"""What the plan pages show: a week of sessions beside the runs done, the list of weeks, and the
plan on a run's page. This module only picks the figures and turns them into display text; the
rules for what a session may hold, and every write, are in `plan`.

A week reads from the Monday: seven days, each with the sessions planned for it and, beside each
session, the runs the runner linked to it. A run done on a day with no session, or one that isn't
linked, is shown on its own day, so the week still says everything that was run. The runner links
runs by hand: this module suggests a session for a run, it never links one.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from runlog import diary, plan, workouts
from runlog.formatting import (
    format_duration,
    format_pace,
    format_plain_km,
    format_short_date,
    format_week_range,
)
from runlog.plan import Session
from runlog.rollups import monday_of
from runlog.zones import BOUNDARY_COLUMNS, ranges_from_boundaries

WEEKS_EITHER_SIDE = 8  # the list of weeks shows this many on each side of the week in view

# The columns an activity needs to be drawn as a dot beside a session. Named, never SELECT *.
_ACTIVITY = (
    "a.garmin_activity_id, a.local_date, a.is_run, a.distance_m, a.duration_s, a.avg_hr, "
    + ", ".join(f"a.{column}" for column in BOUNDARY_COLUMNS)
)


def week_url(monday: date) -> str:
    return f"/plan?week={monday.isoformat()}"


# ---------------------------------------------------------------- a run, beside a session


@dataclass(frozen=True)
class ActivityLine:
    """One run (or ride) as the plan shows it: the diary's dot, its figures, and a link."""

    id: int
    day: date
    headline: str  # "9.3 km", or the time when there is no distance
    meta: str  # "58:47 · 6:19 /km · HR 131"
    radius: float
    tone: str  # "zone-2", "zone-3", "zone-4" or "none": the dot's colour class
    tag: str  # "not in the plan", "ran Fri 15 Jan", or empty
    link: str
    text: str  # what a screen reader says


def _line(row: sqlite3.Row, monday: date, tag: str = "") -> ActivityLine:
    is_run = bool(row["is_run"])
    distance = row["distance_m"] or 0
    km = distance / 1000
    pieces = [format_duration(row["duration_s"])]
    if is_run and km > 0:
        pieces.append(format_pace(row["distance_m"], row["duration_s"]))
    if row["avg_hr"] is not None:
        pieces.append(f"HR {row['avg_hr']}")
    headline = f"{km:.1f} km" if km > 0 else format_duration(row["duration_s"])
    ranges = ranges_from_boundaries([row[column] for column in BOUNDARY_COLUMNS])
    day = date.fromisoformat(row["local_date"])
    meta = " · ".join(pieces)
    return ActivityLine(
        id=row["garmin_activity_id"],
        day=day,
        headline=headline,
        meta=meta,
        radius=round(diary.dot_radius(km), 1),
        tone=diary.zone_tone(row["avg_hr"], ranges) if is_run else "none",
        tag=tag,
        link=f"/activities/{row['garmin_activity_id']}?plan={monday.isoformat()}",
        text=f"{format_short_date(row['local_date'])}: {headline}, {meta}",
    )


# ---------------------------------------------------------------- a session


@dataclass(frozen=True)
class SessionView:
    id: int
    type: str
    type_label: str
    title: str
    figures: str  # "9 km", or "8 km · 30 min"
    details: str  # "Z1–Z2 · HR max 137 · fuel 40 g/h"
    notes: str
    state: str  # done, none (the day has passed), today, later or rest
    runs: list[ActivityLine]
    edit_url: str
    link_url: str  # the part of the edit page where a run is linked


def _figures(session: Session) -> str:
    pieces = []
    if session.distance_km:
        pieces.append(f"{format_plain_km(session.distance_km)} km")
    if session.duration_min:
        pieces.append(f"{session.duration_min} min")
    return " · ".join(pieces)


def _details(session: Session) -> str:
    pieces = []
    if session.intensity:
        pieces.append(session.intensity)
    if session.target_hr_max is not None:
        pieces.append(f"HR max {session.target_hr_max}")
    if session.fuel_g_per_h is not None:
        pieces.append(f"fuel {session.fuel_g_per_h} g/h")
    return " · ".join(pieces)


def _state(session: Session, runs: list[ActivityLine], today: date) -> str:
    if session.type == "rest":
        return "rest"
    if runs:
        return "done"
    if session.day < today:
        return "none"
    return "today" if session.day == today else "later"


def _session_view(session: Session, runs: list[ActivityLine], today: date) -> SessionView:
    edit = f"/plan/sessions/{session.id}"
    return SessionView(
        id=session.id,
        type=session.type,
        type_label=plan.label_of(session.type),
        title=session.title,
        figures=_figures(session),
        details=_details(session),
        notes=session.notes or "",
        state=_state(session, runs, today),
        runs=runs,
        edit_url=edit,
        link_url=f"{edit}#link",
    )


# ---------------------------------------------------------------- the week


@dataclass(frozen=True)
class MoveOption:
    """One day a session could be moved to, as a choice in a list."""

    value: str  # "2027-01-08"
    text: str  # "Fri 8 Jan · Easy run, rest", or "Sun 10 Jan · nothing planned"
    here: bool  # the day the session is on now: there is no moving it there
    selected: bool  # the day after, which is where a session most often goes


@dataclass(frozen=True)
class DayView:
    day: date
    weekday: str  # "Tue"
    date_text: str  # "12 Jan"
    is_today: bool
    sessions: list[SessionView]
    others: list[ActivityLine]  # runs of the day that no session of this week has
    moves: list[MoveOption] = field(default_factory=list)  # the week's days, as seen from this one


def _short(title: str, longest: int = 24) -> str:
    return title if len(title) <= longest else title[: longest - 1].rstrip() + "…"


def _move_options(days: list[tuple[date, list[Session]]], here: date) -> list[MoveOption]:
    """The days of a week as choices for moving a session that is on `here`."""
    after = here + timedelta(days=1)
    last = days[-1][0]
    pick = after if after <= last else here - timedelta(days=1)
    options = []
    for day, sessions in days:
        planned = ", ".join(_short(session.title) for session in sessions) or "nothing planned"
        options.append(
            MoveOption(
                value=day.isoformat(),
                text=f"{format_short_date(day.isoformat())} · {planned}",
                here=day == here,
                selected=day == pick,
            )
        )
    return options


@dataclass(frozen=True)
class Figures:
    planned: str  # "44"
    run: str  # "33.9"
    run_word: str  # "Run so far" for a week still going, otherwise "Run"
    done: int
    total: int
    linked_km: float
    planned_km: float
    note: str


@dataclass(frozen=True)
class WeekLink:
    url: str
    text: str


@dataclass(frozen=True)
class RailWeek:
    monday: date
    name: str  # "11 – 17 Jan"
    note: str  # "test · 42 km · this week"
    done: int
    total: int
    url: str
    viewing: bool


@dataclass(frozen=True)
class WeekView:
    monday: date
    title: str  # "11 – 17 Jan 2027"
    label: str  # "test", or empty
    is_this_week: bool
    older: WeekLink
    newer: WeekLink
    days: list[DayView]
    has_plan: bool
    figures: Figures | None
    other_runs: list[ActivityLine] = field(default_factory=list)  # all of the week's, for no plan
    nearest: WeekLink | None = None  # for a week with no plan: the closest week that has one
    rail: list[RailWeek] = field(default_factory=list)


def _nearby_link(monday: date, labels: dict[date, str]) -> WeekLink:
    label = labels.get(monday)
    text = format_week_range(monday) + (f", {label}" if label else "")
    return WeekLink(week_url(monday), text)


def _nearest_plan_week(conn: sqlite3.Connection, monday: date) -> WeekLink | None:
    """The first week after this one that has a plan, or else the last one before it."""
    after = conn.execute(
        "SELECT MIN(plan_date) FROM plan_sessions WHERE plan_date > ?",
        ((monday + timedelta(days=6)).isoformat(),),
    ).fetchone()[0]
    before = conn.execute(
        "SELECT MAX(plan_date) FROM plan_sessions WHERE plan_date < ?", (monday.isoformat(),)
    ).fetchone()[0]
    found = after or before
    if found is None:
        return None
    target = monday_of(date.fromisoformat(found))
    return _nearby_link(target, plan.week_labels(conn, target, target))


def week_view(conn: sqlite3.Connection, monday: date, today: date) -> WeekView:
    """The plan for the week that starts on `monday`, beside what was run."""
    monday = monday_of(monday)
    sunday = monday + timedelta(days=6)
    sessions = plan.sessions_between(conn, monday, sunday)
    ids = [session.id for session in sessions]

    linked: dict[int, list[ActivityLine]] = {}
    linked_km = 0.0
    if ids:
        marks = ", ".join("?" for _ in ids)
        for row in conn.execute(
            f"SELECT {_ACTIVITY}, l.session_id, s.plan_date FROM plan_links l"
            " JOIN activities a ON a.garmin_activity_id = l.activity_id"
            " JOIN plan_sessions s ON s.id = l.session_id"
            f" WHERE l.session_id IN ({marks}) ORDER BY a.start_time_utc",
            ids,
        ):
            moved = row["local_date"] != row["plan_date"]
            tag = f"ran {format_short_date(row['local_date'])}" if moved else ""
            linked.setdefault(row["session_id"], []).append(_line(row, monday, tag))
            if row["is_run"]:
                linked_km += (row["distance_m"] or 0) / 1000

    # The week's runs that no session of this week has: unplanned, not linked, or linked to a
    # session in another week.
    days_with_session = {session.day for session in sessions if session.type != "rest"}
    others_by_day: dict[date, list[ActivityLine]] = {}
    run_km = 0.0
    other_km = 0.0
    for row in conn.execute(
        f"SELECT {_ACTIVITY}, s.plan_date AS linked_date FROM activities a"
        " LEFT JOIN plan_links l ON l.activity_id = a.garmin_activity_id"
        " LEFT JOIN plan_sessions s ON s.id = l.session_id"
        " WHERE a.is_run = 1 AND a.local_date BETWEEN ? AND ? ORDER BY a.start_time_utc",
        (monday.isoformat(), sunday.isoformat()),
    ):
        km = (row["distance_m"] or 0) / 1000
        run_km += km
        linked_date = row["linked_date"]
        if linked_date is not None and monday.isoformat() <= linked_date <= sunday.isoformat():
            continue  # it is shown under its session
        day = date.fromisoformat(row["local_date"])
        if linked_date is not None:
            tag = f"linked to {format_short_date(linked_date)}"
        elif day in days_with_session:
            tag = "not linked"
        else:
            tag = "not in the plan"
        other_km += km
        others_by_day.setdefault(day, []).append(_line(row, monday, tag))

    week_days = [
        (
            monday + timedelta(days=offset),
            [s for s in sessions if s.day == monday + timedelta(days=offset)],
        )
        for offset in range(7)
    ]
    days = []
    for day, on_day in week_days:
        days.append(
            DayView(
                day=day,
                weekday=f"{day:%a}",
                date_text=f"{day.day} {day:%b}",
                is_today=day == today,
                sessions=[
                    _session_view(session, linked.get(session.id, []), today) for session in on_day
                ],
                others=others_by_day.get(day, []),
                moves=_move_options(week_days, day) if on_day else [],
            )
        )

    counted = [session for session in sessions if session.type != "rest"]
    planned_km = sum(
        session.distance_km or 0.0 for session in counted if session.type in plan.RUN_TYPES
    )
    without = sum(1 for s in counted if s.type in plan.RUN_TYPES and not s.distance_km)
    done = sum(1 for session in counted if linked.get(session.id))
    figures = None
    if sessions:
        linked_text = format_plain_km(round(linked_km, 1))
        note = [
            f"{linked_text} km of the {format_plain_km(planned_km)} km planned is in linked runs."
        ]
        if other_km:
            note.append(
                f"{format_plain_km(round(other_km, 1))} km was in runs that aren't linked "
                "to this week's plan."
            )
        if without:
            noun = "session has" if without == 1 else "sessions have"
            note.append(f"{without} running {noun} no distance, so it isn't in the total.")
        figures = Figures(
            planned=format_plain_km(planned_km),
            run=format_plain_km(round(run_km, 1)),
            run_word="Run so far" if sunday >= today else "Run",
            done=done,
            total=len(counted),
            linked_km=linked_km,
            planned_km=planned_km,
            note=" ".join(note),
        )

    older, newer = monday - timedelta(weeks=1), monday + timedelta(weeks=1)
    labels = plan.week_labels(conn, older, newer)
    return WeekView(
        monday=monday,
        title=format_week_range(monday, year=True),
        label=labels.get(monday, ""),
        is_this_week=monday == monday_of(today),
        older=_nearby_link(older, labels),
        newer=_nearby_link(newer, labels),
        days=days,
        has_plan=bool(sessions),
        figures=figures,
        other_runs=[line for day in days for line in day.others] if not sessions else [],
        nearest=None if sessions else _nearest_plan_week(conn, monday),
        rail=_rail(conn, monday, today),
    )


def _rail(conn: sqlite3.Connection, viewing: date, today: date) -> list[RailWeek]:
    """The weeks near the one in view that have a plan, the latest first."""
    first = viewing - timedelta(weeks=WEEKS_EITHER_SIDE)
    last = viewing + timedelta(weeks=WEEKS_EITHER_SIDE, days=6)
    sessions = plan.sessions_between(conn, first, last)
    counts = plan.linked_counts(conn, [session.id for session in sessions])
    labels = plan.week_labels(conn, first, last)
    weeks: dict[date, list[Session]] = {}
    for session in sessions:
        weeks.setdefault(monday_of(session.day), []).append(session)
    rail = []
    for monday in sorted(weeks, reverse=True):
        counted = [session for session in weeks[monday] if session.type != "rest"]
        km = sum(s.distance_km or 0.0 for s in counted if s.type in plan.RUN_TYPES)
        notes = [
            labels.get(monday, ""),
            f"{format_plain_km(km)} km" if km else "",
            "this week" if monday == monday_of(today) else "",
        ]
        rail.append(
            RailWeek(
                monday=monday,
                name=format_week_range(monday),
                note=" · ".join(note for note in notes if note),
                done=sum(1 for session in counted if counts.get(session.id)),
                total=len(counted),
                url=week_url(monday),
                viewing=monday == viewing,
            )
        )
    return rail


# ---------------------------------------------------------------- one session's page


def form_values(session: Session) -> dict[str, str]:
    """A saved session as the text the edit form's boxes hold (the names are the form's)."""

    def text(value: object) -> str:
        return "" if value is None else str(value)

    return {
        "date": session.day.isoformat(),
        "type": session.type,
        "title": session.title,
        "distance_km": format_plain_km(session.distance_km) if session.distance_km else "",
        "duration_min": text(session.duration_min),
        "intensity": text(session.intensity),
        "target_hr_max": text(session.target_hr_max),
        "fuel_g_per_h": text(session.fuel_g_per_h),
        "notes": text(session.notes),
    }


@dataclass(frozen=True)
class SessionPage:
    session: Session
    day_text: str  # "Saturday 16 January 2027"
    week_url: str
    runs: list[ActivityLine]
    candidates: list[
        tuple[int, str]
    ]  # (activity id, label) of the activities it could be linked to
    can_link: bool


def _candidate_label(row: sqlite3.Row, line: ActivityLine) -> str:
    return f"{format_short_date(row['local_date'])} · {line.headline} · {line.meta.split(' · ')[0]}"


def session_page(conn: sqlite3.Connection, session: Session) -> SessionPage:
    monday = monday_of(session.day)
    runs = [
        _line(row, monday)
        for row in conn.execute(
            f"SELECT {_ACTIVITY} FROM plan_links l"
            " JOIN activities a ON a.garmin_activity_id = l.activity_id"
            " WHERE l.session_id = ? ORDER BY a.start_time_utc",
            (session.id,),
        )
    ]
    candidates: list[tuple[int, str]] = []
    if session.type != "rest":
        first, last = plan.window(session.day)
        for row in conn.execute(
            f"SELECT {_ACTIVITY} FROM activities a"
            " LEFT JOIN plan_links l ON l.activity_id = a.garmin_activity_id"
            " WHERE l.activity_id IS NULL AND a.is_run = ? AND a.local_date BETWEEN ? AND ?"
            " ORDER BY a.start_time_utc",
            (int(session.type in plan.RUN_TYPES), first.isoformat(), last.isoformat()),
        ):
            candidates.append(
                (row["garmin_activity_id"], _candidate_label(row, _line(row, monday)))
            )
    return SessionPage(
        session=session,
        day_text=f"{session.day:%A} {session.day.day} {session.day:%B %Y}",
        week_url=week_url(monday),
        runs=runs,
        candidates=candidates,
        can_link=session.type != "rest",
    )


# ---------------------------------------------------------------- the plan on a run's page


@dataclass(frozen=True)
class SessionCard:
    """A session as the run page shows it."""

    id: int
    type: str
    type_label: str
    title: str
    day_text: str  # "Sat 16 Jan"
    figures: str  # "19 km", or "8 km · 30 min"
    facts: list[tuple[str, str]]  # (label, value): Distance, Time, Intensity, Heart rate max, Fuel
    notes: str
    edit_url: str
    hr_max: int | None = None  # the heart rate max the session sets, for the goal of each lap


@dataclass(frozen=True)
class RunPlan:
    linked: SessionCard | None  # the session this run was done against
    suggestion: SessionCard | None  # a session planned for the run's day that has no run yet
    choices: list[tuple[int, str]]  # (session id, label): the sessions it could be linked to
    selected: int | None


def _card(session: Session) -> SessionCard:
    facts: list[tuple[str, str]] = []
    if session.distance_km:
        facts.append(("Distance", f"{format_plain_km(session.distance_km)} km"))
    if session.duration_min:
        facts.append(("Time", f"{session.duration_min} min"))
    if session.intensity:
        facts.append(("Intensity", session.intensity))
    if session.target_hr_max is not None:
        facts.append(("Heart rate max", str(session.target_hr_max)))
    if session.fuel_g_per_h is not None:
        facts.append(("Fuel", f"{session.fuel_g_per_h} g/h"))
    return SessionCard(
        id=session.id,
        type=session.type,
        type_label=plan.label_of(session.type),
        title=session.title,
        day_text=format_short_date(session.day.isoformat()),
        figures=_figures(session),
        facts=facts,
        notes=session.notes or "",
        edit_url=f"/plan/sessions/{session.id}",
        hr_max=session.target_hr_max,
    )


def _choice_label(session: Session, has_run: bool) -> str:
    figures = _figures(session)
    text = f"{format_short_date(session.day.isoformat())} · {session.title}"
    if figures:
        text += f", {figures}"
    return text + (" (has a run)" if has_run else "")


def run_plan(conn: sqlite3.Connection, activity: sqlite3.Row) -> RunPlan | None:
    """What the plan box on an activity's page shows, or None when there is nothing to show.

    A run with no link and no session planned for its day shows nothing, so a run that has no
    plan looks exactly as it did before the plan existed.
    """
    activity_id = activity["garmin_activity_id"]
    is_run = bool(activity["is_run"])
    day = date.fromisoformat(activity["local_date"])
    selected = plan.session_of(conn, activity_id)
    first, last = plan.window(day)
    nearby = [
        session
        for session in plan.sessions_between(conn, first, last)
        if plan.can_link(session.type, is_run)
    ]
    chosen = plan.get_session(conn, selected) if selected is not None else None
    if chosen is not None and all(session.id != chosen.id for session in nearby):
        nearby.append(chosen)  # a session outside the window stays in the list so it can be kept
    counts = plan.linked_counts(conn, [session.id for session in nearby])

    suggestion = None
    if chosen is None:
        same_day = [session for session in nearby if session.day == day]
        if not same_day:
            return None
        # Offer the first session of the day that has no run yet. When each already has one, the
        # list is still shown: a long run the watch recorded in two parts has two runs to link.
        free = [session for session in same_day if not counts.get(session.id)]
        suggestion = _card(free[0]) if free else None
    choices = [
        (
            session.id,
            _choice_label(session, bool(counts.get(session.id)) and session.id != selected),
        )
        for session in sorted(nearby, key=lambda s: (s.day, s.position))
    ]
    return RunPlan(
        linked=_card(chosen) if chosen is not None else None,
        suggestion=suggestion,
        choices=choices,
        selected=selected,
    )


# ---------------------------------------------------------------- the goal of each lap


OVER, UNDER = "over", "under"


@dataclass(frozen=True)
class LapGoal:
    """What a lap was meant to be, and how it came out, ready to show beside the lap."""

    goal: str  # '5:00 at 100-110 bpm', or 'up to 137 bpm'
    verdict: str  # '5 bpm over', '9 bpm under', '10 bpm above the range', or '' when it was on goal
    result: str  # the rest: '75% · 25% below', 'at the max', or '' when there is nothing to add
    side: (
        str  # OVER (harder than the goal), UNDER (easier than it) or '' (on goal, or no way to say)
    )


def _side_of_range(step: workouts.Step, sport: str, done: workouts.Done) -> tuple[str, str]:
    """The side of the step's range a lap's average fell on, and the words for it.

    Heart rate over the range, or a pace faster than it, is harder than the goal (OVER); the other
    ways are easier (UNDER). Inside the range, or with no range of its own to compare to (a zone,
    no readings), it is neither.
    """
    if step.target_type == "heart_rate":
        amount = workouts.hr_vs_range(step, done.avg_hr)
        harder = amount is not None and amount > 0
        pace = False
    else:
        amount = workouts.pace_vs_range(step, sport, done.distance_m, done.duration_s)
        harder = amount is not None and amount < 0  # a pace under the range is a faster one
        pace = True
    if amount is None or amount == 0:
        return "", ""
    return (OVER if harder else UNDER), workouts.vs_range_text(amount, pace=pace)


def lap_goals(
    conn: sqlite3.Connection, activity_id: int, session_hr_max: int | None
) -> dict[int, LapGoal]:
    """The goal of each lap of a run that was done against a planned session, by lap number.

    The plan holds a total for a session, not a target for each lap, so a lap's goal comes from the
    most exact thing there is for it: the target of the watch workout's step it was done against,
    else the session's heart rate max. A lap with neither has no entry, and a run with no entry at
    all has no goal column.
    """
    goals: dict[int, LapGoal] = {}
    workout = workouts.get_workout(conn, activity_id)
    if workout is not None and workout.linked:
        for done in workout.laps:
            step = done.step
            if step is not None and workouts.target_text(step, workout.sport):
                shares = workouts.range_shares(done)  # None: no readings, so nothing to say
                side, verdict = _side_of_range(step, workout.sport, done)
                goals[done.lap_number] = LapGoal(
                    goal=workouts.plan_text(step, workout.sport),
                    verdict=verdict,
                    result="" if shares is None else workouts.shares_text(*shares),
                    side=side,
                )
    if session_hr_max is not None:
        for row in conn.execute(
            "SELECT lap_index, avg_hr FROM laps WHERE activity_id = ? ORDER BY lap_index",
            (activity_id,),
        ):
            number = row["lap_index"] + 1
            if number in goals:
                continue
            average = row["avg_hr"]
            goals[number] = _against_cap(average, session_hr_max)
    return goals


def _against_cap(average: int | None, cap: int) -> LapGoal:
    """A lap against the session's heart rate max. A cap has no floor, so anything under it is
    simply easier than the goal: UNDER, with how far."""
    goal = f"up to {cap} bpm"
    if average is None:
        return LapGoal(goal, "", "", "")
    if average > cap:
        return LapGoal(goal, f"{average - cap} bpm over", "", OVER)
    if average < cap:
        return LapGoal(goal, f"{cap - average} bpm under", "", UNDER)
    return LapGoal(goal, "", "at the max", "")
