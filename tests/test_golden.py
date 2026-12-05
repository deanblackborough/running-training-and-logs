"""Golden files: the pack as it is pasted into Claude, compared with a file kept in the repo.

A golden file is the exact text a pack renders to for a made-up training log. When the pack's
wording or layout changes on purpose, this test fails and shows the difference: read it, and if
it is what you meant, write the new files with

    UPDATE_GOLDEN=1 uv run pytest tests/test_golden.py

then look through the changed files in git before you commit them. Every value in them is made
up (see seed.py): nothing here comes from a real log.
"""

import json
import os
from datetime import date
from pathlib import Path

import pytest

from runlog.export import (
    build_pack,
    build_run,
    find_run,
    render_json,
    render_markdown,
    render_run_json,
    render_run_markdown,
)
from seed import make_long_log, set_profile

GOLDEN = Path(__file__).parent / "golden"
TODAY = date(2026, 11, 22)  # a Sunday


@pytest.fixture
def long_log(conn):
    """The longer made-up log, with an athlete, a background, a phase and a data note."""
    make_long_log(conn)
    set_profile(
        conn,
        max_hr="182", lthr="160", resting_hr="48",
        hr_zone1_floor="103", hr_zone2_floor="128", hr_zone3_floor="144",
        hr_zone4_floor="156", hr_zone5_floor="170", hr_zone_method="HR_RESERVE",
        about_me="Made-up background.\nA made-up goal.",
        current_phase="base",
        phase_base="Mostly easy running, one longer run a week.",
        phase_block="Two hard sessions a week.",
        data_notes="A made-up remark about the data.",
        limits="A made-up limit on the week.\nA made-up limit on one run.",
        fixed_points=(
            "2026-11-20 A made-up date that has passed\n"
            "2026-11-26 to 2026-11-27 A made-up trip\n"
            "2026-11-24 A made-up appointment\n"
            "A made-up standing routine"
        ),
    )  # fmt: skip
    return conn


def check_golden(name: str, text: str) -> None:
    """Compare with tests/golden/<name>, or write it when UPDATE_GOLDEN=1."""
    path = GOLDEN / name
    if os.environ.get("UPDATE_GOLDEN") == "1":
        path.write_text(text, encoding="utf-8")
        return
    assert path.exists(), f"{path} is missing: run with UPDATE_GOLDEN=1 to write it"
    assert text == path.read_text(encoding="utf-8"), (
        f"{name} differs from what the pack renders now. If the change is on purpose, run with "
        "UPDATE_GOLDEN=1 and review the files in git."
    )


def test_a_long_pack_in_markdown(long_log):
    """Two months of history, two weeks in compact form and two in full, two sets of zones."""
    pack = build_pack(long_log, today=TODAY, weeks=4, history_months=2, detail_weeks=2)
    check_golden("long_pack.md", render_markdown(pack))


def test_a_long_pack_in_json(long_log):
    pack = build_pack(long_log, today=TODAY, weeks=4, history_months=2, detail_weeks=2)
    text = render_json(pack)
    json.loads(text)  # it is valid, whatever else changes
    check_golden("long_pack.json", text)


def test_the_last_two_runs_in_markdown(long_log):
    """What the Export page gives on its first visit: a couple of runs, in full, no history."""
    check_golden("last_two_runs.md", render_markdown(build_pack(long_log, today=TODAY, last=2)))


def test_a_pack_with_the_analysis_request_in_front(long_log):
    from runlog.export import load_prompt

    pack = build_pack(long_log, today=TODAY, last=1)
    check_golden(
        "last_run_with_analysis_request.md", render_markdown(pack, load_prompt("analysis"))
    )


def single_run(conn):
    """The run of 2026-11-21: it has a title and its own zone ranges."""
    return build_run(conn, today=TODAY, activity_id=find_run(conn, "2026-11-21", today=TODAY))


def test_a_single_run_in_markdown(long_log):
    """For an AI that already has the context: the run itself, with no pack around it."""
    check_golden("single_run.md", render_run_markdown(single_run(long_log)))


def test_a_single_run_in_json(long_log):
    text = render_run_json(single_run(long_log))
    json.loads(text)  # it is valid, whatever else changes
    check_golden("single_run.json", text)


def test_the_golden_files_hold_no_garmin_names_or_places(long_log):
    for path in GOLDEN.iterdir():
        text = path.read_text(encoding="utf-8")
        assert "Sandwell" not in text, path.name
        assert "garmin_name" not in text and "latitude" not in text.lower(), path.name


def test_every_golden_file_is_used_by_a_test():
    """A leftover file would go stale unnoticed."""
    used = {
        "long_pack.md",
        "long_pack.json",
        "last_two_runs.md",
        "last_run_with_analysis_request.md",
        "single_run.md",
        "single_run.json",
    }
    assert {path.name for path in GOLDEN.iterdir()} == used
