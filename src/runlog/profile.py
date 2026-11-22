"""Small settings stored in the database's `profile` table (key, value, where it came from)."""

import sqlite3
from collections.abc import Mapping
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
