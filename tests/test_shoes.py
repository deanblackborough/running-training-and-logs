"""Shoes and their mileage (src/runlog/shoes.py and migration 0012). Every value is made up."""

import sqlite3
from datetime import date

import pytest

from runlog import shoes
from runlog.db.connection import SQLITE_MAX_INT
from seed import add_run

TODAY = date(2026, 12, 5)


def add_shoe(conn, name="Pegasus", *, start="400", as_of="2026-11-30", replace_at="", default=True,
             retired=False):  # fmt: skip
    """Add a shoe through the same form checks the page uses. Returns its id."""
    form = {"name": name, "start_km": start, "as_of_date": as_of, "replace_at_km": replace_at}
    if default:
        form["is_default"] = "1"
    shoe_id = shoes.create_shoe(conn, form, today=TODAY)
    if retired:
        conn.execute(
            "UPDATE shoes SET retired_on = '2026-12-01', is_default = 0 WHERE id = ?", (shoe_id,)
        )
        conn.commit()
    return shoe_id


def use_of(conn, shoe_id):
    use = shoes.get_use(conn, shoe_id)
    assert use is not None
    return use


# ---------------------------------------------------------------- the tables


def test_a_shoe_is_stored_with_the_defaults(conn):
    shoe_id = shoes.create_shoe(conn, {"name": "Pegasus", "as_of_date": "2026-12-05"}, today=TODAY)
    shoe = shoes.get_shoe(conn, shoe_id)
    assert (shoe.name, shoe.start_km, shoe.replace_at_km) == ("Pegasus", 0.0, 650.0)
    assert shoe.as_of_date == TODAY
    assert not shoe.is_default and shoe.active


def test_only_one_shoe_can_be_the_default_in_the_database(conn):
    add_shoe(conn, "A", default=True)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO shoes (name, as_of_date, is_default) VALUES ('B', '2026-12-01', 1)"
        )


def test_a_retired_shoe_cannot_be_the_default_in_the_database(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO shoes (name, as_of_date, is_default, retired_on)"
            " VALUES ('B', '2026-12-01', 1, '2026-12-02')"
        )


def test_a_shoe_with_runs_cannot_be_deleted_from_under_them(conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM shoes WHERE id = ?", (shoe_id,))


def test_a_run_with_a_shoe_cannot_be_deleted_by_accident(conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM activities WHERE garmin_activity_id = 1")


# ---------------------------------------------------------------- adding a shoe


def test_the_names_are_unique_whatever_the_case(conn):
    add_shoe(conn, "Pegasus", default=False)
    with pytest.raises(shoes.ShoeError, match="already a shoe called 'pegasus'"):
        add_shoe(conn, "pegasus", default=False)


def test_a_failed_add_leaves_the_default_alone(conn):
    first = add_shoe(conn, "A", default=True)
    with pytest.raises(shoes.ShoeError):
        add_shoe(conn, "a", default=True)  # same name: nothing may change
    assert shoes.default_shoe(conn).id == first


def test_adding_a_default_shoe_takes_the_default_from_the_old_one(conn):
    first = add_shoe(conn, "A", default=True)
    second = add_shoe(conn, "B", default=True)
    assert shoes.default_shoe(conn).id == second
    assert not shoes.get_shoe(conn, first).is_default


def test_the_name_is_tidied(conn):
    shoe_id = add_shoe(conn, "  Nike \t Pegasus\n41 ", default=False)
    assert shoes.get_shoe(conn, shoe_id).name == "Nike Pegasus 41"


@pytest.mark.parametrize(
    "name", ["", "   ", "x" * (shoes.MAX_NAME_LENGTH + 1), "bad\x00name", "bad\x1bname"]
)
def test_a_bad_name_is_refused(conn, name):
    with pytest.raises(shoes.ShoeError, match="name"):
        add_shoe(conn, name)
    assert shoes.list_uses(conn) == []


def test_the_longest_name_is_accepted(conn):
    assert add_shoe(conn, "x" * shoes.MAX_NAME_LENGTH)


@pytest.mark.parametrize(
    "text", ["abc", "-5", "1e3", "nan", "inf", "1,5", "4 12", "٤١٢", "412.1234", "1234567", "12."]
)
def test_a_bad_mileage_is_refused(conn, text):
    with pytest.raises(shoes.ShoeError, match="kilometres"):
        add_shoe(conn, start=text)


def test_a_mileage_over_the_limit_is_refused(conn):
    with pytest.raises(shoes.ShoeError, match="more than"):
        add_shoe(conn, start="100001")
    assert add_shoe(conn, start="100000")


def test_the_mileage_may_be_blank_or_have_decimals(conn):
    assert shoes.get_shoe(conn, add_shoe(conn, "A", start="", default=False)).start_km == 0
    assert shoes.get_shoe(conn, add_shoe(conn, "B", start="412.5", default=False)).start_km == 412.5


def test_the_replace_at_distance_must_be_more_than_nothing(conn):
    with pytest.raises(shoes.ShoeError, match="more than 0"):
        add_shoe(conn, replace_at="0")
    assert shoes.get_shoe(conn, add_shoe(conn, replace_at="800")).replace_at_km == 800


@pytest.mark.parametrize(
    "text", ["", "5 Dec 2026", "20261205", "2026-12-5", "2026-13-01", "2026-02-30", "٢٠٢٦-١٢-٠٥"]
)
def test_a_bad_date_is_refused(conn, text):
    with pytest.raises(shoes.ShoeError, match="Enter the date"):
        add_shoe(conn, as_of=text)


def test_a_date_in_the_future_or_long_ago_is_refused(conn):
    with pytest.raises(shoes.ShoeError, match="future"):
        add_shoe(conn, as_of="2026-12-06")
    with pytest.raises(shoes.ShoeError, match="from 2000"):
        add_shoe(conn, as_of="1999-12-31")
    assert add_shoe(conn, as_of="2026-12-05")  # today is fine


# ---------------------------------------------------------------- the mileage


def test_the_mileage_is_the_start_plus_the_runs_after_the_as_of_date(conn):
    shoe_id = add_shoe(conn, start="400", as_of="2026-11-30")
    for number, (day, metres) in enumerate(
        [("2026-12-01", 10000.0), ("2026-12-03", 5500.0)], start=1
    ):
        add_run(conn, number, day, distance=metres)
        shoes.set_run_shoe(conn, number, shoe_id)
    use = use_of(conn, shoe_id)
    assert use.km == pytest.approx(415.5)
    assert (use.counted_runs, use.earlier_runs, use.last_run) == (2, 0, "2026-12-03")


def test_a_run_on_the_as_of_date_is_already_in_the_start(conn):
    shoe_id = add_shoe(conn, start="400", as_of="2026-11-30")
    add_run(conn, 1, "2026-11-30", distance=10000.0)  # the day itself: included in the 400
    add_run(conn, 2, "2026-11-29", distance=10000.0)  # before: included too
    add_run(conn, 3, "2026-12-01", distance=10000.0)  # the day after: counted
    for number in (1, 2, 3):
        shoes.set_run_shoe(conn, number, shoe_id)
    use = use_of(conn, shoe_id)
    assert use.km == pytest.approx(410.0)
    assert (use.counted_runs, use.earlier_runs) == (1, 2)
    assert use.last_run == "2026-12-01"


def test_a_run_with_no_distance_adds_nothing(conn):
    shoe_id = add_shoe(conn, start="100")
    add_run(conn, 1, "2026-12-01", distance=None)
    shoes.set_run_shoe(conn, 1, shoe_id)
    use = use_of(conn, shoe_id)
    assert use.km == 100 and use.counted_runs == 1


def test_a_shoe_with_no_runs_is_its_start(conn):
    use = use_of(conn, add_shoe(conn, start="123.5"))
    assert (use.km, use.counted_runs, use.earlier_runs, use.last_run) == (123.5, 0, 0, None)


def test_moving_a_run_to_another_shoe_corrects_both_totals(conn):
    old = add_shoe(conn, "Old", start="300", default=False)
    new = add_shoe(conn, "New", start="0", default=True)
    add_run(conn, 1, "2026-12-01", distance=12000.0)
    shoes.set_run_shoe(conn, 1, old)
    assert use_of(conn, old).km == pytest.approx(312.0)
    assert use_of(conn, new).km == 0

    shoes.set_run_shoe(conn, 1, new)  # changed after the fact

    assert use_of(conn, old).km == pytest.approx(300.0)
    assert use_of(conn, new).km == pytest.approx(12.0)
    assert shoes.run_count(conn, old) == 0 and shoes.run_count(conn, new) == 1


def test_clearing_a_runs_shoe_takes_it_off_the_total(conn):
    shoe_id = add_shoe(conn, start="0")
    add_run(conn, 1, "2026-12-01", distance=12000.0)
    shoes.set_run_shoe(conn, 1, shoe_id)
    shoes.set_run_shoe(conn, 1, None)
    assert use_of(conn, shoe_id).km == 0
    assert shoes.shoe_of(conn, 1) is None


def test_the_distance_of_a_run_is_read_when_asked_so_a_garmin_correction_follows(conn):
    shoe_id = add_shoe(conn, start="0")
    add_run(conn, 1, "2026-12-01", distance=10000.0)
    shoes.set_run_shoe(conn, 1, shoe_id)
    conn.execute("UPDATE activities SET distance_m = 10500 WHERE garmin_activity_id = 1")
    assert use_of(conn, shoe_id).km == pytest.approx(10.5)


def test_a_run_missing_from_garmin_still_counts(conn):
    shoe_id = add_shoe(conn, start="0")
    add_run(conn, 1, "2026-12-01", distance=10000.0, missing_from_garmin_at="2026-12-04T06:00:00Z")
    shoes.set_run_shoe(conn, 1, shoe_id)
    assert use_of(conn, shoe_id).km == pytest.approx(10.0)


def test_the_shoes_come_in_use_first_with_the_default_on_top(conn):
    add_shoe(conn, "Zed", default=False)
    add_shoe(conn, "Old", default=False, retired=True)
    add_shoe(conn, "Alpha", default=False)
    add_shoe(conn, "Mid", default=True)
    assert [use.shoe.name for use in shoes.list_uses(conn)] == ["Mid", "Alpha", "Zed", "Old"]


def test_the_share_and_the_nearly_worn_out_line(conn):
    almost = add_shoe(conn, "A", start="584.9", default=False)
    at_line = add_shoe(conn, "B", start="585", default=False)
    over = add_shoe(conn, "C", start="700", default=False)
    retired = add_shoe(conn, "D", start="700", default=False, retired=True)
    assert not use_of(conn, almost).near_limit
    assert use_of(conn, at_line).near_limit  # exactly 90% of 650
    assert use_of(conn, over).near_limit and use_of(conn, over).share > 1
    assert not use_of(conn, retired).near_limit  # retired: nothing to replace
    assert {use.shoe.name for use in shoes.near_limit(conn)} == {"B", "C"}


def test_a_huge_or_unknown_id_is_just_no_shoe(conn):
    assert shoes.get_use(conn, SQLITE_MAX_INT + 1) is None
    assert shoes.get_shoe(conn, 0) is None
    assert shoes.get_shoe(conn, -3) is None
    assert shoes.get_shoe(conn, 999) is None


# ---------------------------------------------------------------- changing and retiring


def form_for(conn, shoe_id, **changes):
    """The edit form as it comes back unchanged, then with `changes` applied."""
    shoe = shoes.get_shoe(conn, shoe_id)
    form = {
        "name": shoe.name,
        "start_km": f"{shoe.start_km:g}",
        "as_of_date": shoe.as_of_date.isoformat(),
        "replace_at_km": f"{shoe.replace_at_km:g}",
    }
    if shoe.is_default:
        form["is_default"] = "1"
    if not shoe.active:
        form["retired"] = "1"
    form.update(changes)
    return {key: value for key, value in form.items() if value is not None}


def test_a_shoe_can_be_corrected(conn):
    shoe_id = add_shoe(conn)
    shoes.update_shoe(
        conn,
        shoe_id,
        form_for(conn, shoe_id, name="Pegasus 41", start_km="410.5", replace_at_km="700"),
        today=TODAY,
    )
    shoe = shoes.get_shoe(conn, shoe_id)
    assert (shoe.name, shoe.start_km, shoe.replace_at_km) == ("Pegasus 41", 410.5, 700.0)


def test_retiring_stops_it_being_the_default_and_records_the_day(conn):
    shoe_id = add_shoe(conn, default=True)
    shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, retired="1"), today=TODAY)
    shoe = shoes.get_shoe(conn, shoe_id)
    assert shoe.retired_on == TODAY and not shoe.is_default
    assert shoes.default_shoe(conn) is None


def test_saving_a_retired_shoe_again_keeps_its_first_retired_date(conn):
    shoe_id = add_shoe(conn)
    shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, retired="1"), today=date(2026, 12, 1))
    shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, name="Renamed"), today=TODAY)
    assert shoes.get_shoe(conn, shoe_id).retired_on == date(2026, 12, 1)


def test_a_shoe_can_be_brought_back(conn):
    shoe_id = add_shoe(conn, retired=True)
    shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, retired=None), today=TODAY)
    assert shoes.get_shoe(conn, shoe_id).active


def test_making_a_shoe_the_default_moves_the_default(conn):
    first = add_shoe(conn, "A", default=True)
    second = add_shoe(conn, "B", default=False)
    shoes.update_shoe(conn, second, form_for(conn, second, is_default="1"), today=TODAY)
    assert shoes.default_shoe(conn).id == second
    assert not shoes.get_shoe(conn, first).is_default


def test_unticking_the_default_leaves_no_default(conn):
    shoe_id = add_shoe(conn, default=True)
    shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, is_default=None), today=TODAY)
    assert shoes.default_shoe(conn) is None


def test_a_rename_to_a_taken_name_is_refused_and_changes_nothing(conn):
    add_shoe(conn, "A", default=False)
    other = add_shoe(conn, "B", default=True)
    with pytest.raises(shoes.ShoeError, match="already a shoe called"):
        shoes.update_shoe(conn, other, form_for(conn, other, name="a", start_km="999"), today=TODAY)
    shoe = shoes.get_shoe(conn, other)
    assert (shoe.name, shoe.start_km, shoe.is_default) == ("B", 400.0, True)


def test_changing_a_shoe_that_is_gone_is_refused(conn):
    with pytest.raises(shoes.ShoeError, match="no longer exists"):
        shoes.update_shoe(conn, 99, {"name": "X", "as_of_date": "2026-12-01"}, today=TODAY)


def test_a_bad_edit_changes_nothing(conn):
    shoe_id = add_shoe(conn)
    with pytest.raises(shoes.ShoeError):
        shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, start_km="abc"), today=TODAY)
    assert shoes.get_shoe(conn, shoe_id).start_km == 400.0


def test_a_shoe_with_no_runs_can_be_deleted(conn):
    shoe_id = add_shoe(conn)
    shoes.delete_shoe(conn, shoe_id)
    assert shoes.get_shoe(conn, shoe_id) is None


def test_a_shoe_with_runs_is_retired_not_deleted(conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, shoe_id)
    with pytest.raises(shoes.ShoeError, match="Retire it instead"):
        shoes.delete_shoe(conn, shoe_id)
    assert shoes.get_shoe(conn, shoe_id) is not None


def test_deleting_a_shoe_that_is_gone_is_refused(conn):
    with pytest.raises(shoes.ShoeError, match="no longer exists"):
        shoes.delete_shoe(conn, 99)


# ---------------------------------------------------------------- the shoe of one run


def test_a_runs_shoe_is_one_row_that_changes(conn):
    first, second = add_shoe(conn, "A", default=False), add_shoe(conn, "B", default=False)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, first)
    shoes.set_run_shoe(conn, 1, second)
    assert shoes.shoe_of(conn, 1) == second
    assert conn.execute("SELECT COUNT(*) FROM activity_shoes").fetchone()[0] == 1


def test_only_a_run_can_have_a_shoe(conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01", type_key="cycling", is_run=0)
    with pytest.raises(shoes.ShoeError, match="only kept for a run"):
        shoes.set_run_shoe(conn, 1, shoe_id)
    with pytest.raises(shoes.ShoeError, match="No such run"):
        shoes.set_run_shoe(conn, 404, shoe_id)


def test_an_unknown_shoe_is_refused(conn):
    add_run(conn, 1, "2026-12-01")
    with pytest.raises(shoes.ShoeError, match="no longer exists"):
        shoes.set_run_shoe(conn, 1, 99)
    with pytest.raises(shoes.ShoeError, match="no longer exists"):
        shoes.set_run_shoe(conn, 1, SQLITE_MAX_INT + 1)


def test_a_retired_shoe_cannot_be_given_to_a_run_but_the_one_it_has_stays(conn):
    shoe_id = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    shoes.set_run_shoe(conn, 1, shoe_id)
    conn.execute(
        "UPDATE shoes SET retired_on = '2026-12-04', is_default = 0 WHERE id = ?", (shoe_id,)
    )
    with pytest.raises(shoes.ShoeError, match="retired"):
        shoes.set_run_shoe(conn, 2, shoe_id)
    shoes.set_run_shoe(conn, 1, shoe_id)  # saving the form again without changing it is fine


@pytest.mark.parametrize(("text", "expected"), [("", None), ("  ", None), (" 3 ", 3), ("12", 12)])
def test_the_choice_from_the_form(text, expected):
    assert shoes.choose_shoe(text) == expected


@pytest.mark.parametrize("text", ["x", "-1", "1.5", "٣", "3; DROP TABLE shoes"])
def test_a_bad_choice_is_refused(text):
    with pytest.raises(shoes.ShoeError, match="Choose a shoe"):
        shoes.choose_shoe(text)


def test_the_names_for_a_page_of_runs(conn):
    pegasus = add_shoe(conn, "Pegasus")
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    shoes.set_run_shoe(conn, 1, pegasus)
    assert shoes.shoe_names(conn, [1, 2]) == {1: "Pegasus"}
    assert shoes.shoe_names(conn, []) == {}


# ---------------------------------------------------------------- how far a shoe had gone at a run


def test_a_runs_shoe_has_gone_its_starting_mileage_plus_the_runs_so_far(conn):
    pegasus = add_shoe(conn, "Pegasus", start="400", as_of="2026-11-30", replace_at="600")
    for number, day in ((1, "2026-12-01"), (2, "2026-12-03"), (3, "2026-12-04")):
        add_run(conn, number, day, distance=10_000.0)
        shoes.set_run_shoe(conn, number, pegasus)
    at = shoes.shoes_at_runs(conn, [1, 2, 3])
    assert [(at[n].name, at[n].km, at[n].replace_at_km) for n in (1, 2, 3)] == [
        ("Pegasus", 410.0, 600.0),
        ("Pegasus", 420.0, 600.0),
        ("Pegasus", 430.0, 600.0),
    ]
    assert use_of(conn, pegasus).km == 430.0  # the last run's figure is the shoe's total today


def test_the_figure_does_not_depend_on_which_runs_are_asked_for(conn):
    pegasus = add_shoe(conn)
    for number, day in ((1, "2026-12-01"), (2, "2026-12-02"), (3, "2026-12-03")):
        add_run(conn, number, day, distance=5_000.0)
        shoes.set_run_shoe(conn, number, pegasus)
    assert shoes.shoes_at_runs(conn, [2])[2].km == 410.0  # not just the runs asked for
    assert shoes.shoes_at_runs(conn, [3])[3].km == 415.0


def test_two_shoes_are_counted_apart(conn):
    first, second = add_shoe(conn, "First", start="100"), add_shoe(conn, "Second", start="200")
    for number, day, shoe in ((1, "2026-12-01", first), (2, "2026-12-02", second),
                              (3, "2026-12-03", first)):  # fmt: skip
        add_run(conn, number, day, distance=10_000.0)
        shoes.set_run_shoe(conn, number, shoe)
    at = shoes.shoes_at_runs(conn, [1, 2, 3])
    assert (at[1].km, at[2].km, at[3].km) == (110.0, 210.0, 120.0)


def test_a_run_in_the_starting_mileage_gets_the_starting_mileage_and_its_date(conn):
    pegasus = add_shoe(conn, as_of="2026-12-02", start="400", replace_at="500")
    add_run(conn, 1, "2026-12-01", distance=10_000.0)
    add_run(conn, 2, "2026-12-02", distance=10_000.0)  # on the as-of date: already counted
    add_run(conn, 3, "2026-12-03", distance=10_000.0)
    for number in (1, 2, 3):
        shoes.set_run_shoe(conn, number, pegasus)
    at = shoes.shoes_at_runs(conn, [1, 2, 3])
    assert (at[1].name, at[1].km, at[1].replace_at_km) == ("Pegasus", 400.0, 500.0)
    assert at[1].as_of == at[2].as_of == date(2026, 12, 2)  # the 400 is for that date
    assert at[2].km == 400.0
    assert (at[3].km, at[3].as_of) == (410.0, None)  # after the date: counted, nothing to qualify


def test_runs_on_one_day_are_counted_in_the_order_they_started(conn):
    pegasus = add_shoe(conn)
    add_run(conn, 7, "2026-12-01", hour=18, distance=3_000.0)
    add_run(conn, 8, "2026-12-01", hour=6, distance=5_000.0)  # the earlier run has the later id
    for number in (7, 8):
        shoes.set_run_shoe(conn, number, pegasus)
    at = shoes.shoes_at_runs(conn, [7, 8])
    assert (at[8].km, at[7].km) == (405.0, 408.0)


def test_two_runs_that_start_at_the_same_moment_are_counted_by_id(conn):
    pegasus = add_shoe(conn)
    add_run(conn, 9, "2026-12-01", hour=7, distance=4_000.0)
    add_run(conn, 3, "2026-12-01", hour=7, distance=6_000.0)
    for number in (9, 3):
        shoes.set_run_shoe(conn, number, pegasus)
    at = shoes.shoes_at_runs(conn, [3, 9])
    assert (at[3].km, at[9].km) == (406.0, 410.0)


def test_a_run_with_no_distance_adds_nothing_to_the_figure_at_a_run(conn):
    pegasus = add_shoe(conn)
    add_run(conn, 1, "2026-12-01", distance=None)
    add_run(conn, 2, "2026-12-02", distance=2_000.0)
    for number in (1, 2):
        shoes.set_run_shoe(conn, number, pegasus)
    at = shoes.shoes_at_runs(conn, [1, 2])
    assert (at[1].km, at[2].km) == (400.0, 402.0)


def test_moving_a_run_to_another_shoe_moves_its_distance_in_every_figure(conn):
    first, second = add_shoe(conn, "First"), add_shoe(conn, "Second", default=False)
    for number, day in ((1, "2026-12-01"), (2, "2026-12-02"), (3, "2026-12-03")):
        add_run(conn, number, day, distance=10_000.0)
        shoes.set_run_shoe(conn, number, first)
    shoes.set_run_shoe(conn, 2, second)  # worn the other pair after all
    at = shoes.shoes_at_runs(conn, [1, 2, 3])
    assert [(at[n].name, at[n].km) for n in (1, 2, 3)] == [
        ("First", 410.0),
        ("Second", 410.0),
        ("First", 420.0),
    ]


def test_only_runs_with_a_shoe_are_given(conn):
    pegasus = add_shoe(conn)
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    shoes.set_run_shoe(conn, 1, pegasus)
    assert set(shoes.shoes_at_runs(conn, [1, 2, 999])) == {1}
    assert shoes.shoes_at_runs(conn, []) == {}


def test_a_retired_shoe_still_gives_its_figures(conn):
    old = add_shoe(conn, "Old")
    add_run(conn, 1, "2026-12-01", distance=10_000.0)
    shoes.set_run_shoe(conn, 1, old)
    conn.execute("UPDATE shoes SET retired_on = '2026-12-03', is_default = 0 WHERE id = ?", (old,))
    conn.commit()
    assert shoes.shoes_at_runs(conn, [1])[1].km == 410.0


# ---------------------------------------------------------------- the box on a run's page


def activity(conn, activity_id):
    return conn.execute(
        "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()


def test_there_is_no_box_until_a_shoe_exists_and_never_for_a_ride(conn):
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-01", type_key="cycling", is_run=0)
    assert shoes.run_shoe(conn, activity(conn, 1)) is None  # no shoes at all
    add_shoe(conn)
    assert shoes.run_shoe(conn, activity(conn, 1)) is not None
    assert shoes.run_shoe(conn, activity(conn, 2)) is None


def test_the_box_offers_the_shoes_in_use_and_the_runs_own_retired_one(conn):
    live = add_shoe(conn, "Live", default=True)
    gone = add_shoe(conn, "Gone", default=False)
    other_gone = add_shoe(conn, "Other", default=False, retired=True)
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    shoes.set_run_shoe(conn, 1, gone)  # in use when the run was done...
    shoes.set_run_shoe(conn, 2, live)
    conn.execute(
        "UPDATE shoes SET retired_on = '2026-12-04' WHERE id = ?", (gone,)
    )  # ...retired since
    box = shoes.run_shoe(conn, activity(conn, 1))
    assert box.choices == [(live, "Live"), (gone, "Gone (retired)")]
    assert box.selected == gone and other_gone not in dict(box.choices)
    assert [name for _, name in shoes.run_shoe(conn, activity(conn, 2)).choices] == ["Live"]


def test_the_box_says_whether_the_run_is_added_to_the_mileage(conn):
    shoe_id = add_shoe(conn, as_of="2026-11-30")
    add_run(conn, 1, "2026-11-30")
    add_run(conn, 2, "2026-12-01")
    add_run(conn, 3, "2026-12-02")
    shoes.set_run_shoe(conn, 1, shoe_id)
    shoes.set_run_shoe(conn, 2, shoe_id)
    assert not shoes.run_shoe(conn, activity(conn, 1)).counted  # already in the start figure
    assert shoes.run_shoe(conn, activity(conn, 2)).counted
    unassigned = shoes.run_shoe(conn, activity(conn, 3))
    assert unassigned.selected is None and unassigned.use is None and not unassigned.counted


# ---------------------------------------------------------------- the default for new runs


def test_new_runs_get_the_default_shoe(conn):
    shoe_id = add_shoe(conn, as_of="2026-11-30")
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    assert shoes.give_default_to_new_runs(conn, [1, 2]) == 2
    assert shoes.shoe_of(conn, 1) == shoes.shoe_of(conn, 2) == shoe_id


def test_runs_on_or_before_the_as_of_date_are_left_alone(conn):
    add_shoe(conn, as_of="2026-11-30")
    add_run(conn, 1, "2026-11-30")
    add_run(conn, 2, "2026-11-01")
    assert shoes.give_default_to_new_runs(conn, [1, 2]) == 0
    assert shoes.shoe_of(conn, 1) is None and shoes.shoe_of(conn, 2) is None


def test_only_runs_get_a_default_shoe(conn):
    add_shoe(conn, as_of="2026-11-30")
    add_run(conn, 1, "2026-12-01", type_key="indoor_cycling", is_run=0)
    assert shoes.give_default_to_new_runs(conn, [1]) == 0
    assert shoes.shoe_of(conn, 1) is None


def test_a_shoe_the_runner_chose_is_never_replaced(conn):
    add_shoe(conn, "Default", default=True)
    chosen = add_shoe(conn, "Chosen", default=False)
    add_run(conn, 1, "2026-12-01")
    shoes.set_run_shoe(conn, 1, chosen)
    assert shoes.give_default_to_new_runs(conn, [1]) == 0
    assert shoes.shoe_of(conn, 1) == chosen


def test_a_second_sync_does_not_change_anything(conn):
    add_shoe(conn, as_of="2026-11-30")
    add_run(conn, 1, "2026-12-01")
    assert shoes.give_default_to_new_runs(conn, [1]) == 1
    assert shoes.give_default_to_new_runs(conn, [1]) == 0


def test_with_no_default_shoe_nothing_is_assigned(conn):
    add_shoe(conn, default=False)
    add_run(conn, 1, "2026-12-01")
    assert shoes.give_default_to_new_runs(conn, [1]) == 0
    assert shoes.give_default_to_new_runs(conn, []) == 0
    assert shoes.shoe_of(conn, 1) is None


def test_a_retired_shoe_is_never_given_to_new_runs(conn):
    shoe_id = add_shoe(conn, default=True)
    shoes.update_shoe(conn, shoe_id, form_for(conn, shoe_id, retired="1"), today=TODAY)
    add_run(conn, 1, "2026-12-04")
    assert shoes.give_default_to_new_runs(conn, [1]) == 0


def test_changing_the_default_does_not_touch_runs_that_already_have_one(conn):
    first = add_shoe(conn, "A", default=True)
    add_run(conn, 1, "2026-12-01")
    add_run(conn, 2, "2026-12-02")
    shoes.give_default_to_new_runs(conn, [1])
    second = add_shoe(conn, "B", default=True)
    shoes.give_default_to_new_runs(conn, [1, 2])
    assert shoes.shoe_of(conn, 1) == first  # the earlier run keeps its shoe
    assert shoes.shoe_of(conn, 2) == second
