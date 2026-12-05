"""Building the export pack: one structured object that both output formats are rendered from.

The pack is what you paste into Claude. It holds Garmin's numbers for your recent runs, your own
ratings and notes, and the context Claude needs to read them correctly.

Privacy rules (plan, milestone M5). The pack never contains GPS coordinates, the owner's name,
Garmin ids or image links, or Garmin's own activity names, which usually contain a place
("<Town> Running"). Every query below names its columns, instead of using SELECT *, so a field
like that can't get in by accident. The only free text is what the owner typed: titles, notes,
the data notes, and what they wrote under About you and your training. Those go in exactly as
typed, so the export page tells you to check them.

Size (plan, milestone M8). The newest weeks are shown in full. Older weeks in the same window are
"compact": their totals are complete but each run is one short line, with no laps or zone times.
Before the window, the months can be added as totals only. The heart rate zone ranges are not
repeated on every run: each distinct set is kept once, and a run says which one it had.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from runlog import dashboard, enrichment, profile, rollups, shoes, workouts
from runlog.enrichment import EnrichmentType
from runlog.export import periods, units
from runlog.export.periods import Highlights, PeriodContext
from runlog.export.units import WEEKDAYS
from runlog.rollups import MIN_STANDING_S, PeriodTotals
from runlog.zones import (
    BOUNDARY_COLUMNS,
    SeriesBreak,
    ZoneRanges,
    ranges_of,
    run_zone_times_of,
)

# 6: shoes (a shoe on each run, and a list of them). 5: review fixes (M11): notes split into
# ratings and text, the watch's share of a rating, a lap's average against its step's range, what
# is not recorded, the easy ceiling. 4: planned workouts (M10). 3: months of history, zone sets,
# easy... (M8).
SCHEMA_VERSION = 6
MAX_WEEKS = 104
MAX_RUNS = 500  # the most `last` can ask for: 104 weeks at 4 runs a week, rounded up
MAX_HISTORY_MONTHS = 240  # twenty years: more than any history there will be
DEFAULT_DETAIL_WEEKS = 12  # how many of the newest weeks are shown in full
RECENT_RUNS_SHOWN = 30  # how many runs the single run page offers to choose from

# What is read about each run, for a pack and for a single run alike. Named columns, never
# SELECT *, so a field like Garmin's own name for the activity can't get in by accident.
_RUN_COLUMNS = (
    "garmin_activity_id, local_date, distance_m, duration_s, avg_hr, max_hr,"
    " avg_cadence, elev_gain_m, aerobic_training_effect, anaerobic_training_effect,"
    " training_load, training_effect_label, watch_feel, watch_rpe,"
    " zone1_s, zone2_s, zone3_s, zone4_s, zone5_s,"
    " below_zone1_s,"
    " run_s, walk_s, stand_s, run_distance_m, walk_distance_m,"
    f" {', '.join(BOUNDARY_COLUMNS)}"
)

# The leftover final lap of a run is left out when it is shorter than this: a few metres.
MIN_LEFTOVER_LAP_M = 100
# It is marked + (not comparable with the full laps) only when it is shorter than this. A longer
# one is a real stretch of running, so it is shown as a lap of its own, with its distance and time.
MAX_MARKED_LEFTOVER_M = 750

# What the app has no place to record, or does not put in the pack. The pack says so, because a
# reader can't tell "nothing happened" from "nothing is recorded". An item is dropped when the
# runner has set up a type with one of its keys: then it is recorded, run by run.
SHOE_KEYS = ("shoes", "shoe", "gear")
NOT_RECORDED = (
    ("shoes", SHOE_KEYS),
    ("the route (coordinates are left out on purpose)", ("route",)),
    ("fuel and drink", ("fuel", "nutrition", "drink")),
    ("the weather and temperature", ("weather", "conditions", "temperature")),
    (
        "stretching, mobility and strength work the watch did not record "
        "(what it did record is under Other activities)",
        ("stretching", "mobility", "strength", "physio"),
    ),
    ("time spent sitting or driving", ("sitting", "driving")),
    (
        "all-day measures other than steps, such as stress and body battery "
        "(the app holds them but leaves them out)",
        (),
    ),
)

FULL, COMPACT = "full", "compact"  # how much a week or a run shows

# The key in the pack's athlete details for the top of zone 2 today: where easy running ends.
EASY_CEILING = "easy_ceiling_bpm"

# The rolling totals count back from today, whatever the pack covers: these many days, each its
# own figure, and the calendar weeks back to this many weeks ago (this week included).
ROLLING_DAYS = (7, 28)
ROLLING_WEEKS = 8

# The day-by-day list also counts back from today: this many days are listed one by one, and the
# longest stretch with no activity at all is looked for over this many.
DAY_LINES = 14
IDLE_LOOKBACK = 28
WATCH_DAY_COLUMNS = ("steps", "resting_hr", "hrv_last_night", "sleep_duration_s")

# A week or month rarely holds more than two moves of the heart rate zones, and each is told in
# full. A long list is summed up instead.
MOST_MOVES_TOLD_IN_FULL = 2


def reading_guide(
    note_keys: list[str],
    *,
    compact: bool = False,
    history: bool = False,
    planned: bool = False,
    easy_ceiling: bool = False,
    limits: bool = False,
    fixed_points: bool = False,
    shoes: bool = False,
) -> list[str]:
    """How to read the pack. It names the types that count as notes, so a type you add appears.

    `easy_ceiling` says the Athlete section gives today's top of zone 2, so the guide can point
    at it. `limits` and `fixed_points` say the runner has typed some, so the guide explains them.
    `shoes` says the runner keeps a list of shoes, so the guide explains the Shoes section.
    """
    notes = ", ".join(note_keys) if note_keys else "none set up"
    guide = [
        "This pack comes from a runner's own training log: numbers recorded by a Garmin watch, "
        "plus notes the runner added in their own words (what counts as notes is explained below).",
        'A missing value means "not recorded". It never means zero. A recorded 0 is a real answer '
        "(for example 0 = no pain).",
        "Pace is minutes per kilometre. Laps show each lap's pace, then in brackets its average "
        "heart rate and the metres climbed (for example 5:41 (149, ↑12 m)). A lap that is not a "
        "whole kilometre also gives its distance and time before its pace (for example "
        "0.40 km in 1:30 = 3:45/km). A lap marked + is the shorter leftover at the end of the run "
        f"(under {MAX_MARKED_LEFTOVER_M / 1000:.2f} km), after the last full lap. It can include "
        "a slow cool-down or walking, so its pace can be much slower than the rest and is not "
        "comparable with the full laps. A longer leftover is not marked: it is a lap of its own.",
        "Running, walking and standing are the watch's own split of a run's time. The pace beside "
        "the running time leaves the walking out, so it is faster than the run's average pace. "
        f"Standing is only listed when it is {MIN_STANDING_S} seconds or more.",
        "Zones (Z1 to Z5) shows the time spent in each of the watch's five heart rate zones. The "
        "heart rates each zone covers are given in a line starting Zone ranges, above the first "
        "run they apply to. A later run with the same ranges says so and names the run that "
        'gave them ("Zone ranges: same as 2026-11-03"), and a run with none saved says that. '
        "The watch sets them for each run's day, and the limits move a few beats over time, so "
        "keep that in mind when comparing zone times between runs. The zone boundaries under "
        "Athlete are today's. Below Z1 is the time under the lowest heart rate of zone 1. Time "
        "with no heart rate reading at all (a strap that lost contact) is in no zone, and is "
        "listed apart where a run has any.",
        "Easy means everything below the top of zone 2: below zone 1, zone 1 and zone 2"
        + (" (today's top of zone 2 is under Athlete)" if easy_ceiling else "")
        + ". Mix gives the share of the time with a heart rate reading that was easy, in zone 3, "
        "and in zones 4 and 5. It describes how the time was spent: easy is not a target, and "
        "zone 3 is useful base work too. A mix only covers the runs that have zone times.",
        f"A quality session is a run with at least {periods.QUALITY_MIN_S // 60} minutes in zones "
        "4 and 5 together that make up at least a third of its time with a heart rate reading. "
        "It is a rule of thumb from the heart rate data, not a label from the watch.",
        "Ratings give the average and the highest of each rating (feel, effort, back and so on) "
        "over the runs that have a value for it, and say how many that was when it isn't every "
        "run. Feel and effort use the watch's own answers where the runner saved none, and the "
        "figure says how many of its values those are.",
        "Training effect (aerobic and anaerobic, 0 to 5) and load, on a run's Also line, are "
        "Garmin's own estimates for the activity. Training effect says how much the session "
        "worked the aerobic and the anaerobic system. Load says how much it taxed the body: "
        "higher is harder. Garmin "
        "does not publish how either is worked out, and both depend on the runner's own fitness "
        "profile, so compare them with the runner's other runs, not with anyone else's. A run "
        "may also carry Garmin's label for it (Aerobic base, Tempo, Recovery and so on): that is "
        "Garmin's classification of the session, not the runner's, it is not a target, and it "
        "can disagree with the runner's own zones and ratings.",
        "Wellness gives daily averages of the resting heart rate, the overnight HRV and the sleep "
        "from the watch, over the days that have a reading: 5 of 7 days means two days had none.",
        "Weeks run Monday to Sunday. A week marked so far, or that starts part-way through, counts "
        "only the days in this pack.",
        "Rolling totals count back from the day the pack was made, whatever the pack covers: the "
        "last 7 and 28 days, then whole Monday-to-Sunday weeks for the weeks before the pack's "
        "window and for any week the window cuts short (the pack's own week totals count only "
        "the days inside it). They are the recent load, so use them rather than a cut week.",
        f"Day by day lists each of the last {DAY_LINES} days, counted back from the day the pack "
        "was made, with what was recorded and the watch's steps for the day. Nothing recorded "
        "means the watch synced that day and there was no activity on it. No data held means "
        "the app has nothing at all for the day, so a rest day can't be told from a missing "
        "export. Steps are the watch's daily count: they show how much a day without a run was "
        "spent on its feet, not what the movement was (sitting and driving are not recorded).",
    ]
    if compact:
        guide.append(
            "A week marked compact is an older week: its totals are complete, but each run is one "
            "line, and the laps, zone times, the run and walk split and any planned workout are "
            "left out to save space (they are not missing)."
        )
    if planned:
        guide.append(
            "A planned workout is a structured session (for example made in Garmin Connect) that "
            "the runner started on the watch. The pack gives the plan, then each lap beside the "
            "step it was done against: its time (and for a run its distance and pace), its average "
            "heart rate, and, for a step with a heart rate or pace range, how far the lap's "
            "average was from the range (for example 10 bpm above the range) and the share of the "
            "lap's time with a reading that was inside the range, with any share below or above "
            "it. Heart rate trails effort in both directions: after a step up the first minute or "
            "more reads below the range, after a step down it reads above it, and after a big drop "
            "it can take several minutes to settle. The average against the range is the fairer "
            "reading for a short step or one that follows a big change, where the share in range "
            "is harsh. A "
            "repeat is listed once in the plan, and its steps appear again for each round. A step "
            "that was done in more than one lap (a long step run as kilometre laps, or a repeated "
            "one) is also given a total for all its laps. Steps not reached are ones the workout "
            "stopped before. Garmin's compliance score is "
            "Garmin's own figure: how it is worked out is not published. Only workouts that were "
            "started can be seen. One that was scheduled and skipped leaves nothing in the data, "
            "so an activity with no planned workout does not mean none was planned."
        )
    if history:
        guide.append(
            "Earlier history lists the calendar months before the weeks, oldest first, as totals "
            "only. A month marked with a date counts only the days from or up to that date."
        )
    if limits:
        guide.append(
            "Limits are the runner's own caps on their training, exactly as they typed them. A "
            "week or a run that reaches one is worth noting, and a plan should stay inside them."
        )
    if fixed_points:
        guide.append(
            "Fixed points are days and routines the runner has to plan around, exactly as they "
            "typed them. A line with a date is only here until that date has passed, and a line "
            "with no date is standing and always here. A day with a fixed point may leave no "
            "room for a run, whatever the data from earlier weeks says."
        )
    if shoes:
        guide.append(
            "Shoe, on a run, is the pair the runner wore, as they named it, and how far that "
            "pair had gone once the run was done, against the distance the runner plans to "
            "replace it at (for example 412.6 of 650 km). A pair's mileage is the mileage the "
            "runner gave it when they added it, plus the runs done in it since. A run from "
            "before then is already inside that starting mileage, so how far the pair had gone "
            "at that run is not known: it shows the pair's mileage on the date the runner gave, "
            "which includes the run (for example 25.5 of 650 km by 2026-12-05, which includes "
            "this run). The Shoes section gives each pair's mileage today, and how many runs and "
            "kilometres of this pack were in it. A run with no shoe has none recorded, which "
            "says nothing about what was worn."
        )
    guide += [
        f"Notes means everything the runner adds themselves: {notes}. The pack counts the runs "
        "that have notes in two ways: ratings are the numbers among them (such as back and "
        "achilles) and text is the words (such as the title and notes). Feel and effort "
        f"({', '.join(enrichment.WATCH_KEYS)}) are not notes: they are the watch's own questions "
        "after a run, which the runner can confirm or change. The Data notes section is something "
        "else: remarks about how to read the data.",
        "A value marked (watch) was recorded by the watch's own questions after the run and has "
        "not been confirmed by the runner.",
        'A run that says "Notes ...: not recorded" has no notes although it should have. A run '
        "from before the runner started recording notes says nothing about them (see the data "
        "notes).",
        "Garmin's own names for the runs, places, coordinates and ids are left out of this pack. "
        "The text the runner typed (About the runner, Training phase, Data notes, titles and "
        "notes) is exactly as they typed it.",
    ]
    return guide


@dataclass
class LapLine:
    number: int
    distance_km: float | None
    duration_s: float | None
    duration: str
    pace: str | None  # minutes per kilometre, like "5:59"
    avg_hr: int | None
    climb_m: int | None  # metres climbed during the lap
    # The short leftover final lap, under MAX_MARKED_LEFTOVER_M: its pace is not comparable.
    partial: bool


@dataclass
class PlannedStep:
    """One line of a planned workout's plan: a step, or a repeat of the steps before it."""

    step: int | None  # the step's number in the plan, from 1. None for a repeat line
    name: str | None  # the step's own name, or what it is for ("Warm up")
    planned: str  # for example "5:00 at 100-110 bpm", or "repeat steps 3 to 4, 4 times"
    target_type: str | None  # "heart_rate", "speed" or "cadence". None: the step has no target
    target_zone: int | None  # when the target is one of the watch's zones
    # A custom range. Beats per minute, metres per second, or steps per minute (running) or
    # revolutions per minute (cycling).
    target_low: float | None
    target_high: float | None


@dataclass
class PlannedLap:
    """One lap of an activity done against a plan: the step it belonged to, and what it came to."""

    lap: int  # 1 for the first lap
    step: int | None  # the plan's step number. None: the lap is outside the plan
    name: str | None
    round: int | None  # which round of a repeat, from 1
    rounds: int | None  # how many rounds the repeat has in all
    duration_s: int | None
    duration: str
    distance_km: float | None
    pace: str | None  # minutes per kilometre. Runs only
    avg_hr: int | None
    max_hr: int | None
    # The shares of the lap's time with a reading that were inside, below and above the step's
    # heart rate or pace range. None when the step had no range, or no readings.
    in_range_pct: int | None
    below_range_pct: int | None
    above_range_pct: int | None
    # How far the lap's average was from the step's range: 0 inside it, above 0 over it, below 0
    # under it. Beats per minute for a heart rate range, seconds per kilometre slower (above 0)
    # or faster (below 0) for a pace range. None when the step had no such range.
    avg_hr_vs_range: int | None = None
    pace_vs_range: int | None = None


@dataclass
class PlannedStepTotal:
    """All the laps done against one step, added up. Only for a step done in more than one lap."""

    step: int  # the plan's step number
    name: str | None
    laps: int
    duration_s: int | None
    duration: str
    distance_km: float | None
    pace: str | None  # minutes per kilometre. Runs only
    avg_hr: int | None  # the laps' averages, each counting for the time it lasted
    in_range_pct: int | None
    below_range_pct: int | None
    above_range_pct: int | None
    avg_hr_vs_range: int | None = None  # as on PlannedLap
    pace_vs_range: int | None = None


@dataclass
class PlannedWorkoutEntry:
    """The workout an activity was done against, and how it went (M10)."""

    name: str | None  # as the runner named it in Garmin Connect
    sport: str  # "running" or "cycling"
    compliance_score: int | None  # Garmin's own score, 0 to 100
    steps: int  # how many steps the plan has, repeat lines not counted
    # False when the file didn't say which lap was which step: then `laps` is empty.
    linked: bool
    plan: list[PlannedStep]
    laps: list[PlannedLap]
    # A total for each step that was done in more than one lap (a long step run as kilometre
    # laps, or a repeated one). A step done in one lap is its lap.
    step_totals: list[PlannedStepTotal]
    not_reached: list[int]  # the numbers of steps the workout stopped before


@dataclass
class ZoneTime:
    """Time spent in one heart rate zone."""

    zone: int  # 1 to 5
    seconds: int
    time: str


@dataclass
class ZoneBand:
    """The heart rates one zone covered: from low to high, both included."""

    zone: int
    low_bpm: int
    high_bpm: int


@dataclass
class ZoneSet:
    """One set of zone ranges that some runs had. Each is kept once, not on every run (M8).

    A run points at its set by number. A set can come back (the watch moves the zones and later
    moves them back), so the dates say when the first and the last run with it were.
    """

    number: int
    first_date: str
    last_date: str
    below_zone1_under_bpm: int  # the heart rate zone 1 started at
    zones: list[ZoneBand]


@dataclass
class RunWalk:
    """The watch's split of a run, or of several runs added up: running, walking and standing."""

    running_s: int
    running: str
    running_km: float | None
    running_pace: str | None  # leaves the walking out
    walking_s: int
    walking: str
    walking_km: float | None
    standing_s: int
    standing: str


@dataclass
class Rating:
    """One saved value for a run: a rating, a number, a yes or no, or some text."""

    key: str
    kind: str  # scale, number, bool or text
    value: float | int | bool | str
    note: str | None = None


@dataclass
class RunEntry:
    date: str
    weekday: str
    title: str | None  # a title the owner typed. Never Garmin's own name for the activity
    distance_km: float | None
    duration_s: float | None
    duration: str
    pace: str | None
    avg_hr: int | None
    max_hr: int | None
    cadence_spm: int | None
    elevation_gain_m: int | None
    aerobic_training_effect: float | None
    anaerobic_training_effect: float | None
    training_load: float | None
    # Garmin's own label for the run, as it spells it ("AEROBIC_BASE", "TEMPO"). None: it gave none,
    # or this is a compact run (the training figures are left out of those)
    training_label: str | None
    run_walk: RunWalk | None  # None when the watch gave no split for this run
    zones: list[ZoneTime]  # empty when the watch gave no zone times
    zone_set: int | None  # the number of the ZoneSet this run had. None: no saved ranges
    below_zone1_s: int | None  # the time under the lowest heart rate of zone 1
    below_zone1: str | None
    no_reading_s: int | None  # time with no heart rate reading at all, in no zone
    no_reading: str | None
    easy_s: int | None  # time easy (D31) and its share of the time with a reading
    easy: str | None
    easy_pct: float | None
    # "recorded": the run has notes (anything but the watch's feel and effort, D25). "not_recorded":
    # it should have, but has none (not the same as zero). "before_notes_started": from before the
    # runner began recording notes.
    notes_status: str
    entries: list[Rating] = field(default_factory=list)
    # The watch's own answers for feel and effort, only where the owner hasn't saved their own.
    watch_suggestions: dict[str, int] = field(default_factory=dict)
    laps: list[LapLine] = field(default_factory=list)
    planned_workout: PlannedWorkoutEntry | None = None  # None: none that we can see (or compact)
    shoe: str | None = None  # the pair worn, as the runner named it. None: none recorded
    # How far that pair had gone once this run was done, and the distance the runner replaces it
    # at. None: no shoe. A run in the mileage the runner gave the pair has the date that mileage is
    # for in shoe_km_as_of, and the figure then includes the run (how far it had gone at the run
    # itself isn't known). None there: the figure is the mileage after this run
    shoe_km: float | None = None
    shoe_replace_at_km: float | None = None
    shoe_km_as_of: str | None = None
    # "compact": a run in an older week. Its laps, zones, split, cadence and training figures are
    # left out to save space, which is not the same as not recorded.
    detail: str = FULL


@dataclass
class OtherActivity:
    date: str
    weekday: str
    type: str
    duration_s: float | None
    duration: str
    avg_hr: int | None
    distance_km: float | None
    planned_workout: PlannedWorkoutEntry | None = None


@dataclass
class LegendItem:
    key: str
    label: str
    kind: str
    scale_min: int | None
    scale_max: int | None
    hint: str | None
    retired: bool
    source: str  # "watch" for feel and effort, which are not notes; "runner" for the rest


@dataclass
class Totals:
    """Added-up figures for a whole pack, a week or a month (the same code works out all three)."""

    runs: int
    distance_km: float
    duration_s: float
    duration: str
    avg_pace: str | None
    climb_m: int
    avg_hr: int | None
    run_walk: RunWalk | None  # only over the runs that have a split
    run_walk_runs: int  # how many runs that was
    zones: list[ZoneTime]  # only over the runs that have zone times
    zones_runs: int
    runs_with_notes: int  # anything the runner wrote: ratings, text, or both (D25)
    other_activities: int
    other_duration_s: int
    other_duration: str
    easy_mix: periods.EasyMix | None = None  # over the runs that have zone times
    longest_run: periods.LongestRun | None = None
    quality_sessions: list[str] = field(default_factory=list)  # dates, oldest first
    ratings: list[periods.RatingStat] = field(default_factory=list)
    wellness: periods.WellnessStats | None = None
    # Of the runs with notes: those with numbers (back, achilles) and those with words (title,
    # notes). A run with both is in both. "Notes on 4 of 5 runs" can mean four scores and no text.
    runs_with_ratings: int = 0
    runs_with_text: int = 0


@dataclass
class NoteCounts:
    """How many runs have notes, and of those how many have ratings and how many have text."""

    any: int
    ratings: int
    text: int


@dataclass
class RollingTotal:
    """Added-up figures for a stretch of days, counted from the database and not from the pack."""

    label: str  # "Last 7 days (Wed 2026-11-25 to Tue 2026-12-01)", "Week of Mon 2026-11-16"
    first_day: str  # the days it counts
    last_day: str
    runs: int
    distance_km: float
    duration_s: float
    duration: str
    easy_pct: float | None  # the share of the time with a reading that was easy. None: no zones
    zones_runs: int  # how many of the runs the easy share is over
    longest_run_km: float | None
    km_per_week: float | None  # only where the stretch is a few weeks long
    note: str | None  # says so where the pack counts only part of the stretch


@dataclass
class RollingTotals:
    """The recent load, whatever window the pack was asked for (M11)."""

    as_of: str  # the day they are counted back from: the day the pack was made
    days: list[RollingTotal]  # the last 7 days and the last 28
    weeks: list[RollingTotal]  # whole weeks the pack doesn't give in full, oldest first


@dataclass
class DayActivity:
    """One activity on a day: a run, or anything else the watch recorded."""

    type: str  # Garmin's type key, like "running" or "indoor_cycling"
    is_run: bool
    duration: str
    distance_km: float | None


@dataclass
class DayEntry:
    """One day of the day-by-day list."""

    date: str
    weekday: str
    # "activity": something was recorded. "nothing_recorded": the watch synced that day and
    # there was no activity on it. "no_data_held": the app has nothing for the day at all.
    status: str
    activities: list[DayActivity]
    steps: int | None  # the watch's count for the day (so far, for today). None: not held


@dataclass
class IdleStretch:
    """A run of days in a row with no activity of any kind."""

    first_day: str
    last_day: str
    days: int
    ongoing: bool  # it reaches today, so it may still end


@dataclass
class DayByDay:
    """The last days one by one, and how long the quietest stretch was (M11)."""

    as_of: str  # the day it is counted back from: the day the pack was made
    days: list[DayEntry]  # oldest first. Days before the app held anything are not listed
    nothing_recorded_days: int
    no_data_days: int
    idle_lookback_days: int  # how many days the longest stretch was looked for over
    longest_idle: IdleStretch | None  # None: every day in that time had an activity
    last_run: str | None  # the date of the latest run held. None: no run at all
    days_since_last_run: int | None


@dataclass
class WeekEntry:
    """One Monday-to-Sunday week of the pack, with its own totals."""

    week_start: str  # the Monday
    week_end: str  # the Sunday
    counted_from: str  # the part of the week inside the pack
    counted_to: str
    partial: str | None  # "so far", "from Thu 2026-10-29" and so on; None for a whole week
    totals: Totals
    runs: list[RunEntry]
    other_activities: list[OtherActivity]
    detail: str = FULL  # "compact" for an older week: one line per run
    zone_note: str | None = None  # says so when the heart rate zones moved during the week


@dataclass
class MonthEntry:
    """One calendar month of the earlier history: totals only, with no runs listed."""

    month: str  # "2026-08"
    month_start: str  # the 1st
    month_end: str  # and the last day
    counted_from: str  # the part of it that is covered
    counted_to: str
    partial: str | None  # "from Wed 2022-02-02", "to Sun 2026-08-30"; None for a whole month
    totals: Totals
    zone_note: str | None = None


@dataclass
class TrainingPhase:
    """Which phase the runner is in, and what each phase looks like for them (D24)."""

    current: str  # "base" or "block"
    statement: str  # "Right now the runner is in a training block."
    base_building: list[str]  # the runner's own description, one entry per line. Empty: none
    training_block: list[str]


@dataclass
class FixedPointEntry:
    """Something the runner has to plan around: on a date or dates, or standing (no dates)."""

    first_day: str | None  # None: a standing line, such as a weekly routine
    last_day: str | None  # the same as first_day for a single day
    text: str  # as the runner typed it


@dataclass
class ShoeEntry:
    """A pair of shoes: how far it has gone, and how much of that is in this pack."""

    name: str  # as the runner named it
    km: float  # the mileage they gave it, plus the runs done in it since
    replace_at_km: float  # the distance they plan to replace it at
    used_pct: int  # km as a share of replace_at_km
    status: str  # "in use", "nearly at its limit", "past its limit" or "retired"
    retired_on: str | None
    runs_in_pack: int
    km_in_pack: float


@dataclass
class Selection:
    """What was asked for: the last N runs, the last N weeks, or everything since a date."""

    kind: str  # "last_runs", "weeks" or "since"
    label: str  # for example "last 2 runs"


@dataclass
class Pack:
    generated_on: str
    window_start: str
    window_end: str
    selection: Selection
    about_runner: list[str]  # what the runner wrote about themselves and their goals, per line
    training_phase: TrainingPhase | None  # None until the runner has said which phase they are in
    limits: list[str]  # the runner's own caps, one entry per line they typed. Empty: none
    fixed_points: list[FixedPointEntry]  # dated ones not yet past, soonest first, then standing
    athlete: dict[str, Any]
    reading_guide: list[str]
    data_notes: list[str]
    missing_data: list[str]  # what the pack can't say, worked out from the data (M8)
    not_recorded: list[str]  # what the app never records or leaves out, whatever the data (M11)
    notes_types: list[str]  # the keys that count as notes: everything but feel and effort (D25)
    legend: list[LegendItem]
    totals: Totals
    detail_weeks: int  # how many of the newest weeks are shown in full
    history: list[MonthEntry]  # the months before the window, oldest first. Empty: none asked for
    zone_sets: list[ZoneSet]  # the zone ranges the runs in full had, each kept once
    weeks: list[WeekEntry]
    rolling: RollingTotals
    daily: DayByDay
    # The pairs in use, and any retired pair a run in the pack was done in. Empty: no shoes kept
    shoes: list[ShoeEntry] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION

    @property
    def runs(self) -> list[RunEntry]:
        """Every run, oldest first, whichever week it is in."""
        return [run for week in self.weeks for run in week.runs]

    @property
    def other_activities(self) -> list[OtherActivity]:
        return [activity for week in self.weeks for activity in week.other_activities]

    def zone_set(self, number: int | None) -> ZoneSet | None:
        return next((one for one in self.zone_sets if one.number == number), None)


@dataclass
class RunExport:
    """One run on its own, with none of the pack's context: the export for an AI that has it.

    It is the run's block of a pack and nothing else: no profile, reading guide, totals or days
    around it.
    """

    generated_on: str
    run: RunEntry
    zone_set: ZoneSet | None  # the heart rate ranges this run had. None: none were saved
    notes_types: list[str]  # the keys that count as notes, so the run can say what "notes" covers


@dataclass
class RunChoice:
    """One run in the list to pick from."""

    id: int  # the id in the run's page address. It is never put in an export
    date: str
    weekday: str
    distance_km: float | None
    duration: str


def check_choice(
    *,
    today: date,
    weeks: int | None = None,
    last: int | None = None,
    since: date | None = None,
    history_months: int = 0,
    detail_weeks: int = DEFAULT_DETAIL_WEEKS,
) -> None:
    """Raise ValueError, with a message for the person, unless exactly one valid choice was made.

    This needs no database, so a command or a page can check before it opens one.
    """
    if len([value for value in (weeks, last, since) if value is not None]) != 1:
        raise ValueError("choose exactly one of weeks, last or since")
    if weeks is not None and not 1 <= weeks <= MAX_WEEKS:
        raise ValueError(f"weeks must be from 1 to {MAX_WEEKS}")
    if last is not None and not 1 <= last <= MAX_RUNS:
        raise ValueError(f"last must be from 1 to {MAX_RUNS}")
    if since is not None and since > today:
        raise ValueError("since must not be in the future")
    if since is not None and (today - since).days >= MAX_WEEKS * 7:
        raise ValueError(f"since must be within the last {MAX_WEEKS} weeks")
    if not 0 <= history_months <= MAX_HISTORY_MONTHS:
        raise ValueError(f"history must be from 0 to {MAX_HISTORY_MONTHS} months")
    if not 1 <= detail_weeks <= MAX_WEEKS:
        raise ValueError(f"detail-weeks must be from 1 to {MAX_WEEKS}")


def build_pack(
    conn: sqlite3.Connection,
    *,
    today: date,
    weeks: int | None = None,
    last: int | None = None,
    since: date | None = None,
    history_months: int = 0,
    detail_weeks: int = DEFAULT_DETAIL_WEEKS,
    extra_notes: tuple[str, ...] = (),
) -> Pack:
    """The pack for exactly one of: the last `weeks` weeks, the last `last` runs, or `since` a date.

    Every choice ends today. The last runs also bring in the cross-training done since the oldest
    of them, so the load in between is complete.

    `history_months` adds that many calendar months before the window as totals only (0: none).
    The newest `detail_weeks` weeks are shown in full and any older week in the window is compact.
    `extra_notes` are added to the data notes, for example to say the pack was cut down to fit.
    """
    check_choice(
        today=today,
        weeks=weeks,
        last=last,
        since=since,
        history_months=history_months,
        detail_weeks=detail_weeks,
    )

    run_ids: list[int] | None = None  # set when the pack is "the last N runs"
    if weeks is not None:
        start = today - timedelta(days=weeks * 7 - 1)
        selection = Selection("weeks", f"last {units.count(weeks, 'week')}")
    elif last is not None:
        picked = conn.execute(
            "SELECT garmin_activity_id, local_date FROM activities"
            " WHERE is_run = 1 AND local_date <= ? ORDER BY start_time_utc DESC LIMIT ?",
            (today.isoformat(), last),
        ).fetchall()
        run_ids = [row["garmin_activity_id"] for row in picked]
        start = date.fromisoformat(min(row["local_date"] for row in picked)) if picked else today
        label = "last run" if len(picked) == 1 else f"last {len(picked)} runs"
        selection = Selection("last_runs", label)
    else:
        assert since is not None
        start = since
        selection = Selection("since", f"since {since.isoformat()}")

    notes_start = profile.get_enrichment_start_date(conn)
    types = enrichment.list_types(conn)
    note_keys = enrichment.note_type_keys(types)
    values = profile.all_values(conn)

    if run_ids is None:
        run_filter, run_args = "local_date BETWEEN ? AND ?", (start.isoformat(), today.isoformat())
    else:
        marks = ", ".join("?" for _ in run_ids) or "NULL"
        run_filter, run_args = f"garmin_activity_id IN ({marks})", tuple(run_ids)
    run_rows = conn.execute(
        f"SELECT {_RUN_COLUMNS}"
        f" FROM activities WHERE is_run = 1 AND {run_filter} ORDER BY start_time_utc",
        run_args,
    ).fetchall()
    run_ids_in_pack = [row["garmin_activity_id"] for row in run_rows]
    saved = _saved_entries(conn, run_ids_in_pack)

    # The totals come from the same rows the runs and other activities below came from, so a
    # week's total always matches the runs listed under it, and always matches the main page.
    pack_run_ids = set(run_ids_in_pack)
    rows = [
        row
        for row in rollups.load_activities(conn, start, today)
        if not row["is_run"] or row["garmin_activity_id"] in pack_run_ids
    ]
    week_periods = rollups.weeks(rows, start, today)
    # The newest `detail_weeks` weeks are shown in full, the weeks before them compactly.
    detail_from = week_periods[-detail_weeks:][0].counted_from.isoformat()
    laps = _laps(
        conn, [row["garmin_activity_id"] for row in run_rows if row["local_date"] >= detail_from]
    )

    worn = shoes.shoes_at_runs(conn, run_ids_in_pack)
    runs: list[RunEntry] = []
    ranges_by_run: list[tuple[RunEntry, ZoneRanges]] = []
    for row in run_rows:
        compact = row["local_date"] < detail_from
        entry = _run_entry(row, saved, laps, notes_start, compact)
        _set_shoe(entry, worn.get(row["garmin_activity_id"]))
        if not compact:
            entry.planned_workout = _planned_workout(conn, row["garmin_activity_id"])
        runs.append(entry)
        ranges = ranges_of(row)
        if ranges is not None and not compact:
            ranges_by_run.append((entry, ranges))
    zone_sets = _assign_zone_sets(ranges_by_run)

    other = [
        OtherActivity(
            date=row["local_date"],
            weekday=units.weekday(row["local_date"]),
            type=row["type"],
            duration_s=row["duration_s"],
            duration=units.clock(row["duration_s"]),
            avg_hr=row["avg_hr"],
            distance_km=units.km(row["distance_m"]),
            planned_workout=(
                None
                if row["local_date"] < detail_from
                else _planned_workout(conn, row["garmin_activity_id"])
            ),
        )
        for row in conn.execute(
            "SELECT garmin_activity_id, local_date, type, duration_s, avg_hr, distance_m"
            " FROM activities"
            " WHERE is_run = 0 AND local_date BETWEEN ? AND ? ORDER BY start_time_utc",
            (start.isoformat(), today.isoformat()),
        )
    ]

    first_run = dashboard.first_run_day(conn)
    history_start = _history_start(start, history_months, first_run)
    span_start = history_start or start
    breaks = dashboard.series_breaks(conn)
    rated = periods.rating_values(conn, span_start, today)
    context = PeriodContext(
        ratings=rated.values,
        order=periods.rating_order(types),
        wellness=periods.load_wellness(conn, span_start, today),
        from_watch=rated.from_watch,
    )

    week_entries = []
    for period in week_periods:
        first, last_day = period.counted_from.isoformat(), period.counted_to.isoformat()
        week_runs = [run for run in runs if first <= run.date <= last_day]
        week_entries.append(
            WeekEntry(
                week_start=period.first_day.isoformat(),
                week_end=period.last_day.isoformat(),
                counted_from=first,
                counted_to=last_day,
                partial=_partial_note(period),
                totals=_totals(
                    period,
                    _note_counts(week_runs),
                    context.highlights(period, _run_rows_in(rows, period)),
                ),
                runs=week_runs,
                other_activities=[a for a in other if first <= a.date <= last_day],
                detail=COMPACT if first < detail_from else FULL,
                zone_note=_zone_note(breaks, period),
            )
        )

    whole = rollups.totals(rows, start, today)
    totals = _totals(
        whole,
        _note_counts(runs),
        context.highlights(whole, _run_rows_in(rows, whole)),
    )

    history: list[MonthEntry] = []
    history_rows: list[sqlite3.Row] = []
    if history_start is not None:
        history_end = start - timedelta(days=1)
        history_rows = rollups.load_activities(conn, history_start, history_end)
        noted = periods.noted_runs(conn, history_start, history_end)
        for period in rollups.months(history_rows, history_start, history_end):
            month_runs = _run_rows_in(history_rows, period)
            history.append(
                MonthEntry(
                    month=f"{period.first_day:%Y-%m}",
                    month_start=period.first_day.isoformat(),
                    month_end=period.last_day.isoformat(),
                    counted_from=period.counted_from.isoformat(),
                    counted_to=period.counted_to.isoformat(),
                    partial=_partial_note(period, through_today=False),
                    totals=_totals(
                        period,
                        NoteCounts(
                            any=_count_in(month_runs, noted.any),
                            ratings=_count_in(month_runs, noted.ratings),
                            text=_count_in(month_runs, noted.text),
                        ),
                        context.highlights(period, month_runs),
                    ),
                    zone_note=_zone_note(breaks, period),
                )
            )

    used_type_keys = {entry.key for run in runs for entry in run.entries}
    shoe_entries = _shoe_entries(shoes.list_uses(conn), runs)
    kept_shoes = bool(conn.execute("SELECT 1 FROM shoes LIMIT 1").fetchone())
    athlete = _athlete(values)
    limit_lines = _typed_lines(values.get(profile.LIMITS, ""))
    fixed_point_entries = _fixed_points(values, today)
    return Pack(
        generated_on=today.isoformat(),
        window_start=start.isoformat(),
        window_end=today.isoformat(),
        selection=selection,
        about_runner=_typed_lines(values.get(profile.ABOUT_ME, "")),
        training_phase=_training_phase(values),
        limits=limit_lines,
        fixed_points=fixed_point_entries,
        athlete=athlete,
        reading_guide=reading_guide(
            note_keys,
            compact=any(week.detail == COMPACT for week in week_entries),
            history=bool(history),
            planned=any(run.planned_workout for run in runs)
            or any(activity.planned_workout for activity in other),
            easy_ceiling=EASY_CEILING in athlete,
            limits=bool(limit_lines),
            fixed_points=bool(fixed_point_entries),
            shoes=bool(shoe_entries),
        ),
        data_notes=[*_data_notes(values, notes_start, note_keys), *extra_notes],
        missing_data=_missing_data(
            conn,
            run_rows=[row for row in [*history_rows, *rows] if row["is_run"]],
            runs=runs,
            context=context,
            span_start=span_start,
            today=today,
            first_run_reached=first_run if history_start == first_run else None,
        ),
        not_recorded=_not_recorded(types, shoes_kept=kept_shoes),
        notes_types=note_keys,
        legend=_legend(types, used_type_keys),
        totals=totals,
        detail_weeks=detail_weeks,
        history=history,
        zone_sets=zone_sets,
        weeks=week_entries,
        rolling=_rolling_totals(
            conn,
            today=today,
            window_start=start,
            first_run=first_run,
            # A week the pack gives in full from its first day needs no second line.
            shown_whole={
                week.week_start for week in week_entries if week.counted_from == week.week_start
            },
        ),
        daily=_day_by_day(conn, today=today),
        shoes=shoe_entries,
    )


# ---------------------------------------------------------------- one run on its own


def find_run(conn: sqlite3.Connection, which: str, *, today: date) -> int:
    """The id of the run asked for: "latest", a date like 2026-11-22, or a run's id.

    Raises ValueError, with a message for the person, when there is no such run or when a date
    has more than one run on it.
    """
    which = which.strip()
    if which.lower() == "latest":
        found = conn.execute(
            "SELECT garmin_activity_id FROM activities"
            " WHERE is_run = 1 AND local_date <= ? ORDER BY start_time_utc DESC LIMIT 1",
            (today.isoformat(),),
        ).fetchone()
        if found is None:
            raise ValueError("There are no runs yet.")
        return found["garmin_activity_id"]
    if which.isdecimal() and len(which) <= 18:  # longer than any id, and too big for SQLite
        found = conn.execute(
            "SELECT garmin_activity_id FROM activities WHERE is_run = 1 AND garmin_activity_id = ?",
            (int(which),),
        ).fetchone()
        if found is None:
            raise ValueError(f"There is no run with the id {which}.")
        return found["garmin_activity_id"]
    try:
        day = date.fromisoformat(which)
    except ValueError:
        raise ValueError(
            "Say which run: latest, a date like 2026-11-22, or the id from a run's page address."
        ) from None
    on_the_day = conn.execute(
        "SELECT garmin_activity_id, distance_m FROM activities"
        " WHERE is_run = 1 AND local_date = ? ORDER BY start_time_utc",
        (day.isoformat(),),
    ).fetchall()
    if not on_the_day:
        raise ValueError(f"There is no run on {day.isoformat()}.")
    if len(on_the_day) > 1:
        runs = ", ".join(
            f"{units.km(row['distance_m']) or '?'} km is {row['garmin_activity_id']}"
            for row in on_the_day
        )
        raise ValueError(
            f"There are {len(on_the_day)} runs on {day.isoformat()} ({runs}). Choose one by its id."
        )
    return on_the_day[0]["garmin_activity_id"]


def recent_runs(
    conn: sqlite3.Connection,
    *,
    today: date,
    limit: int = RECENT_RUNS_SHOWN,
    include: int | None = None,
) -> list[RunChoice]:
    """The newest runs, newest first, to pick one from. `include` adds a run if it is older."""
    rows = conn.execute(
        "SELECT garmin_activity_id, local_date, distance_m, duration_s FROM activities"
        " WHERE is_run = 1 AND (garmin_activity_id = ? OR garmin_activity_id IN ("
        "   SELECT garmin_activity_id FROM activities"
        "   WHERE is_run = 1 AND local_date <= ? ORDER BY start_time_utc DESC LIMIT ?))"
        " ORDER BY start_time_utc DESC",
        (include, today.isoformat(), limit),
    )
    return [
        RunChoice(
            id=row["garmin_activity_id"],
            date=row["local_date"],
            weekday=units.weekday(row["local_date"]),
            distance_km=units.km(row["distance_m"]),
            duration=units.clock(row["duration_s"]),
        )
        for row in rows
    ]


def build_run(conn: sqlite3.Connection, *, today: date, activity_id: int) -> RunExport:
    """One run as the pack tells it, in full, without the pack around it.

    Raises ValueError when the id is not a run.
    """
    row = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM activities WHERE is_run = 1 AND garmin_activity_id = ?",
        (activity_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"There is no run with the id {activity_id}.")
    entry = _run_entry(
        row,
        _saved_entries(conn, [activity_id]),
        _laps(conn, [activity_id]),
        profile.get_enrichment_start_date(conn),
        compact=False,
    )
    entry.planned_workout = _planned_workout(conn, activity_id)
    _set_shoe(entry, shoes.shoes_at_runs(conn, [activity_id]).get(activity_id))
    ranges = ranges_of(row)
    zone_sets = _assign_zone_sets([(entry, ranges)]) if ranges is not None else []
    return RunExport(
        generated_on=today.isoformat(),
        run=entry,
        zone_set=zone_sets[0] if zone_sets else None,
        notes_types=enrichment.note_type_keys(enrichment.list_types(conn)),
    )


# ---------------------------------------------------------------- what goes in each part


def _run_entry(
    row: sqlite3.Row,
    saved: dict[int, tuple[str | None, list[Rating]]],
    laps: dict[int, list[LapLine]],
    notes_start: date | None,
    compact: bool,
) -> RunEntry:
    """One run. A compact run (in an older week) leaves out the laps, zones and the other detail."""
    activity_id = row["garmin_activity_id"]
    title, entries = saved.get(activity_id, (None, []))
    times = run_zone_times_of(row)
    has_mix = times is not None and times.measured_s > 0
    below_zone1_s = _at_least_a_second(times.below_s if times else None)
    no_reading_s = _at_least_a_second(times.no_reading_s if times else None)
    return RunEntry(
        date=row["local_date"],
        weekday=units.weekday(row["local_date"]),
        title=title,
        distance_km=units.km(row["distance_m"]),
        duration_s=row["duration_s"],
        duration=units.clock(row["duration_s"]),
        pace=units.pace(row["distance_m"], row["duration_s"]),
        avg_hr=row["avg_hr"],
        max_hr=row["max_hr"],
        cadence_spm=None if compact else units.whole(row["avg_cadence"]),
        elevation_gain_m=units.whole(row["elev_gain_m"]),
        aerobic_training_effect=None
        if compact
        else units.one_decimal(row["aerobic_training_effect"]),
        anaerobic_training_effect=(
            None if compact else units.one_decimal(row["anaerobic_training_effect"])
        ),
        training_load=None if compact else units.whole(row["training_load"]),
        training_label=None if compact else row["training_effect_label"],
        run_walk=None if compact else _run_walk(row),
        zones=[] if compact else _zone_times([row[f"zone{number}_s"] for number in range(1, 6)]),
        zone_set=None,  # filled in once every run's ranges are known
        below_zone1_s=None if compact else below_zone1_s,
        below_zone1=None if compact or below_zone1_s is None else units.clock(below_zone1_s),
        no_reading_s=None if compact else no_reading_s,
        no_reading=None if compact or no_reading_s is None else units.clock(no_reading_s),
        easy_s=round(times.easy_s) if has_mix and times else None,
        easy=units.clock(times.easy_s) if has_mix and times else None,
        easy_pct=round(times.easy_s / times.measured_s * 100, 1) if has_mix and times else None,
        notes_status=_notes_status(
            bool(title) or any(enrichment.is_note_key(entry.key) for entry in entries),
            row["local_date"],
            notes_start,
        ),
        entries=entries,
        watch_suggestions=_watch_suggestions(row, {entry.key for entry in entries}),
        laps=[] if compact else laps.get(activity_id, []),
        detail=COMPACT if compact else FULL,
    )


def _assign_zone_sets(runs: list[tuple[RunEntry, ZoneRanges]]) -> list[ZoneSet]:
    """Give each distinct set of zone ranges a number, and tell each run which one it had."""
    sets: list[ZoneSet] = []
    by_ranges: dict[tuple[tuple[int, int], ...], ZoneSet] = {}
    for entry, ranges in runs:
        key = tuple((zone.low_bpm, zone.high_bpm) for zone in ranges.zones)
        found = by_ranges.get(key)
        if found is None:
            found = ZoneSet(
                number=len(sets) + 1,
                first_date=entry.date,
                last_date=entry.date,
                below_zone1_under_bpm=ranges.below_zone1_under_bpm,
                zones=[ZoneBand(zone.zone, zone.low_bpm, zone.high_bpm) for zone in ranges.zones],
            )
            by_ranges[key] = found
            sets.append(found)
        found.last_date = entry.date
        entry.zone_set = found.number
    return sets


def _saved_entries(
    conn: sqlite3.Connection, activity_ids: list[int]
) -> dict[int, tuple[str | None, list[Rating]]]:
    """For each run with saved values: the owner's title, and the other values in type order."""
    if not activity_ids:
        return {}
    marks = ", ".join("?" for _ in activity_ids)
    rows = conn.execute(
        "SELECT e.activity_id, t.key, t.value_kind, e.value_num, e.value_text, e.note"
        " FROM enrichments e JOIN enrichment_types t ON t.id = e.type_id"
        f" WHERE e.activity_id IN ({marks}) ORDER BY t.sort_order, t.id",
        activity_ids,
    )
    result: dict[int, tuple[str | None, list[Rating]]] = {}
    for row in rows:
        title, entries = result.setdefault(row["activity_id"], (None, []))
        if row["key"] == "title":
            result[row["activity_id"]] = (row["value_text"], entries)
            continue
        kind = row["value_kind"]
        if kind == "text":
            value: float | int | bool | str = row["value_text"]
        elif kind == "bool":
            value = bool(row["value_num"])
        else:
            value = units.plain_number(row["value_num"])
        entries.append(Rating(key=row["key"], kind=kind, value=value, note=row["note"]))
    return result


def _laps(conn: sqlite3.Connection, activity_ids: list[int]) -> dict[int, list[LapLine]]:
    if not activity_ids:
        return {}
    marks = ", ".join("?" for _ in activity_ids)
    rows = conn.execute(
        "SELECT activity_id, lap_index, distance_m, duration_s, avg_hr, elev_gain_m, is_partial"
        " FROM laps"
        f" WHERE activity_id IN ({marks}) ORDER BY activity_id, lap_index",
        activity_ids,
    )
    result: dict[int, list[LapLine]] = {}
    for row in rows:
        if row["is_partial"] and (row["distance_m"] or 0) < MIN_LEFTOVER_LAP_M:
            continue
        result.setdefault(row["activity_id"], []).append(
            LapLine(
                number=row["lap_index"] + 1,
                distance_km=units.km(row["distance_m"], decimals=3),
                duration_s=row["duration_s"],
                duration=units.clock(row["duration_s"]),
                pace=units.pace(row["distance_m"], row["duration_s"]),
                avg_hr=row["avg_hr"],
                climb_m=units.whole(row["elev_gain_m"]),
                # The leftover is only marked when it is short: a long one is a real stretch.
                partial=bool(row["is_partial"])
                and (row["distance_m"] or 0) < MAX_MARKED_LEFTOVER_M,
            )
        )
    return result


def _planned_workout(conn: sqlite3.Connection, activity_id: int) -> PlannedWorkoutEntry | None:
    """The planned workout of one activity as the pack tells it, or None when it has none."""
    workout = workouts.get_workout(conn, activity_id)
    if workout is None:
        return None
    return PlannedWorkoutEntry(
        name=workout.name,
        sport=workout.sport,
        compliance_score=workout.compliance,
        steps=len(workout.planned_steps),
        linked=workout.linked,
        plan=[_planned_step(workout, step) for step in workout.steps],
        laps=[_planned_lap(workout, done) for done in workout.laps] if workout.linked else [],
        step_totals=[
            _planned_step_total(workout, total) for total in workouts.step_totals(workout)
        ],
        not_reached=[step.number for step in workout.not_reached if step.number is not None],
    )


def _planned_step(workout: workouts.Workout, step: workouts.Step) -> PlannedStep:
    if step.duration_type == workouts.MARKER:
        return PlannedStep(
            step=None,
            name=None,
            planned=workouts.repeat_text(workout, step),
            target_type=None,
            target_zone=None,
            target_low=None,
            target_high=None,
        )
    return PlannedStep(
        step=step.number,
        name=workouts.kind_of(step),
        planned=workouts.plan_text(step, workout.sport),
        target_type=None if step.target_type == "open" else step.target_type,
        target_zone=step.target_zone,
        target_low=step.target_low,
        target_high=step.target_high,
    )


def _planned_step_total(workout: workouts.Workout, total: workouts.StepTotal) -> PlannedStepTotal:
    shares = workouts.total_shares(total)
    running = workout.sport == "running"
    return PlannedStepTotal(
        step=total.step.number or 0,  # a step that was done has a number: only markers lack one
        name=workouts.kind_of(total.step),
        laps=total.laps,
        duration_s=units.whole(total.duration_s),
        duration=units.clock(total.duration_s),
        distance_km=units.km(total.distance_m, decimals=3),
        pace=units.pace(total.distance_m, total.duration_s) if running else None,
        avg_hr=total.avg_hr,
        in_range_pct=None if shares is None else shares[0],
        below_range_pct=None if shares is None else shares[1],
        above_range_pct=None if shares is None else shares[2],
        avg_hr_vs_range=workouts.hr_vs_range(total.step, total.avg_hr),
        pace_vs_range=workouts.pace_vs_range(
            total.step, workout.sport, total.distance_m, total.duration_s
        ),
    )


def _planned_lap(workout: workouts.Workout, done: workouts.Done) -> PlannedLap:
    shares = workouts.range_shares(done)
    running = workout.sport == "running"
    return PlannedLap(
        lap=done.lap_number,
        step=done.step.number if done.step else None,
        name=workouts.kind_of(done.step) if done.step else None,
        round=done.round,
        rounds=done.rounds,
        duration_s=units.whole(done.duration_s),
        duration=units.clock(done.duration_s),
        distance_km=units.km(done.distance_m, decimals=3),
        pace=units.pace(done.distance_m, done.duration_s) if running else None,
        avg_hr=done.avg_hr,
        max_hr=done.max_hr,
        in_range_pct=None if shares is None else shares[0],
        below_range_pct=None if shares is None else shares[1],
        above_range_pct=None if shares is None else shares[2],
        avg_hr_vs_range=workouts.hr_vs_range(done.step, done.avg_hr),
        pace_vs_range=workouts.pace_vs_range(
            done.step, workout.sport, done.distance_m, done.duration_s
        ),
    )


def _zone_times(seconds: list[float | None]) -> list[ZoneTime]:
    """Zones 1 to 5, or nothing at all when the watch gave no times (never five zeros)."""
    if any(value is None for value in seconds):
        return []
    return [
        ZoneTime(zone=number, seconds=round(value), time=units.clock(value))
        for number, value in enumerate(seconds, start=1)
    ]


def _at_least_a_second(seconds: float | None) -> int | None:
    """Whole seconds, or None when there is nothing to say: unknown, or under a second."""
    if seconds is None:
        return None
    whole = round(seconds)
    return whole if whole >= 1 else None


def _run_walk(row: sqlite3.Row | PeriodTotals) -> RunWalk | None:
    """The split for one run (a database row) or for a week (rollup totals)."""
    if isinstance(row, PeriodTotals):
        if not row.has_split:
            return None
        values = (row.run_s, row.walk_s, row.stand_s, row.run_distance_m, row.walk_distance_m)
    else:
        if row["run_s"] is None:
            return None
        values = (
            row["run_s"],
            row["walk_s"],
            row["stand_s"],
            row["run_distance_m"],
            row["walk_distance_m"],
        )
    running, walking, standing, running_m, walking_m = (value or 0 for value in values)
    return RunWalk(
        running_s=round(running),
        running=units.clock(running),
        running_km=units.km(running_m),
        running_pace=units.pace(running_m, running),
        walking_s=round(walking),
        walking=units.clock(walking),
        walking_km=units.km(walking_m),
        standing_s=round(standing),
        standing=units.clock(standing),
    )


def _totals(period: PeriodTotals, notes: NoteCounts, highlights: Highlights) -> Totals:
    return Totals(
        runs=period.runs,
        distance_km=round(period.distance_m / 1000, 1),
        duration_s=period.duration_s,
        duration=units.clock(period.duration_s),
        avg_pace=units.pace(period.distance_m, period.duration_s),
        climb_m=round(period.climb_m),
        avg_hr=period.avg_hr,
        run_walk=_run_walk(period),
        run_walk_runs=period.split_runs,
        zones=_zone_times(list(period.zone_s)) if period.has_zones else [],
        zones_runs=period.zone_runs,
        runs_with_notes=notes.any,
        runs_with_ratings=notes.ratings,
        runs_with_text=notes.text,
        other_activities=period.other_activities,
        other_duration_s=round(period.other_duration_s),
        other_duration=units.clock(period.other_duration_s),
        easy_mix=highlights.easy_mix,
        longest_run=highlights.longest_run,
        quality_sessions=highlights.quality_sessions,
        ratings=highlights.ratings,
        wellness=highlights.wellness,
    )


def _run_rows_in(rows: list[sqlite3.Row], period: PeriodTotals) -> list[sqlite3.Row]:
    """The runs among `rows` that fall in the part of the period that is counted."""
    first, last = period.counted_from.isoformat(), period.counted_to.isoformat()
    return [row for row in rows if row["is_run"] and first <= row["local_date"] <= last]


def _history_start(window_start: date, history_months: int, first_run: date | None) -> date | None:
    """The first day of the earlier history, or None when there is none to show.

    It reaches back `history_months` calendar months from the day before the window, but never
    before the first run: months before the running began would only be rows of zeros.
    """
    if history_months <= 0:
        return None
    history_end = window_start - timedelta(days=1)
    if first_run is None or first_run > history_end:
        return None
    earliest = dashboard.months_back(history_end.replace(day=1), history_months - 1)
    return max(first_run, earliest)


def _rolling_totals(
    conn: sqlite3.Connection,
    *,
    today: date,
    window_start: date,
    first_run: date | None,
    shown_whole: set[str],
) -> RollingTotals:
    """The recent load, counted from the database and so the same whatever window was asked for.

    The last 7 and 28 days end today. Then come whole Monday-to-Sunday weeks, back to
    ROLLING_WEEKS weeks ago, but only the ones the pack does not already give from their first day:
    the weeks before its window, and a week the window starts part-way through (which the pack
    counts from the window's first day only). Weeks before the first run are left out.
    """
    first_monday = rollups.monday_of(today) - timedelta(weeks=ROLLING_WEEKS - 1)
    earliest = min(first_monday, today - timedelta(days=max(ROLLING_DAYS) - 1))
    rows = rollups.load_activities(conn, earliest, today)

    days = []
    for number in ROLLING_DAYS:
        first = today - timedelta(days=number - 1)
        label = f"Last {number} days ({_day(first)} to {_day(today)})"
        inside = [row for row in rows if first.isoformat() <= row["local_date"]]  # none is later
        days.append(
            _rolling_total(label, rollups.totals(inside, first, today), inside, days_counted=number)
        )

    weeks = []
    for period in rollups.weeks(rows, first_monday, today):
        if period.first_day.isoformat() in shown_whole:
            continue
        if first_run is None or period.last_day < first_run:
            continue  # before the first run there was nothing to count
        label = f"Week of {_day(period.first_day)}" + (" (so far)" if period.cut_end else "")
        note = None
        if period.first_day < window_start <= period.last_day:
            note = f"this pack's weeks count only from {_day(window_start)}"
        weeks.append(_rolling_total(label, period, rows, note=note))
    return RollingTotals(as_of=today.isoformat(), days=days, weeks=weeks)


def _day_by_day(conn: sqlite3.Connection, *, today: date) -> DayByDay:
    """The last DAY_LINES days one by one, and the longest stretch with no activity at all.

    A day with an activity says what it was. A day without one is "nothing recorded" when the
    watch has data for it (it synced, and there was nothing to sync), and "no data held" when the
    app has nothing for the day at all, because then a rest day and a missing export look alike.
    Days before the app held anything are left out.
    """
    earliest = today - timedelta(days=IDLE_LOOKBACK - 1)
    by_day: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(
        "SELECT local_date, type, is_run, distance_m, duration_s FROM activities"
        " WHERE local_date BETWEEN ? AND ? ORDER BY start_time_utc",
        (earliest.isoformat(), today.isoformat()),
    ):
        by_day.setdefault(row["local_date"], []).append(row)
    watch = {
        row["date"]: row
        for row in conn.execute(
            f"SELECT date, {', '.join(WATCH_DAY_COLUMNS)} FROM wellness_daily"
            " WHERE date BETWEEN ? AND ?",
            (earliest.isoformat(), today.isoformat()),
        )
    }
    starts = [
        day
        for day in (
            conn.execute("SELECT MIN(local_date) FROM activities").fetchone()[0],
            conn.execute("SELECT MIN(date) FROM wellness_daily").fetchone()[0],
        )
        if day
    ]
    data_start = date.fromisoformat(min(starts)) if starts else None

    days: list[DayEntry] = []
    idle: list[date] = []  # the days with no activity, over the whole look back
    for number in range(IDLE_LOOKBACK):
        day = earliest + timedelta(days=number)
        if data_start is None or day < data_start:
            continue
        iso = day.isoformat()
        if iso not in by_day:
            idle.append(day)
        if day < today - timedelta(days=DAY_LINES - 1):
            continue
        activities = [
            DayActivity(
                type=row["type"],
                is_run=bool(row["is_run"]),
                duration=units.clock(row["duration_s"]),
                distance_km=units.km(row["distance_m"]),
            )
            for row in by_day.get(iso, [])
        ]
        figures = watch.get(iso)
        has_watch_data = figures is not None and any(
            figures[column] is not None for column in WATCH_DAY_COLUMNS
        )
        days.append(
            DayEntry(
                date=iso,
                weekday=units.weekday(iso),
                status=(
                    "activity"
                    if activities
                    else ("nothing_recorded" if has_watch_data else "no_data_held")
                ),
                activities=activities,
                steps=None if figures is None else figures["steps"],
            )
        )

    last_run = conn.execute(
        "SELECT MAX(local_date) FROM activities WHERE is_run = 1 AND local_date <= ?",
        (today.isoformat(),),
    ).fetchone()[0]
    return DayByDay(
        as_of=today.isoformat(),
        days=days,
        nothing_recorded_days=sum(1 for day in days if day.status == "nothing_recorded"),
        no_data_days=sum(1 for day in days if day.status == "no_data_held"),
        idle_lookback_days=0
        if data_start is None
        else (today - max(earliest, data_start)).days + 1,
        longest_idle=_longest_stretch(idle, today),
        last_run=last_run,
        days_since_last_run=None
        if last_run is None
        else (today - date.fromisoformat(last_run)).days,
    )


def _longest_stretch(idle_days: list[date], today: date) -> IdleStretch | None:
    """The longest run of days in a row among `idle_days`. With a tie, the latest one."""
    best: tuple[date, date] | None = None
    start = end = None
    for day in idle_days:
        if end is not None and day == end + timedelta(days=1):
            end = day
        else:
            start = end = day
        assert start is not None and end is not None
        if best is None or (end - start) >= (best[1] - best[0]):
            best = (start, end)
    if best is None:
        return None
    return IdleStretch(
        first_day=best[0].isoformat(),
        last_day=best[1].isoformat(),
        days=(best[1] - best[0]).days + 1,
        ongoing=best[1] == today,
    )


def _rolling_total(
    label: str,
    period: PeriodTotals,
    rows: list[sqlite3.Row],
    *,
    days_counted: int | None = None,
    note: str | None = None,
) -> RollingTotal:
    mix = periods.easy_mix(period)
    longest = periods.longest_run(_run_rows_in(rows, period))
    long_enough = days_counted is not None and days_counted >= 14  # a weekly figure needs weeks
    return RollingTotal(
        label=label,
        first_day=period.counted_from.isoformat(),
        last_day=period.counted_to.isoformat(),
        runs=period.runs,
        distance_km=round(period.distance_m / 1000, 1),
        duration_s=period.duration_s,
        duration=units.clock(period.duration_s),
        easy_pct=None if mix is None else mix.easy_pct,
        zones_runs=period.zone_runs,
        longest_run_km=None if longest is None else longest.distance_km,
        km_per_week=(
            round(period.distance_m / 1000 / (days_counted / 7), 1)
            if long_enough and days_counted
            else None
        ),
        note=note,
    )


def _partial_note(period: PeriodTotals, *, through_today: bool = True) -> str | None:
    """Says so when a period is cut short: still in progress, or started part-way through.

    A week or month that ends at today's date is "so far". The last month of the earlier history
    is also cut short, but by the start of the weeks that follow it, so it says where it stops.
    """
    if period.cut_start and period.cut_end:
        return f"{_day(period.counted_from)} to {_day(period.counted_to)}"
    if period.cut_end:
        return "so far" if through_today else f"to {_day(period.counted_to)}"
    if period.cut_start:
        return f"from {_day(period.counted_from)}"
    return None


def _day(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.isoformat()}"


def _zone_note(breaks: list[SeriesBreak], period: PeriodTotals) -> str | None:
    """Says so when the heart rate zones moved during a period, or nothing when they didn't.

    Easy ends at the top of zone 2, so that is the number that tells how far they moved. A share
    before and after a move uses different zones, so it can't be compared directly.
    """
    found = [one for one in breaks if period.counted_from <= one.day <= period.counted_to]
    if not found:
        return None
    if len(found) <= MOST_MOVES_TOLD_IN_FULL:
        moves = "; ".join(
            f"{one.day.isoformat()}: easy ran up to {one.zone2_before.high_bpm} bpm before, "
            f"up to {one.zone2_after.high_bpm} bpm after"
            for one in found
        )
        return f"The heart rate zones moved ({moves}). Shares either side use different zones."
    tops = [zone.high_bpm for one in found for zone in (one.zone2_before, one.zone2_after)]
    return (
        f"The heart rate zones moved {len(found)} times: easy ran up to between {min(tops)} and "
        f"{max(tops)} bpm. Shares either side of a move use different zones."
    )


def _missing_data(
    conn: sqlite3.Connection,
    *,
    run_rows: list[sqlite3.Row],
    runs: list[RunEntry],
    context: PeriodContext,
    span_start: date,
    today: date,
    first_run_reached: date | None,
) -> list[str]:
    """What the pack can't say, worked out from the data, so a gap isn't read as zero (M8)."""
    notes = []
    total = len(run_rows)
    no_zones = sum(1 for row in run_rows if row["zone1_s"] is None)
    if no_zones:
        notes.append(
            f"Zone times are missing for {no_zones} of {total} runs, so those runs are left out "
            "of every easy, zone and quality figure."
        )
    no_split = sum(1 for row in run_rows if row["run_s"] is None)
    if no_split:
        notes.append(
            f"The run and walk split is missing for {no_split} of {total} runs, so those runs "
            "are left out of the running and walking times."
        )
    in_full = [run for run in runs if run.detail == FULL]
    no_laps = sum(1 for run in in_full if not run.laps)
    if no_laps:
        notes.append(f"Laps are missing for {no_laps} of the {len(in_full)} runs shown in full.")
    notes += _shoe_gap(conn, runs)
    notes += _wellness_gaps(conn, context, span_start, today)
    if first_run_reached is not None:
        notes.append(
            f"The first run in the log is on {first_run_reached.isoformat()}. The history starts "
            "there: nothing earlier is held."
        )
    return notes


def _wellness_gaps(
    conn: sqlite3.Connection, context: PeriodContext, span_start: date, today: date
) -> list[str]:
    """Says where the wellness data starts and which days after that have none."""
    what = "resting heart rate, HRV and sleep"
    first = conn.execute("SELECT MIN(date) FROM wellness_daily").fetchone()[0]
    if first is None:
        return [f"No wellness data ({what}) is held, so the pack has none."]
    first_day = date.fromisoformat(first)
    notes = []
    if first_day > span_start:
        notes.append(
            f"Wellness data ({what}) is only held from {first}. Anything earlier has none."
        )
    from_day = max(first_day, span_start)
    if from_day <= today:
        days = (today - from_day).days + 1
        held = periods.wellness_days(context.wellness, from_day, today)
        if held < days:
            notes.append(
                f"Wellness has no figures for {days - held} of the {days} days "
                f"from {from_day.isoformat()} to {today.isoformat()}."
            )
    return notes


def _not_recorded(types: list[EnrichmentType], *, shoes_kept: bool = False) -> list[str]:
    """What the app has no place for, minus anything the runner has since set up a type for.

    Shoes are recorded once the runner keeps a list of them, so they are no longer listed here.
    """
    active = {t.key for t in types if t.active}
    return [
        text
        for text, keys in NOT_RECORDED
        if not active.intersection(keys) and not (shoes_kept and keys == SHOE_KEYS)
    ]


def _set_shoe(entry: RunEntry, worn: shoes.ShoeAtRun | None) -> None:
    """Say which shoe the run was done in, and how far it had gone by the end of the run."""
    if worn is None:
        return
    entry.shoe = worn.name
    entry.shoe_km = round(worn.km, 1)
    entry.shoe_replace_at_km = round(worn.replace_at_km, 1)
    entry.shoe_km_as_of = worn.as_of.isoformat() if worn.as_of else None


def _shoe_gap(conn: sqlite3.Connection, runs: list[RunEntry]) -> list[str]:
    """Says how many runs have a shoe, when the runner keeps shoes and some runs have none."""
    first = conn.execute("SELECT MIN(as_of_date) FROM shoes").fetchone()[0]
    with_shoe = sum(1 for run in runs if run.shoe)
    if first is None or with_shoe == len(runs):
        return []
    return [
        f"A shoe is recorded for {with_shoe} of the {len(runs)} runs in this pack. The runner "
        f"only started recording shoes after {first}, so earlier runs have none, and a later run "
        "has none where no shoe was chosen."
    ]


def _shoe_entries(uses: list[shoes.ShoeUse], runs: list[RunEntry]) -> list[ShoeEntry]:
    """The pairs in use, and any retired pair that a run in the pack was done in."""
    in_pack: dict[str, list[RunEntry]] = {}
    for run in runs:
        if run.shoe:
            in_pack.setdefault(run.shoe, []).append(run)
    entries = []
    for use in uses:
        worn = in_pack.get(use.shoe.name, [])
        if not use.shoe.active and not worn:
            continue
        if not use.shoe.active:
            status = "retired"
        elif use.share >= 1:
            status = "past its limit"
        elif use.near_limit:
            status = "nearly at its limit"
        else:
            status = "in use"
        entries.append(
            ShoeEntry(
                name=use.shoe.name,
                km=round(use.km, 1),
                replace_at_km=round(use.shoe.replace_at_km, 1),
                used_pct=round(use.share * 100),
                status=status,
                retired_on=use.shoe.retired_on.isoformat() if use.shoe.retired_on else None,
                runs_in_pack=len(worn),
                km_in_pack=round(sum(run.distance_km or 0 for run in worn), 1),
            )
        )
    return entries


def _note_counts(runs: list[RunEntry]) -> NoteCounts:
    """The note counts for runs listed in the pack: the title is text, the rest go by their kind."""

    def has_ratings(run: RunEntry) -> bool:
        return any(
            entry.kind != "text" and enrichment.is_note_key(entry.key) for entry in run.entries
        )

    def has_text(run: RunEntry) -> bool:
        return bool(run.title) or any(
            entry.kind == "text" and enrichment.is_note_key(entry.key) for entry in run.entries
        )

    return NoteCounts(
        any=sum(1 for run in runs if run.notes_status == "recorded"),
        ratings=sum(1 for run in runs if has_ratings(run)),
        text=sum(1 for run in runs if has_text(run)),
    )


def _count_in(rows: list[sqlite3.Row], activity_ids: set[int]) -> int:
    """How many of the rows (activities) are among the ids."""
    return sum(1 for row in rows if row["garmin_activity_id"] in activity_ids)


def _notes_status(has_notes: bool, local_date: str, notes_start: date | None) -> str:
    if has_notes:
        return "recorded"
    if notes_start is None or local_date < notes_start.isoformat():
        return "before_notes_started"
    return "not_recorded"


def _watch_suggestions(row: sqlite3.Row, saved_keys: set[str]) -> dict[str, int]:
    """The watch's own answers, but only where the owner hasn't saved a value of their own."""
    suggestions = {
        "feel": enrichment.watch_feel_to_scale(row["watch_feel"]),
        "rpe": enrichment.watch_rpe_to_scale(row["watch_rpe"]),
    }
    return {
        key: value
        for key, value in suggestions.items()
        if value is not None and key not in saved_keys
    }


def _athlete(values: dict[str, str]) -> dict[str, Any]:
    """Heart rate details, only the ones that are set."""
    athlete: dict[str, Any] = {}
    for key, name in (
        ("max_hr", "max_hr_bpm"),
        ("lthr", "lactate_threshold_hr_bpm"),
        ("resting_hr", "resting_hr_bpm"),
    ):
        if key in values:
            athlete[name] = int(values[key])
    zones = [
        {"zone": number, "starts_at_bpm": int(values[f"hr_zone{number}_floor"])}
        for number in range(1, 6)
        if f"hr_zone{number}_floor" in values
    ]
    if zones:
        athlete["heart_rate_zones"] = zones
        if values.get(profile.HR_ZONE_METHOD):
            athlete["heart_rate_zone_method"] = values[profile.HR_ZONE_METHOD]
    if "hr_zone3_floor" in values:
        # Easy is everything below the top of zone 2, which is one beat below where zone 3 starts.
        athlete[EASY_CEILING] = int(values["hr_zone3_floor"]) - 1
    return athlete


def _typed_lines(text: str) -> list[str]:
    """Text the runner typed, as one entry per line: line breaks and runs of spaces are squeezed."""
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def _fixed_points(values: dict[str, str], today: date) -> list[FixedPointEntry]:
    """The runner's fixed points that still matter today: dated ones not yet past, then standing."""
    return [
        FixedPointEntry(
            first_day=point.first_day.isoformat() if point.first_day else None,
            last_day=point.last_day.isoformat() if point.last_day else None,
            text=point.text,
        )
        for point in profile.current_fixed_points(values.get(profile.FIXED_POINTS, ""), today)
    ]


def _training_phase(values: dict[str, str]) -> TrainingPhase | None:
    """Which phase the runner is in, and what each looks like. None until they have said.

    Until the Settings form has first been saved there is no phase, and the pack says nothing
    about one rather than guess.
    """
    current = values.get(profile.CURRENT_PHASE)
    if current not in (profile.BASE, profile.BLOCK):
        return None
    statement = (
        "Right now the runner is in a training block."
        if current == profile.BLOCK
        else "Right now the runner is in base building."
    )
    return TrainingPhase(
        current=current,
        statement=statement,
        base_building=_typed_lines(values.get(profile.PHASE_BASE, "")),
        training_block=_typed_lines(values.get(profile.PHASE_BLOCK, "")),
    )


def _data_notes(
    values: dict[str, str], notes_start: date | None, note_keys: list[str]
) -> list[str]:
    """Notes that change how the numbers should be read: automatic ones, then the owner's.

    Wherever this says "notes" it spells out what that covers (plan D25).
    """
    covers = f" ({', '.join(note_keys)})" if note_keys else ""
    if notes_start is None:
        notes = [f"The runner has not recorded any notes{covers} for any run yet."]
    else:
        started = notes_start.isoformat()
        notes = [
            f"The runner started recording notes{covers} on {started}, so earlier runs mostly "
            'have none. A run with none means "not recorded", not zero.'
        ]
    custom = values.get(profile.DATA_NOTES, "")
    notes += _typed_lines(custom)
    return notes


def _legend(types: list[EnrichmentType], used_keys: set[str]) -> list[LegendItem]:
    """What each rating means: active types, plus retired ones that still appear in the runs."""
    return [
        LegendItem(
            key=t.key,
            label=t.label,
            kind=t.value_kind,
            scale_min=t.scale_min,
            scale_max=t.scale_max,
            hint=t.scale_hint,
            retired=not t.active,
            source="runner" if enrichment.is_note_key(t.key) else "watch",
        )
        for t in types
        if t.key != "title" and (t.active or t.key in used_keys)
    ]
