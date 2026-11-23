"""Reading laps out of Garmin's FIT files (the Personal API's activity JSON doesn't have them).

Uses Garmin's own `garmin-fit-sdk`. FIT files hold the whole recording, second by second, plus
device serials and a user profile, so real ones are personal data: they live under data/raw/ and
are never committed or pasted anywhere. This module only returns the lap summaries.
"""

import io
import zipfile
from dataclasses import dataclass

from garmin_fit_sdk import Decoder, Stream


class FitError(Exception):
    """The activity file is missing its FIT file or can't be read."""


@dataclass(frozen=True)
class Lap:
    lap_index: int  # 0 for the first lap
    distance_m: float | None
    duration_s: float | None  # moving (timer) time, which is what Garmin Connect shows for a lap
    avg_hr: int | None
    max_hr: int | None
    avg_cadence: float | None  # steps per minute, both feet
    elev_gain_m: float | None
    # True for the leftover final lap of a run that was split into laps by distance: it was cut
    # short by stopping the activity, so it is shorter than the others (for example the last 9 m).
    is_partial: bool


def fit_from_zip(zip_bytes: bytes) -> bytes:
    """The FIT file inside the ZIP that Garmin's download returns."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            names = [name for name in archive.namelist() if name.lower().endswith(".fit")]
            if not names:
                raise FitError("the downloaded ZIP has no .fit file in it")
            return archive.read(names[0])
    except zipfile.BadZipFile as error:
        raise FitError("the downloaded file is not a valid ZIP") from error


@dataclass(frozen=True)
class FitSummary:
    """What we keep from a FIT file: the laps, and the heart rate zone boundaries of the run."""

    laps: list[Lap]
    # The lowest heart rate of zones 1 to 5, then the top of zone 5: six numbers, rising. None
    # when the file has no usable time-in-zone record for the whole run.
    zone_boundaries: tuple[int, ...] | None
    # Seconds below zone 1, in zones 1 to 5, and above zone 5: seven numbers. None when the file
    # has no usable time-in-zone record for the whole run.
    time_in_zones: tuple[float, ...] | None = None


def read_fit(fit_bytes: bytes) -> FitSummary:
    """Decode a FIT file once and read the laps and the zone boundaries from it."""
    messages = _decode(fit_bytes)
    return FitSummary(
        laps=_laps(messages),
        zone_boundaries=_zone_boundaries(messages),
        time_in_zones=_time_in_zones(messages),
    )


def parse_laps(fit_bytes: bytes) -> list[Lap]:
    """The laps of a FIT file, in order. An activity recorded without laps gives an empty list."""
    return _laps(_decode(fit_bytes))


def _decode(fit_bytes: bytes) -> dict:
    """The decoded messages of a FIT file. A file with any decode error is refused."""
    try:
        if not Decoder(Stream.from_byte_array(bytearray(fit_bytes))).is_fit():
            raise FitError("the file is not a FIT file")
        messages, errors = Decoder(Stream.from_byte_array(bytearray(fit_bytes))).read()
    except FitError:
        raise
    except Exception as error:  # the SDK can raise many kinds of error on bad input
        raise FitError(f"the FIT file could not be decoded ({type(error).__name__})") from error
    if errors:
        # A damaged file could hide laps without any other sign, so we refuse it rather than guess.
        raise FitError(f"the FIT file has {len(errors)} decode error(s): {errors[0]}")
    return messages


def _zone_boundaries(messages: dict) -> tuple[int, ...] | None:
    """The heart rate zone boundaries in force for the whole run, from its time-in-zone record.

    The file has one time-in-zone record for the session (the whole run) and more for each lap and
    split. Only the session's says which zones were in force on the day. Each record lists six
    numbers: the lowest heart rate of zones 1 to 5, then the top of zone 5.
    """
    for record in messages.get("time_in_zone_mesgs") or []:
        if record.get("reference_mesg") != "session":
            continue
        boundaries = record.get("hr_zone_high_boundary")
        if not isinstance(boundaries, list) or len(boundaries) != 6:
            return None
        numbers = []
        for value in boundaries:
            if isinstance(value, bool) or not isinstance(value, int | float):
                return None
            numbers.append(round(value))
        rising = all(later > earlier for earlier, later in zip(numbers, numbers[1:], strict=False))
        return tuple(numbers) if rising else None
    return None


def _time_in_zones(messages: dict) -> tuple[float, ...] | None:
    """Seconds below zone 1, in zones 1 to 5 and above zone 5, from the session's record.

    Seven numbers, in that order (checked against Garmin's own per-zone times for every run in the
    real history: its zone 5 is the file's zone 5 plus the time above it). Anything else is
    treated as not recorded: a list of another length could mean something else, and guessing
    which entry is which would be worse than having none.
    """
    for record in messages.get("time_in_zone_mesgs") or []:
        if record.get("reference_mesg") != "session":
            continue
        seconds = record.get("time_in_hr_zone")
        if not isinstance(seconds, list) or len(seconds) != 7:
            return None
        numbers = []
        for value in seconds:
            if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
                return None
            numbers.append(float(value))
        return tuple(numbers)
    return None


def _laps(messages: dict) -> list[Lap]:
    raw_laps = messages.get("lap_mesgs") or []
    triggers = [str(raw.get("lap_trigger")) for raw in raw_laps]
    distances = [_number(raw.get("total_distance")) for raw in raw_laps]
    laps = []
    for index, raw in enumerate(raw_laps):
        laps.append(
            Lap(
                lap_index=index,
                distance_m=distances[index],
                duration_s=_number(raw.get("total_timer_time", raw.get("total_elapsed_time"))),
                avg_hr=_whole(raw.get("avg_heart_rate")),
                max_hr=_whole(raw.get("max_heart_rate")),
                avg_cadence=_steps_per_minute(raw),
                elev_gain_m=_number(raw.get("total_ascent")),
                is_partial=_is_leftover_lap(index, triggers, distances),
            )
        )
    return laps


def _is_leftover_lap(index: int, triggers: list[str], distances: list[float | None]) -> bool:
    """Is this the short last lap of a run that was lapped by distance?

    Yes when it is the final lap, ended by stopping the activity, every earlier lap was
    triggered by distance, and it is shorter than all of them. Intervals lapped by hand are
    never "partial": a short last interval is a real interval.
    """
    if index == 0 or index != len(triggers) - 1 or triggers[index] != "session_end":
        return False
    earlier = distances[:index]
    if any(trigger != "distance" for trigger in triggers[:index]) or None in earlier:
        return False
    last = distances[index]
    return last is not None and last < min(earlier) * 0.99


def _steps_per_minute(lap: dict) -> float | None:
    """Garmin stores running cadence as one foot's strides per minute plus a fraction."""
    strides = lap.get("avg_running_cadence", lap.get("avg_cadence"))
    if not isinstance(strides, int | float):
        return None
    fraction = lap.get("avg_fractional_cadence")
    return 2 * (strides + (fraction if isinstance(fraction, int | float) else 0))


def _number(value) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _whole(value) -> int | None:
    number = _number(value)
    return None if number is None else round(number)
