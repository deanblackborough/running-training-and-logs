"""Enrichment: the notes and ratings you add to a run (plan decisions D5, D8 and D12).

What lives here:
  * enrichment types (feel, rpe, back, achilles, notes...): they are data, so a new kind of note
    is a new row and needs no code change;
  * checking what was typed into the form, and saving it;
  * the form model the page is built from;
  * managing the types themselves.

Nothing in here is ever called by sync or parse, so a re-sync can't touch your notes.

A value that is "not recorded" has no row at all. That is different from 0, and the export
(milestone M5) tells Claude so. Clearing a field in the form deletes its row.
"""

import math
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

from runlog import profile
from runlog.db.connection import is_row_id

KINDS = ("scale", "number", "text", "bool")
MAX_TEXT_LENGTH = 2000
MAX_NOTE_LENGTH = 500
MAX_LABEL_LENGTH = 40
MAX_HINT_LENGTH = 120
MAX_SCALE_VALUES = 100
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
WHOLE_NUMBER = re.compile(r"-?\d+")
BOOL_CHOICES = {"1": 1.0, "0": 0.0}


class EnrichmentError(ValueError):
    """Something typed in isn't acceptable. The message is shown to the person."""


# ---------------------------------------------------------------- types


@dataclass(frozen=True)
class EnrichmentType:
    id: int
    key: str
    label: str
    value_kind: str
    scale_min: int | None
    scale_max: int | None
    scale_hint: str | None
    show_by_default: bool
    sort_order: int
    active: bool

    @property
    def scale_choices(self) -> list[int]:
        """The whole numbers a scale offers: the buttons on the form."""
        if self.value_kind != "scale" or self.scale_min is None or self.scale_max is None:
            return []
        return list(range(self.scale_min, self.scale_max + 1))


def _type_from_row(row: sqlite3.Row) -> EnrichmentType:
    return EnrichmentType(
        id=row["id"],
        key=row["key"],
        label=row["label"],
        value_kind=row["value_kind"],
        scale_min=row["scale_min"],
        scale_max=row["scale_max"],
        scale_hint=row["scale_hint"],
        show_by_default=bool(row["show_by_default"]),
        sort_order=row["sort_order"],
        active=bool(row["active"]),
    )


def list_types(conn: sqlite3.Connection, *, active_only: bool = False) -> list[EnrichmentType]:
    where = " WHERE active = 1" if active_only else ""
    rows = conn.execute(f"SELECT * FROM enrichment_types{where} ORDER BY sort_order, id")
    return [_type_from_row(row) for row in rows]


def get_type(conn: sqlite3.Connection, type_id: int) -> EnrichmentType | None:
    if not is_row_id(type_id):
        return None
    row = conn.execute("SELECT * FROM enrichment_types WHERE id = ?", (type_id,)).fetchone()
    return _type_from_row(row) if row else None


def type_use_counts(conn: sqlite3.Connection) -> dict[int, int]:
    """How many runs have a value for each type, by type id."""
    rows = conn.execute("SELECT type_id, COUNT(*) AS uses FROM enrichments GROUP BY type_id")
    return {row["type_id"]: row["uses"] for row in rows}


# ---------------------------------------------------------------- saved values


@dataclass(frozen=True)
class SavedValue:
    """One enrichment row: a number (scale, number, bool) or text, and an optional note."""

    value_num: float | None
    value_text: str | None
    note: str | None


def load_saved(conn: sqlite3.Connection, activity_id: int) -> dict[int, SavedValue]:
    """An activity's saved values, by type id."""
    rows = conn.execute(
        "SELECT type_id, value_num, value_text, note FROM enrichments WHERE activity_id = ?",
        (activity_id,),
    )
    return {
        row["type_id"]: SavedValue(row["value_num"], row["value_text"], row["note"]) for row in rows
    }


def input_text(enrichment_type: EnrichmentType, saved: SavedValue) -> str:
    """The text a form input holds for a saved value: '3', 'Hill reps', or '1' for a yes."""
    if enrichment_type.value_kind == "text":
        return saved.value_text or ""
    if saved.value_num is None:
        return ""
    return f"{saved.value_num:g}"


def display_text(enrichment_type: EnrichmentType, saved: SavedValue) -> str:
    """A saved value as shown on the pages: '3', 'Hill reps', or 'Yes'."""
    if enrichment_type.value_kind == "bool":
        return "Yes" if saved.value_num else "No"
    return input_text(enrichment_type, saved)


# ---------------------------------------------------------------- checking what was typed


@dataclass
class Submission:
    # type id -> the value to save, or None meaning "clear it".
    entries: dict[int, SavedValue | None] = field(default_factory=dict)
    # type id -> a message for that field
    errors: dict[int, str] = field(default_factory=dict)
    # type id -> (value, note) exactly as typed, so the form can show it again
    typed: dict[int, tuple[str, str]] = field(default_factory=dict)


def parse_submission(types: list[EnrichmentType], form: Mapping[str, str]) -> Submission:
    """Check a submitted form against the types it was built from.

    Only fields that were on the form are looked at (they have a value_<id> entry, even if it is
    empty), so fields that weren't shown are never touched. Only the types passed in count, so a
    made-up type id in the form is ignored.
    """
    submission = Submission()
    for enrichment_type in types:
        raw_value = form.get(f"value_{enrichment_type.id}")
        if raw_value is None:
            continue
        value = raw_value.strip()
        note = (form.get(f"note_{enrichment_type.id}") or "").strip()
        submission.typed[enrichment_type.id] = (value, note)
        try:
            submission.entries[enrichment_type.id] = _check(enrichment_type, value, note)
        except EnrichmentError as error:
            submission.errors[enrichment_type.id] = str(error)
    return submission


def _check(enrichment_type: EnrichmentType, value: str, note: str) -> SavedValue | None:
    if len(note) > MAX_NOTE_LENGTH:
        raise EnrichmentError(f"Keep the note under {MAX_NOTE_LENGTH} characters.")
    kind = enrichment_type.value_kind

    if value == "":
        if note and kind != "text":
            raise EnrichmentError("Choose a value first, or clear the note.")
        return None  # nothing entered: this value is "not recorded"

    if kind == "text":
        if len(value) > MAX_TEXT_LENGTH:
            raise EnrichmentError(f"Keep it under {MAX_TEXT_LENGTH} characters.")
        return SavedValue(None, value, None)

    if kind == "scale":
        low, high = enrichment_type.scale_min, enrichment_type.scale_max
        if not WHOLE_NUMBER.fullmatch(value) or not low <= int(value) <= high:
            raise EnrichmentError(f"Choose a whole number from {low} to {high}.")
        return SavedValue(float(int(value)), None, note or None)

    if kind == "number":
        try:
            number = float(value)
        except ValueError:
            raise EnrichmentError("Enter a number.") from None
        if not math.isfinite(number):
            raise EnrichmentError("Enter a number.")
        return SavedValue(number, None, note or None)

    if kind == "bool":
        if value not in BOOL_CHOICES:
            raise EnrichmentError("Choose yes or no.")
        return SavedValue(BOOL_CHOICES[value], None, note or None)

    raise EnrichmentError(f"Unknown kind of value: {kind}")


def save_enrichments(
    conn: sqlite3.Connection,
    activity_id: int,
    entries: Mapping[int, SavedValue | None],
    *,
    today: date,
) -> None:
    """Save checked values in one transaction: all of them or none.

    A value is inserted or updated. None deletes the row. The first time anything is saved,
    `enrichment_start_date` is set to today, so older runs are never flagged as needing notes.
    """
    with conn:
        for type_id, entry in entries.items():
            if entry is None:
                conn.execute(
                    "DELETE FROM enrichments WHERE activity_id = ? AND type_id = ?",
                    (activity_id, type_id),
                )
                continue
            conn.execute(
                "INSERT INTO enrichments (activity_id, type_id, value_num, value_text, note)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (activity_id, type_id) DO UPDATE SET"
                " value_num = excluded.value_num, value_text = excluded.value_text,"
                " note = excluded.note, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
                (activity_id, type_id, entry.value_num, entry.value_text, entry.note),
            )
        if any(entry is not None for entry in entries.values()):
            profile.set_if_unset(
                conn, profile.ENRICHMENT_START_DATE, today.isoformat(), source="auto"
            )


# ---------------------------------------------------------------- the watch's suggestions


def watch_feel_to_scale(raw: int | None) -> int | None:
    """Garmin's feel (0, 25, 50, 75, 100: very weak to very strong) as our 1 to 5."""
    if raw is None:
        return None
    return min(5, max(1, round(raw / 25) + 1))


def watch_rpe_to_scale(raw: int | None) -> int | None:
    """Garmin's effort (perceived exertion 1 to 10, times ten) as our 1 to 10."""
    if raw is None:
        return None
    value = round(raw / 10)
    return None if value < 1 else min(10, value)


def watch_suggestions(activity: sqlite3.Row) -> dict[str, int]:
    """Values the watch recorded for this run, by enrichment type key."""
    suggestions = {
        WATCH_FEEL: watch_feel_to_scale(activity["watch_feel"]),
        WATCH_RPE: watch_rpe_to_scale(activity["watch_rpe"]),
    }
    return {key: value for key, value in suggestions.items() if value is not None}


# ---------------------------------------------------------------- what counts as "notes"

# The two enrichment types the watch answers itself, with its self evaluation (plan decision D25).
# They are saved like any other rating, but they are not "notes": notes is anything the runner
# adds themselves, so a title, the text notes, back and Achilles ratings, and any type added later.
# This is the one place that says which types those are. The "Needs notes" badge, the pack's notes
# counts and its wording all follow it.
WATCH_FEEL = "feel"
WATCH_RPE = "rpe"
WATCH_KEYS = (WATCH_FEEL, WATCH_RPE)


def is_note_key(key: str) -> bool:
    """Does a saved value of this type count as a note? Everything except the watch's answers."""
    return key not in WATCH_KEYS


def note_type_keys(types: list[EnrichmentType]) -> list[str]:
    """The keys of the active types that count as notes, in the runner's order.

    This is what the pack spells out wherever it says "notes", so a type added later is named
    there without a code change.
    """
    return [t.key for t in types if t.active and is_note_key(t.key)]


# ---------------------------------------------------------------- the form a run is edited with


@dataclass
class FormField:
    type: EnrichmentType
    value: str = ""
    note: str = ""
    error: str | None = None
    from_watch: bool = False  # the value is the watch's suggestion and isn't saved yet
    retired: bool = False  # the type has been retired but this run still has a value for it


@dataclass
class FormModel:
    fields: list[FormField]
    addable: list[EnrichmentType]  # types the "add another" control offers


def editable_types(conn: sqlite3.Connection, activity_id: int) -> list[EnrichmentType]:
    """The types a run's form may save: active ones, plus retired ones it already has values for."""
    saved = load_saved(conn, activity_id)
    return [t for t in list_types(conn) if t.active or t.id in saved]


def build_form(
    conn: sqlite3.Connection, activity: sqlite3.Row, submission: Submission | None = None
) -> FormModel:
    """What to show on a run's form.

    Shown up front: active types marked show_by_default, and any type the run already has a value
    for (so saved data is never hidden). Everything else active is offered by "add another".
    After a failed save, `submission` puts back exactly what was typed, with its errors.
    """
    saved = load_saved(conn, activity["garmin_activity_id"])
    suggestions = watch_suggestions(activity)
    typed = submission.typed if submission else {}
    fields: list[FormField] = []
    addable: list[EnrichmentType] = []

    for t in list_types(conn):
        has_value = t.id in saved or t.id in typed
        if not t.active and not has_value:
            continue  # retired and unused here: hidden
        if not (t.show_by_default or has_value):
            addable.append(t)
            continue

        form_field = FormField(type=t, retired=not t.active)
        if t.id in typed:
            form_field.value, form_field.note = typed[t.id]
            form_field.error = submission.errors.get(t.id)
        elif t.id in saved:
            form_field.value = input_text(t, saved[t.id])
            form_field.note = saved[t.id].note or ""
        else:
            suggestion = suggestions.get(t.key)
            if suggestion is not None and t.value_kind == "scale":
                if t.scale_min <= suggestion <= t.scale_max:
                    form_field.value = str(suggestion)
                    form_field.from_watch = True
        fields.append(form_field)
    return FormModel(fields=fields, addable=addable)


# ---------------------------------------------------------------- managing types


def create_type(conn: sqlite3.Connection, form: Mapping[str, str]) -> int:
    """Add a new enrichment type from the "manage types" form. Returns its id."""
    key = form.get("key", "").strip().lower()
    if not KEY_PATTERN.fullmatch(key):
        raise EnrichmentError(
            "The key must start with a letter and use only lower-case letters, digits and "
            "underscores (up to 40 characters), for example 'sleep_quality'."
        )
    kind = form.get("value_kind", "")
    if kind not in KINDS:
        raise EnrichmentError("Choose what kind of value it holds.")
    scale_min, scale_max = _clean_scale(form) if kind == "scale" else (None, None)
    sort_order = _clean_sort_order(form, default=_next_sort_order(conn))
    try:
        with conn:
            cursor = conn.execute(
                "INSERT INTO enrichment_types (key, label, value_kind, scale_min, scale_max,"
                " scale_hint, show_by_default, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    _clean_label(form),
                    kind,
                    scale_min,
                    scale_max,
                    _clean_hint(form),
                    int(_flag(form, "show_by_default")),
                    sort_order,
                ),
            )
    except sqlite3.IntegrityError:
        raise EnrichmentError(f"There is already a type with the key '{key}'.") from None
    return cursor.lastrowid


def update_type(conn: sqlite3.Connection, type_id: int, form: Mapping[str, str]) -> None:
    """Change a type. Its key and kind never change, and its scale is locked once it has data."""
    existing = get_type(conn, type_id)
    if existing is None:
        raise EnrichmentError("That type no longer exists.")

    scale_min, scale_max = existing.scale_min, existing.scale_max
    if existing.value_kind == "scale":
        new_min, new_max = _clean_scale(form)
        if (new_min, new_max) != (scale_min, scale_max):
            if type_use_counts(conn).get(type_id, 0) > 0:
                raise EnrichmentError(
                    "The scale can't change once runs have values for this type. Retire the type "
                    "and add a new one instead."
                )
            scale_min, scale_max = new_min, new_max

    with conn:
        conn.execute(
            "UPDATE enrichment_types SET label = ?, scale_min = ?, scale_max = ?, scale_hint = ?,"
            " show_by_default = ?, sort_order = ?, active = ? WHERE id = ?",
            (
                _clean_label(form),
                scale_min,
                scale_max,
                _clean_hint(form),
                int(_flag(form, "show_by_default")),
                _clean_sort_order(form, default=existing.sort_order),
                int(_flag(form, "active")),
                type_id,
            ),
        )


def _flag(form: Mapping[str, str], name: str) -> bool:
    """A checkbox: present in the form when ticked."""
    return form.get(name, "").lower() in ("1", "on", "true", "yes")


def _clean_label(form: Mapping[str, str]) -> str:
    label = form.get("label", "").strip()
    if not label or len(label) > MAX_LABEL_LENGTH:
        raise EnrichmentError(f"Give it a name of up to {MAX_LABEL_LENGTH} characters.")
    return label


def _clean_hint(form: Mapping[str, str]) -> str | None:
    hint = form.get("scale_hint", "").strip()
    if len(hint) > MAX_HINT_LENGTH:
        raise EnrichmentError(f"Keep the hint under {MAX_HINT_LENGTH} characters.")
    return hint or None


def _clean_scale(form: Mapping[str, str]) -> tuple[int, int]:
    low, high = form.get("scale_min", "").strip(), form.get("scale_max", "").strip()
    if not WHOLE_NUMBER.fullmatch(low) or not WHOLE_NUMBER.fullmatch(high):
        raise EnrichmentError("A scale needs a lowest and a highest whole number.")
    low, high = int(low), int(high)
    if low >= high:
        raise EnrichmentError("The highest number must be bigger than the lowest.")
    if high - low + 1 > MAX_SCALE_VALUES:
        raise EnrichmentError(f"A scale can have at most {MAX_SCALE_VALUES} values.")
    return low, high


def _clean_sort_order(form: Mapping[str, str], default: int) -> int:
    text = form.get("sort_order", "").strip()
    if not text:
        return default
    if not WHOLE_NUMBER.fullmatch(text):
        raise EnrichmentError("The order must be a whole number.")
    return int(text)


def _next_sort_order(conn: sqlite3.Connection) -> int:
    highest = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM enrichment_types").fetchone()[
        0
    ]
    return highest + 10
