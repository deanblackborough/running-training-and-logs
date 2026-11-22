import sqlite3
from datetime import date

import pytest

from conftest import add_activity, type_id
from runlog import enrichment, profile
from runlog.enrichment import (
    EnrichmentError,
    SavedValue,
    build_form,
    create_type,
    editable_types,
    list_types,
    parse_submission,
    save_enrichments,
    update_type,
    watch_feel_to_scale,
    watch_rpe_to_scale,
)

TODAY = date(2026, 11, 22)


def types_by_key(conn):
    return {t.key: t for t in list_types(conn)}


def row(conn, activity_id=1):
    return conn.execute(
        "SELECT * FROM activities WHERE garmin_activity_id = ?", (activity_id,)
    ).fetchone()


def saved_rows(conn, activity_id=1):
    return {
        r["key"]: (r["value_num"], r["value_text"], r["note"])
        for r in conn.execute(
            "SELECT t.key, e.value_num, e.value_text, e.note FROM enrichments e"
            " JOIN enrichment_types t ON t.id = e.type_id WHERE e.activity_id = ?",
            (activity_id,),
        )
    }


def form_for(types, **values):
    """A submitted form: field names are given by type key, like feel='3', feel_note='x'."""
    form = {}
    for key, value in values.items():
        name, _, kind = key.partition("__")
        t = types[name]
        form[f"{'note' if kind == 'note' else 'value'}_{t.id}"] = value
    return form


# ---------------------------------------------------------------- checking what was typed


def test_valid_values_are_accepted(conn):
    types = types_by_key(conn)
    form = form_for(
        types,
        title="  Hill reps by the canal ",
        notes="stiff after sitting all day",
        feel="3",
        feel__note="from km 5",
        rpe="6",
        back="0",
        achilles="10",
    )
    submission = parse_submission(list(types.values()), form)
    assert submission.errors == {}
    assert submission.entries[types["title"].id] == SavedValue(None, "Hill reps by the canal", None)
    assert submission.entries[types["feel"].id] == SavedValue(3.0, None, "from km 5")
    assert submission.entries[types["back"].id] == SavedValue(0.0, None, None)  # 0 is a real value
    assert submission.entries[types["achilles"].id] == SavedValue(10.0, None, None)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("feel", "6", "from 1 to 5"),
        ("feel", "0", "from 1 to 5"),
        ("feel", "-1", "from 1 to 5"),
        ("feel", "3.5", "from 1 to 5"),
        ("feel", "three", "from 1 to 5"),
        ("back", "11", "from 0 to 10"),
        ("title", "x" * 2001, "under 2000"),
    ],
)
def test_bad_values_give_a_message_for_that_field(conn, key, value, message):
    types = types_by_key(conn)
    submission = parse_submission(list(types.values()), form_for(types, **{key: value}))
    assert message in submission.errors[types[key].id]
    assert types[key].id not in submission.entries
    assert submission.typed[types[key].id][0] == value  # kept, so the form can show it again


def test_an_empty_value_means_clear_it(conn):
    types = types_by_key(conn)
    submission = parse_submission(list(types.values()), form_for(types, feel="", notes="   "))
    assert submission.entries == {types["feel"].id: None, types["notes"].id: None}


def test_a_note_without_a_value_is_refused(conn):
    types = types_by_key(conn)
    submission = parse_submission(list(types.values()), form_for(types, feel="", feel__note="hmm"))
    assert "Choose a value first" in submission.errors[types["feel"].id]


def test_a_too_long_note_is_refused(conn):
    types = types_by_key(conn)
    form = form_for(types, feel="3", feel__note="x" * 501)
    assert "under 500" in parse_submission(list(types.values()), form).errors[types["feel"].id]


def test_fields_that_were_not_on_the_form_are_left_alone(conn):
    types = types_by_key(conn)
    submission = parse_submission(list(types.values()), form_for(types, feel="3"))
    assert list(submission.entries) == [types["feel"].id]


def test_unknown_type_ids_in_the_form_are_ignored(conn):
    types = types_by_key(conn)
    form = {"value_9999": "5", "note_9999": "x", **form_for(types, feel="3")}
    submission = parse_submission(list(types.values()), form)
    assert list(submission.entries) == [types["feel"].id]


def test_number_and_bool_types_are_checked(conn):
    for key, kind in (("weather_temp", "number"), ("race_day", "bool")):
        create_type(conn, {"key": key, "label": key, "value_kind": kind})
    types = types_by_key(conn)

    ok = parse_submission(
        list(types.values()),
        form_for(types, weather_temp="-3.5", race_day="1", race_day__note="parkrun"),
    )
    assert ok.entries[types["weather_temp"].id] == SavedValue(-3.5, None, None)
    assert ok.entries[types["race_day"].id] == SavedValue(1.0, None, "parkrun")

    no = parse_submission(list(types.values()), form_for(types, race_day="0"))
    assert no.entries[types["race_day"].id] == SavedValue(0.0, None, None)

    for key, value in (
        ("weather_temp", "warm"),
        ("weather_temp", "nan"),
        ("weather_temp", "inf"),
        ("race_day", "2"),
    ):
        bad = parse_submission(list(types.values()), form_for(types, **{key: value}))
        assert types[key].id in bad.errors, (key, value)


# ---------------------------------------------------------------- saving


def test_values_are_saved_updated_and_cleared(conn):
    add_activity(conn)
    types = types_by_key(conn)

    first = parse_submission(list(types.values()), form_for(types, feel="3", notes="ok", back="2"))
    save_enrichments(conn, 1, first.entries, today=TODAY)
    assert saved_rows(conn) == {
        "feel": (3.0, None, None),
        "notes": (None, "ok", None),
        "back": (2.0, None, None),
    }

    second = parse_submission(
        list(types.values()), form_for(types, feel="4", notes="", back="2", back__note="mild")
    )
    save_enrichments(conn, 1, second.entries, today=TODAY)
    assert saved_rows(conn) == {"feel": (4.0, None, None), "back": (2.0, None, "mild")}


def test_saving_the_same_values_twice_changes_nothing_but_the_timestamp(conn):
    add_activity(conn)
    types = types_by_key(conn)
    entries = parse_submission(list(types.values()), form_for(types, feel="3")).entries
    save_enrichments(conn, 1, entries, today=TODAY)
    save_enrichments(conn, 1, entries, today=TODAY)
    assert conn.execute("SELECT COUNT(*) FROM enrichments").fetchone()[0] == 1


def test_saving_leaves_other_values_and_other_runs_alone(conn):
    add_activity(conn, 1)
    add_activity(conn, 2)
    types = types_by_key(conn)
    save_enrichments(
        conn,
        1,
        parse_submission(list(types.values()), form_for(types, feel="3", back="1")).entries,
        today=TODAY,
    )
    save_enrichments(
        conn,
        2,
        parse_submission(list(types.values()), form_for(types, feel="5")).entries,
        today=TODAY,
    )
    save_enrichments(
        conn,
        1,
        parse_submission(list(types.values()), form_for(types, feel="2")).entries,
        today=TODAY,
    )
    assert saved_rows(conn, 1) == {"feel": (2.0, None, None), "back": (1.0, None, None)}
    assert saved_rows(conn, 2) == {"feel": (5.0, None, None)}


def test_a_failed_save_changes_nothing(conn):
    add_activity(conn)
    types = types_by_key(conn)
    good = parse_submission(list(types.values()), form_for(types, feel="3")).entries
    broken = {**good, 9999: SavedValue(1.0, None, None)}  # no such type: the database refuses it
    with pytest.raises(sqlite3.IntegrityError):
        save_enrichments(conn, 1, broken, today=TODAY)
    assert saved_rows(conn) == {}
    assert profile.get_enrichment_start_date(conn) is None


def test_the_start_date_is_set_by_the_first_save_only(conn):
    add_activity(conn)
    types = types_by_key(conn)
    assert profile.get_enrichment_start_date(conn) is None

    clearing_only = parse_submission(list(types.values()), form_for(types, feel="")).entries
    save_enrichments(conn, 1, clearing_only, today=TODAY)
    assert profile.get_enrichment_start_date(conn) is None  # nothing was actually saved

    entries = parse_submission(list(types.values()), form_for(types, feel="3")).entries
    save_enrichments(conn, 1, entries, today=TODAY)
    assert profile.get_enrichment_start_date(conn) == TODAY
    save_enrichments(conn, 1, entries, today=date(2030, 1, 1))
    assert profile.get_enrichment_start_date(conn) == TODAY  # unchanged


def test_a_start_date_you_chose_is_never_overwritten(conn):
    add_activity(conn)
    profile.set_value(conn, profile.ENRICHMENT_START_DATE, "2026-06-01", "user")
    conn.commit()
    types = types_by_key(conn)
    save_enrichments(
        conn,
        1,
        parse_submission(list(types.values()), form_for(types, feel="3")).entries,
        today=TODAY,
    )
    assert profile.get_enrichment_start_date(conn) == date(2026, 6, 1)


# ---------------------------------------------------------------- the watch's suggestions


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(0, 1), (25, 2), (50, 3), (75, 4), (100, 5), (None, None), (60, 3), (130, 5), (-10, 1)],
)
def test_watch_feel_maps_to_one_to_five(raw, expected):
    assert watch_feel_to_scale(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(10, 1), (40, 4), (100, 10), (None, None), (0, None), (4, None), (130, 10)],
)
def test_watch_rpe_maps_to_one_to_ten(raw, expected):
    assert watch_rpe_to_scale(raw) == expected


# ---------------------------------------------------------------- the form a run is edited with


def field_values(model):
    return {f.type.key: f.value for f in model.fields}


def test_the_form_shows_the_default_types_in_order_and_offers_the_rest(conn):
    add_activity(conn)
    create_type(
        conn,
        {
            "key": "hamstring",
            "label": "Hamstring",
            "value_kind": "scale",
            "scale_min": "0",
            "scale_max": "10",
        },
    )  # not ticked: not shown by default
    model = build_form(conn, row(conn))
    assert [f.type.key for f in model.fields] == [
        "title",
        "notes",
        "feel",
        "rpe",
        "back",
        "achilles",
    ]
    assert [t.key for t in model.addable] == ["hamstring"]


def test_a_saved_value_is_shown_even_for_a_type_not_shown_by_default(conn):
    add_activity(conn)
    create_type(
        conn,
        {
            "key": "hamstring",
            "label": "Hamstring",
            "value_kind": "scale",
            "scale_min": "0",
            "scale_max": "10",
        },
    )
    types = types_by_key(conn)
    entries = parse_submission(list(types.values()), form_for(types, hamstring="4")).entries
    save_enrichments(conn, 1, entries, today=TODAY)
    model = build_form(conn, row(conn))
    assert field_values(model)["hamstring"] == "4"
    assert model.addable == []


def test_saved_values_and_notes_fill_the_form(conn):
    add_activity(conn)
    types = types_by_key(conn)
    entries = parse_submission(
        list(types.values()), form_for(types, title="Hill reps", feel="3", feel__note="from km 5")
    ).entries
    save_enrichments(conn, 1, entries, today=TODAY)
    fields = {f.type.key: f for f in build_form(conn, row(conn)).fields}
    assert fields["title"].value == "Hill reps"
    assert (fields["feel"].value, fields["feel"].note) == ("3", "from km 5")
    assert fields["rpe"].value == ""


def test_the_watch_suggests_feel_and_rpe_until_you_save(conn):
    add_activity(conn)
    conn.execute("UPDATE activities SET watch_feel = 50, watch_rpe = 40")
    conn.commit()
    fields = {f.type.key: f for f in build_form(conn, row(conn)).fields}
    assert (fields["feel"].value, fields["feel"].from_watch) == ("3", True)
    assert (fields["rpe"].value, fields["rpe"].from_watch) == ("4", True)
    assert fields["back"].from_watch is False

    types = types_by_key(conn)
    entries = parse_submission(list(types.values()), form_for(types, feel="5")).entries
    save_enrichments(conn, 1, entries, today=TODAY)
    fields = {f.type.key: f for f in build_form(conn, row(conn)).fields}
    assert (fields["feel"].value, fields["feel"].from_watch) == ("5", False)  # your value wins
    assert fields["rpe"].from_watch is True  # still only a suggestion


def test_a_cleared_field_is_not_refilled_by_the_watch_after_a_failed_save(conn):
    add_activity(conn)
    conn.execute("UPDATE activities SET watch_feel = 50")
    conn.commit()
    types = types_by_key(conn)
    submission = parse_submission(list(types.values()), form_for(types, feel="", back="99"))
    fields = {f.type.key: f for f in build_form(conn, row(conn), submission).fields}
    assert (fields["feel"].value, fields["feel"].from_watch) == ("", False)
    assert fields["back"].error and fields["back"].value == "99"


def test_a_suggestion_outside_the_types_scale_is_ignored(conn):
    add_activity(conn)
    conn.execute("UPDATE activities SET watch_rpe = 100")  # would be 10
    conn.execute("UPDATE enrichment_types SET scale_max = 5 WHERE key = 'rpe'")
    conn.commit()
    fields = {f.type.key: f for f in build_form(conn, row(conn)).fields}
    assert fields["rpe"].value == ""


def test_a_retired_type_is_hidden_unless_the_run_has_a_value_for_it(conn):
    add_activity(conn, 1)
    add_activity(conn, 2)
    types = types_by_key(conn)
    save_enrichments(
        conn,
        1,
        parse_submission(list(types.values()), form_for(types, back="3")).entries,
        today=TODAY,
    )
    update_type(
        conn,
        types["back"].id,
        {
            "label": "Back",
            "scale_min": "0",
            "scale_max": "10",
            "show_by_default": "1",
            "sort_order": "50",
        },
    )  # 'active' not ticked: retired

    with_value = {f.type.key: f for f in build_form(conn, row(conn, 1)).fields}
    assert with_value["back"].retired and with_value["back"].value == "3"
    without_value = [f.type.key for f in build_form(conn, row(conn, 2)).fields]
    assert "back" not in without_value
    assert "back" in [t.key for t in editable_types(conn, 1)]
    assert "back" not in [t.key for t in editable_types(conn, 2)]


# ---------------------------------------------------------------- managing types


def new_type(**overrides):
    form = {"key": "hamstring", "label": "Hamstring", "value_kind": "scale", "scale_min": "0",
            "scale_max": "10", "scale_hint": "0 = no pain", "show_by_default": "1"}  # fmt: skip
    form.update(overrides)
    return form


def test_a_new_type_can_be_added_and_is_listed_last(conn):
    new_id = create_type(conn, new_type())
    created = enrichment.get_type(conn, new_id)
    assert (created.key, created.label, created.value_kind) == ("hamstring", "Hamstring", "scale")
    assert (created.scale_min, created.scale_max, created.scale_hint) == (0, 10, "0 = no pain")
    assert created.show_by_default and created.active
    assert list_types(conn)[-1].id == new_id
    assert created.sort_order == 70  # the seed types go up to 60


def test_the_key_is_lowercased_and_trimmed(conn):
    new_id = create_type(conn, new_type(key="  Sleep_Quality "))
    assert enrichment.get_type(conn, new_id).key == "sleep_quality"


@pytest.mark.parametrize("bad_key", ["", "Two Words", "2fast", "bad-key", "x" * 41, "naïve"])
def test_bad_keys_are_refused(conn, bad_key):
    with pytest.raises(EnrichmentError, match="key"):
        create_type(conn, new_type(key=bad_key))


def test_a_duplicate_key_is_refused(conn):
    with pytest.raises(EnrichmentError, match="already a type with the key 'feel'"):
        create_type(conn, new_type(key="feel"))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"label": ""}, "name"),
        ({"label": "x" * 41}, "name"),
        ({"value_kind": "colour"}, "kind"),
        ({"scale_min": "5", "scale_max": "5"}, "bigger"),
        ({"scale_min": "9", "scale_max": "1"}, "bigger"),
        ({"scale_min": "", "scale_max": "10"}, "lowest and a highest"),
        ({"scale_min": "a", "scale_max": "10"}, "lowest and a highest"),
        ({"scale_min": "0", "scale_max": "100"}, "at most 100"),
        ({"scale_hint": "x" * 121}, "hint"),
        ({"sort_order": "soon"}, "order"),
    ],
)
def test_bad_type_definitions_are_refused(conn, overrides, message):
    with pytest.raises(EnrichmentError, match=message):
        create_type(conn, new_type(**overrides))
    assert len(list_types(conn)) == 6  # nothing was added


def test_scale_settings_are_ignored_for_other_kinds(conn):
    new_id = create_type(
        conn, new_type(key="temp", value_kind="number", scale_min="x", scale_max="")
    )
    created = enrichment.get_type(conn, new_id)
    assert (created.scale_min, created.scale_max) == (None, None)


def test_a_type_without_data_can_change_everything_but_key_and_kind(conn):
    new_id = create_type(conn, new_type())
    update_type(
        conn,
        new_id,
        {
            "label": "Hammy",
            "scale_min": "1",
            "scale_max": "5",
            "scale_hint": "1 = fine",
            "sort_order": "5",
            "active": "1",
        },
    )
    changed = enrichment.get_type(conn, new_id)
    assert (changed.key, changed.value_kind) == ("hamstring", "scale")
    assert (changed.label, changed.scale_min, changed.scale_max, changed.scale_hint) == (
        "Hammy",
        1,
        5,
        "1 = fine",
    )
    assert (changed.sort_order, changed.active, changed.show_by_default) == (5, True, False)


def test_the_scale_is_locked_once_a_run_has_a_value(conn):
    add_activity(conn)
    types = types_by_key(conn)
    save_enrichments(
        conn,
        1,
        parse_submission(list(types.values()), form_for(types, back="3")).entries,
        today=TODAY,
    )
    keep = {
        "label": "Back",
        "scale_hint": "0 = no pain",
        "show_by_default": "1",
        "active": "1",
        "sort_order": "50",
    }

    with pytest.raises(EnrichmentError, match="can't change once runs have values"):
        update_type(conn, types["back"].id, {**keep, "scale_min": "0", "scale_max": "5"})
    assert enrichment.get_type(conn, types["back"].id).scale_max == 10

    # the same scale, with other changes, is fine
    update_type(
        conn, types["back"].id, {**keep, "label": "Lower back", "scale_min": "0", "scale_max": "10"}
    )
    assert enrichment.get_type(conn, types["back"].id).label == "Lower back"


def test_a_missing_type_cannot_be_updated(conn):
    with pytest.raises(EnrichmentError, match="no longer exists"):
        update_type(conn, 9999, {"label": "x"})


def test_retiring_a_type_keeps_its_data(conn):
    add_activity(conn)
    types = types_by_key(conn)
    save_enrichments(
        conn,
        1,
        parse_submission(list(types.values()), form_for(types, back="3")).entries,
        today=TODAY,
    )
    update_type(conn, types["back"].id, {"label": "Back", "scale_min": "0", "scale_max": "10"})
    assert enrichment.get_type(conn, types["back"].id).active is False
    assert saved_rows(conn) == {"back": (3.0, None, None)}
    assert enrichment.type_use_counts(conn) == {type_id(conn, "back"): 1}
