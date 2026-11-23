"""Turning a Pack into text. Markdown is the default, JSON the alternative.

Both are rendered from the same Pack object, so they always say the same thing. Markdown reads
well when pasted into Claude. JSON is there for anything that wants the structure.
"""

import json
from dataclasses import asdict
from datetime import date

from runlog.export.pack import (
    MIN_STANDING_S,
    WEEKDAYS,
    LapLine,
    OtherActivity,
    Pack,
    RunEntry,
    RunWalk,
    Totals,
    TrainingPhase,
    WeekEntry,
    ZoneTime,
)
from runlog.formatting import format_type

# A lap this close to a kilometre is shown by its pace alone. Anything else, such as an interval
# or the leftover at the end of a run, shows its distance and time too.
FULL_LAP_RANGE_KM = (0.95, 1.05)


def render_json(pack: Pack) -> str:
    return json.dumps(asdict(pack), indent=2, ensure_ascii=False) + "\n"


def render_markdown(pack: Pack, prompt: str | None = None) -> str:
    """The pack as Markdown, optionally with a request for Claude written in front of it."""
    lines: list[str] = []
    add = lines.append
    notes_label = _notes_label(pack.notes_types)

    add(f"# Training pack: {pack.window_start} to {pack.window_end} ({pack.selection.label})")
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
    add("## How to read this pack")
    lines += [f"- {item}" for item in pack.reading_guide]
    add("")
    add("## Data notes")
    lines += [f"- {note}" for note in pack.data_notes]
    add("")

    if pack.athlete:
        add("## Athlete")
        lines += _athlete_lines(pack)
        add("")

    if pack.legend:
        add("## What each note and rating means")
        lines += [_legend_line(item) for item in pack.legend]
        add("")

    add("## Totals")
    lines += _totals_lines(pack.totals, notes_label=notes_label)
    add("")

    if len(pack.weeks) > 1:
        # Several weeks: each gets a heading and its own totals at the top.
        for week in pack.weeks:
            lines += _week_lines(week, notes_label)
    else:
        add("## Runs, oldest first")
        add("")
        if not pack.runs:
            add("No runs in this period.")
            add("")
        for run in pack.runs:
            lines += _run_lines(run, notes_label)
            add("")
        if pack.other_activities:
            add("## Other activities")
            lines += _other_lines(pack.other_activities)
            add("")

    text = "\n".join(lines).rstrip() + "\n"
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


def _week_lines(week: WeekEntry, notes_label: str) -> list[str]:
    first = date.fromisoformat(week.week_start)
    heading = f"## Week of {WEEKDAYS[first.weekday()]} {week.week_start}"
    if week.partial:
        heading += f" ({week.partial})"
    lines = [heading, ""]
    lines += _totals_lines(week.totals, prefix="Week total: ")
    lines.append("")
    if not week.runs:
        lines += ["No runs this week.", ""]
    for run in week.runs:
        lines += _run_lines(run, notes_label)
        lines.append("")
    if week.other_activities:
        lines.append("Other activities:")
        lines += _other_lines(week.other_activities)
        lines.append("")
    return lines


def _notes_label(note_keys: list[str]) -> str:
    """The word "notes", with what it covers spelled out: notes (title, notes, back, achilles)."""
    return f"notes ({', '.join(note_keys)})" if note_keys else "notes"


def _totals_lines(totals: Totals, *, prefix: str = "", notes_label: str | None = None) -> list[str]:
    """The added-up figures for a pack or for one week: a summary line, then zones if any.

    Pass `notes_label` to add how many runs have notes (the whole pack's totals do, a week's don't).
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
        parts.append(f"{notes_label} on {totals.runs_with_notes} of {_count(totals.runs, 'run')}")
    lines = [prefix + " · ".join(parts)]
    if totals.zones:
        text = _zones_text(totals.zones)
        if totals.zones_runs < totals.runs:
            text += f" (for {totals.zones_runs} of {totals.runs} runs)"
        lines.append(f"Zones: {text}")
    if totals.other_activities:
        lines.append(
            f"Other activities: {totals.other_activities}, {totals.other_duration or '0:00'}"
            " in total"
        )
    return lines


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
    """Z1 2:10 (98-122) · Z2 ...: the heart rates in brackets only when the run has them."""
    return " · ".join(f"Z{zone.zone} {zone.time}{_zone_range(zone)}" for zone in zones)


def _zone_range(zone: ZoneTime) -> str:
    if zone.low_bpm is None or zone.high_bpm is None:
        return ""
    return f" ({zone.low_bpm}-{zone.high_bpm})"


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
    return lines


def _run_lines(run: RunEntry, notes_label: str) -> list[str]:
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

    if run.run_walk:
        text = " · ".join(_split_parts(run.run_walk, pace=True))
        lines.append(text[0].upper() + text[1:])
    if run.zones:
        text = _zones_text(run.zones)
        if run.below_zone1:
            under = (
                f", under {run.below_zone1_under_bpm}"
                if run.below_zone1_under_bpm is not None
                else ""
            )
            text += f" ({run.below_zone1} below Z1{under})"
        if run.no_reading:
            text += f" ({run.no_reading} with no heart rate reading)"
        lines.append(f"Zones: {text}")

    parts = [_rating_text(entry) for entry in run.entries]
    parts += [f"{key} {value} (watch)" for key, value in run.watch_suggestions.items()]
    if parts:
        lines.append(" · ".join(parts))
    if run.notes_status == "not_recorded":
        # Even a run with feel and effort from the watch says its own notes are missing (D25).
        lines.append(f"{notes_label[0].upper()}{notes_label[1:]}: not recorded")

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
    if run.training_load is not None:
        extras.append(f"load {run.training_load}")
    if extras:
        lines.append("Also: " + " · ".join(extras))
    return lines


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
