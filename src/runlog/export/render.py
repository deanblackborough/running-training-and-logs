"""Turning a Pack into text. Markdown is the default, JSON the alternative.

Both are rendered from the same Pack object, so they always say the same thing. Markdown reads
well when pasted into Claude. JSON is there for anything that wants the structure.
"""

import json
from dataclasses import asdict

from runlog.export.pack import LapLine, Pack, RunEntry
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

    add(f"# Training pack: {pack.window_start} to {pack.window_end} ({pack.weeks} weeks)")
    add("")
    add(f"Generated on {pack.generated_on} by runlog.")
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
        add("## Ratings and notes: what each one means")
        lines += [_legend_line(item) for item in pack.legend]
        add("")

    totals = pack.totals
    add("## Totals")
    add(
        f"{_count(totals.runs, 'run')} · {totals.distance_km:.1f} km"
        f" · {totals.duration or '0:00'} running time"
        f" · {_count(totals.other_activities, 'other activity', 'other activities')}"
        f" · notes on {totals.runs_with_notes} of {totals.runs}"
    )
    add("")

    add("## Runs, oldest first")
    add("")
    if not pack.runs:
        add("No runs in this period.")
        add("")
    for run in pack.runs:
        lines += _run_lines(run)
        add("")

    if pack.other_activities:
        add("## Other activities")
        for activity in pack.other_activities:
            parts = [format_type(activity.type).lower()]
            if activity.duration:
                parts.append(activity.duration)
            if activity.distance_km:
                parts.append(f"{activity.distance_km:.2f} km")
            if activity.avg_hr is not None:
                parts.append(f"avg HR {activity.avg_hr}")
            add(f"- {activity.date} ({activity.weekday}) " + ", ".join(parts))
        add("")

    text = "\n".join(lines).rstrip() + "\n"
    return f"{prompt.rstrip()}\n\n---\n\n{text}" if prompt else text


# ---------------------------------------------------------------- the parts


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
        lines.append(f"- Heart rate zones (bpm): {zones}" + (f" ({method})" if method else ""))
    return lines


def _legend_line(item) -> str:
    if item.kind == "scale":
        meaning = f"whole number {item.scale_min} to {item.scale_max}"
    else:
        meaning = {"number": "a number", "bool": "yes or no", "text": "free text"}[item.kind]
    hint = f" ({item.hint})" if item.hint else ""
    retired = " [retired type]" if item.retired else ""
    return f"- {item.key}: {item.label}, {meaning}{hint}{retired}"


def _run_lines(run: RunEntry) -> list[str]:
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

    parts = [_rating_text(entry) for entry in run.entries]
    parts += [f"{key} {value} (watch)" for key, value in run.watch_suggestions.items()]
    if parts:
        lines.append(" · ".join(parts))
    elif run.notes_status == "not_recorded":
        lines.append("Ratings and notes: not recorded")

    if run.laps:
        lines.append(
            "Laps (pace per km, average HR in brackets): "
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
    heart_rate = f" ({lap.avg_hr})" if lap.avg_hr is not None else ""
    full = (
        lap.distance_km is not None
        and FULL_LAP_RANGE_KM[0] <= lap.distance_km <= FULL_LAP_RANGE_KM[1]
    )
    if full and not lap.partial and lap.pace:
        return f"{lap.pace}{heart_rate}"
    distance = f"{lap.distance_km:.2f} km " if lap.distance_km is not None else ""
    return f"{'+' if lap.partial else ''}{distance}{lap.duration}{heart_rate}"


def _count(number: int, singular: str, plural: str | None = None) -> str:
    return f"{number} {singular if number == 1 else (plural or singular + 's')}"


def _one_line(text: str) -> str:
    """Notes can have line breaks. In the pack each one is a single line."""
    return " ".join(str(text).split())
