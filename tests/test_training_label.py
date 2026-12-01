"""Garmin's own label for each activity: Aerobic base, Tempo and so on (M11, plan D54).

The label was already in the stored JSON. It is shown as Garmin's classification, never as the
runner's and never as a target. Every value here is made up.
"""

import html
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

import seed
from fakes import make_full_summary
from runlog.export import build_pack, render_json, render_markdown
from runlog.formatting import format_training_label
from runlog.raw_store import RawStore
from runlog.sync.parse import activity_row, parse_all
from runlog.sync.runner import snapshot
from runlog.web.app import create_app

TODAY = date(2026, 12, 1)


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def pack_of(conn, **choice):
    return build_pack(conn, today=TODAY, **(choice or {"weeks": 2}))


def also_line(conn, **choice):
    text = render_markdown(pack_of(conn, **choice))
    return next(line for line in text.splitlines() if line.startswith("Also:"))


# ---------------------------------------------------------------- reading it from Garmin's JSON


@pytest.mark.parametrize(
    "key",
    [
        "AEROBIC_BASE",
        "TEMPO",
        "LACTATE_THRESHOLD",
        "RECOVERY",
        "VO2MAX",
        "ANAEROBIC_CAPACITY",
        "SPRINT_2",
    ],
)
def test_a_label_is_kept_as_garmin_spells_it(key):
    assert (
        activity_row(make_full_summary(1, trainingEffectLabel=key))["training_effect_label"] == key
    )


@pytest.mark.parametrize(
    "value",
    [
        "UNKNOWN",  # Garmin's way of saying it has none
        None,
        "",
        "   ",
        "tempo",  # not how Garmin spells them: not trusted
        "Aerobic base",
        "TEMPO; DROP TABLE",
        "A" * 41,
        "RUN AT <b>HOME</b>",
        "Sandwell Running",  # free text must never get into the pack
        7,
        ["TEMPO"],
    ],
)
def test_anything_that_is_not_a_label_is_no_label(value):
    assert (
        activity_row(make_full_summary(1, trainingEffectLabel=value))["training_effect_label"]
        is None
    )


def test_a_label_with_spaces_around_it_is_trimmed():
    row = activity_row(make_full_summary(1, trainingEffectLabel="  TEMPO "))
    assert row["training_effect_label"] == "TEMPO"


def test_a_missing_label_is_none_not_unknown():
    summary = make_full_summary(1)
    del summary["trainingEffectLabel"]
    assert activity_row(summary)["training_effect_label"] is None


def test_the_detail_supplies_the_label_the_list_entry_lacks():
    summary = make_full_summary(1)
    del summary["trainingEffectLabel"]
    detail = {"activityId": 1, "summaryDTO": {"trainingEffectLabel": "TEMPO"}}
    assert activity_row(summary, detail)["training_effect_label"] == "TEMPO"


def test_the_list_entry_wins_over_the_detail():
    detail = {"activityId": 1, "summaryDTO": {"trainingEffectLabel": "RECOVERY"}}
    assert activity_row(make_full_summary(1), detail)["training_effect_label"] == "AEROBIC_BASE"


def test_parse_saves_it_in_the_database_and_a_second_parse_changes_nothing(conn, tmp_path):
    store = RawStore(tmp_path / "raw")
    store.save_activity_summary(11, make_full_summary(11, trainingEffectLabel="TEMPO"))
    store.save_activity_detail(11, {"activityId": 11, "summaryDTO": {}})
    parse_all(conn, store)
    first = conn.execute("SELECT training_effect_label, last_synced_at FROM activities").fetchone()
    assert first["training_effect_label"] == "TEMPO"
    parse_all(conn, store)
    second = conn.execute("SELECT training_effect_label FROM activities").fetchone()
    assert second["training_effect_label"] == "TEMPO"


def test_a_label_that_arrives_or_changes_later_counts_as_an_update(conn):
    seed.add_run(conn, 1, "2026-11-30")
    before = snapshot(conn, date(2026, 11, 1))
    conn.execute("UPDATE activities SET training_effect_label = 'TEMPO'")
    conn.commit()
    assert snapshot(conn, date(2026, 11, 1)) != before


# ---------------------------------------------------------------- how it reads


@pytest.mark.parametrize(
    ("key", "text"),
    [
        ("AEROBIC_BASE", "Aerobic base"),
        ("TEMPO", "Tempo"),
        ("LACTATE_THRESHOLD", "Lactate threshold"),
        ("RECOVERY", "Recovery"),
        ("VO2MAX", "VO2 max"),
        ("ANAEROBIC_CAPACITY", "Anaerobic capacity"),
        ("SOMETHING_NEW", "Something new"),  # a label Garmin adds later is still readable
    ],
)
def test_the_words_for_a_label(key, text):
    assert format_training_label(key) == text


# ---------------------------------------------------------------- in the pack


def with_label(conn, label="TEMPO", **extra):
    seed.add_run(conn, 1, "2026-11-30", aerobic_training_effect=3.4, anaerobic_training_effect=0.1,
                 training_load=113.0, training_effect_label=label, **extra)  # fmt: skip


def test_the_also_line_gives_the_label_between_the_training_effect_and_the_load(conn):
    with_label(conn)
    assert also_line(conn).endswith(
        "training effect 3.4 aerobic, 0.1 anaerobic · Garmin's label Tempo · load 113"
    )


def test_a_run_with_no_label_says_nothing_about_one(conn):
    with_label(conn, label=None)
    line = also_line(conn)
    assert "label" not in line and "training effect 3.4 aerobic" in line


def test_the_label_is_there_even_when_nothing_else_about_training_is(conn):
    seed.add_run(conn, 1, "2026-11-30", training_effect_label="RECOVERY")
    assert also_line(conn) == "Also: Garmin's label Recovery"


def test_a_compact_run_leaves_the_label_out_with_the_rest_of_the_training_figures(conn):
    seed.add_run(conn, 1, "2026-10-05", training_effect_label="TEMPO")  # an old week
    seed.add_run(conn, 2, "2026-11-30")
    pack = build_pack(conn, today=TODAY, weeks=9, detail_weeks=2)
    old = next(run for run in pack.runs if run.date == "2026-10-05")
    assert old.detail == "compact" and old.training_label is None
    assert "Garmin's label Tempo" not in render_markdown(pack)


def test_the_json_has_the_label_as_garmin_spells_it_and_no_key_says_garmin(conn):
    with_label(conn)
    text = render_json(pack_of(conn))
    run = next(r for w in json.loads(text)["weeks"] for r in w["runs"])
    assert run["training_label"] == "TEMPO"
    assert "garmin" not in " ".join(key for key in _all_keys(json.loads(text))).lower()


def _all_keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _all_keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _all_keys(inner)


def test_the_guide_says_whose_label_it_is(conn):
    with_label(conn)
    guide = " ".join(pack_of(conn).reading_guide)
    assert "may also carry Garmin's label for it (Aerobic base, Tempo, Recovery and so on)" in guide
    assert "Garmin's classification of the session, not the runner's, it is not a target" in guide
    assert "can disagree with the runner's own zones and ratings" in guide


# ---------------------------------------------------------------- on the run page


def test_the_run_page_shows_the_label_after_the_training_effect(client, conn):
    seed.add_run(conn, 1, "2026-11-12", aerobic_training_effect=3.1, anaerobic_training_effect=0.4,
                 training_load=120.0, training_effect_label="LACTATE_THRESHOLD")  # fmt: skip
    page = html.unescape(client.get("/activities/1").text)
    assert "Garmin's label" in page and "Lactate threshold" in page
    assert page.index("3.1 aerobic, 0.4 anaerobic") < page.index("Garmin's label")
    assert page.index("Garmin's label") < page.index("Training load")


def test_the_run_page_has_no_label_line_when_garmin_gave_none(client, conn):
    seed.add_run(conn, 1, "2026-11-12", aerobic_training_effect=3.1, anaerobic_training_effect=0.4)
    assert "Garmin's label" not in client.get("/activities/1").text
