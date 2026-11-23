"""Heart rate zone boundaries: the range of each zone on the day of a run (plan decision D22).

A run keeps six numbers: the lowest heart rate of zones 1 to 5, then the top of zone 5. A zone
ends one beat before the next one starts, so the zones 98, 123, 139, 151, 165 and 177 are
98 to 122, 123 to 138, 139 to 150, 151 to 164 and 165 to 177. Anything lower is "below zone 1".

The app and the export both turn the stored numbers into ranges here, so they can't disagree.
"""

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

# The columns that hold a run's boundaries, in order: zone 1 low ... zone 5 low, zone 5 high.
BOUNDARY_COLUMNS = (
    "zone1_low_bpm",
    "zone2_low_bpm",
    "zone3_low_bpm",
    "zone4_low_bpm",
    "zone5_low_bpm",
    "zone5_high_bpm",
)


@dataclass(frozen=True)
class ZoneRange:
    zone: int  # 1 to 5
    low_bpm: int
    high_bpm: int


@dataclass(frozen=True)
class ZoneRanges:
    """A run's five zone ranges, and where "below zone 1" stops."""

    zones: tuple[ZoneRange, ...]

    @property
    def below_zone1_under_bpm(self) -> int:
        return self.zones[0].low_bpm

    def of(self, zone: int) -> ZoneRange:
        return self.zones[zone - 1]


def ranges_from_boundaries(boundaries: Sequence[int | None]) -> ZoneRanges | None:
    """Zone ranges from the six stored numbers, or None unless all six are there and make sense.

    "Make sense" means each number is higher than the one before. A set that doesn't is treated
    as not recorded: showing a wrong range would be worse than showing none.
    """
    if len(boundaries) != len(BOUNDARY_COLUMNS) or any(b is None for b in boundaries):
        return None
    numbers = [int(b) for b in boundaries]
    if any(later <= earlier for earlier, later in zip(numbers, numbers[1:], strict=False)):
        return None
    zones = tuple(
        ZoneRange(zone=zone, low_bpm=numbers[zone - 1], high_bpm=numbers[zone] - (zone < 5))
        for zone in range(1, 6)
    )
    return ZoneRanges(zones)


def ranges_of(activity: sqlite3.Row) -> ZoneRanges | None:
    """The zone ranges saved for one activity row, or None when it has none."""
    return ranges_from_boundaries([activity[column] for column in BOUNDARY_COLUMNS])


# ---------------------------------------------------------------- time in the zones


@dataclass(frozen=True)
class RunZoneTimes:
    """How one run's time split between the zones, with "easy" defined once (plan D31).

    Easy is everything below the top of zone 2: the time below zone 1, in zone 1 and in zone 2.
    A share is a share of the time that had a heart rate reading (`measured_s`), so Easy, zone 3
    and zones 4 and 5 add up to exactly 100%. Time with no reading at all (a strap that lost
    contact) is in no zone and in no share: it is never counted as easy.
    """

    below_s: float  # under the lowest heart rate of zone 1
    zone_s: tuple[float, ...]  # zones 1 to 5
    no_reading_s: float  # no heart rate reading. 0 when the exact time below zone 1 is unknown
    exact: bool  # False: below_s is the leftover of the run, which can also hold a dropout

    @property
    def measured_s(self) -> float:
        return self.below_s + sum(self.zone_s)

    @property
    def easy_s(self) -> float:
        return self.below_s + self.zone_s[0] + self.zone_s[1]


def run_zone_times(
    duration_s: float | None,
    zone_seconds: Sequence[float | None],
    below_zone1_s: float | None,
) -> RunZoneTimes | None:
    """A run's time in the zones, or None when the watch gave no zone times.

    With the exact time below zone 1 (from the FIT file) the rest of the run is the time with no
    reading. Without it, the whole rest of the run counts as below zone 1, as it always did: that
    is the best that can be said, and the run says so (`exact` is False).
    """
    if len(zone_seconds) != 5 or any(value is None for value in zone_seconds):
        return None
    in_zones = tuple(float(value) for value in zone_seconds if value is not None)
    rest = max((duration_s or 0) - sum(in_zones), 0.0)
    if below_zone1_s is None:
        return RunZoneTimes(rest, in_zones, 0.0, exact=False)
    return RunZoneTimes(below_zone1_s, in_zones, max(rest - below_zone1_s, 0.0), exact=True)


def run_zone_times_of(activity: sqlite3.Row) -> RunZoneTimes | None:
    """The zone times of one activity row (needs duration_s, zone1_s to zone5_s, below_zone1_s)."""
    return run_zone_times(
        activity["duration_s"],
        [activity[f"zone{number}_s"] for number in range(1, 6)],
        activity["below_zone1_s"],
    )


# ---------------------------------------------------------------- when the zones move

# Garmin moves the zones a little as the maximum heart rate it uses changes: across the real runs
# the boundaries drift by up to 3 beats. A retest moves them by more. When any boundary has moved
# this far from where the current series began, the shares before and after are not comparable,
# so the dashboard marks a series break.
SERIES_BREAK_BPM = 4


@dataclass(frozen=True)
class SeriesBreak:
    """The first run of a new series of zones."""

    day: date  # the date of that run
    zone2_before: ZoneRange  # zone 2 in the series that ended
    zone2_after: ZoneRange  # and in the one that began


def boundary_shift(first: ZoneRanges, second: ZoneRanges) -> int:
    """The biggest move, in beats per minute, of any of the six boundaries between two sets."""

    def edges(ranges: ZoneRanges) -> list[int]:
        return [*(zone.low_bpm for zone in ranges.zones), ranges.zones[-1].high_bpm]

    return max(abs(a - b) for a, b in zip(edges(first), edges(second), strict=True))


def find_series_breaks(runs: Iterable[tuple[date, ZoneRanges]]) -> list[SeriesBreak]:
    """Where the zones moved by SERIES_BREAK_BPM or more, from runs given oldest first.

    Each run is compared with the first run of the current series, not just with the run before
    it, so a slow drift of a beat or two at a time is caught once it adds up. Runs without
    boundaries are not passed in: they say nothing about the zones.
    """
    breaks: list[SeriesBreak] = []
    reference: ZoneRanges | None = None
    for day, ranges in runs:
        if reference is None:
            reference = ranges
        elif boundary_shift(reference, ranges) >= SERIES_BREAK_BPM:
            breaks.append(SeriesBreak(day, reference.of(2), ranges.of(2)))
            reference = ranges
    return breaks
