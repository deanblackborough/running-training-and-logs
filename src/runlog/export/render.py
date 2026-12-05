"""Turning a Pack into text. Markdown is the default, JSON the alternative.

Both are rendered from the same Pack object, so they always say the same thing. Markdown reads
well when pasted into Claude. JSON is there for anything that wants the structure.
"""

import json
import re
from dataclasses import asdict, dataclass
from datetime import date

from runlog import workouts
from runlog.export.pack import (
    COMPACT,
    EASY_CEILING,
    MIN_STANDING_S,
    SCHEMA_VERSION,
    WEEKDAYS,
    DayActivity,
    DayByDay,
    DayEntry,
    FixedPointEntry,
    LapLine,
    MonthEntry,
    OtherActivity,
    Pack,
    PlannedLap,
    PlannedStep,
    PlannedStepTotal,
    PlannedWorkoutEntry,
    RollingTotal,
    RollingTotals,
    RunEntry,
    RunExport,
    RunWalk,
    ShoeEntry,
    Totals,
    TrainingPhase,
    WeekEntry,
    ZoneSet,
    ZoneTime,
)
from runlog.export.periods import EasyMix, RatingStat, WellnessStats
from runlog.formatting import format_training_label, format_type

# A lap this close to a kilometre is shown by its pace alone. Anything else, such as an interval
# or the leftover at the end of a run, shows its distance and time too.
FULL_LAP_RANGE_KM = (0.95, 1.05)

# A week with a single run has no "longest run" or average rating worth a line of its own: the
# run is right there. These lines start at two runs.
MIN_RUNS_FOR_HIGHLIGHTS = 2

# The dates of the quality sessions are listed up to this many, then only counted.
MOST_QUALITY_DATES_LISTED = 6

# What the "missing from the data" section says when its checks found no gap, and how it
# introduces the things the app never records.
NO_GAPS_FOUND = (
    "No gaps found in what the app holds for these runs (zone times, the run and walk split, "
    "laps and wellness figures are all there)."
)
NOT_RECORDED_INTRO = (
    "Not recorded, or not in this pack, whatever the runs look like, so nothing here says "
    "whether they changed: "
)


def render_json(pack: Pack) -> str:
    return json.dumps(asdict(pack), indent=2, ensure_ascii=False) + "\n"


@dataclass
class SectionInfo:
    """One part of a rendered pack: what it is called, how much of the pack it takes, and why."""

    title: str
    characters: int
    purpose: str


# Why each part is in the pack, for the export page. Every heading the pack can have needs an
# entry (a test checks), so a part added later can't go unexplained.
RUNS_TITLE = "The runs themselves"
SECTION_PURPOSE = {
    "About the runner": "What you wrote about yourself and your goals in Settings.",
    "Training phase": "Which phase you are in, and what each phase looks like in your words.",
    "Limits the runner has set": "Your own caps, as you typed them, for a plan to stay inside.",
    "Fixed points to plan around": "Dates and routines you can't move, until their date passes.",
    "How to read this pack": (
        "Explains each figure and symbol, so an AI that knows nothing about your log reads them "
        "correctly. If Claude already has this, the Single run export leaves it out."
    ),
    "Data notes": "What changed in the data and when, as you typed it.",
    "What is missing from the data": "Gaps worked out from your data, and what is never recorded.",
    "Athlete": "Your maximum, threshold and resting heart rate, and today's zones.",
    "Shoes": "Each pair's mileage against the distance you replace it at, and what this pack used.",
    "What each note and rating means": "The scale of each rating you record, such as back 0 to 10.",
    "Rolling totals": "The last 7 and 28 days, and the weeks before the pack, counted from today.",
    "Day by day": "Each of the last 14 days, with steps and whether there was any data.",
    "Earlier history, month by month": "The months before the pack's runs, as totals only.",
    "Totals": "Adds up the runs in the pack: distance, time, zones, ratings and wellness.",
    RUNS_TITLE: (
        "Each run with its zones, ratings, notes and laps (older weeks get one line a run), "
        "and the other activities done in between."
    ),
}
# The heading of a week, or of the runs of a short pack, all count as the runs themselves.
RUN_HEADINGS = ("Week of ", "Runs, oldest first", "Other activities")


def describe_sections(markdown: str) -> list[SectionInfo]:
    """The parts of a rendered pack in order, each with its size in characters.

    This is for the pack without a request in front. The weeks and runs are one part.
    """
    sizes: dict[str, int] = {}
    for chunk in re.split(r"(?m)^(?=## )", markdown):
        if not chunk.startswith("## "):
            continue  # the title and the line under it
        title = chunk.splitlines()[0].removeprefix("## ")
        if title.startswith(RUN_HEADINGS):
            title = RUNS_TITLE
        sizes[title] = sizes.get(title, 0) + len(chunk)
    return [
        SectionInfo(title=title, characters=size, purpose=SECTION_PURPOSE.get(title, ""))
        for title, size in sizes.items()
    ]


def render_run_markdown(export: RunExport) -> str:
    """One run as Markdown: its own block from the pack and nothing around it.

    There is no key to the figures, because this is for an AI that already has the context. The
    run's heading is the document's title, so it is one level up from where a pack puts it.
    """
    lines = _run_lines(
        export.run, _notes_label(export.notes_types), _ZoneRangesShown(_zone_sets(export))
    )
    lines[0] = lines[0].removeprefix("##")
    return "\n".join(lines) + "\n"


def render_run_json(export: RunExport) -> str:
    """One run as JSON: the same run as the pack's JSON gives it, with the zone ranges it had."""
    document = {
        "kind": "single_run",
        "schema_version": SCHEMA_VERSION,
        "generated_on": export.generated_on,
        "run": asdict(export.run),
        "zone_set": asdict(export.zone_set) if export.zone_set else None,
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _zone_sets(export: RunExport) -> list[ZoneSet]:
    return [export.zone_set] if export.zone_set else []


def render_markdown(pack: Pack, prompt: str | None = None) -> str:
    """The pack as Markdown, optionally with a request for Claude written in front of it."""
    lines: list[str] = []
    add = lines.append
    notes_label = _notes_label(pack.notes_types)
    ranges = _ZoneRangesShown(pack.zone_sets)

    header = f"# Training pack: {pack.window_start} to {pack.window_end} ({pack.selection.label}"
    if pack.history:
        header += f", with {len(pack.history)} months of earlier history"
    add(header + ")")
    add("")
    add(f"Generated on {pack.generated_on} by runlog.")
    add("")
    if pack.about_runner:
        add("## About the runner")
        # Bullets, like the data notes: a line the runner starts with "#" can't become a heading.
        lines += [f"- {line}" for line in pack.about_runner]
        add("")
    if pack.training_phase:
        add("## Training phase")
        lines += _phase_lines(pack.training_phase)
        add("")
    if pack.limits:
        add("## Limits the runner has set")
        lines += [f"- {line}" for line in pack.limits]
        add("")
    if pack.fixed_points:
        add("## Fixed points to plan around")
        lines += [_fixed_point_line(point) for point in pack.fixed_points]
        add("")
    add("## How to read this pack")
    lines += [f"- {item}" for item in pack.reading_guide]
    add("")
    add("## Data notes")
    lines += [f"- {note}" for note in pack.data_notes]
    add("")
    # Always printed: the prompt says to read it first, and "nothing found" is worth knowing.
    add("## What is missing from the data")
    lines += [f"- {note}" for note in pack.missing_data] or [f"- {NO_GAPS_FOUND}"]
    if pack.not_recorded:
        lines.append(f"- {NOT_RECORDED_INTRO}{_list_in_words(pack.not_recorded)}.")
    add("")

    if pack.athlete:
        add("## Athlete")
        lines += _athlete_lines(pack)
        add("")

    if pack.shoes:
        add("## Shoes")
        lines += [_shoe_line(shoe) for shoe in pack.shoes]
        add("")

    if pack.legend:
        add("## What each note and rating means")
        lines += [_legend_line(item) for item in pack.legend]
        add("")

    add("## Rolling totals")
    lines += _rolling_lines(pack.rolling)
    add("")

    add("## Day by day")
    lines += _day_by_day_lines(pack.daily)
    add("")

    if pack.history:
        add("## Earlier history, month by month")
        add("")
        for month in pack.history:
            lines += _month_lines(month)
            add("")

    add("## Totals")
    if pack.history:
        add(f"The weeks from {pack.window_start} to {pack.window_end}, not the earlier history.")
    lines += _totals_lines(pack.totals, notes_label=notes_label)
    add("")

    if len(pack.weeks) > 1:
        # Several weeks: each gets a heading and its own totals at the top.
        for week in pack.weeks:
            lines += _week_lines(week, notes_label, ranges)
    else:
        add("## Runs, oldest first")
        add("")
        if not pack.runs:
            add("No runs in this period.")
            add("")
        for run in pack.runs:
            lines += _run_lines(run, notes_label, ranges)
            add("")
        if pack.other_activities:
            add("## Other activities")
            lines += _other_lines(pack.other_activities)
            add("")

    return put_request_first(prompt, "\n".join(lines).rstrip() + "\n")


def put_request_first(prompt: str | None, text: str) -> str:
    """The text of a pack, with the request for Claude in front of it when there is one."""
    return f"{prompt.rstrip()}\n\n---\n\n{text}" if prompt else text


# ---------------------------------------------------------------- the parts


def _phase_lines(phase: TrainingPhase) -> list[str]:
    """Which phase the runner is in, then what each phase looks like in their own words."""
    lines = [phase.statement]
    for name, described in (
        ("Base building", phase.base_building),
        ("A training block", phase.training_block),
    ):
        lines.append("")  # a blank line, so a description doesn't run on from the bullets above
        if described:
            lines.append(f"{name}, in the runner's words:")
            lines += [f"- {line}" for line in described]
        else:
            lines.append(f"{name}: the runner has not described it.")
    return lines


def _fixed_point_line(point: FixedPointEntry) -> str:
    """'- Thu 2026-12-03: Dentist', '- Thu 2026-12-03 to Fri 2026-12-04: Away', or the bare text."""
    if point.first_day is None or point.last_day is None:
        return f"- {point.text}"
    when = _spoken_day(point.first_day)
    if point.last_day != point.first_day:
        when += f" to {_spoken_day(point.last_day)}"
    return f"- {when}: {point.text}"


def _shoe_text(run: RunEntry, *, compact: bool = False) -> str:
    """The pair a run was done in, with how far it had gone by the end of the run."""
    name = _one_line(run.shoe or "")
    if run.shoe_km is None or run.shoe_replace_at_km is None:
        return name
    figure = f"{run.shoe_km:g} of {run.shoe_replace_at_km:g} km"
    if run.shoe_km_as_of:
        # In the mileage the runner gave the pair: the figure is for a later date, run included.
        when = f" by {run.shoe_km_as_of}" + ("" if compact else ", which includes this run")
        return f"{name} ({figure}{when})"
    return f"{name} ({figure}{'' if compact else ' after this run'})"


def _shoe_line(shoe: ShoeEntry) -> str:
    """A pair of shoes: its mileage against the replace-at distance, and its share of the pack."""
    status = shoe.status if shoe.retired_on is None else f"retired {shoe.retired_on}"
    runs = f"{shoe.runs_in_pack} run{'' if shoe.runs_in_pack == 1 else 's'}"
    return (
        f"- {_one_line(shoe.name)}: {shoe.km:g} of {shoe.replace_at_km:g} km ({shoe.used_pct}%), "
        f"{status} · in this pack {runs}, {shoe.km_in_pack:g} km"
    )


def _athlete_lines(pack: Pack) -> list[str]:
    athlete = pack.athlete
    basics = [
        f"{label} {athlete[key]} bpm"
        for key, label in (
            ("max_hr_bpm", "max heart rate"),
            ("lactate_threshold_hr_bpm", "lactate threshold heart rate"),
            ("resting_hr_bpm", "resting heart rate"),
        )
        if key in athlete
    ]
    lines = ["- " + " · ".join(basics)] if basics else []
    if "heart_rate_zones" in athlete:
        zones = " · ".join(
            f"Z{zone['zone']} from {zone['starts_at_bpm']}" for zone in athlete["heart_rate_zones"]
        )
        method = athlete.get("heart_rate_zone_method")
        lines.append(
            f"- Heart rate zones today (bpm): {zones}" + (f" ({method})" if method else "")
        )
    if EASY_CEILING in athlete:
        lines.append(
            f"- Easy is up to {athlete[EASY_CEILING]} bpm today, the top of zone 2 "
            "(the limits move a few beats over time)"
        )
    return lines


def _legend_line(item) -> str:
    if item.kind == "scale":
        meaning = f"whole number {item.scale_min} to {item.scale_max}"
    else:
        meaning = {"number": "a number", "bool": "yes or no", "text": "free text"}[item.kind]
    hint = f" ({item.hint})" if item.hint else ""
    retired = " [retired type]" if item.retired else ""
    watch = " [asked by the watch, not counted as notes]" if item.source == "watch" else ""
    return f"- {item.key}: {item.label}, {meaning}{hint}{watch}{retired}"


def _list_in_words(items: list[str]) -> str:
    """'a', or 'a; b; and c'. Semicolons, because the items themselves may have commas."""
    if len(items) <= 1:
        return "".join(items)
    return "; ".join(items[:-1]) + "; and " + items[-1]


class _ZoneRangesShown:
    """Remembers which zone ranges were last printed, so each run can say which ones it had.

    The ranges of each set are in the pack once, in full, before the first run that had them.
    Every later run with zones says either "same as <date>" (the run that gave them) or that
    none were saved, so a missing line never has to be read as either.
    """

    def __init__(self, zone_sets: list[ZoneSet]) -> None:
        self.zone_sets = zone_sets
        self.shown: int | None = None
        self.shown_on: str | None = None  # the date of the run that printed the set in `shown`

    def lines_for(self, run: RunEntry) -> list[str]:
        if not run.zones:
            return []
        if run.zone_set is None:
            self.shown = None  # the next run with ranges must say what they are
            return ["Zone ranges: not saved for this run"]
        if run.zone_set == self.shown:
            return [f"Zone ranges: same as {self.shown_on}"]
        self.shown = run.zone_set
        self.shown_on = run.date
        zone_set = next((one for one in self.zone_sets if one.number == run.zone_set), None)
        assert zone_set is not None
        bands = " · ".join(
            f"Z{band.zone} {band.low_bpm}-{band.high_bpm}" for band in zone_set.zones
        )
        return [f"Zone ranges (bpm): {bands} · below Z1 under {zone_set.below_zone1_under_bpm}"]


def _week_lines(week: WeekEntry, notes_label: str, ranges: _ZoneRangesShown) -> list[str]:
    first = date.fromisoformat(week.week_start)
    heading = f"## Week of {WEEKDAYS[first.weekday()]} {week.week_start}"
    tags = [week.partial] if week.partial else []
    if week.detail == COMPACT:
        tags.append("compact")
    if tags:
        heading += f" ({', '.join(tags)})"
    lines = [heading, ""]
    lines += _totals_lines(week.totals, prefix="Week total: ")
    if week.zone_note:
        lines.append(week.zone_note)
    lines.append("")
    if not week.runs:
        lines += ["No runs this week.", ""]
    if week.detail == COMPACT:
        lines += [_compact_run_line(run) for run in week.runs]
        if week.runs:
            lines.append("")
    else:
        for run in week.runs:
            lines += _run_lines(run, notes_label, ranges)
            lines.append("")
    if week.other_activities:
        lines.append("Other activities:")
        lines += _other_lines(week.other_activities)
        lines.append("")
    return lines


def _month_lines(month: MonthEntry) -> list[str]:
    """One month of the earlier history: its totals, and nothing about single runs."""
    heading = f"### {month.month}"
    if month.partial:
        heading += f" ({month.partial})"
    lines = [heading]
    lines += _totals_lines(month.totals, zone_times=False)
    if month.zone_note:
        lines.append(month.zone_note)
    return lines


def _rolling_lines(rolling: RollingTotals) -> list[str]:
    """The last 7 and 28 days, then whole weeks: counted from today, whatever the pack covers."""
    lines = [f"Counted back from {rolling.as_of}, whatever this pack covers."]
    lines += [_rolling_line(total) for total in rolling.days]
    if rolling.weeks:
        lines.append(
            "Whole Monday-to-Sunday weeks from before this pack's window, or that it cuts short, "
            "oldest first:"
        )
        lines += [_rolling_line(total) for total in rolling.weeks]
    return lines


def _day_by_day_lines(daily: DayByDay) -> list[str]:
    """The last days one by one, then how many were empty and how long the quietest stretch was."""
    if not daily.days:
        return ["Nothing is held yet, so there is no day to list."]
    lines = [
        f"The last {len(daily.days)} days, counted back from {daily.as_of}, whatever this pack "
        'covers. "Nothing recorded": the watch synced that day and there was no activity on it. '
        '"No data held": the app has nothing at all for the day, so a rest day can\'t be told '
        "from a missing export."
    ]
    lines += [_day_line(day, daily.as_of) for day in daily.days]
    counted = [f"{daily.nothing_recorded_days} of {len(daily.days)} days have nothing recorded"]
    if daily.no_data_days:
        counted.append(f"{daily.no_data_days} have no data held")
    lines.append(", ".join(counted) + ".")
    lines.append(_idle_text(daily))
    lines.append(_last_run_text(daily))
    return lines


def _day_line(day: DayEntry, as_of: str) -> str:
    """'- Sun 2026-11-29: nothing recorded · 7,351 steps'. Today's steps are the count so far."""
    today = day.date == as_of
    if day.activities:
        what = ", ".join(_day_activity_text(activity) for activity in day.activities)
    elif day.status == "nothing_recorded":
        what = "nothing recorded yet" if today else "nothing recorded"
    else:
        what = "no data held"
    steps = ""
    if day.steps is not None:
        steps = f" · {day.steps:,} steps" + (" so far" if today else "")
    return f"- {day.weekday} {day.date}: {what}{steps}"


def _day_activity_text(activity: DayActivity) -> str:
    """'running 7.52 km' for a run, 'indoor cycling 20:07' for anything else."""
    name = format_type(activity.type).lower()
    if activity.is_run and activity.distance_km:
        return f"{name} {activity.distance_km:.2f} km"
    return f"{name} {activity.duration}".rstrip()


def _idle_text(daily: DayByDay) -> str:
    """How long the longest stretch with no activity of any kind was, and when."""
    period = f"in the last {daily.idle_lookback_days} days"
    stretch = daily.longest_idle
    if stretch is None:
        return f"No day without some activity {period}."
    first, last = _spoken_day(stretch.first_day), _spoken_day(stretch.last_day)
    when = first if first == last else f"{first} to {last}"
    ongoing = ", still going" if stretch.ongoing else ""
    return (
        f"Longest stretch with no activity of any kind {period}: "
        f"{_count(stretch.days, 'day')} ({when}{ongoing})."
    )


def _last_run_text(daily: DayByDay) -> str:
    if daily.last_run is None or daily.days_since_last_run is None:
        return "No run is held."
    if daily.days_since_last_run == 0:
        return "Days since the last run: 0 (a run today)."
    return (
        f"Days since the last run: {daily.days_since_last_run} "
        f"(last run {_spoken_day(daily.last_run)})."
    )


def _spoken_day(iso_date: str) -> str:
    return f"{WEEKDAYS[date.fromisoformat(iso_date).weekday()]} {iso_date}"


def _rolling_line(total: RollingTotal) -> str:
    """'- Week of Mon 2026-11-16: 4 runs · 38.9 km · 4:15:49 · easy 56% · longest run 18.00 km'."""
    parts = [_count(total.runs, "run")]
    if total.runs:
        parts += [f"{total.distance_km:.1f} km", total.duration or "0:00"]
        if total.easy_pct is not None:
            easy = f"easy {total.easy_pct:.0f}%"
            if total.zones_runs < total.runs:
                easy += f" (zone times for {total.zones_runs} of {total.runs} runs)"
            parts.append(easy)
        if total.longest_run_km is not None:
            parts.append(f"longest run {total.longest_run_km:.2f} km")
        if total.km_per_week is not None:
            parts.append(f"{total.km_per_week:.1f} km a week")
    note = f" ({total.note})" if total.note else ""
    return f"- {total.label}: {' · '.join(parts)}{note}"


def _notes_label(note_keys: list[str]) -> str:
    """The word "notes", with what it covers spelled out: notes (title, notes, back, achilles)."""
    return f"notes ({', '.join(note_keys)})" if note_keys else "notes"


def _totals_lines(
    totals: Totals, *, prefix: str = "", notes_label: str | None = None, zone_times: bool = True
) -> list[str]:
    """The added-up figures for a pack, a week or a month, and what goes with them.

    First a summary line, then the time in each zone (not for a month, which only gives the mix),
    the mix of easy and harder running, the longest run and quality sessions, the ratings and the
    wellness figures, then cross-training. Pass `notes_label` to add how many runs have notes (the
    whole pack's totals do, a week's don't).
    """
    parts = [_count(totals.runs, "run")]
    if totals.runs:
        parts.append(f"{totals.distance_km:.1f} km")
        time = totals.duration or "0:00"
        if totals.run_walk:
            split = _split_parts(totals.run_walk)
            if totals.run_walk_runs < totals.runs:
                split.append(f"for {totals.run_walk_runs} of {totals.runs} runs")
            time += f" ({', '.join(split)})"
        parts.append(time)
        if totals.avg_pace:
            parts.append(f"{totals.avg_pace}/km")
        if totals.climb_m:
            parts.append(f"climb {totals.climb_m} m")
        if totals.avg_hr is not None:
            parts.append(f"avg HR {totals.avg_hr}")
    if notes_label:
        parts.append(
            f"{notes_label} on {totals.runs_with_notes} of {_count(totals.runs, 'run')}"
            f" (ratings on {totals.runs_with_ratings}, text on {totals.runs_with_text})"
        )
    lines = [prefix + " · ".join(parts)]
    covered = (
        f" (for {totals.zones_runs} of {totals.runs} runs)"
        if totals.zones_runs < totals.runs
        else ""
    )
    if totals.zones and zone_times:
        lines.append(f"Zones: {_zones_text(totals.zones)}{covered}")
    if totals.easy_mix:
        lines.append(f"Mix: {_mix_text(totals.easy_mix)}{covered}")
    lines += _highlight_lines(totals)
    if totals.other_activities:
        lines.append(
            f"Other activities: {totals.other_activities}, {totals.other_duration or '0:00'}"
            " in total"
        )
    return lines


def _mix_text(mix: EasyMix) -> str:
    """Easy 3:20:11 (62%) · zone 3 25% · zones 4-5 13%, shares of the time with a reading."""
    return (
        f"easy {mix.easy} ({mix.easy_pct:.0f}%) · zone 3 {mix.zone3_pct:.0f}% · "
        f"zones 4-5 {mix.zone4_up_pct:.0f}%"
    )


def _highlight_lines(totals: Totals) -> list[str]:
    """The longest run, the quality sessions, the ratings and the wellness figures.

    The first three are left out for a single run, which would only say what the run says.
    """
    lines = []
    if totals.runs >= MIN_RUNS_FOR_HIGHLIGHTS:
        picked = []
        if totals.longest_run:
            longest = totals.longest_run
            picked.append(
                f"longest run {longest.distance_km:.2f} km "
                f"({longest.weekday} {longest.date}, {longest.duration})"
            )
        if totals.zones_runs:
            picked.append(_quality_text(totals))
        if picked:
            lines.append("Highlights: " + " · ".join(picked))
        if totals.ratings:
            lines.append(
                "Ratings: "
                + " · ".join(_rating_stat_text(stat, totals.runs) for stat in totals.ratings)
            )
    if totals.wellness:
        lines.append(f"Wellness (daily averages): {_wellness_text(totals.wellness)}")
    return lines


def _quality_text(totals: Totals) -> str:
    dates = totals.quality_sessions
    if not dates:
        text = "no quality sessions"
    elif len(dates) <= MOST_QUALITY_DATES_LISTED:
        text = f"{_count(len(dates), 'quality session')} ({', '.join(dates)})"
    else:
        text = _count(len(dates), "quality session")
    if totals.zones_runs < totals.runs:
        text += f" among the {totals.zones_runs} runs with zone times"
    return text


def _rating_stat_text(stat: RatingStat, runs: int) -> str:
    """'feel avg 3.2, max 4 (4 of 5 runs, 1 from the watch)': what the figure rests on."""
    text = f"{stat.key} avg {stat.average:g}, max {stat.maximum:g}"
    basis = []
    if stat.runs < runs:
        basis.append(f"{stat.runs} of {runs} runs")
    if stat.from_watch:
        basis.append(
            "all from the watch"
            if stat.from_watch == stat.runs
            else f"{stat.from_watch} from the watch"
        )
    return text + (f" ({', '.join(basis)})" if basis else "")


def _wellness_text(wellness: WellnessStats) -> str:
    parts = []
    if wellness.resting_hr is not None:
        parts.append(f"resting HR {wellness.resting_hr}")
    if wellness.hrv_ms is not None:
        parts.append(f"HRV {wellness.hrv_ms} ms")
    if wellness.sleep is not None:
        score = f", score {wellness.sleep_score}" if wellness.sleep_score is not None else ""
        parts.append(f"sleep {wellness.sleep}{score}")
    elif wellness.sleep_score is not None:
        parts.append(f"sleep score {wellness.sleep_score}")
    parts.append(f"{wellness.days} of {wellness.days_in_period} days")
    return " · ".join(parts)


def _split_parts(split: RunWalk, *, pace: bool = False) -> list[str]:
    """['running 41:20', 'walking 5:50'], with standing when it is notable, and the running pace."""
    running = f"running {split.running}"
    if pace and split.running_pace:
        running += f" ({split.running_pace}/km)"
    parts = [running, f"walking {split.walking}"]
    if split.standing_s >= MIN_STANDING_S:
        parts.append(f"standing {split.standing}")
    return parts


def _zones_text(zones: list[ZoneTime]) -> str:
    """Z1 2:10 · Z2 20:14 · ...: the heart rates of each zone are given once, apart from this."""
    return " · ".join(f"Z{zone.zone} {zone.time}" for zone in zones)


def _other_lines(activities: list[OtherActivity]) -> list[str]:
    lines = []
    for activity in activities:
        parts = [format_type(activity.type).lower()]
        if activity.duration:
            parts.append(activity.duration)
        if activity.distance_km:
            parts.append(f"{activity.distance_km:.2f} km")
        if activity.avg_hr is not None:
            parts.append(f"avg HR {activity.avg_hr}")
        lines.append(f"- {activity.date} ({activity.weekday}) " + ", ".join(parts))
        if activity.planned_workout:
            lines += _planned_lines(activity.planned_workout, indent="  ")
    return lines


def _planned_lines(workout: PlannedWorkoutEntry, indent: str = "") -> list[str]:
    """A planned workout: its title, the plan, then each lap beside the step it was done against."""
    facts = [workout.sport]
    if workout.compliance_score is not None:
        facts.append(f"Garmin compliance score {workout.compliance_score}")
    name = f' "{_one_line(workout.name)}"' if workout.name else ""
    lines = [
        f"Planned workout{name} ({', '.join(facts)})",
        "Plan: " + " · ".join(_plan_step_text(step) for step in workout.plan),
    ]
    if workout.linked:
        lines += [f"- {_planned_lap_text(lap)}" for lap in workout.laps]
        if workout.step_totals:
            lines.append("Steps done in more than one lap, all their laps together:")
            lines += [f"- {_step_total_text(total)}" for total in workout.step_totals]
        if workout.not_reached:
            numbers = ", ".join(str(number) for number in workout.not_reached)
            lines.append(f"Steps not reached: {numbers}")
    else:
        lines.append("The file doesn't say which lap was which step, so no step has a result.")
    return [indent + line for line in lines]


def _plan_step_text(step: PlannedStep) -> str:
    if step.step is None:
        return f"[{step.planned}]"
    kind = f"{_one_line(step.name)}: " if step.name else ""
    return f"{step.step}. {kind}{step.planned}"


def _step_total_text(total: PlannedStepTotal) -> str:
    """'Step 1 Interval (12 laps): 1:01:58, 11.20 km, 5:32/km, avg HR 148, in range 58%'."""
    label = workouts.label_of(total.step, total.name and _one_line(total.name), None, None)
    done = [total.duration] if total.duration else []
    if total.distance_km:
        done.append(f"{total.distance_km:.2f} km")
    if total.pace:
        done.append(_with_range(f"{total.pace}/km", total.pace_vs_range, pace=True))
    if total.avg_hr is not None:
        done.append(_with_range(f"avg HR {total.avg_hr}", total.avg_hr_vs_range))
    if total.in_range_pct is not None:
        shares = (total.in_range_pct, total.below_range_pct or 0, total.above_range_pct or 0)
        done.append(f"in range {workouts.shares_text(*shares)}")
    return f"Step {label} ({total.laps} laps): " + ", ".join(done)


def _planned_lap_text(lap: PlannedLap) -> str:
    """'Lap 3 (step 2 Interval, round 2 of 4): 4:02, 0.98 km, 4:07/km, avg HR 160, in range 80%'."""
    if lap.step is None:
        where = "not in the plan"
    else:
        label = workouts.label_of(lap.step, lap.name and _one_line(lap.name), lap.round, lap.rounds)
        where = f"step {label}"
    done = [lap.duration] if lap.duration else []
    if lap.distance_km:
        done.append(f"{lap.distance_km:.2f} km")
    if lap.pace:
        done.append(_with_range(f"{lap.pace}/km", lap.pace_vs_range, pace=True))
    if lap.avg_hr is not None:
        done.append(_with_range(f"avg HR {lap.avg_hr}", lap.avg_hr_vs_range))
    if lap.in_range_pct is not None:
        shares = (lap.in_range_pct, lap.below_range_pct or 0, lap.above_range_pct or 0)
        done.append(f"in range {workouts.shares_text(*shares)}")
    return f"Lap {lap.lap} ({where}): " + ", ".join(done)


def _with_range(text: str, amount: int | None, *, pace: bool = False) -> str:
    """'avg HR 115 (10 bpm above the range)', or the text alone when the step has no such range."""
    if amount is None:
        return text
    return f"{text} ({workouts.vs_range_text(amount, pace=pace)})"


def _run_lines(run: RunEntry, notes_label: str, ranges: _ZoneRangesShown) -> list[str]:
    header = [run.date]
    if run.title:
        header[0] += f' "{_one_line(run.title)}"'
    facts = [run.weekday]
    if run.distance_km:
        facts.append(f"{run.distance_km:.2f} km")
    if run.duration:
        facts.append(run.duration)
    if run.pace:
        facts.append(f"{run.pace}/km")
    if run.avg_hr is not None:
        facts.append(f"avg HR {run.avg_hr}")
    if run.max_hr is not None:
        facts.append(f"max HR {run.max_hr}")
    lines = [f"### {header[0]} ({', '.join(facts)})"]
    if run.shoe:
        lines.append(f"Shoe: {_shoe_text(run)}")

    if run.run_walk:
        text = " · ".join(_split_parts(run.run_walk, pace=True))
        lines.append(text[0].upper() + text[1:])
    if run.zones:
        lines += ranges.lines_for(run)
        text = _zones_text(run.zones)
        if run.below_zone1:
            text += f" ({run.below_zone1} below Z1)"
        if run.no_reading:
            text += f" ({run.no_reading} with no heart rate reading)"
        lines.append(f"Zones: {text}")
        if run.easy:
            lines.append(f"Easy: {run.easy} ({run.easy_pct:.0f}%)")

    parts = [_rating_text(entry) for entry in run.entries]
    parts += [f"{key} {value} (watch)" for key, value in run.watch_suggestions.items()]
    if parts:
        lines.append(" · ".join(parts))
    if run.notes_status == "not_recorded":
        # Even a run with feel and effort from the watch says its own notes are missing (D25).
        lines.append(f"{notes_label[0].upper()}{notes_label[1:]}: not recorded")

    if run.planned_workout:
        lines += _planned_lines(run.planned_workout)

    if run.laps:
        lines.append(
            "Laps (pace per km; in brackets average HR and climb): "
            + " · ".join(_lap_text(lap) for lap in run.laps)
        )

    extras = []
    if run.cadence_spm is not None:
        extras.append(f"cadence {run.cadence_spm} spm")
    if run.elevation_gain_m is not None:
        extras.append(f"climb {run.elevation_gain_m} m")
    if run.aerobic_training_effect is not None:
        anaerobic = run.anaerobic_training_effect
        extras.append(
            f"training effect {run.aerobic_training_effect} aerobic"
            + (f", {anaerobic} anaerobic" if anaerobic is not None else "")
        )
    if run.training_label:
        extras.append(f"Garmin's label {format_training_label(run.training_label)}")
    if run.training_load is not None:
        extras.append(f"load {run.training_load}")
    if extras:
        lines.append("Also: " + " · ".join(extras))
    return lines


def _compact_run_line(run: RunEntry) -> str:
    """A run in an older week: one line with the figures that matter and the runner's own words."""
    header = f"{run.date} {run.weekday}"
    if run.title:
        header += f' "{_one_line(run.title)}"'
    facts = []
    if run.distance_km:
        facts.append(f"{run.distance_km:.2f} km")
    if run.duration:
        facts.append(run.duration)
    if run.pace:
        facts.append(f"{run.pace}/km")
    if run.avg_hr is not None:
        facts.append(f"avg HR {run.avg_hr}")
    if run.elevation_gain_m is not None:
        facts.append(f"climb {run.elevation_gain_m} m")
    if run.easy_pct is not None:
        facts.append(f"easy {run.easy_pct:.0f}%")
    if run.shoe:
        facts.append(f"shoe {_shoe_text(run, compact=True)}")
    facts += [_rating_text(entry) for entry in run.entries]
    facts += [f"{key} {value} (watch)" for key, value in run.watch_suggestions.items()]
    if run.notes_status == "not_recorded":
        facts.append("notes not recorded")  # what notes covers is in the data notes
    return f"- {header}: {' · '.join(facts)}" if facts else f"- {header}"


def _rating_text(entry) -> str:
    if entry.kind == "text":
        return f"{entry.key}: {_one_line(entry.value)}"
    value = ("yes" if entry.value else "no") if entry.kind == "bool" else entry.value
    note = f" ({_one_line(entry.note)})" if entry.note else ""
    return f"{entry.key} {value}{note}"


def _lap_text(lap: LapLine) -> str:
    """One lap: its pace, then in brackets its average heart rate and climb.

    A lap that is not a whole kilometre says its distance and time first, so the pace beside it
    can be checked: `+0.99 km in 7:55 = 8:02/km (134, ↑37 m)`. The + marks the leftover at the end.
    """
    details = []
    if lap.avg_hr is not None:
        details.append(str(lap.avg_hr))
    if lap.climb_m is not None:
        details.append(f"↑{lap.climb_m} m")
    brackets = f" ({', '.join(details)})" if details else ""
    full = (
        lap.distance_km is not None
        and FULL_LAP_RANGE_KM[0] <= lap.distance_km <= FULL_LAP_RANGE_KM[1]
    )
    if full and not lap.partial and lap.pace:
        return f"{lap.pace}{brackets}"
    text = "+" if lap.partial else ""
    if lap.distance_km is not None:
        text += f"{lap.distance_km:.2f} km"
        text += f" in {lap.duration}" if lap.duration else ""
    else:
        text += lap.duration
    if lap.pace:
        text += f" = {lap.pace}/km"
    return text + brackets


def _count(number: int, singular: str, plural: str | None = None) -> str:
    return f"{number} {singular if number == 1 else (plural or singular + 's')}"


def _one_line(text: str) -> str:
    """Notes can have line breaks. In the pack each one is a single line."""
    return " ".join(str(text).split())
