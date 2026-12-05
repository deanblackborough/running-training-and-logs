"""Shoes and the mileage on them: the runner's own list, kept in the database.

Garmin keeps gear in Connect, but neither its Personal API nor the activity files carry it, so
this is the one place the app knows which shoes a run was done in. Like the notes, it is the
runner's own data: parse, fetch and backfill never touch it. The one thing sync does is give the
default shoe to the runs that are new to it (`give_default_to_new_runs`), and that never replaces
a shoe that is already there.

A shoe's mileage is never stored. It is worked out each time as the mileage it had when it was
added (`start_km`) plus the distance of the runs assigned to it that are dated after `as_of_date`,
the date of the last run that starting figure already includes. So moving a run from one shoe to
another corrects both totals, and there is nothing to repair afterwards. A shoe has a few hundred
runs at most, so adding them up on each page costs nothing.
"""

import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from runlog.db.connection import is_row_id

MAX_NAME_LENGTH = 60
MAX_KM = 100_000
DEFAULT_REPLACE_AT_KM = 650
NEAR_LIMIT_SHARE = 0.9  # a shoe is "nearly worn out" from this share of its replace-at distance
EARLIEST_AS_OF = date(2000, 1, 1)

# Plain digits only: `\d` would also accept digits from other scripts.
_KM = re.compile(r"[0-9]{1,6}(\.[0-9]{1,3})?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ShoeError(ValueError):
    """Something typed in isn't acceptable. The message is shown to the person."""


# ---------------------------------------------------------------- reading


@dataclass(frozen=True)
class Shoe:
    id: int
    name: str
    start_km: float
    as_of_date: date  # the last run date that start_km already includes
    replace_at_km: float
    is_default: bool
    retired_on: date | None

    @property
    def active(self) -> bool:
        return self.retired_on is None


@dataclass(frozen=True)
class ShoeUse:
    """A shoe with its worked-out mileage."""

    shoe: Shoe
    km: float  # start_km plus the runs dated after as_of_date
    counted_runs: int  # the runs that are added to start_km
    earlier_runs: int  # assigned runs dated on or before as_of_date: already in start_km
    last_run: str | None  # local date of the newest run assigned to it (any date)

    @property
    def share(self) -> float:
        """How much of the replace-at distance is used (1.0 is all of it)."""
        return self.km / self.shoe.replace_at_km

    @property
    def near_limit(self) -> bool:
        """In use, and at 90% of its replace-at distance or more."""
        return self.shoe.active and self.share >= NEAR_LIMIT_SHARE


# One query for every shoe's total. NULL distances (no distance recorded) add nothing.
_USES_SQL = """
SELECT s.id, s.name, s.start_km, s.as_of_date, s.replace_at_km, s.is_default, s.retired_on,
       COALESCE(SUM(CASE WHEN a.local_date > s.as_of_date THEN a.distance_m END), 0) AS counted_m,
       COUNT(CASE WHEN a.local_date > s.as_of_date THEN 1 END) AS counted_runs,
       COUNT(CASE WHEN a.local_date <= s.as_of_date THEN 1 END) AS earlier_runs,
       MAX(a.local_date) AS last_run
  FROM shoes s
  LEFT JOIN activity_shoes x ON x.shoe_id = s.id
  LEFT JOIN activities a ON a.garmin_activity_id = x.activity_id
 {where}
 GROUP BY s.id
 ORDER BY (s.retired_on IS NOT NULL), s.is_default DESC, s.name COLLATE NOCASE
"""


def _shoe_from_row(row: sqlite3.Row) -> Shoe:
    return Shoe(
        id=row["id"],
        name=row["name"],
        start_km=row["start_km"],
        as_of_date=date.fromisoformat(row["as_of_date"]),
        replace_at_km=row["replace_at_km"],
        is_default=bool(row["is_default"]),
        retired_on=date.fromisoformat(row["retired_on"]) if row["retired_on"] else None,
    )


def _use_from_row(row: sqlite3.Row) -> ShoeUse:
    return ShoeUse(
        shoe=_shoe_from_row(row),
        km=row["start_km"] + row["counted_m"] / 1000,
        counted_runs=row["counted_runs"],
        earlier_runs=row["earlier_runs"],
        last_run=row["last_run"],
    )


def list_uses(conn: sqlite3.Connection) -> list[ShoeUse]:
    """Every shoe with its mileage: the ones in use first (the default at the top), then retired."""
    return [_use_from_row(row) for row in conn.execute(_USES_SQL.format(where=""))]


def get_use(conn: sqlite3.Connection, shoe_id: int) -> ShoeUse | None:
    if not is_row_id(shoe_id):
        return None
    row = conn.execute(_USES_SQL.format(where="WHERE s.id = ?"), (shoe_id,)).fetchone()
    return _use_from_row(row) if row else None


def get_shoe(conn: sqlite3.Connection, shoe_id: int) -> Shoe | None:
    use = get_use(conn, shoe_id)
    return use.shoe if use else None


def default_shoe(conn: sqlite3.Connection) -> Shoe | None:
    """The shoe new runs get, or None when there isn't one (a retired shoe is never it)."""
    row = conn.execute(
        "SELECT id FROM shoes WHERE is_default = 1 AND retired_on IS NULL"
    ).fetchone()
    return get_shoe(conn, row["id"]) if row else None


def run_count(conn: sqlite3.Connection, shoe_id: int) -> int:
    """How many runs are assigned to a shoe, counted or not."""
    return conn.execute(
        "SELECT COUNT(*) FROM activity_shoes WHERE shoe_id = ?", (shoe_id,)
    ).fetchone()[0]


def near_limit(conn: sqlite3.Connection) -> list[ShoeUse]:
    """The shoes in use that are at 90% of their replace-at distance or more."""
    return [use for use in list_uses(conn) if use.near_limit]


def shoe_names(conn: sqlite3.Connection, activity_ids: Iterable[int]) -> dict[int, str]:
    """The shoe name of each of these activities that has one. One query, for a page of runs."""
    ids = list(activity_ids)
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT x.activity_id, s.name FROM activity_shoes x JOIN shoes s ON s.id = x.shoe_id"
        f" WHERE x.activity_id IN ({marks})",
        ids,
    )
    return {row["activity_id"]: row["name"] for row in rows}


@dataclass(frozen=True)
class ShoeAtRun:
    """The shoe a run was done in, and how far that shoe had gone.

    Normally `km` is the mileage once the run was done. A run dated on or before the shoe's as-of
    date is already inside its starting mileage, so how far the shoe had gone at that run can't be
    worked out: `km` is then the starting mileage and `as_of` is the date it is for, which is
    after the run and includes it.
    """

    name: str
    km: float
    replace_at_km: float
    as_of: date | None  # None: km is the mileage after this run


# Each run's running total for its shoe, worked out over all the shoe's runs in the order they
# were done (two runs that start together go by their ids), then cut down to the runs asked for.
# A run dated on or before the shoe's as-of date adds nothing, because the starting mileage
# already holds it: how far the shoe had gone at such a run is not known, so it gets the starting
# mileage and the date that is for.
_AT_RUN_SQL = """
SELECT activity_id, name, replace_at_km, counted, as_of_date,
       start_km + cumulative_m / 1000.0 AS km, start_km
  FROM (
    SELECT x.activity_id, s.name, s.start_km, s.replace_at_km, s.as_of_date,
           a.local_date > s.as_of_date AS counted,
           SUM(CASE WHEN a.local_date > s.as_of_date THEN COALESCE(a.distance_m, 0) ELSE 0 END)
             OVER (PARTITION BY s.id ORDER BY a.start_time_utc, a.garmin_activity_id
                   ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cumulative_m
      FROM activity_shoes x
      JOIN shoes s ON s.id = x.shoe_id
      JOIN activities a ON a.garmin_activity_id = x.activity_id
  )
 WHERE activity_id IN ({marks})
"""


def shoes_at_runs(conn: sqlite3.Connection, activity_ids: Iterable[int]) -> dict[int, ShoeAtRun]:
    """For each of these runs that has a shoe: its name and its mileage once the run was done."""
    ids = list(activity_ids)
    if not ids:
        return {}
    rows = conn.execute(_AT_RUN_SQL.format(marks=", ".join("?" for _ in ids)), ids)
    return {
        row["activity_id"]: ShoeAtRun(
            name=row["name"],
            km=row["km"] if row["counted"] else row["start_km"],
            replace_at_km=row["replace_at_km"],
            as_of=None if row["counted"] else date.fromisoformat(row["as_of_date"]),
        )
        for row in rows
    }


def shoe_of(conn: sqlite3.Connection, activity_id: int) -> int | None:
    """The id of the shoe a run was done in, or None when it has none."""
    row = conn.execute(
        "SELECT shoe_id FROM activity_shoes WHERE activity_id = ?", (activity_id,)
    ).fetchone()
    return row["shoe_id"] if row else None


# ---------------------------------------------------------------- the run page


@dataclass(frozen=True)
class RunShoe:
    """What the shoe box on a run's page shows."""

    choices: list[tuple[int, str]]  # (id, label) of the shoes that can be picked
    selected: int | None
    use: ShoeUse | None  # the selected shoe's mileage
    counted: bool  # whether this run is added to that mileage (dated after its as-of date)


def run_shoe(conn: sqlite3.Connection, activity: sqlite3.Row) -> RunShoe | None:
    """The shoe box for a run, or None for an activity that isn't a run or when no shoe exists.

    A shoe that has been retired can be picked only while it is the run's own shoe: the form can
    still be saved without changing it.
    """
    if not activity["is_run"]:
        return None
    uses = list_uses(conn)
    if not uses:
        return None
    selected = shoe_of(conn, activity["garmin_activity_id"])
    choices = [
        (use.shoe.id, use.shoe.name if use.shoe.active else f"{use.shoe.name} (retired)")
        for use in uses
        if use.shoe.active or use.shoe.id == selected
    ]
    chosen = next((use for use in uses if use.shoe.id == selected), None)
    counted = bool(chosen and activity["local_date"] > chosen.shoe.as_of_date.isoformat())
    return RunShoe(choices=choices, selected=selected, use=chosen, counted=counted)


# ---------------------------------------------------------------- the shoes themselves


def create_shoe(conn: sqlite3.Connection, form: Mapping[str, str], *, today: date) -> int:
    """Add a shoe from the form. Returns its id."""
    fields = _clean_fields(form, today)
    make_default = _flag(form, "is_default")
    try:
        with conn:
            if make_default:
                conn.execute("UPDATE shoes SET is_default = 0 WHERE is_default = 1")
            cursor = conn.execute(
                "INSERT INTO shoes (name, start_km, as_of_date, replace_at_km, is_default)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    fields.name,
                    fields.start_km,
                    fields.as_of.isoformat(),
                    fields.replace_at_km,
                    int(make_default),
                ),
            )
    except sqlite3.IntegrityError:
        raise ShoeError(f"There is already a shoe called '{fields.name}'.") from None
    assert cursor.lastrowid is not None  # an INSERT always sets it
    return cursor.lastrowid


def update_shoe(
    conn: sqlite3.Connection, shoe_id: int, form: Mapping[str, str], *, today: date
) -> None:
    """Change a shoe. Retiring it also stops it being the default."""
    existing = get_shoe(conn, shoe_id)
    if existing is None:
        raise ShoeError("That shoe no longer exists.")
    fields = _clean_fields(form, today)
    retire = _flag(form, "retired")
    make_default = _flag(form, "is_default") and not retire
    # Retiring keeps the date it was first retired on, so saving the form again doesn't move it.
    retired_on = (existing.retired_on or today).isoformat() if retire else None
    try:
        with conn:
            if make_default:
                conn.execute(
                    "UPDATE shoes SET is_default = 0 WHERE is_default = 1 AND id <> ?", (shoe_id,)
                )
            conn.execute(
                "UPDATE shoes SET name = ?, start_km = ?, as_of_date = ?, replace_at_km = ?,"
                " is_default = ?, retired_on = ? WHERE id = ?",
                (
                    fields.name,
                    fields.start_km,
                    fields.as_of.isoformat(),
                    fields.replace_at_km,
                    int(make_default),
                    retired_on,
                    shoe_id,
                ),
            )
    except sqlite3.IntegrityError:
        raise ShoeError(f"There is already a shoe called '{fields.name}'.") from None


def delete_shoe(conn: sqlite3.Connection, shoe_id: int) -> None:
    """Delete a shoe that no run has. One with runs is retired instead, so they keep it."""
    if get_shoe(conn, shoe_id) is None:
        raise ShoeError("That shoe no longer exists.")
    if run_count(conn, shoe_id):
        raise ShoeError("This shoe has runs, so it can't be deleted. Retire it instead.")
    with conn:
        conn.execute("DELETE FROM shoes WHERE id = ?", (shoe_id,))


# ---------------------------------------------------------------- the shoe of a run


def choose_shoe(text: str) -> int | None:
    """The shoe id from the run page's form: an empty answer is "no shoe"."""
    text = text.strip()
    if not text:
        return None
    if not text.isascii() or not text.isdecimal():
        raise ShoeError("Choose a shoe from the list.")
    return int(text)


def set_run_shoe(conn: sqlite3.Connection, activity_id: int, shoe_id: int | None) -> None:
    """Record the shoe a run was done in, or (with None) that it has none."""
    activity = conn.execute(
        "SELECT is_run FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()
    if activity is None:
        raise ShoeError("No such run.")
    if not activity["is_run"]:
        raise ShoeError("A shoe is only kept for a run.")
    if shoe_id is None:
        with conn:
            conn.execute("DELETE FROM activity_shoes WHERE activity_id = ?", (activity_id,))
        return
    shoe = get_shoe(conn, shoe_id)
    if shoe is None:
        raise ShoeError("That shoe no longer exists.")
    if not shoe.active and shoe_of(conn, activity_id) != shoe_id:
        raise ShoeError("That shoe is retired. Choose another one.")
    with conn:
        conn.execute(
            "INSERT INTO activity_shoes (activity_id, shoe_id) VALUES (?, ?)"
            " ON CONFLICT (activity_id) DO UPDATE SET shoe_id = excluded.shoe_id,"
            " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
            (activity_id, shoe_id),
        )


def give_default_to_new_runs(conn: sqlite3.Connection, activity_ids: Iterable[int]) -> int:
    """Give the default shoe to these runs, which a sync has just brought in. Returns how many.

    Only runs dated after the shoe's as-of date get it, since earlier ones are already in its
    starting mileage. A run that has a shoe keeps it, and nothing happens when there is no default
    shoe. Sync is the only caller: parse, fetch and backfill never assign shoes.
    """
    ids = list(activity_ids)
    default = default_shoe(conn) if ids else None
    if default is None:
        return 0
    assigned = 0
    with conn:
        for activity_id in ids:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO activity_shoes (activity_id, shoe_id)"
                " SELECT garmin_activity_id, ? FROM activities"
                " WHERE garmin_activity_id = ? AND is_run = 1 AND local_date > ?",
                (default.id, activity_id, default.as_of_date.isoformat()),
            )
            assigned += cursor.rowcount
    return assigned


# ---------------------------------------------------------------- checking what was typed


@dataclass(frozen=True)
class _Fields:
    """The checked values of the add and edit forms."""

    name: str
    start_km: float
    as_of: date
    replace_at_km: float


def _clean_fields(form: Mapping[str, str], today: date) -> _Fields:
    replace_at = _clean_km(
        form.get("replace_at_km", ""), "The replace-at distance", blank=DEFAULT_REPLACE_AT_KM
    )
    if replace_at <= 0:
        raise ShoeError("The replace-at distance must be more than 0 km.")
    return _Fields(
        name=_clean_name(form),
        start_km=_clean_km(form.get("start_km", ""), "The mileage", blank=0.0),
        as_of=_clean_as_of(form.get("as_of_date", ""), today),
        replace_at_km=replace_at,
    )


def _flag(form: Mapping[str, str], name: str) -> bool:
    """A checkbox: present in the form when ticked."""
    return form.get(name, "").lower() in ("1", "on", "true", "yes")


def _clean_name(form: Mapping[str, str]) -> str:
    name = " ".join(form.get("name", "").split())  # no stray spaces, tabs or line breaks
    if not name or len(name) > MAX_NAME_LENGTH or not name.isprintable():
        raise ShoeError(f"Give the shoe a name of up to {MAX_NAME_LENGTH} characters.")
    return name


def _clean_km(text: str, what: str, *, blank: float) -> float:
    text = text.strip()
    if not text:
        return float(blank)
    if not _KM.fullmatch(text):
        raise ShoeError(f"{what} must be a number of kilometres, like 412 or 412.5.")
    value = float(text)
    if value > MAX_KM:
        raise ShoeError(f"{what} can't be more than {MAX_KM:,} km.")
    return value


def _clean_as_of(text: str, today: date) -> date:
    text = text.strip()
    try:
        if not _DATE.fullmatch(text):
            raise ValueError
        day = date.fromisoformat(text)
    except ValueError:
        raise ShoeError(
            "Enter the date of the last run the mileage includes, like 2026-12-05."
        ) from None
    if day > today:
        raise ShoeError("That date is in the future.")
    if day < EARLIEST_AS_OF:
        raise ShoeError(f"Choose a date from {EARLIEST_AS_OF.year} on.")
    return day
