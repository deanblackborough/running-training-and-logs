"""Small settings stored in the database's `profile` table (key, value, where it came from)."""

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

ENRICHMENT_START_DATE = "enrichment_start_date"

# The athlete details shown on the Settings page and in the export pack, in display order. All are
# whole numbers in beats per minute. Garmin fills them in (source "garmin"); a value you type
# yourself (source "user") is never overwritten by Garmin's.
HEART_RATE_FIELDS = (
    ("max_hr", "Max heart rate"),
    ("lthr", "Lactate threshold heart rate"),
    ("resting_hr", "Resting heart rate"),
    ("hr_zone1_floor", "Zone 1 starts at"),
    ("hr_zone2_floor", "Zone 2 starts at"),
    ("hr_zone3_floor", "Zone 3 starts at"),
    ("hr_zone4_floor", "Zone 4 starts at"),
    ("hr_zone5_floor", "Zone 5 starts at"),
)
HR_ZONE_METHOD = "hr_zone_method"  # how Garmin works the zones out, for example HR_RESERVE
DATA_NOTES = "data_notes"  # free text for the export pack's data notes
MIN_BPM, MAX_BPM = 30, 250

# The runner's own background (plan decisions D24 and D26). It lives here, in the database, and is
# edited in Settings: never in a file in the repository, which could one day be public.
ABOUT_ME = "about_me"  # races, goals, health history: anything the pack can't know
PHASE_BASE = "phase_base"  # what base building looks like for this runner
PHASE_BLOCK = "phase_block"  # and what a training block looks like
CURRENT_PHASE = "current_phase"  # "base" or "block". Not set until the form is first saved
BASE, BLOCK = "base", "block"
ABOUT_FIELDS = (
    (ABOUT_ME, "About me and my goals"),
    (PHASE_BASE, "Base building"),
    (PHASE_BLOCK, "A training block"),
)


# The runner's own limits and the things they have to plan around (plan decision D53). Both are
# typed in Settings and go into the pack exactly as typed, like the About texts above.
LIMITS = "limits"  # their own caps, for example a most they will run in a week
FIXED_POINTS = "fixed_points"  # days and routines to plan around, some with a date
PLAN_FIELDS = (
    (LIMITS, "My limits"),
    (FIXED_POINTS, "Fixed points"),
)


def get_value(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM profile WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_value(conn: sqlite3.Connection, key: str, value: str, source: str) -> None:
    conn.execute(
        "INSERT INTO profile (key, value, source) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value, source = excluded.source,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
        (key, value, source),
    )


def set_if_unset(conn: sqlite3.Connection, key: str, value: str, source: str) -> bool:
    """Save the value only if there is none yet. Returns True if it was saved."""
    cursor = conn.execute(
        "INSERT INTO profile (key, value, source) VALUES (?, ?, ?) ON CONFLICT (key) DO NOTHING",
        (key, value, source),
    )
    return cursor.rowcount == 1


def get_enrichment_start_date(conn: sqlite3.Connection) -> date | None:
    """The first day runs should be asked for notes. None until the form is first used.

    Runs before this date are history: they can still be enriched by hand but are never flagged.
    """
    text = get_value(conn, ENRICHMENT_START_DATE)
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def get_source(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT source FROM profile WHERE key = ?", (key,)).fetchone()
    return row["source"] if row else None


def all_values(conn: sqlite3.Connection) -> dict[str, str]:
    """Every profile value, by key."""
    return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM profile")}


def delete_value(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM profile WHERE key = ?", (key,))


def set_from_garmin(conn: sqlite3.Connection, key: str, value: str) -> bool:
    """Save a value Garmin supplied, unless the person has set that value themselves.

    Nothing is written when the value is already there, so parsing the same file again changes
    nothing, not even the timestamp. Returns True if a row was written.
    """
    cursor = conn.execute(
        "INSERT INTO profile (key, value, source) VALUES (?, ?, 'garmin')"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value, source = 'garmin',"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
        " WHERE profile.source IS NOT 'user'"
        " AND (profile.value != excluded.value OR profile.source IS NOT 'garmin')",
        (key, value),
    )
    return cursor.rowcount == 1


def delete_user_values(conn: sqlite3.Connection, keys: list[str]) -> int:
    """Forget values the person typed in, so Garmin's can be used again. Returns how many."""
    marks = ", ".join("?" for _ in keys)
    cursor = conn.execute(f"DELETE FROM profile WHERE source = 'user' AND key IN ({marks})", keys)
    return cursor.rowcount


def get_phase(conn: sqlite3.Connection) -> str | None:
    """The phase the runner is in right now: "base" or "block", or None until they have said."""
    value = get_value(conn, CURRENT_PHASE)
    return value if value in (BASE, BLOCK) else None


class ProfileError(ValueError):
    """Something typed into the athlete form isn't acceptable. The message is shown."""


MAX_DATA_NOTES_LENGTH = 2000


def save_athlete(conn: sqlite3.Connection, form: Mapping[str, str]) -> None:
    """Check and save the athlete form (the heart rate numbers and the data notes).

    A blank number leaves that value as it is. A number that differs from what is saved becomes
    yours (source "user"), so a later fetch from Garmin won't overwrite it. A number that matches
    what is saved changes nothing. Everything is checked before anything is saved.
    """
    current = all_values(conn)
    changes: dict[str, str] = {}
    for key, label in HEART_RATE_FIELDS:
        text = form.get(key, "").strip()
        if not text:
            continue
        if not text.isascii() or not text.isdecimal():
            raise ProfileError(f"{label}: enter a whole number of beats per minute.")
        number = int(text)
        if not MIN_BPM <= number <= MAX_BPM:
            raise ProfileError(f"{label}: should be between {MIN_BPM} and {MAX_BPM}.")
        if str(number) != current.get(key):
            changes[key] = str(number)

    merged = {**current, **changes}
    floors = [
        int(merged[key])
        for key, _ in HEART_RATE_FIELDS
        if key.startswith("hr_zone") and key in merged
    ]
    if floors != sorted(set(floors)):
        raise ProfileError("The zones must start higher and higher: zone 1 lowest, zone 5 highest.")
    if "max_hr" in merged and "lthr" in merged and int(merged["max_hr"]) <= int(merged["lthr"]):
        raise ProfileError("Max heart rate should be higher than the lactate threshold heart rate.")

    notes = form.get("data_notes", "").strip()
    if len(notes) > MAX_DATA_NOTES_LENGTH:
        raise ProfileError(f"Keep the notes under {MAX_DATA_NOTES_LENGTH} characters.")

    with conn:
        for key, value in changes.items():
            set_value(conn, key, value, "user")
        if notes != current.get(DATA_NOTES, ""):
            if notes:
                set_value(conn, DATA_NOTES, notes, "user")
            else:
                delete_value(conn, DATA_NOTES)


@dataclass(frozen=True)
class FixedPoint:
    """One line of the fixed points: something to plan around, on a date or standing."""

    first_day: date | None  # None: a standing line with no date, such as a weekly routine
    last_day: date | None  # the same day as first_day for a single day
    text: str

    def is_past(self, today: date) -> bool:
        """A dated line whose last day is before today. A standing line is never past."""
        return self.last_day is not None and self.last_day < today


# A line starts with a date when it starts with year-month-day. LOOKS_LIKE_A_DATE is looser, so a
# date typed as 2026-12-3 is told to be written in full and not quietly taken for a standing line.
_LOOKS_LIKE_A_DATE = re.compile(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}")
_DATE_OR_RANGE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:\s+to\s+([0-9]{4}-[0-9]{2}-[0-9]{2}))?", re.I
)
_BETWEEN_DATE_AND_TEXT = " :-\u2013\u2014,"


def parse_fixed_points(text: str, *, strict: bool = True) -> list[FixedPoint]:
    """Read the fixed points, one per line: `2026-12-03 Dentist`, `2026-12-03 to 2026-12-05 Away`
    or a standing line with no date at all.

    Strict (the form): a line that starts like a date but can't be read is an error that names the
    line. Not strict (the export): such a line is kept as a standing one, so a value that was
    edited by hand can never stop a pack being made.
    """
    points = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = " ".join(raw.split())
        if not line:
            continue
        try:
            points.append(_parse_fixed_point(line, number))
        except ProfileError:
            if strict:
                raise
            points.append(FixedPoint(None, None, line))
    return points


def _parse_fixed_point(line: str, number: int) -> FixedPoint:
    if not _LOOKS_LIKE_A_DATE.match(line):
        return FixedPoint(None, None, line)
    found = _DATE_OR_RANGE.match(line)
    if found is None:
        raise ProfileError(f"line {number}: write the date in full, like 2026-12-03.")
    days = []
    for given in (found[1], found[2] or found[1]):
        try:
            days.append(date.fromisoformat(given))
        except ValueError:
            raise ProfileError(f"line {number}: {given} isn't a real date.") from None
    if days[1] < days[0]:
        raise ProfileError(f"line {number}: the last day is before the first.")
    text = line[found.end() :].lstrip(_BETWEEN_DATE_AND_TEXT)
    if not text:
        raise ProfileError(f"line {number}: say what is on {found[0]}.")
    return FixedPoint(days[0], days[1], text)


def current_fixed_points(text: str, today: date) -> list[FixedPoint]:
    """The fixed points that still matter: dated ones not yet past, soonest first, then the
    standing ones in the order they were typed."""
    points = parse_fixed_points(text, strict=False)
    dated = [point for point in points if point.first_day and not point.is_past(today)]
    dated.sort(key=lambda point: (point.first_day, point.last_day))
    return dated + [point for point in points if point.first_day is None]


def save_plan(conn: sqlite3.Connection, form: Mapping[str, str]) -> None:
    """Check and save the "Limits and fixed points" form (plan decision D53).

    Two texts, each as long as the data notes may be. A blank text clears that value. Fixed
    points are checked line by line, so a date that can't be read is refused with its line number
    instead of being shown to Claude as a standing line. Everything is checked before anything is
    saved.
    """
    texts: dict[str, str] = {}
    for key, label in PLAN_FIELDS:
        text = form.get(key, "").replace("\r\n", "\n").strip()
        if len(text) > MAX_DATA_NOTES_LENGTH:
            raise ProfileError(f"{label}: keep it under {MAX_DATA_NOTES_LENGTH} characters.")
        texts[key] = text
    try:
        parse_fixed_points(texts[FIXED_POINTS])
    except ProfileError as error:
        raise ProfileError(f"Fixed points, {error}") from None

    with conn:
        for key, text in texts.items():
            if text:
                set_value(conn, key, text, "user")
            else:
                delete_value(conn, key)


def save_about(conn: sqlite3.Connection, form: Mapping[str, str]) -> None:
    """Check and save the "About you and your training" form (plan decisions D24 and D26).

    Three texts, each as long as the data notes may be, and a tick box: ticked means the runner is
    in a training block, unticked means base building. The first save is what makes the pack say
    which phase the runner is in, so until then it says nothing rather than guess. A blank text
    clears that value. Everything is checked before anything is saved.
    """
    texts: dict[str, str] = {}
    for key, label in ABOUT_FIELDS:
        text = form.get(key, "").replace("\r\n", "\n").strip()
        if len(text) > MAX_DATA_NOTES_LENGTH:
            raise ProfileError(f"{label}: keep it under {MAX_DATA_NOTES_LENGTH} characters.")
        texts[key] = text

    in_block = form.get("in_block", "").lower() in ("1", "on", "true", "yes")
    with conn:
        for key, text in texts.items():
            if text:
                set_value(conn, key, text, "user")
            else:
                delete_value(conn, key)
        set_value(conn, CURRENT_PHASE, BLOCK if in_block else BASE, "user")
