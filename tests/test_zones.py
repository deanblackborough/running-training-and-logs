import pytest

from runlog.zones import BOUNDARY_COLUMNS, ranges_from_boundaries, ranges_of


def test_a_zone_ends_one_beat_before_the_next_starts():
    ranges = ranges_from_boundaries([98, 123, 139, 151, 165, 177])
    assert [(z.zone, z.low_bpm, z.high_bpm) for z in ranges.zones] == [
        (1, 98, 122),
        (2, 123, 138),
        (3, 139, 150),
        (4, 151, 164),
        (5, 165, 177),  # the top of zone 5 is the stored maximum itself
    ]
    assert ranges.below_zone1_under_bpm == 98
    assert ranges.of(3).low_bpm == 139


@pytest.mark.parametrize(
    "boundaries",
    [
        [None] * 6,
        [98, 123, 139, 151, 165, None],  # one missing: all or nothing
        [98, 123, 139, 151, 165],  # too few
        [98, 123, 139, 151, 165, 177, 190],  # too many
        [98, 123, 123, 151, 165, 177],  # equal neighbours
        [177, 165, 151, 139, 123, 98],  # backwards
    ],
)
def test_boundaries_that_are_missing_or_make_no_sense_give_no_ranges(boundaries):
    assert ranges_from_boundaries(boundaries) is None


def test_ranges_are_read_from_an_activity_row(conn):
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run,"
        f" {', '.join(BOUNDARY_COLUMNS)}) VALUES (1, '2026-11-01T07:00:00Z', '2026-11-01',"
        " 'running', 1, 98, 123, 139, 151, 165, 177)"
    )
    conn.execute(
        "INSERT INTO activities (garmin_activity_id, start_time_utc, local_date, type, is_run)"
        " VALUES (2, '2026-11-02T07:00:00Z', '2026-11-02', 'running', 1)"
    )

    def row(activity_id):
        return conn.execute(
            "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
        ).fetchone()

    assert ranges_of(row(1)).of(2).high_bpm == 138
    assert ranges_of(row(2)) is None  # never filled in from anywhere else
