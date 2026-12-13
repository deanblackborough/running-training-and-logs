"""The training plan: sessions planned for days, and the runs done against them.

A session is one planned piece of training on one date: its type, a title, a distance and/or a
time, the effort in the runner's own zone words, and a few optional extras (a heart rate ceiling,
fuel, notes). The plan comes from a chat with an AI and is pasted in (`plan_import`) or typed in
one session at a time; a week need not have one, and a run need not belong to one.

Like the notes and the shoes it is the runner's own data. Parse, fetch, sync and backfill never
write to these tables, and a link between a run and a session is only ever made by the runner:
the app suggests a session for a run, never links one by itself.

The week and the weekday of a session are never stored: both come from its date, so they can't
disagree with it. This module is the one place that decides what a session may hold
(`clean_fields`), so the form on the Plan page and the paste import accept exactly the same things.
"""

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from runlog.db.connection import is_row_id
from runlog.rollups import monday_of

# The kinds of session. This list is the only place it lives: the database keeps the word.
TYPES = ("easy", "long", "structured", "test", "race", "bike", "rest")
# The sessions a run can be done against. A bike session takes the other activities (a ride), and
# a rest day takes nothing.
RUN_TYPES = ("easy", "long", "structured", "test", "race")

MAX_TITLE = 100
MAX_INTENSITY = 60
MAX_NOTES = 1000
MAX_LABEL = 40
MAX_PER_DAY = 9

# A session and an activity are offered to each other when their dates are this close: a run done
# a day late is still that session's run.
LINK_WINDOW_DAYS = 3

EARLIEST = date(2000, 1, 1)
LATEST = date(2100, 12, 31)

# Plain digits only: `\d` would also accept digits from other scripts.
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_KM = re.compile(r"[0-9]{1,4}(\.[0-9]{1,2})?")
_WHOLE = re.compile(r"[0-9]{1,4}")

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class PlanError(ValueError):
    """Something typed in or pasted isn't acceptable. The message is shown to the person."""


# ---------------------------------------------------------------- what a session holds


@dataclass(frozen=True)
class Fields:
    """The checked content of a session: everything but where it is stored."""

    day: date
    type: str
    title: str
    distance_km: float | None
    duration_min: int | None
    intensity: str | None
    target_hr_max: int | None
    fuel_g_per_h: int | None
    notes: str | None


@dataclass(frozen=True)
class Session(Fields):
    id: int
    position: int

    @property
    def content(self) -> Fields:
        """Just the content, to compare a stored session with one that was pasted."""
        return Fields(
            self.day,
            self.type,
            self.title,
            self.distance_km,
            self.duration_min,
            self.intensity,
            self.target_hr_max,
            self.fuel_g_per_h,
            self.notes,
        )


def label_of(session_type: str) -> str:
    """'structured' -> 'Structured'."""
    return session_type.capitalize()


def can_link(session_type: str, is_run: bool) -> bool:
    """Whether an activity may be done against a session of this type.

    A run goes with a running session, anything else (a ride) with a bike session, and a rest day
    takes nothing.
    """
    return session_type in RUN_TYPES if is_run else session_type == "bike"


# ---------------------------------------------------------------- checking what was typed


def clean_date(text: str) -> date:
    """A date as YYYY-MM-DD. Anything else is refused, so nothing is guessed."""
    text = text.strip()
    try:
        if not _DATE.fullmatch(text):
            raise ValueError
        day = date.fromisoformat(text)
    except ValueError:
        raise PlanError("The date must be written like 2027-01-12.") from None
    if not EARLIEST <= day <= LATEST:
        raise PlanError(f"The date must be between {EARLIEST.year} and {LATEST.year}.")
    return day


def clean_type(text: str) -> str:
    kind = text.strip().lower()
    if kind not in TYPES:
        raise PlanError(f"The type must be one of {', '.join(TYPES)}.")
    return kind


_FULL_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def clean_weekday(text: str) -> int:
    """'Thu' or 'Thursday' -> 3 (Monday is 0). Used to check a pasted day against its date."""
    word = text.strip().lower()
    for index, (short, full) in enumerate(zip(WEEKDAYS, _FULL_NAMES, strict=True)):
        if word in (short, full):
            return index
    raise PlanError("The day must be Mon, Tue, Wed, Thu, Fri, Sat or Sun.")


def clean_text(text: str, what: str, longest: int, *, required: bool = False) -> str | None:
    """One line of text: spaces tidied, nothing but printable characters, not too long."""
    tidy = " ".join(text.split())
    if not tidy:
        if required:
            raise PlanError(f"{what} can't be empty.")
        return None
    if len(tidy) > longest or not tidy.isprintable():
        raise PlanError(f"{what} can be up to {longest} characters, on one line.")
    return tidy


def clean_notes(text: str) -> str | None:
    """Notes may run to a few lines: line breaks are kept, other control characters are refused."""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    tidy = "\n".join(" ".join(line.split()) for line in unified.split("\n")).strip()
    if not tidy:
        return None
    if len(tidy) > MAX_NOTES or not all(ch == "\n" or ch.isprintable() for ch in tidy):
        raise PlanError(f"Notes can be up to {MAX_NOTES} characters.")
    return tidy


def _distance(text: str) -> float | None:
    text = text.strip()
    if not text:
        return None
    if not _KM.fullmatch(text):
        raise PlanError("The distance must be a plain number of kilometres, like 8 or 8.5.")
    value = float(text)
    if not 0 < value <= 1000:
        raise PlanError("The distance must be more than 0 and no more than 1000 km.")
    return value


def _whole(text: str, what: str, low: int, high: int, unit: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if not _WHOLE.fullmatch(text):
        raise PlanError(f"{what} must be a whole number of {unit}.")
    value = int(text)
    if not low <= value <= high:
        raise PlanError(f"{what} must be from {low} to {high} {unit}.")
    return value


def clean_fields(values: Mapping[str, str]) -> Fields:
    """Check one session's content. The keys are the column names of the pasted table.

    Used by the form and by the import, so both accept exactly the same things. Raises PlanError
    with a message for the person.
    """
    kind = clean_type(values.get("type", ""))
    fields = Fields(
        day=clean_date(values.get("date", "")),
        type=kind,
        title=clean_text(values.get("title", ""), "The title", MAX_TITLE, required=True) or "",
        distance_km=_distance(values.get("distance_km", "")),
        duration_min=_whole(values.get("duration_min", ""), "The time", 1, 1440, "minutes"),
        intensity=clean_text(values.get("intensity", ""), "The intensity", MAX_INTENSITY),
        target_hr_max=_whole(values.get("target_hr_max", ""), "The heart rate", 60, 230, "bpm"),
        fuel_g_per_h=_whole(values.get("fuel_g_per_h", ""), "The fuel", 0, 200, "grams an hour"),
        notes=clean_notes(values.get("notes", "")),
    )
    if kind == "rest" and (fields.distance_km is not None or fields.duration_min is not None):
        raise PlanError("A rest day has no distance or time. Leave both empty.")
    return fields


def clean_label(text: str) -> str | None:
    """A week's label, or None for none."""
    return clean_text(text, "The label", MAX_LABEL)


# ---------------------------------------------------------------- reading


_COLUMNS = (
    "id, plan_date, position, type, title, distance_km, duration_min, intensity,"
    " target_hr_max, fuel_g_per_h, notes"
)


def _from_row(row: sqlite3.Row) -> Session:
    return Session(
        day=date.fromisoformat(row["plan_date"]),
        type=row["type"],
        title=row["title"],
        distance_km=row["distance_km"],
        duration_min=row["duration_min"],
        intensity=row["intensity"],
        target_hr_max=row["target_hr_max"],
        fuel_g_per_h=row["fuel_g_per_h"],
        notes=row["notes"],
        id=row["id"],
        position=row["position"],
    )


def get_session(conn: sqlite3.Connection, session_id: int) -> Session | None:
    if not is_row_id(session_id):
        return None
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM plan_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    return _from_row(row) if row else None


def sessions_between(conn: sqlite3.Connection, first: date, last: date) -> list[Session]:
    """The sessions dated from `first` to `last`, both included, in the order of the days."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM plan_sessions WHERE plan_date BETWEEN ? AND ?"
        " ORDER BY plan_date, position",
        (first.isoformat(), last.isoformat()),
    )
    return [_from_row(row) for row in rows]


def has_any_session(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM plan_sessions LIMIT 1").fetchone() is not None


def week_labels(conn: sqlite3.Connection, first: date, last: date) -> dict[date, str]:
    """The labels of the weeks that start from `first` to `last`, by their Monday."""
    rows = conn.execute(
        "SELECT week_start, label FROM plan_weeks WHERE week_start BETWEEN ? AND ?",
        (first.isoformat(), last.isoformat()),
    )
    return {date.fromisoformat(row["week_start"]): row["label"] for row in rows}


# ---------------------------------------------------------------- writing


def _free_position(conn: sqlite3.Connection, day: date) -> int:
    """The first place in the day that has no session, or an error when the day is full."""
    taken = {
        row[0]
        for row in conn.execute(
            "SELECT position FROM plan_sessions WHERE plan_date = ?", (day.isoformat(),)
        )
    }
    for position in range(1, MAX_PER_DAY + 1):
        if position not in taken:
            return position
    raise PlanError(f"A day can have up to {MAX_PER_DAY} sessions.")


def _values(fields: Fields) -> tuple[object, ...]:
    return (
        fields.type,
        fields.title,
        fields.distance_km,
        fields.duration_min,
        fields.intensity,
        fields.target_hr_max,
        fields.fuel_g_per_h,
        fields.notes,
    )


_INSERT = (
    "INSERT INTO plan_sessions (plan_date, position, type, title, distance_km, duration_min,"
    " intensity, target_hr_max, fuel_g_per_h, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_UPDATE = (
    "UPDATE plan_sessions SET plan_date = ?, position = ?, type = ?, title = ?, distance_km = ?,"
    " duration_min = ?, intensity = ?, target_hr_max = ?, fuel_g_per_h = ?, notes = ?,"
    " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?"
)


def insert_session(conn: sqlite3.Connection, fields: Fields, position: int | None = None) -> int:
    """Add a session without committing: the caller owns the transaction. Returns its id."""
    place = _free_position(conn, fields.day) if position is None else position
    cursor = conn.execute(_INSERT, (fields.day.isoformat(), place, *_values(fields)))
    assert cursor.lastrowid is not None  # an INSERT always sets it
    return cursor.lastrowid


def update_session_row(conn: sqlite3.Connection, session: Session, fields: Fields) -> None:
    """Change a session without committing. A new date takes the first free place on that day."""
    position = session.position if fields.day == session.day else _free_position(conn, fields.day)
    if fields.type != session.type and not can_link_all(conn, session.id, fields.type):
        raise PlanError(
            "Runs or rides are linked to this session, so it can't change to a type they can't "
            "be done against. Unlink them first."
        )
    conn.execute(_UPDATE, (fields.day.isoformat(), position, *_values(fields), session.id))


def can_link_all(conn: sqlite3.Connection, session_id: int, new_type: str) -> bool:
    """Whether every activity linked to the session could go with a session of this type."""
    rows = conn.execute(
        "SELECT a.is_run FROM plan_links l"
        " JOIN activities a ON a.garmin_activity_id = l.activity_id WHERE l.session_id = ?",
        (session_id,),
    )
    return all(can_link(new_type, bool(row["is_run"])) for row in rows)


def create_session(conn: sqlite3.Connection, values: Mapping[str, str]) -> int:
    """Add a session from the form. Returns its id."""
    fields = clean_fields(values)
    with conn:
        return insert_session(conn, fields)


def update_session(conn: sqlite3.Connection, session_id: int, values: Mapping[str, str]) -> None:
    session = get_session(conn, session_id)
    if session is None:
        raise PlanError("That session no longer exists.")
    fields = clean_fields(values)
    with conn:
        update_session_row(conn, session, fields)


def delete_session_row(conn: sqlite3.Connection, session_id: int) -> int:
    """Delete a session and unlink its runs, without committing. Returns how many were linked."""
    cursor = conn.execute("DELETE FROM plan_links WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM plan_sessions WHERE id = ?", (session_id,))
    return cursor.rowcount


def delete_session(conn: sqlite3.Connection, session_id: int) -> int:
    """Delete a session. Its linked runs are kept and unlinked. Returns how many were unlinked."""
    if get_session(conn, session_id) is None:
        raise PlanError("That session no longer exists.")
    with conn:
        return delete_session_row(conn, session_id)


# ---------------------------------------------------------------- moving

# What `move_session` did, which is also the word the page uses to say so.
MOVED = "moved"
EXCHANGED = "exchanged"  # the session moved and a rest day took the place it left
SWAPPED = "swapped"  # the two days traded everything planned on them


def _sessions_on(conn: sqlite3.Connection, day: date) -> list[Session]:
    return sessions_between(conn, day, day)


def _relocate(conn: sqlite3.Connection, session_id: int, day: date, position: int) -> None:
    conn.execute(
        "UPDATE plan_sessions SET plan_date = ?, position = ?,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
        (day.isoformat(), position, session_id),
    )


def _send(conn: sqlite3.Connection, sessions: list[Session], day: date) -> None:
    """Put each session on `day`, in the order given, each in the first free place there."""
    for session in sessions:
        _relocate(conn, session.id, day, _free_position(conn, day))


def _compact(conn: sqlite3.Connection, day: date) -> None:
    """Number the day's sessions 1, 2, 3 in their order again, after some have left.

    The pasted table numbers a day's sessions the same way, and a paste is matched to what is
    saved by the day and that number, so a gap would stop a later paste matching.
    """
    for number, session in enumerate(_sessions_on(conn, day), start=1):
        if session.position != number:  # in order, so a place it takes is never held by another
            _relocate(conn, session.id, day, number)


def _swap_days(conn: sqlite3.Connection, first: date, second: date) -> None:
    mine, theirs = _sessions_on(conn, first), _sessions_on(conn, second)
    if len(mine) + len(theirs) > MAX_PER_DAY:
        raise PlanError(f"Those two days have more than {MAX_PER_DAY} sessions between them.")
    # Two places can't hold the same day and number, so one day is cleared into the free places of
    # the other first (they fit: the check above).
    _send(conn, mine, second)
    _send(conn, theirs, first)
    _compact(conn, second)
    _compact(conn, first)


def move_session(
    conn: sqlite3.Connection, session_id: int, day: date, *, swap: bool = False
) -> str:
    """Move a session to another day, or (with `swap`) trade everything on its day and that one.

    A session keeps its id, so the runs linked to it stay linked. A rest day and a session that
    isn't one don't share a day through a move: whatever the move would have put with a rest day
    (or a rest day with a session) goes to the day the session left instead. Anything else lands
    beside what is already planned, in the first free place. All of it happens or none of it does.
    Returns `MOVED`, `EXCHANGED` or `SWAPPED`.
    """
    session = get_session(conn, session_id)
    if session is None:
        raise PlanError("That session no longer exists.")
    if not EARLIEST <= day <= LATEST:
        raise PlanError(f"The date must be between {EARLIEST.year} and {LATEST.year}.")
    if day == session.day:
        raise PlanError("It is already planned for that day.")
    there = _sessions_on(conn, day)
    with conn:
        if swap:
            if not there:
                raise PlanError(
                    "Nothing is planned for that day, so there is nothing to swap with."
                )
            _swap_days(conn, session.day, day)
            return SWAPPED
        is_rest = session.type == "rest"
        displaced = [one for one in there if (one.type == "rest") != is_rest]
        _send(conn, displaced, session.day)
        _send(conn, [session], day)
        _compact(conn, session.day)
        _compact(conn, day)
        return EXCHANGED if displaced else MOVED


def set_week_label_row(conn: sqlite3.Connection, monday: date, label: str | None) -> None:
    """Name a week, or (with None) take its name away, without committing."""
    if label is None:
        conn.execute("DELETE FROM plan_weeks WHERE week_start = ?", (monday.isoformat(),))
        return
    conn.execute(
        "INSERT INTO plan_weeks (week_start, label) VALUES (?, ?)"
        " ON CONFLICT (week_start) DO UPDATE SET label = excluded.label",
        (monday.isoformat(), label),
    )


def set_week_label(conn: sqlite3.Connection, monday: date, text: str) -> None:
    """Name the week that starts on `monday` (an empty text clears the name)."""
    if monday != monday_of(monday):
        raise PlanError("A week starts on a Monday.")
    label = clean_label(text)
    with conn:
        set_week_label_row(conn, monday, label)


# ---------------------------------------------------------------- the links


def choose_session(text: str) -> int | None:
    """The session id from a run page's form: an empty answer is "not linked"."""
    text = text.strip()
    if not text:
        return None
    if not text.isascii() or not text.isdecimal():
        raise PlanError("Choose a session from the list.")
    return int(text)


def session_of(conn: sqlite3.Connection, activity_id: int) -> int | None:
    """The id of the session an activity was done against, or None."""
    if not is_row_id(activity_id):
        return None
    row = conn.execute(
        "SELECT session_id FROM plan_links WHERE activity_id = ?", (activity_id,)
    ).fetchone()
    return row["session_id"] if row else None


def linked_count(conn: sqlite3.Connection, session_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM plan_links WHERE session_id = ?", (session_id,)
    ).fetchone()[0]


def linked_counts(conn: sqlite3.Connection, session_ids: list[int]) -> dict[int, int]:
    """How many activities are linked to each of these sessions (those with none are left out)."""
    if not session_ids:
        return {}
    marks = ", ".join("?" for _ in session_ids)
    rows = conn.execute(
        f"SELECT session_id, COUNT(*) AS n FROM plan_links WHERE session_id IN ({marks})"
        " GROUP BY session_id",
        session_ids,
    )
    return {row["session_id"]: row["n"] for row in rows}


def link_activity(conn: sqlite3.Connection, activity_id: int, session_id: int | None) -> None:
    """Record the session an activity was done against, or (with None) that it has none.

    Linking again moves the activity to the new session.
    """
    activity = (
        conn.execute(
            "SELECT is_run FROM activities WHERE garmin_activity_id = ?", (activity_id,)
        ).fetchone()
        if is_row_id(activity_id)
        else None
    )
    if activity is None:
        raise PlanError("No such activity.")
    if session_id is None:
        with conn:
            conn.execute("DELETE FROM plan_links WHERE activity_id = ?", (activity_id,))
        return
    session = get_session(conn, session_id)
    if session is None:
        raise PlanError("That session no longer exists.")
    if session.type == "rest":
        raise PlanError("A rest day has nothing to link a run to.")
    if not can_link(session.type, bool(activity["is_run"])):
        raise PlanError(
            "A run can only be linked to a running session."
            if activity["is_run"]
            else "Only a bike session can be linked to an activity that isn't a run."
        )
    with conn:
        conn.execute(
            "INSERT INTO plan_links (activity_id, session_id) VALUES (?, ?)"
            " ON CONFLICT (activity_id) DO UPDATE SET session_id = excluded.session_id,"
            " created_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
            (activity_id, session_id),
        )


def window(day: date) -> tuple[date, date]:
    """The dates a session or an activity on `day` is offered a partner from."""
    spread = timedelta(days=LINK_WINDOW_DAYS)
    return day - spread, day + spread
