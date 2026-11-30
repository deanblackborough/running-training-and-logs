"""Reading laps, heart rate zones and the planned workout out of Garmin's FIT files.

The Personal API's activity JSON has none of these, so they come from the FIT file. Uses Garmin's
own `garmin-fit-sdk`. FIT files hold the whole recording, second by second, plus device serials
and a user profile, so real ones are personal data: they live under data/raw/ and are never
committed or pasted anywhere. This module only returns summaries.
"""

import io
import zipfile
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from garmin_fit_sdk import Decoder, Stream

from runlog.profile import MAX_BPM, MIN_BPM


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
    # The planned workout step this lap was done against (`WorkoutStep.step_index`), or None when
    # the activity had no planned workout, or the lap was outside it.
    planned_step: int | None = None
    # Seconds of the lap with a reading inside, below and above that step's heart rate or pace
    # range. None unless the step has such a range and the lap has readings.
    in_range_s: float | None = None
    below_range_s: float | None = None
    above_range_s: float | None = None


# Sports whose planned workouts are kept. A strength or breathing workout lists exercises and
# repetitions, which have no heart rate or pace to compare with what was done.
WORKOUT_SPORTS = ("running", "cycling")

# What a step is for, as the file names it. Anything else is kept as "not said".
INTENSITIES = ("warmup", "active", "interval", "recovery", "rest", "cooldown")

# A planned step can last at most a day or a thousand kilometres: anything bigger is a bad number.
_MAX_STEP_SECONDS = 24 * 3600
_MAX_STEP_METRES = 1_000_000
# Pace targets: a speed above this (180 km/h) is a mis-read number, not a target.
_MAX_TARGET_MPS = 50.0
# A heart rate or speed reading counts for the time to the next reading, but at most this long: a
# longer gap is a pause or a dropout, not a reading that went on.
MAX_READING_GAP_S = 10.0


@dataclass(frozen=True)
class WorkoutStep:
    """One step of a planned workout, as the workout was set up on the watch (or in Garmin Connect).

    A repeat step (`duration_type` "repeat") is only a marker: it says "go back to step
    `repeat_from` and do the steps in between `repeat_times` times in all". The laps of the
    activity name the steps they were done against, so a repeated step is named once per round.
    """

    step_index: int  # the file's own number for the step, which the laps refer to; starts at 0
    name: str | None  # the step's own name, when it has one
    intensity: str | None  # one of INTENSITIES, or None
    duration_type: str  # "time", "distance", "open" (until the lap button), "repeat" or "other"
    duration_s: float | None  # for "time"
    duration_m: float | None  # for "distance"
    repeat_from: int | None  # for "repeat": the step_index the repeat goes back to
    repeat_times: int | None  # for "repeat": how many rounds in all
    target_type: str  # "open", "heart_rate", "speed", "cadence" or "other"
    # A target is a zone (target_zone) or a custom range (low and high), never both. The units
    # are beats per minute, metres per second, and steps per minute (both feet) for running or
    # revolutions per minute for cycling.
    target_zone: int | None
    target_low: float | None
    target_high: float | None


@dataclass(frozen=True)
class Workout:
    """The planned workout an activity was done against."""

    name: str | None
    sport: str  # one of WORKOUT_SPORTS
    steps: list[WorkoutStep]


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
    # The planned workout, when the activity was done against a real one (see `_workout`).
    workout: Workout | None = None


def read_fit(fit_bytes: bytes) -> FitSummary:
    """Decode a FIT file once and read the laps, zones and planned workout from it."""
    messages = _decode(fit_bytes)
    workout = _workout(messages)
    return FitSummary(
        laps=_laps(messages, workout),
        zone_boundaries=_zone_boundaries(messages),
        time_in_zones=_time_in_zones(messages),
        workout=workout,
    )


@dataclass(frozen=True)
class Band:
    """A range a planned step asked for, over the stretch of the recording it was done in."""

    start_s: float  # seconds from the first reading
    end_s: float
    kind: str  # "heart_rate" (beats per minute) or "speed" (metres per second)
    low: float
    high: float


@dataclass(frozen=True)
class Recording:
    """The second-by-second readings of an activity, for drawing against time.

    The three lists are as long as each other. A reading the watch didn't take (a strap that lost
    contact, a speed with no signal) is None, never zero. No positions are kept.
    """

    seconds: list[float]  # when each reading was taken, in seconds from the first one
    heart_rate: list[float | None]  # beats per minute
    speed: list[float | None]  # metres per second
    bands: list[Band]  # the ranges of the planned workout, empty without one
    # The heart rate zones on the day, as the file's own session record has them: the lowest heart
    # rate of zones 1 to 5, then the top of zone 5 (see `zones.ranges_from_boundaries`). Any kind of
    # activity has them, not only a run. None when the file has no usable record: never today's.
    zone_boundaries: tuple[int, ...] | None = None


def read_recording(fit_bytes: bytes) -> Recording:
    """The readings of a FIT file against time, with the planned workout's ranges laid over them."""
    messages = _decode(fit_bytes)
    readings = _Readings(messages)
    if not readings.times:
        return Recording(seconds=[], heart_rate=[], speed=[], bands=[])
    first = readings.times[0]
    workout = _workout(messages)
    steps = {step.step_index: step for step in workout.steps} if workout else {}
    bands = []
    for lap in messages.get("lap_mesgs") or []:
        step = steps.get(lap.get("wkt_step_index"))
        start = lap.get("start_time")
        elapsed = _number(lap.get("total_elapsed_time", lap.get("total_timer_time")))
        if step is None or not _has_range(step) or not isinstance(start, datetime):
            continue
        if not elapsed or elapsed <= 0:
            continue
        begin = (start - first).total_seconds()
        assert step.target_low is not None and step.target_high is not None  # _has_range
        bands.append(
            Band(
                start_s=max(begin, 0.0),
                end_s=begin + elapsed,
                kind=step.target_type,
                low=step.target_low,
                high=step.target_high,
            )
        )
    return Recording(
        seconds=[(moment - first).total_seconds() for moment in readings.times],
        heart_rate=readings.heart_rate,
        speed=readings.speed,
        bands=bands,
        zone_boundaries=_plausible_zones(_zone_boundaries(messages)),
    )


def _plausible_zones(boundaries: tuple[int, ...] | None) -> tuple[int, ...] | None:
    """The zone boundaries if every one is a believable heart rate, as when a run's are saved."""
    if boundaries is None or not all(MIN_BPM <= number <= MAX_BPM for number in boundaries):
        return None
    return boundaries


def parse_laps(fit_bytes: bytes) -> list[Lap]:
    """The laps of a FIT file, in order. An activity recorded without laps gives an empty list."""
    messages = _decode(fit_bytes)
    return _laps(messages, _workout(messages))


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


def _laps(messages: dict, workout: Workout | None = None) -> list[Lap]:
    """The laps in order. With a planned workout, each lap names the step it was done against."""
    raw_laps = messages.get("lap_mesgs") or []
    triggers = [str(raw.get("lap_trigger")) for raw in raw_laps]
    distances = [_number(raw.get("total_distance")) for raw in raw_laps]
    steps = {step.step_index: step for step in workout.steps} if workout else {}
    readings: _Readings | None = None  # decoded when the first lap needs it
    laps = []
    for index, raw in enumerate(raw_laps):
        step = steps.get(raw.get("wkt_step_index"))
        if step is not None and step.duration_type == "repeat":
            step = None  # a repeat marker is never done: a lap pointing at one is not trusted
        counts = None
        if step is not None and _has_range(step):
            readings = readings or _Readings(messages)
            counts = readings.seconds_in_range(raw, step)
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
                planned_step=None if step is None else step.step_index,
                in_range_s=None if counts is None else counts[0],
                below_range_s=None if counts is None else counts[1],
                above_range_s=None if counts is None else counts[2],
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
    """Garmin stores running cadence as one foot's strides per minute plus a fraction.

    A ride's cadence is in revolutions per minute, which doubling would spoil, so it is not kept.
    """
    if lap.get("sport") == "cycling":
        return None
    strides = lap.get("avg_running_cadence", lap.get("avg_cadence"))
    if not isinstance(strides, int | float):
        return None
    fraction = lap.get("avg_fractional_cadence")
    return 2 * (strides + (fraction if isinstance(fraction, int | float) else 0))


# ---------------------------------------------------------------- the planned workout


def _workout(messages: dict) -> Workout | None:
    """The planned workout the activity was done against, or None.

    A file has at most one. It is kept when its sport is one of WORKOUT_SPORTS and at least one
    step is a real plan: a time, a distance, a repeat or a target. Many files carry a placeholder
    with one step that has neither a duration nor a target (the watch's plain "just run"): that is
    no plan, so it is not kept. A file whose step numbers repeat is not trusted either.
    """
    headers = messages.get("workout_mesgs") or []
    raw_steps = messages.get("workout_step_mesgs") or []
    if not headers or not raw_steps or headers[0].get("sport") not in WORKOUT_SPORTS:
        return None
    sport = headers[0]["sport"]
    steps = [_step(raw, position, sport) for position, raw in enumerate(raw_steps)]
    if len({step.step_index for step in steps}) != len(steps):
        return None
    if all(step.duration_type == "open" and step.target_type == "open" for step in steps):
        return None
    return Workout(name=_text(headers[0].get("wkt_name"), 80), sport=sport, steps=steps)


def _step(raw: dict, position: int, sport: str) -> WorkoutStep:
    index = raw.get("message_index")
    # The low twelve bits are the number: the top bits are flags such as "selected".
    step_index = (
        index & 0x0FFF if isinstance(index, int) and not isinstance(index, bool) else position
    )
    duration = _step_duration(raw)
    target: dict[str, Any]
    if duration["duration_type"] == "repeat":
        target = {
            "target_type": "open",
            "target_zone": None,
            "target_low": None,
            "target_high": None,
        }
    else:
        target = _step_target(raw, sport)
    intensity = raw.get("intensity")
    return WorkoutStep(
        step_index=step_index,
        name=_text(raw.get("wkt_step_name"), 60),
        intensity=intensity if intensity in INTENSITIES else None,
        **duration,
        **target,
    )


def _step_duration(raw: dict) -> dict[str, Any]:
    """How long a step lasts: what the file says, kept only when it is a believable number."""
    nothing = {"duration_s": None, "duration_m": None, "repeat_from": None, "repeat_times": None}
    kind = raw.get("duration_type")
    if kind == "open":
        return {"duration_type": "open", **nothing}
    if kind == "time":
        seconds = _positive(raw.get("duration_time"), _MAX_STEP_SECONDS)
        if seconds is not None:
            return {"duration_type": "time", **nothing, "duration_s": seconds}
    if kind == "distance":
        metres = _positive(raw.get("duration_distance"), _MAX_STEP_METRES)
        if metres is not None:
            return {"duration_type": "distance", **nothing, "duration_m": metres}
    if kind == "repeat_until_steps_cmplt":
        start, rounds = _whole_int(raw.get("duration_step")), _whole_int(raw.get("repeat_steps"))
        if start is not None and rounds is not None and rounds >= 1:
            return {
                "duration_type": "repeat",
                **nothing,
                "repeat_from": start,
                "repeat_times": rounds,
            }
    return {"duration_type": "other", **nothing}


_TARGET_KINDS = {"heart_rate": "heart_rate", "speed": "speed", "cadence": "cadence"}


def _step_target(raw: dict, sport: str) -> dict[str, Any]:
    """What a step asks for: a heart rate, a pace or a cadence, as a zone or as a custom range."""
    raw_kind = raw.get("target_type")
    kind = "open" if raw_kind == "open" else _TARGET_KINDS.get(str(raw_kind), "other")
    target: dict[str, Any] = {
        "target_type": kind,
        "target_zone": None,
        "target_low": None,
        "target_high": None,
    }
    if kind in ("open", "other"):
        return target
    # target_value is 0 for a custom range, or the number of the zone the step asks for.
    zone = _whole_int(raw.get("target_value"))
    if zone is not None and zone > 0:
        target["target_zone"] = zone
        return target
    names: tuple[str, str]
    limit: tuple[float, float]
    if kind == "heart_rate":
        # In Garmin's own files these are plain beats per minute (checked against what was done in
        # the real laps), not the "plus 100" the FIT documentation describes.
        names, limit, factor = (
            ("custom_target_value_low", "custom_target_value_high"),
            (MIN_BPM, MAX_BPM),
            1,
        )
    elif kind == "speed":
        names, limit, factor = (
            ("custom_target_speed_low", "custom_target_speed_high"),
            (0, _MAX_TARGET_MPS),
            1,
        )
    else:
        # A running cadence target is one foot's strides per minute, like the file's laps: doubled
        # here to steps per minute, the way the rest of the app counts running cadence.
        names = ("custom_target_cadence_low", "custom_target_cadence_high")
        limit, factor = (0, 300), 2 if sport == "running" else 1
    low, high = _number(raw.get(names[0])), _number(raw.get(names[1]))
    if low is not None and high is not None:
        low, high = low * factor, high * factor
        if 0 < low <= high and limit[0] <= low and high <= limit[1]:
            target["target_low"], target["target_high"] = low, high
    return target


def _has_range(step: WorkoutStep) -> bool:
    """Does the step ask for a heart rate or a pace between two numbers?"""
    return (
        step.target_type in ("heart_rate", "speed")
        and step.target_low is not None
        and step.target_high is not None
    )


class _Readings:
    """A file's second-by-second records, to say how long a lap was inside its step's range."""

    def __init__(self, messages: dict) -> None:
        records = [
            record
            for record in messages.get("record_mesgs") or []
            if isinstance(record.get("timestamp"), datetime)
        ]
        records.sort(key=lambda record: record["timestamp"])
        self.times = [record["timestamp"] for record in records]
        self.heart_rate = [_reading(record.get("heart_rate")) for record in records]
        self.speed = [
            _reading(record.get("enhanced_speed", record.get("speed"))) for record in records
        ]

    def seconds_in_range(self, lap: dict, step: WorkoutStep) -> tuple[float, float, float] | None:
        """Seconds of the lap inside, below and above the step's range, or None without readings.

        Each reading counts until the next one, but for no longer than MAX_READING_GAP_S. The lap's
        start and length come from the lap itself: its own end time is not reliable in these files.
        """
        start = lap.get("start_time")
        elapsed = _number(lap.get("total_elapsed_time", lap.get("total_timer_time")))
        if not isinstance(start, datetime) or not elapsed or elapsed <= 0:
            return None
        end = start + timedelta(seconds=elapsed)
        values = self.heart_rate if step.target_type == "heart_rate" else self.speed
        low, high = step.target_low, step.target_high
        assert low is not None and high is not None  # _has_range was checked
        inside = below = above = 0.0
        for position in range(bisect_left(self.times, start), len(self.times)):
            moment = self.times[position]
            if moment >= end:
                break
            value = values[position]
            if value is None:
                continue
            following = self.times[position + 1] if position + 1 < len(self.times) else end
            seconds = min((min(following, end) - moment).total_seconds(), MAX_READING_GAP_S)
            if value < low:
                below += seconds
            elif value > high:
                above += seconds
            else:
                inside += seconds
        return (inside, below, above) if inside + below + above > 0 else None


def _reading(value) -> float | None:
    """A heart rate or speed reading. Zero means the strap or sensor gave nothing."""
    number = _number(value)
    return number if number is not None and number > 0 else None


def _text(value, limit: int) -> str | None:
    """Text from the file, made safe to show: printable characters only, on one line, shortened."""
    if not isinstance(value, str):
        return None
    text = " ".join("".join(char if char.isprintable() else " " for char in value).split())
    return text[:limit].rstrip() or None


def _positive(value, maximum: float) -> float | None:
    number = _number(value)
    return number if number is not None and 0 < number <= maximum else None


def _whole_int(value) -> int | None:
    """The value if it is an integer (a bool is not one), otherwise None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _whole(value) -> int | None:
    number = _number(value)
    return None if number is None else round(number)
