"""Heart rate zone boundaries: the range of each zone on the day of a run (plan decision D22).

A run keeps six numbers: the lowest heart rate of zones 1 to 5, then the top of zone 5. A zone
ends one beat before the next one starts, so the zones 98, 123, 139, 151, 165 and 177 are
98 to 122, 123 to 138, 139 to 150, 151 to 164 and 165 to 177. Anything lower is "below zone 1".

The app and the export both turn the stored numbers into ranges here, so they can't disagree.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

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
