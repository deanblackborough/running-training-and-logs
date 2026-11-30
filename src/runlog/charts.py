"""A run's heart rate and pace against time, drawn on the server as SVG pictures.

Why a picture. The pages' security policy allows no inline scripts or styles and nothing from a CDN
(web/security.py), and the usual interactive Python charting libraries (Plotly, Bokeh) need both.
A picture needs neither: matplotlib draws an SVG and the page shows it in an <img>, which
`img-src 'self'` already allows. The cost is that a chart can't be hovered or zoomed. If that is
wanted later, the next step is a small vendored JavaScript chart (like htmx) fed by the numbers
from `_series`, which this module keeps apart from the drawing for that reason.

A picture can't use the stylesheet's colours, so each theme has its own copy of them (kept in step
with app.css by hand) and the page asks for the one that matches the reader's theme.
"""

import io
import math
import threading
from dataclasses import dataclass

import matplotlib
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator, MultipleLocator

from runlog.formatting import format_duration
from runlog.garmin.fit import Band, Recording

# One salt makes the SVG's generated ids the same every time, so the same run draws the same bytes.
matplotlib.rcParams["svg.hashsalt"] = "runlog"

HEART_RATE = "heart-rate"
PACE = "pace"
KINDS = (HEART_RATE, PACE)
THEME_NAMES = ("light", "dark")

# The size the pictures are drawn at. The page scales them to fit, so these set the shape and how
# large the text looks beside it.
WIDTH, HEIGHT = 560, 280
_INCHES = (WIDTH / 100, HEIGHT / 100)

# Pace is the speed averaged over this many seconds: GPS speed jumps about from one second to the
# next, and the raw line is unreadable.
SMOOTHING_S = 15
# A longer gap between two readings is a pause or a dropout: the line is broken there, not joined.
BREAK_S = 30
# Slower than this (20:50 /km) means standing still, which has no pace worth drawing.
MIN_SPEED = 0.8
# The pace axis shows the middle of the readings, so one stray GPS jump doesn't squash the rest.
SPREAD = (0.02, 0.98)
MIN_PACE_RANGE_S = 30  # never zoom in further than this: a steady run would look wild
PACE_STEPS_S = (5, 10, 15, 30, 60, 120, 300)  # the gaps between the pace axis's labels

# The same colours as app.css, per theme. `line` is --accent and `band` is --ok.
THEMES = {
    "light": {
        "text": "#1c1917",
        "muted": "#6b665f",
        "border": "#d6d3cd",
        "line": "#1d6fb8",
        "band": "#1f7a3d",
        "band_alpha": 0.18,
    },
    "dark": {
        "text": "#ecebe8",
        "muted": "#a09b93",
        "border": "#3b3835",
        "line": "#5aa7ef",
        "band": "#5fcf80",
        "band_alpha": 0.22,
    },
}

# matplotlib keeps font and layout state that isn't safe to share between threads, and the two
# pictures on a page are asked for at the same moment.
_DRAW_LOCK = threading.Lock()


@dataclass(frozen=True)
class Chart:
    """A chart the page can show: where to ask for it, and the words that go with it."""

    kind: str  # one of KINDS: the name in the picture's address
    title: str
    alt: str  # what the picture says, for someone who can't see it
    note: str | None  # a line under it, explaining what the bands and axes mean
    width: int = WIDTH
    height: int = HEIGHT


@dataclass(frozen=True)
class _Series:
    """Everything one chart draws, in the units it shows (minutes, beats or seconds per km)."""

    x: list[float]  # minutes; a nan breaks the line
    y: list[float]
    bands: list[tuple[float, float, float, float]]  # x from, x to, y from, y to
    bottom: float  # the y axis's two ends. For pace the bottom is the larger number: faster is up.
    top: float
    y_label: str
    pace_axis: bool
    alt: str
    note: str | None


# ---------------------------------------------------------------- what to draw


def charts_for(recording: Recording | None, *, is_run: bool) -> list[Chart]:
    """The charts this activity has enough readings for, in the order the page shows them."""
    if recording is None:
        return []
    charts = []
    for kind, title in ((HEART_RATE, "Heart rate"), (PACE, "Pace")):
        if kind == PACE and not is_run:
            continue  # a pace means nothing on a bike
        series = _series(recording, kind)
        if series is not None:
            charts.append(Chart(kind=kind, title=title, alt=series.alt, note=series.note))
    return charts


def draw(recording: Recording | None, kind: str, theme: str) -> bytes | None:
    """The chart as SVG, or None when the activity doesn't have the readings for it."""
    if recording is None or kind not in KINDS:
        return None
    series = _series(recording, kind)
    if series is None:
        return None
    colours = THEMES[theme if theme in THEMES else "light"]
    with _DRAW_LOCK:
        return _svg(series, colours)


def _series(recording: Recording, kind: str) -> _Series | None:
    return _heart_rate_series(recording) if kind == HEART_RATE else _pace_series(recording)


def _heart_rate_series(recording: Recording) -> _Series | None:
    rates = [rate for rate in recording.heart_rate if rate is not None]
    if len(rates) < 2:
        return None
    bands = _merged(
        [band for band in recording.bands if band.kind == "heart_rate"], recording.seconds[-1]
    )
    shown = rates + [value for _, _, low, high in bands for value in (low, high)]
    bottom, top = _padded(min(shown), max(shown), minimum_range=20)
    x, y = _line(recording.seconds, recording.heart_rate)
    low, high = round(min(rates)), round(max(rates))
    return _Series(
        x=x,
        y=y,
        bands=bands,
        bottom=bottom,
        top=top,
        y_label="Heart rate (bpm)",
        pace_axis=False,
        alt=(
            f"Heart rate against time over {format_duration(recording.seconds[-1])}, "
            f"from {low} to {high} beats per minute."
        ),
        note=(
            "The green bands are the heart rate each step of the workout asked for."
            if bands
            else None
        ),
    )


def _pace_series(recording: Recording) -> _Series | None:
    moving = [
        speed if speed is not None and speed >= MIN_SPEED else None for speed in recording.speed
    ]
    if sum(speed is not None for speed in moving) < 2:
        return None
    smooth = smoothed(recording.seconds, moving, SMOOTHING_S)
    paces = [None if speed is None else 1000 / speed for speed in smooth]
    known = [pace for pace in paces if pace is not None]
    fastest, slowest = _spread(known)
    # A speed band is a range of speeds: the faster end is the smaller number of seconds per km.
    bands = _merged(
        [band for band in recording.bands if band.kind == "speed"], recording.seconds[-1]
    )
    bands = [(start, end, 1000 / high, 1000 / low) for start, end, low, high in bands]
    shown = [fastest, slowest] + [value for _, _, fast, slow in bands for value in (fast, slow)]
    fast_end, slow_end = _padded(min(shown), max(shown), minimum_range=MIN_PACE_RANGE_S)
    x, y = _line(recording.seconds, paces)
    return _Series(
        x=x,
        y=y,
        bands=bands,
        bottom=slow_end,  # faster is up, the way pace is usually drawn
        top=fast_end,
        y_label="Pace (min/km)",
        pace_axis=True,
        alt=(
            f"Pace against time over {format_duration(recording.seconds[-1])}, "
            f"{_pace_words(fastest, slowest)} per kilometre."
        ),
        note=(
            f"Faster is higher. Pace is smoothed over {SMOOTHING_S} seconds, and times you were "
            "standing still are left out."
            + (" The green bands are the pace each step of the workout asked for." if bands else "")
        ),
    )


# ---------------------------------------------------------------- the numbers behind a chart


def smoothed(seconds: list[float], values: list[float | None], window: float) -> list[float | None]:
    """Each reading averaged with the ones within half the window either side of it.

    A reading that is None stays None, and None readings are left out of everyone's average, so a
    stop doesn't pull the readings next to it down.
    """
    half = window / 2
    result: list[float | None] = []
    first = last = 0  # the readings from `first` up to (not including) `last` are in the window
    total, count = 0.0, 0
    for position, moment in enumerate(seconds):
        while last < len(seconds) and seconds[last] <= moment + half:
            if values[last] is not None:
                total += values[last]  # type: ignore[operator]
                count += 1
            last += 1
        while seconds[first] < moment - half:
            if values[first] is not None:
                total -= values[first]  # type: ignore[operator]
                count -= 1
            first += 1
        result.append(total / count if values[position] is not None and count else None)
    return result


def _line(seconds: list[float], values: list[float | None]) -> tuple[list[float], list[float]]:
    """Minutes and values for a line, with a nan wherever it should be broken.

    A missing reading breaks the line, and so does a gap of more than BREAK_S seconds before one.
    """
    x: list[float] = []
    y: list[float] = []
    previous: float | None = None
    for moment, value in zip(seconds, values, strict=True):
        if value is None:
            if y and not math.isnan(y[-1]):
                x.append(moment / 60)
                y.append(math.nan)
            previous = None
            continue
        if previous is not None and moment - previous > BREAK_S and not math.isnan(y[-1]):
            x.append(moment / 60)
            y.append(math.nan)
        x.append(moment / 60)
        y.append(value)
        previous = moment
    return x, y


def _merged(bands: list[Band], end_s: float) -> list[tuple[float, float, float, float]]:
    """The bands as (from minute, to minute, low, high), cut to the recording, runs of one joined.

    A long step done as kilometre laps has a band for each lap with the same range. Drawn one by
    one they would show faint seams between them.
    """
    merged: list[list[float]] = []
    for band in sorted(bands, key=lambda band: band.start_s):
        start, end = band.start_s, min(band.end_s, end_s)
        if end <= start:
            continue
        if (
            merged
            and (merged[-1][2], merged[-1][3]) == (band.low, band.high)
            and start - merged[-1][1] <= 1
        ):
            merged[-1][1] = end
        else:
            merged.append([start, end, band.low, band.high])
    return [(start / 60, end / 60, low, high) for start, end, low, high in merged]


def _spread(values: list[float]) -> tuple[float, float]:
    """The smallest and largest of the middle of the values, leaving out the extreme few."""
    ordered = sorted(values)
    last = len(ordered) - 1
    return ordered[int(SPREAD[0] * last)], ordered[int(SPREAD[1] * last)]


def _padded(low: float, high: float, *, minimum_range: float) -> tuple[float, float]:
    """The ends of an axis: the range with some room round it, and never narrower than asked."""
    span = max(high - low, minimum_range)
    middle = (low + high) / 2
    return middle - span / 2 - span * 0.06, middle + span / 2 + span * 0.06


def _pace_step(span_s: float) -> int:
    """Seconds between the pace axis's labels: the smallest round step with six labels or fewer.

    Round means a time you would say aloud: 15 and 30 seconds, then whole minutes. The generic
    tick finders would put labels at 6:40 and 8:20.
    """
    for step in PACE_STEPS_S:
        if span_s / step <= 6:
            return step
    return PACE_STEPS_S[-1]


def _pace_label(seconds_per_km: float) -> str:
    total = round(seconds_per_km)
    return f"{total // 60}:{total % 60:02d}"


def _pace_words(fastest: float, slowest: float) -> str:
    """'mostly between 5:21 and 10:02', or 'about 5:33' when the pace hardly changed."""
    low, high = _pace_label(fastest), _pace_label(slowest)
    return f"about {low}" if low == high else f"mostly between {low} and {high}"


# ---------------------------------------------------------------- the drawing


def _svg(series: _Series, colours: dict) -> bytes:
    figure = Figure(figsize=_INCHES, layout="constrained")
    figure.patch.set_alpha(0)  # the page's card shows through, in either theme
    axes = figure.add_subplot()
    axes.set_facecolor("none")

    for start, end, low, high in series.bands:
        axes.add_patch(
            Rectangle(
                (start, low),
                end - start,
                high - low,
                facecolor=colours["band"],
                alpha=colours["band_alpha"],
                edgecolor="none",
                linewidth=0,
            )
        )
    axes.plot(series.x, series.y, color=colours["line"], linewidth=1.6, solid_joinstyle="round")

    axes.set_xlim(0, max(series.x[-1], 1 / 60))
    axes.set_ylim(series.bottom, series.top)
    axes.xaxis.set_major_locator(MaxNLocator(nbins=8, steps=[1, 2, 5, 10], integer=True))
    if series.pace_axis:
        axes.yaxis.set_major_locator(MultipleLocator(_pace_step(series.bottom - series.top)))
        axes.yaxis.set_major_formatter(FuncFormatter(lambda value, _: _pace_label(value)))
    else:
        axes.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 5, 10], integer=True))

    axes.set_xlabel("Time (minutes)", color=colours["muted"], fontsize=9)
    axes.set_ylabel(series.y_label, color=colours["muted"], fontsize=9)
    axes.tick_params(colors=colours["muted"], labelsize=9, length=3)
    axes.grid(axis="y", color=colours["border"], linewidth=0.6)
    axes.set_axisbelow(True)
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(colours["border"])

    buffer = io.BytesIO()
    figure.savefig(buffer, format="svg", metadata={"Date": None})
    return buffer.getvalue()
