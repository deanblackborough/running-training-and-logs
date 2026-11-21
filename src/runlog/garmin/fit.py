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


def parse_laps(fit_bytes: bytes) -> list[Lap]:
    """The laps of a FIT file, in order. An activity recorded without laps gives an empty list."""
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
