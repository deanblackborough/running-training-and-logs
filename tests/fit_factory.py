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


def step(
    index: int,
    *,
    seconds: float | None = None,
    metres: float | None = None,
    hr: tuple[int, int] | None = None,
    speed: tuple[float, float] | None = None,
    cadence: tuple[int, int] | None = None,
    zone: int | None = None,
    zone_of: str = "heart_rate",
    intensity: str | None = "active",
    **fields,
) -> dict:
    """One step of a planned workout, as the watch writes it. Every value is made up.

    The duration is `seconds`, `metres`, or neither for a step that lasts until the lap button. The
    target is a heart rate range `hr` in beats per minute, a pace range `speed` in metres per
    second, a cadence range `cadence` (one foot's strides per minute, as in the real files), or a
    `zone` of kind `zone_of`. With none of them the step has no target. Pass other fields to
    override or add (None removes one).
    """
    values: dict = {"message_index": index, "intensity": intensity, "target_value": 0}
    if seconds is not None:
        values.update(duration_type="time", duration_value=round(seconds * 1000))
    elif metres is not None:
        values.update(duration_type="distance", duration_value=round(metres * 100))
    else:
        values.update(duration_type="open")
    if hr is not None:
        values.update(target_type="heart_rate", custom_target_value_low=hr[0])
        values.update(custom_target_value_high=hr[1])
    elif speed is not None:
        values.update(target_type="speed", custom_target_value_low=round(speed[0] * 1000))
        values.update(custom_target_value_high=round(speed[1] * 1000))
    elif cadence is not None:
        values.update(target_type="cadence", custom_target_value_low=cadence[0])
        values.update(custom_target_value_high=cadence[1])
    elif zone is not None:
        values.update(target_type=zone_of, target_value=zone)
    else:
        values.update(target_type="open")
    values.update(fields)
    return {key: value for key, value in values.items() if value is not None}


def repeat(index: int, back_to: int, times: int) -> dict:
    """A repeat step: go back to step `back_to` and do the steps from there `times` rounds in all."""
    return {
        "message_index": index,
        "duration_type": "repeat_until_steps_cmplt",
        "duration_value": back_to,
        "target_value": times,
    }


def readings(heart_rates: list[int | None], start_second: int = 0, speed=None) -> list[dict]:
    """One record a second, starting `start_second` seconds in, with these heart rates.

    A None leaves the heart rate out of that record, as a strap that lost contact does. `speed`
    adds the same speed (metres per second) to each record.
    """
    return [
        {
            "second": start_second + number,
            **({} if rate is None else {"heart_rate": rate}),
            **({} if speed is None else {"enhanced_speed": speed}),
        }
        for number, rate in enumerate(heart_rates)
    ]


def make_fit(
    laps: list[dict],
    sport: str = "running",
    zone_records: list[dict] | None = None,
    *,
    workout: dict | None = None,
    steps: list[dict] | None = None,
    records: list[dict] | None = None,
) -> bytes:
    """A FIT file with these laps. `workout` and `steps` add a planned workout, and `records` the
    second-by-second readings (each has the `second` it was taken at, counted from the start)."""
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
    if workout is not None:
        encoder.write_mesg({"mesg_num": numbers["WORKOUT"], **workout})
    for values in steps or []:
        encoder.write_mesg({"mesg_num": numbers["WORKOUT_STEP"], **values})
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
    for record in records or []:
        values = {key: value for key, value in record.items() if key != "second"}
        moment = START + timedelta(seconds=record["second"])
        encoder.write_mesg({"mesg_num": numbers["RECORD"], "timestamp": moment, **values})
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
    laps: list[dict],
    sport: str = "running",
    zone_records: list[dict] | None = None,
    **planned,
) -> bytes:
    """What Garmin's download returns: a ZIP holding one FIT file. See `make_fit` for `planned`."""
    return zip_of({"12345_ACTIVITY.fit": make_fit(laps, sport, zone_records, **planned)})
