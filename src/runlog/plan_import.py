"""Pasting a plan in: a strict table, a preview of what would change, and one all-or-nothing save.

The plan is written by an AI in a chat, so it arrives as text. The format is fixed on purpose: a
header row with exactly the columns below, then one row per session. Nothing is guessed. A row
with a problem is shown in the preview with what is wrong with it, and while any row has a problem
nothing at all is saved, so a plan never lands half right.

A paste normally replaces the weeks it covers: sessions in those weeks that the paste doesn't
mention are removed, except that a session with a run linked to it is never removed by an import.
The other choice (`ADD`) only adds and updates, and leaves everything else alone. Sessions are
matched to the ones already saved by their date and their place in the day, so pasting a revised
plan shows what changed (and keeps the links of the sessions that are still there).

`build_preview` only reads. `save` builds the same preview again from the same text and writes it
in one transaction, so what is saved is what the preview showed.
"""

import csv
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from runlog import plan
from runlog.formatting import (
    format_date,
    format_plain_km,
    format_short_date,
    format_week_range,
)
from runlog.plan import Fields, PlanError, Session
from runlog.rollups import monday_of

# The columns a pasted table must have, and the one it may have. Any other column is refused.
REQUIRED = (
    "date",
    "day",
    "type",
    "title",
    "distance_km",
    "duration_min",
    "intensity",
    "target_hr_max",
    "fuel_g_per_h",
    "notes",
    "week_label",
)
OPTIONAL = ("week_start",)

REPLACE = "replace"
ADD = "add"
MODES = (REPLACE, ADD)

MAX_CHARS = 100_000
MAX_ROWS = 400  # a year of plan is well under this
SHOWN_CHARS = 40  # a cell that is shown back in the preview is cut to this

_SEPARATOR = re.compile(r":?-+:?")  # one cell of a Markdown table's divider row


# ---------------------------------------------------------------- what to ask the chat for


def format_request() -> str:
    """The words that ask a chat for the plan as a table this import accepts.

    Built from the same lists the import checks against, so what the chat is asked for and what
    is accepted can't drift apart. The Export page's plan request ends with it, and the import page
    shows it with a Copy button.
    """
    columns = ", ".join(REQUIRED)
    return "\n".join(
        [
            "Give the plan as one table that I can paste into my running log: a header row,",
            "then one row per session, with tabs between the cells and exactly these columns:",
            "",
            columns,
            "",
            "- date: written like 2027-01-12.",
            "- day: Mon, Tue, Wed, Thu, Fri, Sat or Sun, and it must be the day of that date.",
            f"- type: one of {', '.join(plan.TYPES)}.",
            "- title: a short name for the session. Always give one.",
            "- distance_km: a plain number such as 8 or 8.5, with no units. Give one for every "
            "running session, estimated if the session is set by time.",
            "- duration_min: whole minutes, or empty.",
            "- intensity: a few words in my own heart rate zones, such as Z1-Z2, Z3 upper or "
            "threshold, or empty.",
            "- target_hr_max: a heart rate in beats a minute, or empty.",
            "- fuel_g_per_h: grams of carbohydrate an hour, or empty.",
            "- notes: one line, or empty.",
            "- week_label: a short name for the week, such as test or step-back, repeated on every "
            "row of that week, or empty.",
            "",
            "A rest day has the type rest, a title, and no distance or time. Leave out any day "
            "with nothing planned. Keep a tab for every empty cell, so each row has the same "
            "number of cells as the header. Don't add other columns, and put nothing else "
            "inside the table.",
        ]
    )


# ---------------------------------------------------------------- reading the paste


@dataclass(frozen=True)
class Cells:
    """The text of one row of the preview."""

    date: str
    type: str
    title: str
    distance: str
    time: str
    intensity: str
    heart_rate: str
    fuel: str


def _cells_of(fields: Fields) -> Cells:
    return Cells(
        date=format_short_date(fields.day.isoformat()),
        type=fields.type,
        title=fields.title,
        distance=f"{format_plain_km(fields.distance_km)} km" if fields.distance_km else "–",
        time=f"{fields.duration_min} min" if fields.duration_min else "–",
        intensity=fields.intensity or "–",
        heart_rate=str(fields.target_hr_max) if fields.target_hr_max is not None else "–",
        fuel=f"{fields.fuel_g_per_h} g/h" if fields.fuel_g_per_h is not None else "–",
    )


def _short(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        return "–"
    return text if len(text) <= SHOWN_CHARS else text[: SHOWN_CHARS - 1] + "…"


def _raw_cells_of(values: dict[str, str]) -> Cells:
    """A row that couldn't be read, shown as it was pasted."""
    return Cells(
        date=_short(values.get("date", "")),
        type=_short(values.get("type", "")),
        title=_short(values.get("title", "")),
        distance=_short(values.get("distance_km", "")),
        time=_short(values.get("duration_min", "")),
        intensity=_short(values.get("intensity", "")),
        heart_rate=_short(values.get("target_hr_max", "")),
        fuel=_short(values.get("fuel_g_per_h", "")),
    )


def _delimiter(header_line: str) -> str | None:
    """Tabs (a copied table), pipes (a Markdown table) or commas, judged from the header row."""
    if "\t" in header_line:
        return "\t"
    if "|" in header_line:
        return "|"
    if "," in header_line:
        return ","
    return None


def _split(line: str, delimiter: str) -> list[str]:
    if delimiter == "|":
        body = line.strip()
        body = body.removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in body.split("|")]
    try:
        return next(csv.reader([line], delimiter=delimiter), [])
    except csv.Error:
        return []


def _is_divider(cells: list[str]) -> bool:
    """The row of dashes under a Markdown table's header."""
    return bool(cells) and all(_SEPARATOR.fullmatch(cell.replace(" ", "")) for cell in cells)


@dataclass
class _Row:
    number: int  # 1 for the first row under the header
    cells: list[str]


def _read_table(text: str) -> tuple[list[str], list[_Row], list[str]]:
    """The header, the rows under it, and what is wrong with the table itself (the columns)."""
    lines = [
        line
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("```")  # a fence round the table
    ]
    if not lines:
        return [], [], ["Paste the table first."]
    delimiter = _delimiter(lines[0])
    if delimiter is None:
        return [], [], ["The first line should be the header row, with the column names."]
    header = [cell.strip().lower() for cell in _split(lines[0], delimiter)]

    problems = []
    missing = [name for name in REQUIRED if name not in header]
    unknown = [name or "(empty)" for name in header if name not in REQUIRED + OPTIONAL]
    repeated = sorted({name for name in header if name and header.count(name) > 1})
    if missing:
        problems.append(f"These columns are missing: {', '.join(missing)}.")
    if unknown:
        problems.append(
            f"These columns aren't part of the format: {', '.join(unknown)}. "
            "Use only the columns listed above."
        )
    if repeated:
        problems.append(f"These columns appear more than once: {', '.join(repeated)}.")
    if problems:
        return header, [], problems

    rows: list[_Row] = []
    for line in lines[1:]:
        cells = _split(line, delimiter)
        if delimiter == "|" and _is_divider(cells):
            continue
        rows.append(_Row(len(rows) + 1, cells))
    if not rows:
        return header, [], ["There are no sessions under the header row."]
    if len(rows) > MAX_ROWS:
        return header, [], [f"That is more than {MAX_ROWS} sessions. Paste a shorter plan."]
    return header, rows, []


# ---------------------------------------------------------------- the preview


@dataclass(frozen=True)
class Item:
    """One line of the preview: a pasted session, or an existing one the paste would remove."""

    day: date
    position: int
    status: str  # new, changed, unchanged, problem, removed or kept
    cells: Cells
    notes: list[str]  # what changed, or why it is kept
    problems: list[str]
    linked: int  # runs linked to the existing session it matches


@dataclass(frozen=True)
class PreviewWeek:
    monday: date
    name: str  # "11 – 17 Jan"
    label: str  # the label the paste gives the week, or empty
    label_note: str  # "was test" or "removed", when the label changes
    sessions: int
    distance: str  # "about 44 km", from the sessions pasted for the week
    items: list[Item]


@dataclass(frozen=True)
class _Write:
    fields: Fields
    position: int
    existing: Session | None


@dataclass
class Preview:
    mode: str
    errors: list[str] = field(default_factory=list)  # the table itself is wrong
    weeks: list[PreviewWeek] = field(default_factory=list)
    rows: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    problems: int = 0
    removed: int = 0
    kept: int = 0
    writes: list[_Write] = field(default_factory=list)
    removals: list[int] = field(default_factory=list)
    labels: dict[date, str | None] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Whether it can be saved: a readable table, and no row with a problem."""
        return not self.errors and self.problems == 0 and self.rows > 0

    @property
    def saved_count(self) -> int:
        return self.new + self.changed + self.unchanged


@dataclass
class _Pasted:
    row: _Row
    values: dict[str, str]
    fields: Fields | None = None
    position: int = 0
    label: str | None = None
    problems: list[str] = field(default_factory=list)


def _check_row(row: _Row, header: list[str]) -> _Pasted:
    """Everything that can be said about one pasted row without looking at the database."""
    values = {name: cell for name, cell in zip(header, row.cells, strict=False)}
    pasted = _Pasted(row, values)
    if len(row.cells) != len(header):
        pasted.problems.append(
            f"It has {len(row.cells)} cells but the header has {len(header)}. "
            "Keep a tab for every empty cell."
        )
        return pasted
    try:
        pasted.fields = plan.clean_fields(values)
    except PlanError as error:
        pasted.problems.append(str(error))
    try:
        pasted.label = plan.clean_label(values.get("week_label", ""))
    except PlanError as error:
        pasted.problems.append(str(error))
    try:
        weekday = plan.clean_weekday(values.get("day", ""))
    except PlanError as error:
        pasted.problems.append(str(error))
    else:
        if pasted.fields is not None and weekday != pasted.fields.day.weekday():
            day = pasted.fields.day
            pasted.problems.append(
                f"The day says {values['day'].strip()}, but {format_date(day.isoformat())} "
                f"is a {day:%A}."
            )
    start_text = values.get("week_start", "").strip()
    if start_text and pasted.fields is not None:
        try:
            start = plan.clean_date(start_text)
        except PlanError as error:
            pasted.problems.append(f"week_start: {error}")
        else:
            monday = monday_of(pasted.fields.day)
            if start != monday:
                pasted.problems.append(
                    f"The week_start says {start.isoformat()}, but the Monday of that week is "
                    f"{monday.isoformat()}."
                )
    return pasted


def _difference(old: Fields, new: Fields) -> list[str]:
    """What a pasted session changes in the saved one, in words ('distance was 8 km')."""

    def km(value: float | None) -> str:
        return f"{format_plain_km(value)} km" if value else "none"

    def number(value: int | None, unit: str) -> str:
        return f"{value} {unit}".strip() if value is not None else "none"

    changes = []
    if old.type != new.type:
        changes.append(f"type was {old.type}")
    if old.title != new.title:
        changes.append(f"title was {old.title}")
    if old.distance_km != new.distance_km:
        changes.append(f"distance was {km(old.distance_km)}")
    if old.duration_min != new.duration_min:
        changes.append(f"time was {number(old.duration_min, 'min')}")
    if old.intensity != new.intensity:
        changes.append(f"intensity was {old.intensity or 'none'}")
    if old.target_hr_max != new.target_hr_max:
        changes.append(f"heart rate max was {number(old.target_hr_max, '')}")
    if old.fuel_g_per_h != new.fuel_g_per_h:
        changes.append(f"fuel was {number(old.fuel_g_per_h, 'g/h')}")
    if old.notes != new.notes:
        changes.append("notes changed")
    return changes


def build_preview(conn: sqlite3.Connection, text: str, mode: str = REPLACE) -> Preview:
    """Read a pasted table and say what saving it would do. Writes nothing."""
    preview = Preview(mode=mode if mode in MODES else REPLACE)
    if len(text) > MAX_CHARS:
        preview.errors.append(f"The paste is longer than {MAX_CHARS:,} characters.")
        return preview
    header, rows, preview.errors = _read_table(text)
    if preview.errors:
        return preview

    pasted = [_check_row(row, header) for row in rows]
    preview.rows = len(pasted)

    # A session's place in its day is the order of its rows, and a week has one label.
    counts: dict[date, int] = {}
    week_names: dict[date, str] = {}
    for one in pasted:
        if one.fields is None:
            continue
        day = one.fields.day
        counts[day] = counts.get(day, 0) + 1
        one.position = counts[day]
        if one.position > plan.MAX_PER_DAY:
            one.problems.append(f"A day can have up to {plan.MAX_PER_DAY} sessions.")
        if one.label:
            monday = monday_of(day)
            first = week_names.setdefault(monday, one.label)
            if first != one.label:
                one.problems.append(
                    f"The week of {format_week_range(monday)} is labelled {first} on an earlier "
                    f"row, and {one.label} here."
                )

    # The weeks that have at least one row that could be read are the weeks the paste covers: they
    # are the ones compared with what is saved. A row that couldn't be read still has a place in
    # the preview, in its own week if it has a date and in a group of its own if it hasn't.
    mondays = sorted({monday_of(one.fields.day) for one in pasted if one.fields is not None})
    saved: dict[tuple[date, int], Session] = {}
    old_labels: dict[date, str] = {}
    if mondays:
        existing = plan.sessions_between(conn, mondays[0], mondays[-1] + timedelta(days=6))
        saved = {(one.day, one.position): one for one in existing}
        old_labels = plan.week_labels(conn, mondays[0], mondays[-1])
    linked = plan.linked_counts(conn, [one.id for one in saved.values()])

    by_week: dict[date, list[Item]] = {monday: [] for monday in mondays}
    matched: set[tuple[date, int]] = set()
    pasted_km: dict[date, float] = {}
    pasted_count: dict[date, int] = {}
    for one in pasted:
        if one.fields is None:
            item = Item(
                day=_row_day(one),
                position=one.row.number,
                status="problem",
                cells=_raw_cells_of(one.values),
                notes=[],
                problems=one.problems,
                linked=0,
            )
            by_week.setdefault(monday_of(item.day), []).append(item)
            preview.problems += 1
            continue
        fields = one.fields
        monday = monday_of(fields.day)
        old = saved.get((fields.day, one.position))
        count = linked.get(old.id, 0) if old else 0
        notes: list[str] = []
        if old is not None:
            matched.add((fields.day, one.position))
            notes = _difference(old.content, fields)
            if (
                notes
                and fields.type != old.type
                and not plan.can_link_all(conn, old.id, fields.type)
            ):
                one.problems.append(
                    "Runs are linked to the session this would change, and they can't be done "
                    f"against a {fields.type} session. Unlink them first."
                )
        if one.problems:
            status = "problem"
            preview.problems += 1
        elif old is None:
            status = "new"
            preview.new += 1
        elif notes:
            status = "changed"
            preview.changed += 1
        else:
            status = "unchanged"
            preview.unchanged += 1
        if not one.problems:
            preview.writes.append(_Write(fields, one.position, old))
        if fields.type != "rest":
            pasted_count[monday] = pasted_count.get(monday, 0) + 1
        pasted_km[monday] = pasted_km.get(monday, 0.0) + (fields.distance_km or 0.0)
        by_week[monday].append(
            Item(
                day=fields.day,
                position=one.position,
                status=status,
                cells=_cells_of(fields),
                notes=notes if status != "unchanged" else [],
                problems=one.problems,
                linked=count,
            )
        )

    if preview.mode == REPLACE:
        for key, old in saved.items():
            if key in matched or monday_of(old.day) not in mondays:
                continue
            count = linked.get(old.id, 0)
            if count:
                status, notes = "kept", [f"{count} linked, so it stays"]
                preview.kept += 1
            else:
                status, notes = "removed", ["not in the paste"]
                preview.removed += 1
                preview.removals.append(old.id)
            by_week[monday_of(old.day)].append(
                Item(old.day, old.position, status, _cells_of(old.content), notes, [], count)
            )

    for monday in sorted(by_week):
        if monday == monday_of(plan.EARLIEST):  # rows with no usable date
            preview.weeks.append(
                PreviewWeek(monday, "Rows with no usable date", "", "", 0, "", by_week[monday])
            )
            continue
        label = week_names.get(monday)
        old_label = old_labels.get(monday)
        covered = monday in mondays
        if label:
            preview.labels[monday] = label
        elif preview.mode == REPLACE and covered:
            preview.labels[monday] = None
        note = ""
        if label and old_label and label != old_label:
            note = f"was {old_label}"
        elif not label and old_label and preview.mode == REPLACE and covered:
            note = f"{old_label} would be removed"
        km = pasted_km.get(monday, 0.0)
        preview.weeks.append(
            PreviewWeek(
                monday=monday,
                name=format_week_range(monday),
                label=label or "",
                label_note=note,
                sessions=pasted_count.get(monday, 0),
                distance=f"about {format_plain_km(km)} km" if km else "",
                items=sorted(by_week[monday], key=lambda item: (item.day, item.position)),
            )
        )
    return preview


def _row_day(one: _Pasted) -> date:
    """Where a row that couldn't be read goes in the preview: its date if it has one, else the
    earliest date there is, which puts it at the top."""
    try:
        return plan.clean_date(one.values.get("date", ""))
    except PlanError:
        return plan.EARLIEST


# ---------------------------------------------------------------- saving


@dataclass(frozen=True)
class Saved:
    sessions: int
    removed: int
    first_week: date


def save(conn: sqlite3.Connection, text: str, mode: str = REPLACE) -> Saved:
    """Save a pasted plan, all of it or none of it. Raises PlanError when it has problems."""
    preview = build_preview(conn, text, mode)
    if not preview.ok:
        raise PlanError("The plan has problems, so nothing was saved.")
    with conn:
        for write in preview.writes:
            if write.existing is None:
                plan.insert_session(conn, write.fields, write.position)
            elif write.existing.content != write.fields:
                plan.update_session_row(conn, write.existing, write.fields)
        for session_id in preview.removals:
            plan.delete_session_row(conn, session_id)
        for monday, label in preview.labels.items():
            plan.set_week_label_row(conn, monday, label)
    first = min(week.monday for week in preview.weeks)  # no problems, so every week is real
    return Saved(sessions=preview.saved_count, removed=preview.removed, first_week=first)
