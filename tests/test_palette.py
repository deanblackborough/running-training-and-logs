"""The look (D56): warm paper and ink, and the zone colours as the only colour. Nothing is drawn here.

Colours are numbers in the stylesheet, so they can be checked: the zone colours are the set that was
tested for colour-blind readers, the charts keep a copy that must match the stylesheet, and the text
colours are readable on every layer they sit on.
"""

import re

import pytest

from runlog import charts
from runlog.web.app import STATIC_DIR

CSS = (STATIC_DIR / "app.css").read_text()


def tokens(theme: str) -> dict[str, str]:
    """The colour variables of the light or the dark theme, by name without the dashes."""
    light, dark = CSS.split("@media (prefers-color-scheme: dark)")[:2]
    return dict(re.findall(r"--([a-z0-9-]+): (#[0-9a-f]{6});", light if theme == "light" else dark))


def luminance(colour: str) -> float:
    channels = [int(colour[number : number + 2], 16) / 255 for number in (1, 3, 5)]
    red, green, blue = (
        value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    """The WCAG contrast ratio between two colours: 1 for the same, 21 for black on white."""
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize(
    ("theme", "zones"),
    [
        ("light", ("#a99f8d", "#2a78d6", "#1baf7a", "#eda100", "#d6336c")),
        ("dark", ("#7d7466", "#3987e5", "#199e70", "#c98500", "#e0457b")),
    ],
)
def test_the_zone_colours_are_the_checked_set_grey_blue_green_amber_and_raspberry(theme, zones):
    """D56. Re-run the colour-blind check before changing any of these."""
    found = tokens(theme)
    assert (
        tuple(found[name] for name in ("zone-grey", "zone-2", "zone-3", "zone-4", "zone-5"))
        == zones
    )
    assert len(set(zones)) == 5


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_charts_keep_the_stylesheets_colours(theme):
    found, chart = tokens(theme), charts.THEMES[theme]
    assert chart["zones"] == tuple(
        found[name] for name in ("zone-grey", "zone-2", "zone-3", "zone-4", "zone-5")
    )
    assert (chart["text"], chart["muted"], chart["border"]) == (
        found["text"],
        found["muted"],
        found["border"],
    )
    assert chart["line"] == found["text"]  # the heart rate line is ink: colour is for zones only
    assert chart["band"] == found["ok"]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_interface_has_no_colour_of_its_own(theme):
    """Links, buttons and a chosen answer are ink, so the only colour on a page is a zone."""
    found = tokens(theme)
    assert found["accent"] == found["text"]
    assert not {found["accent"], found["text"], found["muted"]} & {
        found[name] for name in ("zone-2", "zone-3", "zone-4", "zone-5")
    }


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_there_are_three_different_layers(theme):
    found = tokens(theme)
    assert len({found["bg"], found["surface"], found["surface-2"]}) == 3


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("text", ["text", "muted", "ok", "error"])
@pytest.mark.parametrize("layer", ["bg", "surface"])
def test_text_is_readable_on_the_page_and_on_a_card(theme, text, layer):
    found = tokens(theme)
    assert contrast(found[text], found[layer]) >= 4.5  # WCAG AA for ordinary text


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("text", ["text", "muted"])
def test_text_is_readable_on_what_is_set_into_a_card(theme, text):
    found = tokens(theme)
    assert contrast(found[text], found["surface-2"]) >= 4.5


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_warning_notice_is_readable(theme):
    found = tokens(theme)
    assert contrast(found["warn-text"], found["warn-bg"]) >= 4.5


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("layer", ["bg", "surface"])
def test_the_grey_of_other_activities_stands_out_on_the_page_in_both_themes(theme, layer):
    """A shape needs 3:1 (WCAG non-text). The zone grey fails it on the light paper (2.3:1), which
    is why other activities have a grey of their own."""
    found = tokens(theme)
    assert contrast(found["other"], found[layer]) >= 3.0


def test_the_grey_of_other_activities_is_not_a_zone_colour_or_text():
    for theme in ("light", "dark"):
        found = tokens(theme)
        zones = {found[name] for name in ("zone-2", "zone-3", "zone-4", "zone-5")}
        assert found["other"] not in zones
    assert tokens("light")["other"] != tokens("light")["zone-grey"]  # the pale one was too faint


def test_the_stylesheet_asks_for_a_dark_set_only_once():
    assert (
        CSS.count("@media (prefers-color-scheme: dark)") == 1
    )  # one block holds every dark colour


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("tint", ["over-bg", "under-bg"])
@pytest.mark.parametrize("text", ["text", "muted"])
def test_text_is_readable_on_the_tint_of_a_lap_over_or_under_its_goal(theme, tint, text):
    """The laps table tints a row red (over) or blue (under); its words, and the muted line under
    the goal, are still ordinary text and keep AA on it."""
    found = tokens(theme)
    assert contrast(found[text], found[tint]) >= 4.5


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_two_tints_differ_from_each_other_and_from_the_page(theme):
    found = tokens(theme)
    assert len({found["over-bg"], found["under-bg"], found["bg"], found["surface"]}) == 4
    # Light enough to sit behind text, and still seen against the page.
    for tint in ("over-bg", "under-bg"):
        assert contrast(found[tint], found["bg"]) >= 1.05
