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
from dataclasses import dataclass, field

import matplotlib
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator, MultipleLocator

from runlog.formatting import format_duration
from runlog.garmin.fit import MAX_READING_GAP_S, Band, Recording
from runlog.zones import ZoneRanges, ranges_from_boundaries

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
# The up-and-down axes show every reading, with a labelled line beyond the highest and the lowest,
# so the extremes can be read against the scale. Each has the smallest gap between its labels, from
# the steps below, that keeps it to MAX_GAPS gaps. The gaps are numbers you would say aloud.
MAX_GAPS = 8
HEART_RATE_STEPS = (1, 2, 5, 10, 20, 25, 50)  # beats per minute
PACE_STEPS_S = (5, 10, 15, 30, 60, 120, 300)  # seconds per kilometre
# An axis is never zoomed in further than this: a steady effort would look wild.
MIN_HEART_RATE_RANGE = 20
MIN_PACE_RANGE_S = 30

# A zone is drawn when the activity spent at least this share of its time with a heart rate reading
# in it, so a minute in zone 4 on a 46 minute run doesn't add a line, and an hour in it does.
MIN_ZONE_SHARE = 0.05
ZONE_COLOUR_NAMES = {1: "grey", 2: "blue", 3: "green", 4: "amber", 5: "raspberry"}

# The same colours as app.css, per theme. `line` is --text (the heart rate line is ink, so the zone
# colours are the only colour in the picture), `band` is --ok, and `zones` are --zone-grey (zone 1)
# and --zone-2 to --zone-5.
THEMES = {
    "light": {
        "text": "#2a2218",
        "muted": "#6f6452",
        "border": "#dcd2bf",
        "line": "#2a2218",
        "band": "#1a6e37",
        "band_alpha": 0.18,
        "zones": ("#a99f8d", "#2a78d6", "#1baf7a", "#eda100", "#d6336c"),
    },
    "dark": {
        "text": "#f3ebe0",
        "muted": "#ada190",
        "border": "#3a3128",
        "line": "#f3ebe0",
        "band": "#5fcf80",
        "band_alpha": 0.22,
        "zones": ("#7d7466", "#3987e5", "#199e70", "#c98500", "#e0457b"),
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
    step: float  # the gap between the y axis's labels. Both ends are labelled.
    y_label: str
    pace_axis: bool
    alt: str
    note: str | None
    zone_lines: list[tuple[int, int]] = field(default_factory=list)  # zone number, bpm of its top
    easy_top: int | None = None  # bpm of the top of zone 2: the bracket marks everything below it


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


# The most points a chart's hover file carries. A run of a few hours has ten thousand readings, and
# a pointer can't tell apart readings a pixel or two apart, so every few seconds is plenty.
MAX_HOVER_POINTS = 700


def hover_data(recording: Recording | None, kind: str) -> dict | None:
    """What a page needs to name the point under the pointer on a chart's picture.

    The picture is drawn by the server and the browser can't read numbers out of it, so this is the
    other half: the plot's place inside the picture (as shares of its width and height, `top` and
    `bottom` counted up from the bottom edge), what the axes run from and to, and the line's points
    as (minutes, value). Pace is in seconds per kilometre, heart rate in beats per minute. The
    heart rate chart also gets the lowest heart rate of each zone, to say which zone a point is in.
    None when the activity doesn't have the readings for the chart.
    """
    if recording is None or kind not in KINDS:
        return None
    series = _series(recording, kind)
    if series is None:
        return None
    with _DRAW_LOCK:
        figure = _figure(series, THEMES["light"])
        # Saved the way the picture is saved, because the layout depends on the renderer's text
        # sizes: measured any other way the plot is a point or two out. The colours don't matter.
        figure.savefig(io.BytesIO(), format="svg", metadata={"Date": None})
        box = figure.axes[0].get_position()
    points = [(x, y) for x, y in zip(series.x, series.y, strict=True) if not math.isnan(y)]
    stride = max(1, math.ceil(len(points) / MAX_HOVER_POINTS))
    ranges = ranges_from_boundaries(recording.zone_boundaries or []) if kind == HEART_RATE else None
    return {
        "kind": kind,
        "plot": {"left": box.x0, "right": box.x1, "top": box.y1, "bottom": box.y0},
        "axis": {"bottom": series.bottom, "top": series.top},
        "minutes": max(series.x[-1], 1 / 60),
        "points": [[round(x, 3), round(y, 1)] for x, y in points[::stride]],
        "zones": [zone.low_bpm for zone in ranges.zones] if ranges is not None else [],
    }


def _series(recording: Recording, kind: str) -> _Series | None:
    return _heart_rate_series(recording) if kind == HEART_RATE else _pace_series(recording)


def _heart_rate_series(recording: Recording) -> _Series | None:
    rates = [rate for rate in recording.heart_rate if rate is not None]
    if len(rates) < 2:
        return None
    bands = _merged(
        [band for band in recording.bands if band.kind == "heart_rate"], recording.seconds[-1]
    )
    zone_lines = _zone_lines(recording)
    ranges = ranges_from_boundaries(recording.zone_boundaries or [])
    easy_top = ranges.of(2).high_bpm if ranges is not None else None
    shown = rates + [value for _, _, low, high in bands for value in (low, high)]
    shown += [bpm for _, bpm in zone_lines]  # the top line of the highest zone is on the chart
    bottom, top, step = _axis(
        min(shown), max(shown), HEART_RATE_STEPS, minimum_range=MIN_HEART_RATE_RANGE
    )
    x, y = _line(recording.seconds, recording.heart_rate)
    low, high = round(min(rates)), round(max(rates))
    return _Series(
        x=x,
        y=y,
        bands=bands,
        bottom=bottom,
        top=top,
        step=step,
        y_label="Heart rate (bpm)",
        pace_axis=False,
        alt=(
            f"Heart rate against time over {format_duration(recording.seconds[-1])}, "
            f"from {low} to {high} beats per minute."
        ),
        note=_heart_rate_note(bool(bands), zone_lines, easy_top is not None),
        zone_lines=zone_lines,
        easy_top=easy_top,
    )


def _heart_rate_note(
    has_bands: bool, zone_lines: list[tuple[int, int]], has_easy: bool = False
) -> str | None:
    notes = []
    if has_bands:
        notes.append("The green bands are the heart rate each step of the workout asked for.")
    if zone_lines:
        shown = ", ".join(f"Z{zone} {ZONE_COLOUR_NAMES[zone]}" for zone, _ in zone_lines)
        notes.append(
            "The faint dashed lines mark the top of each heart rate zone this activity spent "
            f"time in, as your watch had the zones set that day ({shown})."
        )
    if has_easy:
        notes.append("The bracket on the right is easy: everything below the top of zone 2.")
    return " ".join(notes) or None


def _pace_series(recording: Recording) -> _Series | None:
    moving = [
        speed if speed is not None and speed >= MIN_SPEED else None for speed in recording.speed
    ]
    if sum(speed is not None for speed in moving) < 2:
        return None
    smooth = smoothed(recording.seconds, moving, SMOOTHING_S)
    paces = [None if speed is None else 1000 / speed for speed in smooth]
    known = [pace for pace in paces if pace is not None]
    fastest, slowest = min(known), max(known)
    # A speed band is a range of speeds: the faster end is the smaller number of seconds per km.
    bands = _merged(
        [band for band in recording.bands if band.kind == "speed"], recording.seconds[-1]
    )
    bands = [(start, end, 1000 / high, 1000 / low) for start, end, low, high in bands]
    shown = [fastest, slowest] + [value for _, _, fast, slow in bands for value in (fast, slow)]
    fast_end, slow_end, step = _axis(
        min(shown), max(shown), PACE_STEPS_S, minimum_range=MIN_PACE_RANGE_S
    )
    x, y = _line(recording.seconds, paces)
    return _Series(
        x=x,
        y=y,
        bands=bands,
        bottom=slow_end,  # faster is up, the way pace is usually drawn
        top=fast_end,
        step=step,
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


def _zone_lines(recording: Recording) -> list[tuple[int, int]]:
    """The top of each heart rate zone worth drawing, as (zone, beats per minute), lowest first.

    A zone is worth drawing when at least MIN_ZONE_SHARE of the time with a heart rate reading was
    spent in it, and so is every zone between the lowest and the highest of those. The zones are the
    ones in the activity's own file, as they were on the day: none when it has no usable record.
    A zone ends one beat before the next starts, as on the run page ("98 to 122 bpm").
    """
    ranges = ranges_from_boundaries(recording.zone_boundaries or [])
    if ranges is None:
        return []
    shares = _zone_shares(recording, ranges)
    worth = [zone for zone, share in enumerate(shares, start=1) if share >= MIN_ZONE_SHARE]
    if not worth:
        return []
    return [(zone, ranges.of(zone).high_bpm) for zone in range(min(worth), max(worth) + 1)]


def _zone_shares(recording: Recording, ranges: ZoneRanges) -> list[float]:
    """The share of the time with a heart rate reading spent in each of zones 1 to 5.

    Each reading counts until the next one, but for at most MAX_READING_GAP_S, so a dropout isn't
    counted as a long reading (as in the laps' time in range). Below zone 1 is in no zone, but it
    is time with a reading, so it counts towards the total. Above zone 5 counts as zone 5.
    """
    lows = [zone.low_bpm for zone in ranges.zones]
    seconds = [0.0] * 5
    total = 0.0
    times = recording.seconds
    for position, (moment, rate) in enumerate(zip(times, recording.heart_rate, strict=True)):
        if rate is None or position + 1 == len(times):
            continue
        weight = min(max(times[position + 1] - moment, 0.0), MAX_READING_GAP_S)
        total += weight
        zone = sum(rate >= low for low in lows)  # 0 below zone 1, else the highest zone started
        if zone:
            seconds[zone - 1] += weight
    return [value / total for value in seconds] if total else [0.0] * 5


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


def _axis(
    low: float, high: float, steps: tuple[int, ...], *, minimum_range: float
) -> tuple[float, float, int]:
    """The two ends of an axis, and the gap between its labels, for data from `low` to `high`.

    Both ends are labelled lines that lie strictly outside the data, so the highest and the lowest
    reading each have a line beyond them to be read against, and the line never touches the edge.
    The gap is the smallest of `steps` that keeps the axis to MAX_GAPS gaps. Round steps matter
    more than snug ends: the generic tick finders would label a pace at 6:40 and 8:20.
    """
    if high - low < minimum_range:
        middle = (low + high) / 2
        low, high = middle - minimum_range / 2, middle + minimum_range / 2
    for step in steps:
        bottom = (math.ceil(low / step) - 1) * step
        top = (math.floor(high / step) + 1) * step
        if (top - bottom) / step <= MAX_GAPS:
            break
    return bottom, top, step  # with no step small enough, the largest one is used


def _pace_label(seconds_per_km: float) -> str:
    total = round(seconds_per_km)
    return f"{total // 60}:{total % 60:02d}"


def _pace_words(fastest: float, slowest: float) -> str:
    """'between 5:21 and 10:02', or 'about 5:33' when the pace hardly changed."""
    low, high = _pace_label(fastest), _pace_label(slowest)
    return f"about {low}" if low == high else f"between {low} and {high}"


# ---------------------------------------------------------------- the drawing


def _svg(series: _Series, colours: dict) -> bytes:
    buffer = io.BytesIO()
    _figure(series, colours).savefig(buffer, format="svg", metadata={"Date": None})
    return buffer.getvalue()


def _figure(series: _Series, colours: dict) -> Figure:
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
    for zone, bpm in series.zone_lines:
        axes.axhline(
            bpm,
            color=colours["zones"][zone - 1],
            linewidth=1,
            linestyle=(0, (4, 3)),
            alpha=0.6,
            zorder=1.5,  # over the bands, under the heart rate line
        )
    axes.plot(
        series.x, series.y, color=colours["line"], linewidth=1.6, solid_joinstyle="round", zorder=2
    )

    axes.set_xlim(0, max(series.x[-1], 1 / 60))
    axes.set_ylim(series.bottom, series.top)
    axes.xaxis.set_major_locator(MaxNLocator(nbins=8, steps=[1, 2, 5, 10], integer=True))
    axes.yaxis.set_major_locator(MultipleLocator(series.step))
    if series.pace_axis:
        axes.yaxis.set_major_formatter(FuncFormatter(lambda value, _: _pace_label(value)))

    axes.set_xlabel("Time (minutes)", color=colours["muted"], fontsize=9)
    axes.set_ylabel(series.y_label, color=colours["muted"], fontsize=9)
    axes.tick_params(colors=colours["muted"], labelsize=9, length=3)
    axes.grid(axis="y", color=colours["border"], linewidth=0.6)
    axes.set_axisbelow(True)
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(colours["border"])
    if series.zone_lines:
        _label_zones(axes, series.zone_lines, colours)
    if series.easy_top is not None:
        _bracket_easy(axes, series, colours)
    return figure


def _label_zones(axes, zone_lines: list[tuple[int, int]], colours: dict) -> None:
    """Name each zone line (Z1, Z2...) in its own colour, in the margin right of the chart."""
    margin = axes.secondary_yaxis("right")
    margin.set_yticks([bpm for _, bpm in zone_lines])
    margin.set_yticklabels([f"Z{zone}" for zone, _ in zone_lines])
    margin.tick_params(length=0, labelsize=8)
    margin.spines["right"].set_visible(False)
    for label, (zone, _) in zip(margin.get_yticklabels(), zone_lines, strict=True):
        label.set_color(colours["zones"][zone - 1])


# Where the Easy bracket stands, as a share of the chart's width beyond its right edge: clear of
# the zone names (Z1, Z2...) that stand just outside the edge.
EASY_BRACKET_X = 1.075
EASY_BRACKET_WIDTH = 0.012


def _bracket_easy(axes, series: _Series, colours: dict) -> None:
    """Bracket the heart rates below the top of zone 2 and call them Easy, in the margin.

    The bracket runs from the bottom of the chart to the top of zone 2, or to the top of the chart
    when the whole run stayed below it. There is none when the run never got that low.
    """
    top = min(series.easy_top, series.top)
    if top <= series.bottom:
        return
    left, right = EASY_BRACKET_X, EASY_BRACKET_X + EASY_BRACKET_WIDTH
    axes.plot(
        [left, right, right, left],
        [top, top, series.bottom, series.bottom],
        transform=axes.get_yaxis_transform(),  # across in the chart's width, up in heart rate
        color=colours["zones"][1],  # zone 2's blue: easy is zone 2 and below
        linewidth=2,
        solid_joinstyle="round",
        clip_on=False,
    )
    name = axes.secondary_yaxis(right)  # an axis of its own, so the layout leaves room for the word
    name.set_yticks([(top + series.bottom) / 2])
    name.set_yticklabels(["Easy"])
    name.tick_params(length=0, pad=3, labelsize=9, labelrotation=90, labelcolor=colours["text"])
    for label in name.get_yticklabels():
        label.set_fontweight("bold")
        label.set_verticalalignment("center")
    name.spines["right"].set_visible(False)
