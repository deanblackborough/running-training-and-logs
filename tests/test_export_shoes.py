"""Shoes in the export pack and in the single run export. Every value is made up."""

import json
from datetime import date

import pytest

import seed
from runlog import shoes
from runlog.enrichment import create_type
from runlog.export import (
    build_pack,
    build_run,
    describe_sections,
    find_run,
    render_json,
    render_markdown,
    render_run_json,
    render_run_markdown,
)
from runlog.export.pack import SCHEMA_VERSION

TODAY = date(2026, 11, 22)  # a Sunday


def add_shoe(conn, name="Pegasus", *, start="100", as_of="2026-10-01", replace="650", **form):
    fields = {"name": name, "start_km": start, "as_of_date": as_of, "replace_at_km": replace}
    return shoes.create_shoe(conn, {**fields, **form}, today=TODAY)


def wear(conn, shoe_id, *activity_ids):
    for activity_id in activity_ids:
        shoes.set_run_shoe(conn, activity_id, shoe_id)


@pytest.fixture
def three_runs(conn):
    """Three runs of 10 km in one week, none of them in a shoe yet."""
    for number, day in ((1, "2026-11-17"), (2, "2026-11-19"), (3, "2026-11-21")):
        seed.add_run(conn, number, day, distance=10_000.0)
    return conn


def pack_of(conn, **options):
    return build_pack(conn, today=TODAY, **({"weeks": 2} | options))


def section(markdown, title):
    """The lines under a '## title' heading, up to the next heading."""
    lines = markdown.splitlines()
    start = lines.index(f"## {title}") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return [line for line in lines[start:end] if line]


# ---------------------------------------------------------------- with no shoes at all


def test_with_no_shoes_the_pack_says_nothing_new(three_runs):
    pack = pack_of(three_runs)
    markdown = render_markdown(pack)
    assert pack.shoes == [] and all(run.shoe is None for run in pack.runs)
    assert "## Shoes" not in markdown
    assert "Shoe:" not in markdown
    assert "Shoe, on a run" not in markdown  # the guide leaves the explanation out
    assert not [note for note in pack.missing_data if "shoe" in note.lower()]
    assert "shoes" in pack.not_recorded  # still something the app doesn't have


def test_the_json_has_an_empty_list_and_a_null_shoe_when_there_are_none(three_runs):
    data = json.loads(render_json(pack_of(three_runs)))
    assert data["schema_version"] == SCHEMA_VERSION == 6
    assert data["shoes"] == []
    assert [run["shoe"] for week in data["weeks"] for run in week["runs"]] == [None, None, None]


# ---------------------------------------------------------------- each run


def test_a_run_says_which_shoe_it_was_done_in(three_runs):
    shoe_id = add_shoe(three_runs)
    wear(three_runs, shoe_id, 1, 3)
    pack = pack_of(three_runs)
    assert [run.shoe for run in pack.runs] == ["Pegasus", None, "Pegasus"]
    markdown = render_markdown(pack)
    assert "\nShoe: Pegasus (110 of 650 km after this run)\n" in markdown
    assert "\nShoe: Pegasus (120 of 650 km after this run)\n" in markdown


def test_the_shoe_comes_straight_under_the_runs_heading_line(three_runs):
    wear(three_runs, add_shoe(three_runs), 2)
    lines = render_markdown(pack_of(three_runs)).splitlines()
    heading = next(i for i, line in enumerate(lines) if line.startswith("### 2026-11-19"))
    assert lines[heading + 1] == "Shoe: Pegasus (110 of 650 km after this run)"


def test_an_older_week_gives_the_shoe_on_the_runs_one_line(three_runs):
    seed.add_run(three_runs, 4, "2026-10-14", distance=5_000.0)
    wear(three_runs, add_shoe(three_runs, as_of="2026-09-01"), 4)
    markdown = render_markdown(pack_of(three_runs, weeks=6, detail_weeks=2))
    old_line = next(line for line in markdown.splitlines() if line.startswith("- 2026-10-14"))
    assert "shoe Pegasus (105 of 650 km)" in old_line  # a short line: no "after this run"


def test_a_name_is_kept_to_one_line(three_runs):
    shoe_id = add_shoe(three_runs)
    three_runs.execute("UPDATE shoes SET name = ? WHERE id = ?", ("Peg\n## Heading\nasus", shoe_id))
    wear(three_runs, shoe_id, 1)
    markdown = render_markdown(pack_of(three_runs))
    assert "\n## Heading" not in markdown
    assert "Shoe: Peg ## Heading asus (110 of 650 km after this run)" in markdown


# ---------------------------------------------------------------- how far the shoe had gone


def test_each_run_says_how_far_its_shoe_had_gone_by_the_end_of_it(three_runs):
    wear(three_runs, add_shoe(three_runs, start="412.6", replace="600"), 1, 2, 3)
    pack = pack_of(three_runs)
    assert [(run.shoe_km, run.shoe_replace_at_km) for run in pack.runs] == [
        (422.6, 600.0),
        (432.6, 600.0),
        (442.6, 600.0),
    ]
    lines = [line for line in render_markdown(pack).splitlines() if line.startswith("Shoe: ")]
    assert lines == [
        "Shoe: Pegasus (422.6 of 600 km after this run)",
        "Shoe: Pegasus (432.6 of 600 km after this run)",
        "Shoe: Pegasus (442.6 of 600 km after this run)",
    ]


def test_the_figure_is_the_shoes_whole_history_not_only_the_runs_in_the_pack(three_runs):
    wear(three_runs, add_shoe(three_runs), 1, 2, 3)
    (only,) = build_pack(three_runs, today=TODAY, last=1).runs
    assert only.date == "2026-11-21" and only.shoe_km == 130.0  # the 100 and the two before it


def test_the_last_run_has_the_figure_the_shoes_section_gives_for_today(three_runs):
    wear(three_runs, add_shoe(three_runs), 1, 2, 3)
    pack = pack_of(three_runs)
    assert pack.runs[-1].shoe_km == pack.shoes[0].km == 130.0


def test_a_run_in_the_starting_mileage_gives_that_mileage_and_the_date_it_is_for(three_runs):
    wear(three_runs, add_shoe(three_runs, as_of="2026-11-17"), 1, 2)  # run 1 is on the date
    pack = pack_of(three_runs)
    first, second = pack.runs[0], pack.runs[1]
    assert (first.shoe, first.shoe_km, first.shoe_replace_at_km) == ("Pegasus", 100.0, 650.0)
    assert first.shoe_km_as_of == "2026-11-17"
    assert (second.shoe_km, second.shoe_replace_at_km, second.shoe_km_as_of) == (110.0, 650.0, None)
    lines = [line for line in render_markdown(pack).splitlines() if line.startswith("Shoe: ")]
    assert lines == [
        "Shoe: Pegasus (100 of 650 km by 2026-11-17, which includes this run)",
        "Shoe: Pegasus (110 of 650 km after this run)",
    ]


def test_an_older_weeks_line_for_such_a_run_gives_the_date_without_the_explanation(three_runs):
    seed.add_run(three_runs, 4, "2026-10-14", distance=5_000.0)
    wear(three_runs, add_shoe(three_runs, as_of="2026-10-20", start="250"), 4)
    markdown = render_markdown(pack_of(three_runs, weeks=6, detail_weeks=2))
    old_line = next(line for line in markdown.splitlines() if line.startswith("- 2026-10-14"))
    assert "shoe Pegasus (250 of 650 km by 2026-10-20)" in old_line


def test_a_single_run_in_the_starting_mileage_says_so_and_the_json_has_the_date(three_runs):
    wear(three_runs, add_shoe(three_runs, as_of="2026-11-21", start="25.5", replace="650"), 3)
    export = build_run(three_runs, today=TODAY, activity_id=3)
    assert render_run_markdown(export).splitlines()[1] == (
        "Shoe: Pegasus (25.5 of 650 km by 2026-11-21, which includes this run)"
    )
    run = json.loads(render_run_json(export))["run"]
    assert (run["shoe_km"], run["shoe_replace_at_km"], run["shoe_km_as_of"]) == (
        25.5,
        650.0,
        "2026-11-21",
    )


def test_the_figure_is_in_the_json_next_to_the_shoe(three_runs):
    wear(three_runs, add_shoe(three_runs), 2)
    data = json.loads(render_json(pack_of(three_runs)))
    runs = [run for week in data["weeks"] for run in week["runs"]]
    assert [(r["shoe"], r["shoe_km"], r["shoe_replace_at_km"]) for r in runs] == [
        (None, None, None),
        ("Pegasus", 110.0, 650.0),
        (None, None, None),
    ]


def test_the_guide_says_what_the_figure_on_a_run_is(three_runs):
    wear(three_runs, add_shoe(three_runs), 1)
    (line,) = [x for x in pack_of(three_runs).reading_guide if x.startswith("Shoe, on a run")]
    assert "how far that pair had gone once the run was done" in line
    assert "how far the pair had gone at that run is not known" in line
    assert "which includes this run" in line


def test_a_run_with_no_shoe_has_no_figure(three_runs):
    add_shoe(three_runs)
    assert [(r.shoe, r.shoe_km, r.shoe_replace_at_km) for r in pack_of(three_runs).runs] == [
        (None, None, None)
    ] * 3


def test_changing_the_shoe_of_a_run_changes_the_figures_of_the_runs_after_it(three_runs):
    first = add_shoe(three_runs, "First")
    second = add_shoe(three_runs, "Second", start="300")
    wear(three_runs, first, 1, 2, 3)
    assert [r.shoe_km for r in pack_of(three_runs).runs] == [110.0, 120.0, 130.0]
    wear(three_runs, second, 1)  # the first run was in the other pair
    pack = pack_of(three_runs)
    assert [(r.shoe, r.shoe_km) for r in pack.runs] == [
        ("Second", 310.0),
        ("First", 110.0),  # it no longer has the first run behind it
        ("First", 120.0),
    ]


# ---------------------------------------------------------------- the Shoes section


def test_the_section_gives_the_mileage_against_the_replace_at_distance(three_runs):
    wear(three_runs, add_shoe(three_runs, start="412.6"), 1, 2)  # 20 km since 2026-10-01
    lines = section(render_markdown(pack_of(three_runs)), "Shoes")
    assert lines == [
        "- Pegasus: 432.6 of 650 km (67%), in use · in this pack 2 runs, 20 km",
    ]


def test_the_section_comes_straight_after_the_athlete_details(three_runs):
    seed.set_profile(three_runs, max_hr="182")
    wear(three_runs, add_shoe(three_runs), 1)
    headings = [
        line for line in render_markdown(pack_of(three_runs)).splitlines() if line[:3] == "## "
    ]
    assert headings.index("## Shoes") == headings.index("## Athlete") + 1


def test_a_run_before_the_as_of_date_is_not_added_to_the_mileage_again(three_runs):
    shoe_id = add_shoe(three_runs, start="200", as_of="2026-11-17")
    wear(three_runs, shoe_id, 1, 2, 3)  # run 1 is on the as-of date: already in the 200
    (entry,) = pack_of(three_runs).shoes
    assert entry.km == 220.0  # 200 + the runs of the 19th and 21st
    assert (entry.runs_in_pack, entry.km_in_pack) == (3, 30.0)  # but all three were in this pack


def test_a_pair_with_no_run_in_the_pack_is_still_listed_while_it_is_in_use(three_runs):
    add_shoe(three_runs, "Spare", start="55")
    (entry,) = pack_of(three_runs).shoes
    assert (entry.name, entry.km, entry.runs_in_pack, entry.km_in_pack) == ("Spare", 55.0, 0, 0.0)
    assert "- Spare: 55 of 650 km (8%), in use · in this pack 0 runs, 0 km" in section(
        render_markdown(pack_of(three_runs)), "Shoes"
    )


def test_one_run_is_not_pluralised(three_runs):
    wear(three_runs, add_shoe(three_runs), 1)
    assert section(render_markdown(pack_of(three_runs)), "Shoes")[0].endswith("1 run, 10 km")


@pytest.mark.parametrize(
    ("start", "status", "percent"),
    [
        ("300", "in use", 46),
        ("584.9", "in use", 90),  # 584.9 of 650 is 89.98%: not yet at 90%
        ("585", "nearly at its limit", 90),
        ("649", "nearly at its limit", 100),
        ("650", "past its limit", 100),
        ("700", "past its limit", 108),
    ],
)
def test_the_status_follows_the_distance_used(conn, start, status, percent):
    add_shoe(conn, start=start)
    (entry,) = build_pack(conn, today=TODAY, weeks=1).shoes
    assert (entry.status, entry.used_pct) == (status, percent)


def test_a_replace_at_distance_of_its_own_is_used(three_runs):
    add_shoe(three_runs, start="250", replace="300")
    (entry,) = pack_of(three_runs).shoes
    assert (entry.replace_at_km, entry.used_pct, entry.status) == (300.0, 83, "in use")


def test_a_retired_pair_is_listed_only_when_a_run_in_the_pack_was_done_in_it(three_runs):
    old = add_shoe(three_runs, "Old pair")
    new = add_shoe(three_runs, "New pair", is_default="1")
    wear(three_runs, old, 1)
    wear(three_runs, new, 2, 3)
    three_runs.execute("UPDATE shoes SET retired_on = '2026-11-20' WHERE id = ?", (old,))
    three_runs.commit()
    pack = pack_of(three_runs)
    assert [(s.name, s.status, s.retired_on) for s in pack.shoes] == [
        ("New pair", "in use", None),
        ("Old pair", "retired", "2026-11-20"),
    ]
    assert "- Old pair: 110 of 650 km (17%), retired 2026-11-20 · in this pack 1 run, 10 km" in (
        section(render_markdown(pack), "Shoes")
    )
    # a pack that doesn't reach the run in the retired pair leaves it out
    later = build_pack(three_runs, today=TODAY, last=2)
    assert [s.name for s in later.shoes] == ["New pair"]


def test_a_retired_pair_with_no_run_in_the_pack_is_left_out(three_runs):
    old = add_shoe(three_runs, "Old pair")
    three_runs.execute("UPDATE shoes SET retired_on = '2026-10-20' WHERE id = ?", (old,))
    three_runs.commit()
    assert pack_of(three_runs).shoes == []
    assert "## Shoes" not in render_markdown(pack_of(three_runs))


def test_a_pack_of_the_last_runs_counts_only_those_runs(three_runs):
    wear(three_runs, add_shoe(three_runs), 1, 2, 3)
    (entry,) = build_pack(three_runs, today=TODAY, last=2).shoes
    assert (entry.runs_in_pack, entry.km_in_pack) == (2, 20.0)
    assert entry.km == 130.0  # the total is the shoe's own, not the pack's


# ---------------------------------------------------------------- what is missing


def test_shoes_are_no_longer_listed_as_never_recorded_once_there_is_a_shoe(three_runs):
    assert "shoes" in pack_of(three_runs).not_recorded
    add_shoe(three_runs)
    not_recorded = pack_of(three_runs).not_recorded
    assert "shoes" not in not_recorded
    assert len(not_recorded) >= 3  # the route, fuel and the rest are still said


def test_the_gap_says_how_many_runs_have_a_shoe(three_runs):
    wear(three_runs, add_shoe(three_runs), 1)
    (note,) = [n for n in pack_of(three_runs).missing_data if "shoe" in n]
    assert note == (
        "A shoe is recorded for 1 of the 3 runs in this pack. The runner only started recording "
        "shoes after 2026-10-01, so earlier runs have none, and a later run has none where no "
        "shoe was chosen."
    )
    assert note in render_markdown(pack_of(three_runs))


def test_there_is_no_gap_when_every_run_has_a_shoe(three_runs):
    wear(three_runs, add_shoe(three_runs), 1, 2, 3)
    assert not [n for n in pack_of(three_runs).missing_data if "shoe" in n.lower()]


def test_the_gap_dates_itself_from_the_earliest_shoe(three_runs):
    add_shoe(three_runs, "Newer", as_of="2026-11-10")
    add_shoe(three_runs, "Older", as_of="2026-09-05")
    (note,) = [n for n in pack_of(three_runs).missing_data if "shoe" in n]
    assert "after 2026-09-05" in note


def test_a_pack_with_no_runs_has_no_shoe_gap(conn):
    add_shoe(conn)
    assert not [n for n in build_pack(conn, today=TODAY, weeks=1).missing_data if "shoe" in n]


def test_a_type_called_shoes_also_takes_it_off_the_list(conn):
    seed.add_run(conn, 1, "2026-11-20")
    create_type(conn, {"key": "shoes", "label": "Shoes", "value_kind": "text"})
    assert "shoes" not in build_pack(conn, today=TODAY, weeks=1).not_recorded


# ---------------------------------------------------------------- reading it


def test_the_guide_explains_the_section_only_when_there_is_one(three_runs):
    plain = " ".join(pack_of(three_runs).reading_guide)
    assert "The Shoes section" not in plain
    wear(three_runs, add_shoe(three_runs), 1)
    guide = [
        line for line in pack_of(three_runs).reading_guide if line.startswith("Shoe, on a run")
    ]
    assert len(guide) == 1
    assert (
        "A run with no shoe has none recorded, which says nothing about what was worn." in guide[0]
    )


def test_the_section_is_explained_on_the_export_page(three_runs):
    wear(three_runs, add_shoe(three_runs), 1)
    parts = {part.title: part for part in describe_sections(render_markdown(pack_of(three_runs)))}
    assert parts["Shoes"].purpose and parts["Shoes"].characters > 0


def test_the_json_has_each_pair_and_the_shoe_of_each_run(three_runs):
    wear(three_runs, add_shoe(three_runs, "Pegasus", start="100"), 2)
    data = json.loads(render_json(pack_of(three_runs)))
    assert data["shoes"] == [
        {
            "name": "Pegasus",
            "km": 110.0,
            "replace_at_km": 650.0,
            "used_pct": 17,
            "status": "in use",
            "retired_on": None,
            "runs_in_pack": 1,
            "km_in_pack": 10.0,
        }
    ]
    runs = [run for week in data["weeks"] for run in week["runs"]]
    assert [run["shoe"] for run in runs] == [None, "Pegasus", None]


def test_nothing_about_a_shoe_is_in_the_pack_but_its_name_and_mileage(three_runs):
    """No ids, no default flag, no dates the app uses to work: only what the runner would say."""
    wear(three_runs, add_shoe(three_runs), 1)
    data = json.loads(render_json(pack_of(three_runs)))
    assert set(data["shoes"][0]) == {
        "name", "km", "replace_at_km", "used_pct", "status", "retired_on", "runs_in_pack",
        "km_in_pack",
    }  # fmt: skip


# ---------------------------------------------------------------- one run on its own


def test_a_single_run_names_its_shoe(three_runs):
    wear(three_runs, add_shoe(three_runs), 3)
    export = build_run(
        three_runs, today=TODAY, activity_id=find_run(three_runs, "2026-11-21", today=TODAY)
    )
    text = render_run_markdown(export)
    assert text.splitlines()[1] == "Shoe: Pegasus (110 of 650 km after this run)"
    assert json.loads(render_run_json(export))["run"]["shoe"] == "Pegasus"


def test_a_single_run_gives_the_figure_with_the_whole_shoe_history_behind_it(three_runs):
    wear(three_runs, add_shoe(three_runs, replace="500"), 1, 2, 3)
    export = build_run(three_runs, today=TODAY, activity_id=3)
    assert render_run_markdown(export).splitlines()[1] == (
        "Shoe: Pegasus (130 of 500 km after this run)"
    )
    run = json.loads(render_run_json(export))["run"]
    assert (run["shoe"], run["shoe_km"], run["shoe_replace_at_km"]) == ("Pegasus", 130.0, 500.0)


def test_a_single_run_with_no_shoe_has_no_shoe_line(three_runs):
    add_shoe(three_runs)
    export = build_run(three_runs, today=TODAY, activity_id=1)
    assert "Shoe" not in render_run_markdown(export)
    assert json.loads(render_run_json(export))["run"]["shoe"] is None


def test_a_single_run_is_still_the_packs_own_block_for_it(three_runs):
    wear(three_runs, add_shoe(three_runs), 3)
    single = render_run_markdown(build_run(three_runs, today=TODAY, activity_id=3))
    pack = render_markdown(build_pack(three_runs, today=TODAY, last=1))
    block = pack.split("## Runs, oldest first\n\n", 1)[1].rstrip("\n")
    assert single.rstrip("\n") == block.replace("### ", "# ", 1)


def test_changing_the_shoe_changes_the_next_export(three_runs):
    first = add_shoe(three_runs, "First")
    second = add_shoe(three_runs, "Second")
    wear(three_runs, first, 1)
    assert [run.shoe for run in pack_of(three_runs).runs][0] == "First"
    wear(three_runs, second, 1)
    pack = pack_of(three_runs)
    assert [run.shoe for run in pack.runs][0] == "Second"
    assert {s.name: s.runs_in_pack for s in pack.shoes} == {"First": 0, "Second": 1}
