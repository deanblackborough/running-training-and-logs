"""Planned workouts: what a run or ride was planned to be, next to what was done (plan M10).

`parse` saves the plan from the activity's FIT file (see garmin/fit.py): the workout's name, each
step with its duration and target, and on every lap the step it was done against. This module reads
that back for the run page and the export pack, and holds the words both use for it ("5:00 at
100-110 bpm"), so the two can't describe a step differently.

A workout that was scheduled but never started leaves nothing in Garmin's data, so it can't be
listed here. Everything below is about workouts that were started.
"""

import sqlite3
from dataclasses import dataclass, field

from runlog.formatting import format_duration, format_km, format_pace, format_type

MARKER = "repeat"  # the duration type of a step that only says "repeat the steps above"


@dataclass(frozen=True)
class Step:
    index: int  # the file's number for the step, which the laps refer to; starts at 0
    number: int | None  # 1, 2, 3 for the person: repeat markers are not counted, so they have none
    name: str | None
    intensity: str | None
    duration_type: str  # time, distance, open, repeat or other
    duration_s: float | None
    duration_m: float | None
    repeat_from: int | None
    repeat_times: int | None
    target_type: str  # open, heart_rate, speed, cadence or other
    target_zone: int | None
    target_low: float | None
    target_high: float | None


@dataclass(frozen=True)
class Done:
    """One lap of the activity, and the step it was done against."""

    lap_number: int  # 1 for the first lap
    step: Step | None  # None: the lap is outside the plan, or the watch didn't say
    round: int | None  # which round of a repeat this was, 1 for the first. None: not in a repeat
    rounds: int | None  # how many rounds the repeat has in all
    duration_s: float | None
    distance_m: float | None
    avg_hr: int | None
    max_hr: int | None
    in_range_s: float | None
    below_range_s: float | None
    above_range_s: float | None


@dataclass(frozen=True)
class Workout:
    name: str | None
    sport: str  # running or cycling
    compliance: int | None  # Garmin's own score, 0 to 100
    steps: list[Step]  # in the plan's order, repeat markers included
    laps: list[Done]
    # Did the file say which step each lap belonged to? When not, the plan is shown alone and no
    # step can be called "not reached".
    linked: bool = field(default=False)

    @property
    def planned_steps(self) -> list[Step]:
        return [step for step in self.steps if step.duration_type != MARKER]

    @property
    def not_reached(self) -> list[Step]:
        """Steps of the plan that no lap was done against: the workout stopped before them."""
        if not self.linked:
            return []
        reached = {done.step.index for done in self.laps if done.step is not None}
        return [step for step in self.planned_steps if step.index not in reached]


def get_workout(conn: sqlite3.Connection, activity_id: int) -> Workout | None:
    """The planned workout of an activity, or None when it wasn't done against one we can see."""
    head = conn.execute(
        "SELECT w.name, w.sport, a.workout_compliance FROM workouts w"
        " JOIN activities a ON a.garmin_activity_id = w.activity_id WHERE w.activity_id = ?",
        (activity_id,),
    ).fetchone()
    if head is None:
        return None
    rows = conn.execute(
        "SELECT * FROM workout_steps WHERE activity_id = ? ORDER BY step_index", (activity_id,)
    ).fetchall()
    numbers = iter(range(1, len(rows) + 1))
    steps = [
        Step(
            index=row["step_index"],
            number=None if row["duration_type"] == MARKER else next(numbers),
            name=row["name"],
            intensity=row["intensity"],
            duration_type=row["duration_type"],
            duration_s=row["duration_s"],
            duration_m=row["duration_m"],
            repeat_from=row["repeat_from"],
            repeat_times=row["repeat_times"],
            target_type=row["target_type"],
            target_zone=row["target_zone"],
            target_low=row["target_low"],
            target_high=row["target_high"],
        )
        for row in rows
    ]
    by_index = {step.index: step for step in steps}
    rounds = _rounds_of(steps)
    seen: dict[int, int] = {}
    laps = []
    for row in conn.execute(
        "SELECT * FROM laps WHERE activity_id = ? ORDER BY lap_index", (activity_id,)
    ):
        step = by_index.get(row["planned_step"])
        round_number = rounds_in_all = None
        if step is not None:
            seen[step.index] = seen.get(step.index, 0) + 1
            rounds_in_all = rounds.get(step.index)
            if rounds_in_all is not None and seen[step.index] <= rounds_in_all:
                round_number = seen[step.index]
            else:
                rounds_in_all = None  # more laps than rounds: the extra ones are not "round n of m"
        laps.append(
            Done(
                lap_number=row["lap_index"] + 1,
                step=step,
                round=round_number,
                rounds=rounds_in_all,
                duration_s=row["duration_s"],
                distance_m=row["distance_m"],
                avg_hr=row["avg_hr"],
                max_hr=row["max_hr"],
                in_range_s=row["in_range_s"],
                below_range_s=row["below_range_s"],
                above_range_s=row["above_range_s"],
            )
        )
    return Workout(
        name=head["name"],
        sport=head["sport"],
        compliance=head["workout_compliance"],
        steps=steps,
        laps=laps,
        linked=any(done.step is not None for done in laps),
    )


def _rounds_of(steps: list[Step]) -> dict[int, int]:
    """For each step inside a repeat, how many rounds it is done in. Steps outside one have none.

    A repeat marker comes after the steps it repeats and names the first of them. When repeats are
    inside one another the inner one, which starts later, wins.
    """
    result: dict[int, tuple[int, int]] = {}  # step index -> (where its repeat starts, rounds)
    for marker in steps:
        if marker.duration_type != MARKER or marker.repeat_from is None or not marker.repeat_times:
            continue
        for step in steps:
            inside = marker.repeat_from <= step.index < marker.index
            if inside and step.duration_type != MARKER:
                if step.index not in result or marker.repeat_from > result[step.index][0]:
                    result[step.index] = (marker.repeat_from, marker.repeat_times)
    return {index: rounds for index, (_, rounds) in result.items()}


@dataclass(frozen=True)
class StepTotal:
    """All the laps done against one step, added up (for a step done in more than one lap)."""

    step: Step
    laps: int
    duration_s: float
    distance_m: float | None
    avg_hr: int | None  # the laps' averages, each counting for the time it lasted
    in_range_s: float | None
    below_range_s: float | None
    above_range_s: float | None


def step_totals(workout: Workout) -> list[StepTotal]:
    """A total for each step that was done in more than one lap, in the plan's order.

    A long step run as kilometre laps has a lap for each kilometre, and a repeated step one lap
    for each round: the laps say how each went, and this says how the step went as a whole. A
    step done in one lap has no total, because its lap is its total. Nothing without links.
    """
    laps_of: dict[int, list[Done]] = {}
    for done in workout.laps:
        if done.step is not None:
            laps_of.setdefault(done.step.index, []).append(done)
    totals = []
    for step in workout.planned_steps:
        laps = laps_of.get(step.index, [])
        if len(laps) < 2:
            continue
        measured = [done for done in laps if done.avg_hr is not None and done.duration_s]
        weight = sum(done.duration_s or 0 for done in measured)
        ranged = [
            done
            for done in laps
            if None not in (done.in_range_s, done.below_range_s, done.above_range_s)
        ]
        distances = [done.distance_m for done in laps if done.distance_m is not None]
        totals.append(
            StepTotal(
                step=step,
                laps=len(laps),
                duration_s=sum(done.duration_s or 0 for done in laps),
                distance_m=sum(distances) if distances else None,
                avg_hr=(
                    round(
                        sum((done.avg_hr or 0) * (done.duration_s or 0) for done in measured)
                        / weight
                    )
                    if weight
                    else None
                ),
                in_range_s=sum(done.in_range_s or 0 for done in ranged) if ranged else None,
                below_range_s=sum(done.below_range_s or 0 for done in ranged) if ranged else None,
                above_range_s=sum(done.above_range_s or 0 for done in ranged) if ranged else None,
            )
        )
    return totals


# ---------------------------------------------------------------- the words for a step

# Garmin's plain default intensity, "active", says nothing, so a step is not labelled with it.
INTENSITY_LABELS = {
    "warmup": "Warm up",
    "interval": "Interval",
    "recovery": "Recovery",
    "rest": "Rest",
    "cooldown": "Cool down",
}


def kind_of(step: Step) -> str | None:
    """What a step is called: its own name, or what it is for ('Warm up'). None when neither."""
    return step.name or INTENSITY_LABELS.get(step.intensity or "")


def label_of(
    number: int | None, kind: str | None, round_number: int | None, rounds: int | None
) -> str:
    """'3 Interval, round 2 of 4'. A lap outside the plan has no step number."""
    if number is None:
        return "Not in the plan"
    text = f"{number} {kind}" if kind else f"{number}"
    if round_number is not None and rounds is not None:
        text += f", round {round_number} of {rounds}"
    return text


def step_label(step: Step | None, round_number: int | None, rounds: int | None) -> str:
    """The label for a step (or for a lap outside the plan, which has none)."""
    if step is None:
        return label_of(None, None, None, None)
    return label_of(step.number, kind_of(step), round_number, rounds)


def duration_text(step: Step) -> str:
    """How long the step lasts: '5:00', '1.00 km', or 'until the lap button'."""
    if step.duration_type == "time" and step.duration_s is not None:
        return format_duration(step.duration_s)
    if step.duration_type == "distance" and step.duration_m is not None:
        return f"{step.duration_m / 1000:.2f} km"
    if step.duration_type == "open":
        return "until the lap button"
    return "a length the app can't read"


def target_text(step: Step, sport: str) -> str | None:
    """What the step asks for: '100-110 bpm', '5:30-6:54/km', or None for a step with no target."""
    kind = step.target_type
    if kind == "open":
        return None
    names = {"heart_rate": "heart rate", "speed": "pace" if sport == "running" else "speed"}
    if step.target_zone is not None:
        return f"{names.get(kind, kind)} zone {step.target_zone}"
    low, high = step.target_low, step.target_high
    if low is None or high is None:
        return "a target the app can't read" if kind == "other" else f"a {kind} target"
    if kind == "heart_rate":
        return f"{low:.0f}-{high:.0f} bpm"
    if kind == "speed":
        if sport == "running":
            # The faster end of a pace range is the higher speed, so it comes first.
            return f"{_pace(high)}-{_pace(low)}/km"
        return f"{low * 3.6:.0f}-{high * 3.6:.0f} km/h"
    return f"{low:.0f}-{high:.0f} {'steps/min' if sport == 'running' else 'rpm'}"


def repeat_text(workout: "Workout", marker: Step) -> str:
    """'repeat steps 3 to 4, 4 times' for a repeat marker (it has no number of its own)."""
    inside = [
        step
        for step in workout.planned_steps
        if marker.repeat_from is not None and marker.repeat_from <= step.index < marker.index
    ]
    times = f"{marker.repeat_times} times" if marker.repeat_times else "more than once"
    if not inside or inside[0].number is None or inside[-1].number is None:
        return f"repeat the steps before, {times}"
    first, last = inside[0].number, inside[-1].number
    return (
        f"repeat step {first}, {times}"
        if first == last
        else f"repeat steps {first} to {last}, {times}"
    )


def plan_text(step: Step, sport: str) -> str:
    """The whole plan for a step: '5:00 at 100-110 bpm'."""
    target = target_text(step, sport)
    return f"{duration_text(step)} at {target}" if target else duration_text(step)


def range_shares(done: Done) -> tuple[int, int, int] | None:
    """The shares of the lap's time with a reading that were inside, below and above the range.

    Whole percentages. None when the step had no heart rate or pace range, or no readings.
    """
    return shares_of(done.in_range_s, done.below_range_s, done.above_range_s)


def shares_of(
    inside: float | None, below: float | None, above: float | None
) -> tuple[int, int, int] | None:
    """Seconds inside, below and above a range as whole percentages of their total, or None."""
    if inside is None or below is None or above is None:
        return None
    total = inside + below + above
    if total <= 0:
        return None
    return round(inside / total * 100), round(below / total * 100), round(above / total * 100)


def range_text(done: Done) -> str:
    """The lap's shares as text, or a dash when it has none."""
    shares = range_shares(done)
    return "–" if shares is None else shares_text(*shares)


def shares_text(inside: int, below: int, above: int) -> str:
    """'75%' in range, then only what was out of range: '65% · 24% below · 11% above'."""
    parts = [f"{inside}%"]
    if below:
        parts.append(f"{below}% below")
    if above:
        parts.append(f"{above}% above")
    return " · ".join(parts)


def hr_vs_range(step: Step | None, avg_hr: float | None) -> int | None:
    """How far an average heart rate was from the step's range, in beats per minute.

    0 when it was inside the range, above 0 when over the top of it, below 0 when under the
    bottom. None when the step has no heart rate range of its own (no step, a zone target, or no
    target) or there is no average. The range is compared as it is shown, in whole beats.
    """
    if avg_hr is None or step is None or not _has_range(step, "heart_rate"):
        return None
    low, high = round(step.target_low or 0), round(step.target_high or 0)
    if avg_hr > high:
        return round(avg_hr) - high
    if avg_hr < low:
        return round(avg_hr) - low
    return 0


def pace_vs_range(
    step: Step | None, sport: str, distance_m: float | None, duration_s: float | None
) -> int | None:
    """How far a run's average pace was from the step's pace range, in seconds per kilometre.

    0 when inside, above 0 when slower than the slow end of the range, below 0 when faster than
    the fast end. None unless this is a run, the step has a pace range of its own, and the lap
    has a distance and a time. Compared as the paces are shown, to the second.
    """
    if sport != "running" or step is None or not _has_range(step, "speed"):
        return None
    if not distance_m or not duration_s or not step.target_low or not step.target_high:
        return None
    pace = round(duration_s / distance_m * 1000)
    slowest, fastest = round(1000 / step.target_low), round(1000 / step.target_high)
    if pace > slowest:
        return pace - slowest
    if pace < fastest:
        return pace - fastest
    return 0


def vs_range_text(amount: int, *, pace: bool = False) -> str:
    """'10 bpm above the range', '8 s/km slower than the range' or 'inside the range'."""
    if amount == 0:
        return "inside the range"
    if pace:
        return f"{abs(amount)} s/km {'slower' if amount > 0 else 'faster'} than the range"
    return f"{abs(amount)} bpm {'above' if amount > 0 else 'below'} the range"


def _has_range(step: Step, kind: str) -> bool:
    """Does the step have a range of its own of this kind (not a zone, which has no numbers)?"""
    return (
        step.target_type == kind
        and step.target_zone is None
        and step.target_low is not None
        and step.target_high is not None
    )


def _pace(metres_per_second: float) -> str:
    seconds = round(1000 / metres_per_second)
    return f"{seconds // 60}:{seconds % 60:02d}"


# ---------------------------------------------------------------- the run page

NOT_DONE = "Not done"


@dataclass
class PlanRow:
    """One line of the planned workout table on a run's page, already turned into text."""

    step: str  # '3 Interval, round 2 of 4'
    planned: str  # '4:00 at 120-125 bpm'
    done: str  # '4:00', or '1.00 km · 4:07 /km' for a run, or 'Not done'
    avg_hr: str
    in_range: str  # '75% · 25% below', or a dash when the step had no range
    not_done: bool = False  # a planned step the workout never got to


@dataclass
class TotalRow:
    """One line of the table of steps that were done in more than one lap."""

    step: str  # '1 Interval'
    planned: str
    laps: int
    done: str  # all the laps together: time, and for a run distance and pace
    avg_hr: str
    in_range: str


@dataclass
class PlanView:
    title: str | None  # the workout's name, when it has one
    sport: str  # 'Running' or 'Cycling'
    compliance: int | None  # Garmin's own score
    rows: list[PlanRow]
    linked: bool  # False: the file didn't say which lap was which step, so no row has a result
    totals: list[TotalRow]  # empty when no step was done in more than one lap


def page_view(workout: Workout) -> PlanView:
    """The planned workout as the run page shows it: each lap beside its step, then what's left."""
    rows: list[PlanRow] = []
    if workout.linked:
        for done in workout.laps:
            rows.append(
                PlanRow(
                    step=step_label(done.step, done.round, done.rounds),
                    planned=plan_text(done.step, workout.sport) if done.step else "–",
                    done=_done_text(done, workout.sport),
                    avg_hr="–" if done.avg_hr is None else str(done.avg_hr),
                    in_range=range_text(done),
                )
            )
        rows += [
            PlanRow(
                step=step_label(step, None, None),
                planned=plan_text(step, workout.sport),
                done=NOT_DONE,
                avg_hr="–",
                in_range="–",
                not_done=True,
            )
            for step in workout.not_reached
        ]
    else:
        rows = [
            PlanRow(
                step=step_label(step, None, None),
                planned=plan_text(step, workout.sport),
                done="–",
                avg_hr="–",
                in_range="–",
            )
            for step in workout.planned_steps
        ]
    return PlanView(
        title=workout.name,
        sport=format_type(workout.sport),
        compliance=workout.compliance,
        rows=rows,
        linked=workout.linked,
        totals=[
            TotalRow(
                step=step_label(total.step, None, None),
                planned=plan_text(total.step, workout.sport),
                laps=total.laps,
                done=_came_to(total.duration_s, total.distance_m, workout.sport),
                avg_hr="–" if total.avg_hr is None else str(total.avg_hr),
                in_range=_total_range_text(total),
            )
            for total in step_totals(workout)
        ],
    )


def view_of(conn: sqlite3.Connection, activity_id: int) -> PlanView | None:
    """The run page's planned workout for an activity, or None when it has none."""
    workout = get_workout(conn, activity_id)
    return page_view(workout) if workout else None


def _done_text(done: Done, sport: str) -> str:
    """What a lap came to: its time, and for a run its distance and pace."""
    return _came_to(done.duration_s, done.distance_m, sport)


def _came_to(duration_s: float | None, distance_m: float | None, sport: str) -> str:
    """A time, and for a run its distance and pace: '4:00 · 1.00 km · 4:00 /km'."""
    parts = [format_duration(duration_s)]
    if sport == "running" and distance_m and distance_m > 0:
        parts.append(format_km(distance_m))
        pace = format_pace(distance_m, duration_s)
        if pace != "–":
            parts.append(pace)
    return " · ".join(parts)


def total_shares(total: StepTotal) -> tuple[int, int, int] | None:
    """The shares of a step's whole time with a reading that were inside, below and above."""
    return shares_of(total.in_range_s, total.below_range_s, total.above_range_s)


def _total_range_text(total: StepTotal) -> str:
    shares = total_shares(total)
    return "–" if shares is None else shares_text(*shares)
