"""Small helpers that turn numbers into the text and rounded values the pack uses.

They live here, apart from the pack itself, so the parts of the pack that work out extra figures
(`periods.py`) and the pack that holds them (`pack.py`) can share them without importing each
other.
"""

from datetime import date

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # not locale dependent

# What the "pace" of a lap or a run means: below this distance it is not worked out.
MIN_DISTANCE_FOR_PACE_M = 100


def count(number: int, singular: str) -> str:
    """'1 week', '4 weeks'."""
    return f"{number} {singular}" + ("" if number == 1 else "s")


def weekday(iso_date: str) -> str:
    return WEEKDAYS[date.fromisoformat(iso_date).weekday()]


def km(distance_m: float | None, decimals: int = 2) -> float | None:
    return None if not distance_m or distance_m <= 0 else round(distance_m / 1000, decimals)


def clock(seconds: float | None) -> str:
    """2700 -> '45:00', 7394 -> '2:03:14'. An empty string when there is no time at all."""
    if seconds is None:
        return ""
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def hours_and_minutes(seconds: float) -> str:
    """24915 -> '6h55': for an average that seconds would only make look exact."""
    minutes = round(seconds / 60)
    return f"{minutes // 60}h{minutes % 60:02d}"


def pace(distance_m: float | None, seconds: float | None) -> str | None:
    """Minutes per kilometre, like '5:59'. None when the distance is too short to mean anything."""
    if not distance_m or not seconds or distance_m < MIN_DISTANCE_FOR_PACE_M or seconds <= 0:
        return None
    per_km = round(seconds / (distance_m / 1000))
    return f"{per_km // 60}:{per_km % 60:02d}"


def whole(value: float | None) -> int | None:
    return None if value is None else round(value)


def one_decimal(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def plain_number(value: float) -> float | int:
    """3.0 -> 3, so a rating reads as 3 and not 3.0."""
    return int(value) if float(value).is_integer() else round(value, 3)
