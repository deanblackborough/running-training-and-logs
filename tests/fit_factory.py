"""Build synthetic FIT files with Garmin's own encoder. Every value is made up.

Never put a real FIT file in the tests: it carries GPS tracks, device serials and a user profile.
"""

import io
import zipfile
from datetime import UTC, datetime, timedelta

from garmin_fit_sdk import Encoder, Profile

START = datetime(2026, 1, 1, 7, 0, 0, tzinfo=UTC)


def lap(distance=1000.0, seconds=371.0, trigger="distance", **fields) -> dict:
    """One lap with plausible made-up values. Pass fields to override or add (None removes one)."""
    values = {
        "total_distance": distance,
        "total_timer_time": seconds,
        "avg_heart_rate": 127,
        "max_heart_rate": 140,
        "avg_cadence": 80,
        "avg_fractional_cadence": 0.5,
        "total_ascent": 12,
        "lap_trigger": trigger,
    }
    values.update(fields)
    return {key: value for key, value in values.items() if value is not None}


def time_in_zone(boundaries=(98, 123, 139, 151, 165, 177), reference="session", **fields) -> dict:
    """One time-in-zone record, as the watch writes it. Every value is made up.

    The real files have one for the whole session and more for each lap and split. Only the
    session's says which heart rate zones were in force on the day. Pass boundaries=None to leave
    the field out, or other fields to override or add (None removes one).
    """
    values = {
        "reference_mesg": reference,
        "reference_index": 0,
        "time_in_hr_zone": [9.0, 224.4, 899.9, 1544.9, 45.9, 0.0, 0.0],
        "hr_zone_high_boundary": None if boundaries is None else list(boundaries),
        "hr_calc_type": "percent_hrr",
        "max_heart_rate": 177,
        "resting_heart_rate": 46,
        "threshold_heart_rate": 156,
    }
    values.update(fields)
    return {key: value for key, value in values.items() if value is not None}


def make_fit(
    laps: list[dict], sport: str = "running", zone_records: list[dict] | None = None
) -> bytes:
    encoder = Encoder()
    numbers = Profile["mesg_num"]
    encoder.write_mesg(
        {
            "mesg_num": numbers["FILE_ID"],
            "type": "activity",
            "manufacturer": "development",
            "product": 0,
            "time_created": START,
            "serial_number": 1,
        }
    )
    for index, values in enumerate(laps):
        encoder.write_mesg(
            {
                "mesg_num": numbers["LAP"],
                "timestamp": START + timedelta(minutes=6 * (index + 1)),
                "start_time": START + timedelta(minutes=6 * index),
                "sport": sport,
                **values,
            }
        )
    for record in zone_records or []:
        encoder.write_mesg({"mesg_num": numbers["TIME_IN_ZONE"], "timestamp": START, **record})
    return bytes(encoder.close())


def zip_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def make_fit_zip(
    laps: list[dict], sport: str = "running", zone_records: list[dict] | None = None
) -> bytes:
    """What Garmin's download returns: a ZIP holding one FIT file."""
    return zip_of({"12345_ACTIVITY.fit": make_fit(laps, sport, zone_records)})
