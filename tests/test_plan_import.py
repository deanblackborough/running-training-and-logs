"""Pasting a plan in: the strict table, the preview, and the all-or-nothing save.

Every value is made up. The weeks are 4 and 11 January 2027 (Mondays).
"""

from datetime import date

import pytest

from runlog import plan, plan_import
from runlog.export import available_prompts, load_prompt, request_text
from seed import add_run

HEADER = "\t".join(plan_import.REQUIRED)
WEEK_ONE, WEEK_TWO = date(2027, 1, 4), date(2027, 1, 11)


def row(
    day_date="2027-01-05",
    day="Tue",
    kind="easy",
    title="Made-up easy run",
    km="8",
    minutes="",
    intensity="Z1-Z2",
    hr="137",
    fuel="",
    notes="",
    label="",
):
    return "\t".join(
        [day_date, day, kind, title, km, minutes, intensity, hr, fuel, notes, label]
    )  # fmt: skip


def table(*rows):
    return "\n".join([HEADER, *rows])


TWO_WEEKS = table(
    row(label="test"),
    row("2027-01-07", "Thu", "test", "Made-up test", "8", "30", "threshold", "", "", "", "test"),
    row(
        "2027-01-09", "Sat", "long", "Made-up long", "18", "", "Z1-Z2", "137", "40", "flat", "test"
    ),
    row("2027-01-12", "Tue", title="Made-up second week", km="9"),
)


def problems_of(preview):
    return [problem for week in preview.weeks for item in week.items for problem in item.problems]


# ---------------------------------------------------------------- what the chat is asked for


def test_the_request_to_the_chat_names_every_column_and_every_type():
    text = plan_import.format_request()
    for column in plan_import.REQUIRED:
        assert column in text
    for kind in plan.TYPES:
        assert kind in text
    assert "strength" not in text and "week_start" not in text  # not asked for, only tolerated


def test_the_plan_request_ends_with_the_table_to_paste_back():
    text = request_text("plan")
    assert text.startswith(load_prompt("plan").rstrip())
    assert text.rstrip().endswith(plan_import.format_request().rstrip())
    assert "## The table to paste back" in text
    assert "The plan as a table" in text  # the prompt file's own line points at it


def test_only_the_plan_request_carries_the_table():
    assert request_text("analysis") == load_prompt("analysis")
    assert "week_label" not in request_text("analysis")
    for name in available_prompts():
        assert "week_label" not in load_prompt(name)  # the prompt files stay free of it


# ---------------------------------------------------------------- reading the table


def test_a_good_table_is_ready_to_save_and_nothing_is_written_by_looking(conn):
    preview = plan_import.build_preview(conn, TWO_WEEKS)
    assert preview.ok and preview.errors == [] and preview.problems == 0
    assert (preview.rows, preview.new, preview.changed, preview.unchanged) == (4, 4, 0, 0)
    assert [week.monday for week in preview.weeks] == [WEEK_ONE, WEEK_TWO]
    first = preview.weeks[0]
    assert (first.name, first.label, first.sessions, first.distance) == (
        "4 – 10 Jan",
        "test",
        3,
        "about 34 km",
    )
    assert not plan.has_any_session(conn)


def test_a_table_may_come_with_pipes_commas_a_code_fence_or_a_markdown_divider(conn):
    cells = ["2027-01-05", "Tue", "easy", "Made-up easy run", "8", "", "Z1-Z2", "137", "", "", ""]
    names = list(plan_import.REQUIRED)
    shapes = {
        "pipes": "\n".join(
            [
                "| " + " | ".join(names) + " |",
                "|" + "|".join([" --- "] * 11) + "|",
                "| " + " | ".join(cells) + " |",
            ]
        ),
        "commas": ",".join(names) + "\n" + ",".join(cells),
        "fence": "```\n" + table(row()) + "\n```",
        "fence with a language": "```text\n" + table(row()) + "\n```\n",
        "blank lines": "\n\n" + table("", row(), "") + "\n\n",
    }
    for name, text in shapes.items():
        preview = plan_import.build_preview(conn, text)
        assert preview.ok, (name, preview.errors, problems_of(preview))
        assert preview.new == 1, name


def test_the_header_must_be_exactly_the_columns_with_week_start_the_only_extra(conn):
    columns = list(plan_import.REQUIRED)
    cases = {
        "an empty paste": ("", "Paste the table first"),
        "no header": ("just some words", "first line should be the header"),
        "a missing column": ("\t".join(columns[:-1]) + "\nx", "columns are missing: week_label"),
        "an unknown column": (HEADER + "\tcolour\n", "aren't part of the format: colour"),
        "a repeated column": (HEADER + "\ttitle\n", "appear more than once: title"),
        "no rows": (HEADER, "no sessions under the header"),
    }
    for name, (text, message) in cases.items():
        preview = plan_import.build_preview(conn, text)
        assert not preview.ok and any(message in error for error in preview.errors), name
    assert not plan.has_any_session(conn)


def test_a_header_in_capitals_with_spaces_round_it_still_reads(conn):
    text = "  " + "\t".join(name.upper() for name in plan_import.REQUIRED) + "  \n" + row()
    assert plan_import.build_preview(conn, text).ok


def test_week_start_may_be_given_and_must_be_the_monday_of_the_row(conn):
    good = "week_start\t" + HEADER + "\n2027-01-04\t" + row()
    assert plan_import.build_preview(conn, good).ok
    bad = "week_start\t" + HEADER + "\n2027-01-11\t" + row()
    preview = plan_import.build_preview(conn, bad)
    assert not preview.ok
    assert "Monday of that week is 2027-01-04" in problems_of(preview)[0]


def test_a_row_with_the_wrong_number_of_cells_is_refused_not_guessed_at(conn):
    preview = plan_import.build_preview(conn, table("2027-01-05\tTue\teasy"))
    assert not preview.ok and preview.rows == 1
    assert "3 cells but the header has 11" in problems_of(preview)[0]
    too_many = plan_import.build_preview(conn, table(row() + "\textra"))
    assert not too_many.ok and "12 cells" in problems_of(too_many)[0]


@pytest.mark.parametrize(
    ("bad_row", "message"),
    [
        (row(day="Wed"), "The day says Wed, but Tue 5 Jan 2027 is a Tuesday"),
        (row(day="Someday"), "day"),
        (row(day_date="2027-13-05"), "written like"),
        (row(day_date="5 Jan 2027"), "written like"),
        (row(kind="strength"), "type must be one of"),
        (row(title=""), "title"),
        (row(km="8 km"), "distance"),
        (row(km="1e1"), "distance"),
        (row(minutes="half an hour"), "time"),
        (row(hr="300"), "heart rate"),
        (row(fuel="lots"), "fuel"),
        (row(kind="rest", title="Rest", km="5"), "rest day has no distance or time"),
    ],
)
def test_one_bad_row_blocks_the_save_and_says_what_is_wrong(conn, bad_row, message):
    preview = plan_import.build_preview(conn, table(row("2027-01-06", "Wed"), bad_row))
    assert not preview.ok and preview.problems == 1 and preview.new == 1
    assert any(message in problem for problem in problems_of(preview))
    with pytest.raises(plan.PlanError, match="nothing was saved"):
        plan_import.save(conn, table(row("2027-01-06", "Wed"), bad_row))
    assert not plan.has_any_session(conn)  # not even the good row


def test_a_row_with_no_usable_date_still_shows_in_the_preview(conn):
    preview = plan_import.build_preview(conn, table(row(day_date="soon"), row()))
    assert [week.name for week in preview.weeks] == ["Rows with no usable date", "4 – 10 Jan"]
    assert preview.problems == 1 and not preview.ok


def test_a_week_has_one_label_and_a_label_can_be_left_off_most_rows(conn):
    one = table(row(label="test"), row("2027-01-06", "Wed"))  # the second row has none: fine
    assert plan_import.build_preview(conn, one).weeks[0].label == "test"
    two = table(row(label="test"), row("2027-01-06", "Wed", label="step-back"))
    preview = plan_import.build_preview(conn, two)
    assert not preview.ok and "labelled test on an earlier row" in problems_of(preview)[0]


def test_a_day_holds_nine_sessions_and_a_tenth_is_a_problem(conn):
    nine = table(*[row(title=f"Made-up {number}") for number in range(9)])
    assert plan_import.build_preview(conn, nine).ok
    ten = table(*[row(title=f"Made-up {number}") for number in range(10)])
    preview = plan_import.build_preview(conn, ten)
    assert not preview.ok and "up to 9 sessions" in problems_of(preview)[0]


def test_the_paste_has_a_size_limit(conn):
    preview = plan_import.build_preview(conn, "x" * (plan_import.MAX_CHARS + 1))
    assert not preview.ok and "longer than" in preview.errors[0]
    many = table(*[row(title=f"Made-up {number}") for number in range(plan_import.MAX_ROWS + 1)])
    assert "more than 400" in plan_import.build_preview(conn, many).errors[0]


# ---------------------------------------------------------------- saving


def test_saving_writes_every_session_and_every_week_name_in_one_go(conn):
    saved = plan_import.save(conn, TWO_WEEKS)
    assert (saved.sessions, saved.removed, saved.first_week) == (4, 0, WEEK_ONE)
    sessions = plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 17))
    assert [(one.day.day, one.title) for one in sessions] == [
        (5, "Made-up easy run"),
        (7, "Made-up test"),
        (9, "Made-up long"),
        (12, "Made-up second week"),
    ]
    assert (sessions[2].distance_km, sessions[2].fuel_g_per_h, sessions[2].notes) == (
        18,
        40,
        "flat",
    )
    assert plan.week_labels(conn, WEEK_ONE, WEEK_TWO) == {WEEK_ONE: "test"}


def test_pasting_the_same_plan_again_changes_nothing(conn):
    plan_import.save(conn, TWO_WEEKS)
    before = [tuple(r) for r in conn.execute("SELECT * FROM plan_sessions ORDER BY id")]
    preview = plan_import.build_preview(conn, TWO_WEEKS)
    assert (preview.new, preview.changed, preview.unchanged) == (0, 0, 4)
    plan_import.save(conn, TWO_WEEKS)
    assert [tuple(r) for r in conn.execute("SELECT * FROM plan_sessions ORDER BY id")] == before


def test_a_revised_plan_updates_the_sessions_in_place_and_says_what_changed(conn):
    plan_import.save(conn, TWO_WEEKS)
    revised = TWO_WEEKS.replace("Made-up long\t18", "Made-up long\t20")
    preview = plan_import.build_preview(conn, revised)
    assert (preview.changed, preview.unchanged) == (1, 3)
    changed = [item for week in preview.weeks for item in week.items if item.status == "changed"]
    assert changed[0].notes == ["distance was 18 km"]
    ids_before = [one.id for one in plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 17))]
    plan_import.save(conn, revised)
    after = plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 17))
    assert [one.id for one in after] == ids_before and after[2].distance_km == 20


def test_replacing_a_week_removes_what_the_paste_leaves_out(conn):
    plan_import.save(conn, TWO_WEEKS)
    shorter = table(
        row(label="test"), row("2027-01-12", "Tue", title="Made-up second week", km="9")
    )
    preview = plan_import.build_preview(conn, shorter)
    assert preview.removed == 2 and not preview.kept
    gone = [item for week in preview.weeks for item in week.items if item.status == "removed"]
    assert [item.cells.title for item in gone] == ["Made-up test", "Made-up long"]
    saved = plan_import.save(conn, shorter)
    assert saved.removed == 2
    titles = [one.title for one in plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 17))]
    assert titles == ["Made-up easy run", "Made-up second week"]


def test_a_session_with_a_run_linked_to_it_is_never_removed_by_an_import(conn):
    plan_import.save(conn, TWO_WEEKS)
    add_run(conn, 1, "2027-01-09")
    long = [
        one for one in plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 10)) if one.day.day == 9
    ]
    plan.link_activity(conn, 1, long[0].id)
    shorter = table(row(label="test"))
    preview = plan_import.build_preview(conn, shorter)
    assert (preview.removed, preview.kept) == (1, 1)  # the test goes, the linked long run stays
    kept = [item for week in preview.weeks for item in week.items if item.status == "kept"]
    assert kept[0].cells.title == "Made-up long" and "linked" in kept[0].notes[0]
    plan_import.save(conn, shorter)
    assert plan.get_session(conn, long[0].id) is not None
    assert plan.session_of(conn, 1) == long[0].id


def test_a_changed_session_keeps_its_runs_but_not_a_change_they_cannot_follow(conn):
    plan_import.save(conn, table(row()))
    add_run(conn, 1, "2027-01-05")
    plan.link_activity(conn, 1, plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 10))[0].id)
    longer = table(row(km="12"))
    assert plan_import.build_preview(conn, longer).changed == 1
    plan_import.save(conn, longer)
    assert plan.session_of(conn, 1) is not None  # the run is still linked to the changed session
    to_bike = table(row(kind="bike"))
    preview = plan_import.build_preview(conn, to_bike)
    assert not preview.ok and "Unlink them first" in problems_of(preview)[0]


def test_adding_only_adds_and_updates_and_leaves_the_rest_alone(conn):
    plan_import.save(conn, TWO_WEEKS)
    only_one = table(row("2027-01-06", "Wed", title="Made-up extra", label="test"))
    preview = plan_import.build_preview(conn, only_one, plan_import.ADD)
    assert (preview.new, preview.removed, preview.kept) == (1, 0, 0)
    plan_import.save(conn, only_one, plan_import.ADD)
    assert len(plan.sessions_between(conn, WEEK_ONE, date(2027, 1, 17))) == 5


def test_replacing_a_week_also_takes_away_its_name_when_the_paste_has_none(conn):
    plan_import.save(conn, TWO_WEEKS)
    assert plan.week_labels(conn, WEEK_ONE, WEEK_ONE) == {WEEK_ONE: "test"}
    unnamed = table(row())
    preview = plan_import.build_preview(conn, unnamed)
    assert "test would be removed" in preview.weeks[0].label_note
    plan_import.save(conn, unnamed)
    assert plan.week_labels(conn, WEEK_ONE, WEEK_ONE) == {}
    plan_import.save(conn, TWO_WEEKS)
    plan_import.save(conn, unnamed, plan_import.ADD)  # adding leaves a name alone
    assert plan.week_labels(conn, WEEK_ONE, WEEK_ONE) == {WEEK_ONE: "test"}


def test_an_unknown_mode_is_a_replace(conn):
    assert plan_import.build_preview(conn, table(row()), "whatever").mode == plan_import.REPLACE


def test_a_save_that_fails_part_way_leaves_nothing_behind(conn, monkeypatch):
    plan_import.save(conn, table(row()))
    before = [tuple(r) for r in conn.execute("SELECT * FROM plan_sessions ORDER BY id")]
    real = plan.set_week_label_row

    def fail(*args, **kwargs):
        raise RuntimeError("the disk went away")

    monkeypatch.setattr(plan, "set_week_label_row", fail)
    with pytest.raises(RuntimeError):
        plan_import.save(conn, TWO_WEEKS)
    monkeypatch.setattr(plan, "set_week_label_row", real)
    assert [tuple(r) for r in conn.execute("SELECT * FROM plan_sessions ORDER BY id")] == before
