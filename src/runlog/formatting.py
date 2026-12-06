"""Turning numbers into the text shown on the pages. No dependencies, easy to test."""

from datetime import UTC, date, datetime, timedelta, tzinfo

# Below this a "pace" means nothing (for example a 9 m final lap).
MIN_DISTANCE_FOR_PACE_M = 100


def format_km(distance_m: float | None) -> str:
    """8123.4 -> '8.12 km'. Activities with no distance (indoor cycling) show a dash."""
    if not distance_m or distance_m <= 0:
        return "–"
    return f"{distance_m / 1000:.2f} km"


def format_duration(seconds: float | None) -> str:
    """2700.5 -> '45:01', and 7394 -> '2:03:14'."""
    if seconds is None:
        return "–"
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_pace(distance_m: float | None, seconds: float | None) -> str:
    """Minutes per kilometre, like '6:15 /km'. A dash when the distance is too short."""
    if not distance_m or not seconds or distance_m < MIN_DISTANCE_FOR_PACE_M or seconds <= 0:
        return "–"
    per_km = round(seconds / (distance_m / 1000))
    return f"{per_km // 60}:{per_km % 60:02d} /km"


def format_date(iso_date: str) -> str:
    """'2026-11-21' -> 'Sat 21 Nov 2026'."""
    day = date.fromisoformat(iso_date)
    return f"{day:%a} {day.day} {day:%b} {day.year}"


def format_short_date(iso_date: str) -> str:
    """'2026-11-28' -> 'Sat 28 Nov'."""
    day = date.fromisoformat(iso_date)
    return f"{day:%a} {day.day} {day:%b}"


def format_week_range(monday: date, *, year: bool = False) -> str:
    """The week that starts on `monday`: '11 – 17 Jan', or '28 Dec – 3 Jan' across a month.

    With `year`, the year follows ('11 – 17 Jan 2027'), and both years show when the week crosses
    New Year.
    """
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        text = f"{monday.day} – {sunday.day} {sunday:%b}"
    else:
        text = f"{monday.day} {monday:%b} – {sunday.day} {sunday:%b}"
    if not year:
        return text
    if monday.year != sunday.year:
        return f"{monday.day} {monday:%b} {monday.year} – {sunday.day} {sunday:%b} {sunday.year}"
    return f"{text} {sunday.year}"


def format_plain_km(kilometres: float) -> str:
    """8.0 -> '8', 8.5 -> '8.5', 8.25 -> '8.25': a planned distance, with no trailing zeros."""
    return f"{kilometres:.2f}".rstrip("0").rstrip(".")


def format_long_date(iso_date: str, today: date | None = None) -> str:
    """'2026-12-01' -> 'Tuesday 1 December'. The year follows unless it is `today`'s year."""
    day = date.fromisoformat(iso_date)
    text = f"{day:%A} {day.day} {day:%B}"
    return text if today is not None and day.year == today.year else f"{text} {day.year}"


def format_when(utc_stamp: str, tz: tzinfo | None = None) -> str:
    """'2026-11-22T14:05:00Z' -> 'Sun 22 Nov, 14:05', in this computer's time (or `tz`)."""
    moment = datetime.strptime(utc_stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).astimezone(tz)
    return f"{moment:%a} {moment.day} {moment:%b}, {moment:%H:%M}"


def format_type(type_key: str) -> str:
    """'trail_running' -> 'Trail running'."""
    return type_key.replace("_", " ").capitalize()


# How Garmin's labels read. Others it may add are spelled out from their key.
TRAINING_LABELS = {
    "AEROBIC_BASE": "Aerobic base",
    "ANAEROBIC_CAPACITY": "Anaerobic capacity",
    "LACTATE_THRESHOLD": "Lactate threshold",
    "RECOVERY": "Recovery",
    "TEMPO": "Tempo",
    "VO2MAX": "VO2 max",
}


def format_training_label(key: str) -> str:
    """'AEROBIC_BASE' -> 'Aerobic base', 'VO2MAX' -> 'VO2 max'. An unknown key is spelled out."""
    return TRAINING_LABELS.get(key) or key.replace("_", " ").capitalize()


def format_number(value: float | None, decimals: int = 0) -> str:
    """A dash for a missing value, otherwise the number with a fixed number of decimals."""
    return "–" if value is None else f"{value:.{decimals}f}"
