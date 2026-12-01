"""What the pack says about a period besides its plain totals (plan M8).

For a week, a month, or the whole pack, this works out five more things from rows already read
from the database: how the time split between easy running and harder running, the longest run,
the quality sessions, the average and highest of each rating the runner gives, and how the body
looked on the days (resting heart rate, HRV, sleep).

A week and a month are worked out by the same code, so the same figure means the same thing
wherever the pack shows it. Nothing here is rounded for display more than it must be, and a
missing value is skipped, never counted as zero.
"""

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date

from runlog import enrichment
from runlog.enrichment import EnrichmentType
from runlog.export import units
from runlog.rollups import PeriodTotals
from runlog.zones import run_zone_times_of

# A "quality session" is a run with real time at the top of the heart rate zones: at least this
# many seconds in zones 4 and 5 together, and at least this share of the time that had a heart
# rate reading. It is a rule of thumb read from the heart rate data, not something the watch
# says: Garmin's own labels would call nearly every run "improving". On the real history it picks
# out roughly one run in five of the recent running. Change the numbers here to change the rule.
QUALITY_MIN_S = 600
QUALITY_MIN_SHARE = 1 / 3


@dataclass
class LongestRun:
    date: str
    weekday: str
    distance_km: float
    duration: str


@dataclass
class RatingStat:
    """The average and the highest of one rating, over the runs that have a value for it."""

    key: str
    runs: int  # how many runs had a value: it can be fewer than the runs in the period
    average: float
    maximum: float | int
    from_watch: int = 0  # how many of those values are the watch's own answers, not the runner's


@dataclass
class EasyMix:
    """How the time with a heart rate reading split: easy, zone 3, and zones 4 and 5 (D31).

    Easy is everything below the top of zone 2: below zone 1, zone 1 and zone 2. It describes
    how the time was spent, it is not a target. Only the runs that have zone times are in it.
    """

    easy_s: int
    easy: str
    easy_pct: float
    zone3_pct: float
    zone4_up_pct: float


@dataclass
class WellnessStats:
    """Daily averages from the watch's wellness data, over the days that have any."""

    days: int  # days with at least one of the figures
    days_in_period: int
    resting_hr: int | None
    hrv_ms: int | None
    sleep_s: int | None
    sleep: str | None
    sleep_score: int | None


@dataclass
class Highlights:
    easy_mix: EasyMix | None
    longest_run: LongestRun | None
    quality_sessions: list[str]  # the dates of the runs that count, oldest first
    ratings: list[RatingStat]
    wellness: WellnessStats | None


# ---------------------------------------------------------------- one run


def is_quality_session(row: sqlite3.Row) -> bool:
    """Does this run (an activities row with its zone times) count as a quality session?"""
    times = run_zone_times_of(row)
    if times is None or times.measured_s <= 0:
        return False
    hard = times.zone_s[3] + times.zone_s[4]
    return hard >= QUALITY_MIN_S and hard / times.measured_s >= QUALITY_MIN_SHARE


# ---------------------------------------------------------------- reading from the database


@dataclass
class RatingValues:
    """Each run's numeric ratings, and which of them are the watch's own answers."""

    values: dict[int, dict[str, float]]  # by activity id, then type key
    from_watch: dict[int, set[str]]  # by activity id: the keys whose value came from the watch


def rating_values(conn: sqlite3.Connection, start: date, end: date) -> RatingValues:
    """Each run's numeric ratings by type key, for the runs from `start` to `end`.

    Scales and numbers only: text and yes/no values have no average. The watch's own answers for
    feel and effort are used where the runner saved none, because most runs only have those, and
    they are remembered as the watch's so a figure can say how many of its values they are.
    """
    values: dict[int, dict[str, float]] = {}
    from_watch: dict[int, set[str]] = {}
    saved = conn.execute(
        "SELECT e.activity_id AS id, t.key AS key, e.value_num AS value"
        " FROM enrichments e"
        " JOIN enrichment_types t ON t.id = e.type_id"
        " JOIN activities a ON a.garmin_activity_id = e.activity_id"
        " WHERE a.is_run = 1 AND a.local_date BETWEEN ? AND ?"
        " AND t.value_kind IN ('scale', 'number') AND e.value_num IS NOT NULL",
        (start.isoformat(), end.isoformat()),
    )
    for row in saved:
        values.setdefault(row["id"], {})[row["key"]] = row["value"]
    watch_rows = conn.execute(
        "SELECT garmin_activity_id AS id, watch_feel, watch_rpe FROM activities"
        " WHERE is_run = 1 AND local_date BETWEEN ? AND ?"
        " AND (watch_feel IS NOT NULL OR watch_rpe IS NOT NULL)",
        (start.isoformat(), end.isoformat()),
    )
    for row in watch_rows:
        for key, value in enrichment.watch_suggestions(row).items():
            ratings = values.setdefault(row["id"], {})
            if key not in ratings:  # never over a saved value
                ratings[key] = value
                from_watch.setdefault(row["id"], set()).add(key)
    return RatingValues(values=values, from_watch=from_watch)


def rating_order(types: Iterable[EnrichmentType]) -> list[str]:
    """The keys that get an average and a maximum, in the runner's order."""
    return [t.key for t in types if t.value_kind in ("scale", "number")]


@dataclass
class NotedRuns:
    """The runs with something the runner wrote (D25: not feel or effort), split two ways.

    Ratings are the numbers among the notes (back, achilles) and text is the words (title, notes).
    A run with both is in both sets, and in `any` once.
    """

    any: set[int]
    ratings: set[int]
    text: set[int]


def noted_runs(conn: sqlite3.Connection, start: date, end: date) -> NotedRuns:
    """The runs from `start` to `end` with notes, and which of them have ratings and which text."""
    watch = ", ".join("?" for _ in enrichment.WATCH_KEYS)
    rows = conn.execute(
        "SELECT e.activity_id AS id, t.value_kind AS kind FROM enrichments e"
        " JOIN enrichment_types t ON t.id = e.type_id"
        " JOIN activities a ON a.garmin_activity_id = e.activity_id"
        f" WHERE a.is_run = 1 AND a.local_date BETWEEN ? AND ? AND t.key NOT IN ({watch})",
        (start.isoformat(), end.isoformat(), *enrichment.WATCH_KEYS),
    )
    noted = NotedRuns(any=set(), ratings=set(), text=set())
    for row in rows:
        noted.any.add(row["id"])
        (noted.text if row["kind"] == "text" else noted.ratings).add(row["id"])
    return noted


def load_wellness(conn: sqlite3.Connection, start: date, end: date) -> dict[str, sqlite3.Row]:
    """The wellness days from `start` to `end`, by date. Only the four figures the pack uses."""
    rows = conn.execute(
        "SELECT date, resting_hr, hrv_last_night, sleep_duration_s, sleep_score"
        " FROM wellness_daily WHERE date BETWEEN ? AND ? ORDER BY date",
        (start.isoformat(), end.isoformat()),
    )
    return {row["date"]: row for row in rows}


# ---------------------------------------------------------------- working it out


@dataclass
class PeriodContext:
    """Everything the figures need that isn't in the period's own rows."""

    ratings: dict[int, dict[str, float]]  # by activity id
    order: list[str]  # the rating keys that get statistics, in order
    wellness: dict[str, sqlite3.Row]  # by date
    from_watch: dict[int, set[str]] = field(default_factory=dict)  # ratings that are the watch's

    def highlights(self, period: PeriodTotals, run_rows: Sequence[sqlite3.Row]) -> Highlights:
        """The figures for one period. `run_rows` are its runs (activities rows), oldest first."""
        first, last = period.counted_from, period.counted_to
        return Highlights(
            easy_mix=easy_mix(period),
            longest_run=longest_run(run_rows),
            quality_sessions=[row["local_date"] for row in run_rows if is_quality_session(row)],
            ratings=rating_stats([row["garmin_activity_id"] for row in run_rows], self),
            wellness=wellness_stats(self.wellness, first, last),
        )


def easy_mix(period: PeriodTotals) -> EasyMix | None:
    """None when none of the period's runs has zone times."""
    if not period.has_zones or period.zone_measured_s <= 0:
        return None

    def share(seconds: float) -> float:
        return round(period.zone_percent(seconds) or 0.0, 1)

    return EasyMix(
        easy_s=round(period.easy_s),
        easy=units.clock(period.easy_s),
        easy_pct=share(period.easy_s),
        zone3_pct=share(period.zone_s[2]),
        zone4_up_pct=share(period.zone_s[3] + period.zone_s[4]),
    )


def longest_run(run_rows: Sequence[sqlite3.Row]) -> LongestRun | None:
    """The run with the greatest distance. With a tie, the earlier one."""
    with_distance = [row for row in run_rows if (row["distance_m"] or 0) > 0]
    if not with_distance:
        return None
    best = max(with_distance, key=lambda row: row["distance_m"])
    return LongestRun(
        date=best["local_date"],
        weekday=units.weekday(best["local_date"]),
        distance_km=round(best["distance_m"] / 1000, 2),
        duration=units.clock(best["duration_s"]),
    )


def rating_stats(activity_ids: Sequence[int], context: PeriodContext) -> list[RatingStat]:
    """Average and highest of each rating, in the runner's order, skipping ones with no values."""
    stats = []
    for key in context.order:
        found = [
            context.ratings[activity_id][key]
            for activity_id in activity_ids
            if key in context.ratings.get(activity_id, {})
        ]
        if found:
            stats.append(
                RatingStat(
                    key=key,
                    runs=len(found),
                    average=round(sum(found) / len(found), 1),
                    maximum=units.plain_number(max(found)),
                    from_watch=sum(
                        1
                        for activity_id in activity_ids
                        if key in context.from_watch.get(activity_id, set())
                    ),
                )
            )
    return stats


_WELLNESS_COLUMNS = ("resting_hr", "hrv_last_night", "sleep_duration_s", "sleep_score")


def _wellness_rows(wellness: dict[str, sqlite3.Row], first: date, last: date) -> list[sqlite3.Row]:
    """The days from `first` to `last` that have at least one of the figures."""
    return [
        row
        for day, row in wellness.items()
        if first.isoformat() <= day <= last.isoformat()
        and any(row[column] is not None for column in _WELLNESS_COLUMNS)
    ]


def wellness_days(wellness: dict[str, sqlite3.Row], first: date, last: date) -> int:
    """How many days from `first` to `last` have any wellness figure."""
    return len(_wellness_rows(wellness, first, last))


def wellness_stats(
    wellness: dict[str, sqlite3.Row], first: date, last: date
) -> WellnessStats | None:
    """Averages over the days from `first` to `last` that have wellness data, or None."""
    inside = _wellness_rows(wellness, first, last)
    if not inside:
        return None

    def average(column: str) -> int | None:
        found = [row[column] for row in inside if row[column] is not None]
        return round(sum(found) / len(found)) if found else None

    sleep_s = average("sleep_duration_s")
    return WellnessStats(
        days=len(inside),
        days_in_period=(last - first).days + 1,
        resting_hr=average("resting_hr"),
        hrv_ms=average("hrv_last_night"),
        sleep_s=sleep_s,
        sleep=None if sleep_s is None else units.hours_and_minutes(sleep_s),
        sleep_score=average("sleep_score"),
    )
