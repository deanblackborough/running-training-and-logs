import json

import pytest

from fakes import make_full_summary
from runlog import profile
from runlog.profile import ProfileError, get_phase, save_about, save_athlete
from runlog.raw_store import RawStore
from runlog.sync.parse import apply_heart_rate_zones, parse_all, profile_values

# The shape Garmin sends (Phase 0), with made-up numbers.
ZONES = {
    "trainingMethod": "HR_RESERVE",
    "restingHeartRateUsed": 50,
    "lactateThresholdHeartRateUsed": 170,
    "zone1Floor": 110,
    "zone2Floor": 130,
    "zone3Floor": 145,
    "zone4Floor": 160,
    "zone5Floor": 175,
    "maxHeartRateUsed": 190,
    "restingHrAutoUpdateUsed": False,
    "sport": "DEFAULT",
}


def values(conn):
    return {
        r["key"]: (r["value"], r["source"])
        for r in conn.execute("SELECT key, value, source FROM profile")
    }


# ---------------------------------------------------------------- reading Garmin's zones


def test_garmins_zones_map_to_profile_values():
    assert profile_values(ZONES) == {
        "max_hr": "190",
        "lthr": "170",
        "resting_hr": "50",
        "hr_zone1_floor": "110",
        "hr_zone2_floor": "130",
        "hr_zone3_floor": "145",
        "hr_zone4_floor": "160",
        "hr_zone5_floor": "175",
        "hr_zone_method": "HR_RESERVE",
    }


def test_missing_and_absurd_values_are_left_out():
    odd = {"maxHeartRateUsed": 1000, "lactateThresholdHeartRateUsed": 5, "restingHeartRateUsed": "fast",
           "zone1Floor": True, "zone2Floor": None, "zone3Floor": 145.4, "trainingMethod": ""}  # fmt: skip
    assert profile_values(odd) == {"hr_zone3_floor": "145"}
    assert profile_values({}) == {}


# ---------------------------------------------------------------- Garmin's values versus yours


def test_a_garmin_value_is_saved_and_the_source_is_recorded(conn):
    assert profile.set_from_garmin(conn, "max_hr", "190") is True
    assert values(conn)["max_hr"] == ("190", "garmin")


def test_the_same_garmin_value_again_writes_nothing_not_even_the_timestamp(conn):
    profile.set_from_garmin(conn, "max_hr", "190")
    conn.execute("UPDATE profile SET updated_at = '2020-01-01T00:00:00Z'")
    conn.commit()
    assert profile.set_from_garmin(conn, "max_hr", "190") is False
    assert conn.execute("SELECT updated_at FROM profile").fetchone()[0] == "2020-01-01T00:00:00Z"


def test_a_changed_garmin_value_replaces_the_old_one(conn):
    profile.set_from_garmin(conn, "lthr", "156")
    assert profile.set_from_garmin(conn, "lthr", "158") is True
    assert values(conn)["lthr"] == ("158", "garmin")


def test_a_value_you_set_is_never_overwritten_by_garmin(conn):
    profile.set_value(conn, "max_hr", "185", "user")
    assert profile.set_from_garmin(conn, "max_hr", "190") is False
    assert values(conn)["max_hr"] == ("185", "user")


def test_forgetting_your_values_lets_garmins_back_in(conn):
    profile.set_value(conn, "max_hr", "185", "user")
    profile.set_value(conn, "lthr", "160", "garmin")
    assert profile.delete_user_values(conn, ["max_hr", "lthr"]) == 1  # only the one you typed
    assert profile.set_from_garmin(conn, "max_hr", "190") is True
    assert values(conn) == {"max_hr": ("190", "garmin"), "lthr": ("160", "garmin")}


# ---------------------------------------------------------------- the athlete form


def test_numbers_you_type_become_yours(conn):
    save_athlete(
        conn, {"max_hr": "185", "lthr": "160", "hr_zone1_floor": "100", "hr_zone2_floor": "120"}
    )
    assert values(conn) == {
        "max_hr": ("185", "user"),
        "lthr": ("160", "user"),
        "hr_zone1_floor": ("100", "user"),
        "hr_zone2_floor": ("120", "user"),
    }


def test_resubmitting_what_garmin_gave_leaves_it_as_garmins(conn):
    profile.set_from_garmin(conn, "max_hr", "190")
    save_athlete(conn, {"max_hr": "190"})  # an unchanged form, as when only the notes were edited
    assert values(conn)["max_hr"] == ("190", "garmin")


def test_a_blank_number_leaves_the_value_alone(conn):
    profile.set_from_garmin(conn, "max_hr", "190")
    save_athlete(conn, {"max_hr": "  "})
    assert values(conn)["max_hr"] == ("190", "garmin")


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"max_hr": "fast"}, "Max heart rate: enter a whole number"),
        ({"max_hr": "185.5"}, "Max heart rate: enter a whole number"),
        ({"max_hr": "-5"}, "Max heart rate: enter a whole number"),
        ({"resting_hr": "29"}, "between 30 and 250"),
        ({"max_hr": "251"}, "between 30 and 250"),
        ({"hr_zone1_floor": "120", "hr_zone2_floor": "110"}, "zones must start higher and higher"),
        ({"hr_zone1_floor": "120", "hr_zone2_floor": "120"}, "zones must start higher and higher"),
        ({"max_hr": "150", "lthr": "160"}, "Max heart rate should be higher"),
        ({"data_notes": "x" * 2001}, "under 2000 characters"),
    ],
)
def test_bad_numbers_are_refused_and_nothing_is_saved(conn, form, message):
    with pytest.raises(ProfileError, match=message):
        save_athlete(conn, {"lthr": "140", **form} if "max_hr" in form else form)
    assert values(conn) == {}


def test_the_zones_are_checked_against_the_ones_already_saved(conn):
    profile.set_from_garmin(conn, "hr_zone2_floor", "130")
    with pytest.raises(ProfileError, match="zones must start higher"):
        save_athlete(conn, {"hr_zone1_floor": "140"})  # above the saved zone 2
    save_athlete(conn, {"hr_zone1_floor": "110"})  # fine


def test_the_data_notes_are_saved_and_can_be_cleared(conn):
    save_athlete(conn, {"data_notes": "  From 2026-11-22 my watch records 3D distance.  "})
    assert values(conn)["data_notes"] == ("From 2026-11-22 my watch records 3D distance.", "user")
    save_athlete(conn, {"data_notes": ""})
    assert "data_notes" not in values(conn)


# ---------------------------------------------------------------- about you and your training (D24, D26)

ABOUT_KEYS = ("about_me", "phase_base", "phase_block", "current_phase")


def about_values(conn):
    return {key: value for key, value in values(conn).items() if key in ABOUT_KEYS}


def test_nothing_is_known_about_a_phase_until_the_form_is_saved(conn):
    assert get_phase(conn) is None
    assert about_values(conn) == {}


def test_the_texts_and_the_phase_are_saved_as_the_runners_own(conn):
    save_about(conn, {"about_me": "  Goals and history.\nMore.  ", "phase_base": "Easy running.",
                      "phase_block": "A speed session.", "in_block": "1"})  # fmt: skip
    assert about_values(conn) == {
        "about_me": ("Goals and history.\nMore.", "user"),  # stripped, line breaks kept
        "phase_base": ("Easy running.", "user"),
        "phase_block": ("A speed session.", "user"),
        "current_phase": ("block", "user"),
    }
    assert get_phase(conn) == "block"


def test_an_unticked_box_means_base_building_and_ticked_means_a_training_block(conn):
    save_about(conn, {"about_me": "x"})
    assert get_phase(conn) == "base"
    save_about(conn, {"about_me": "x", "in_block": "on"})
    assert get_phase(conn) == "block"
    save_about(conn, {"about_me": "x"})  # the box is simply missing from the post when unticked
    assert get_phase(conn) == "base"


def test_the_first_save_is_what_gives_the_runner_a_phase_even_with_nothing_typed(conn):
    save_about(conn, {})
    assert get_phase(conn) == "base" and about_values(conn) == {"current_phase": ("base", "user")}


def test_a_blank_text_clears_that_value_and_the_others_stay(conn):
    save_about(conn, {"about_me": "Goals.", "phase_base": "Easy.", "phase_block": "Hard."})
    save_about(conn, {"about_me": "   ", "phase_base": "Easy.", "phase_block": ""})
    assert about_values(conn) == {
        "phase_base": ("Easy.", "user"),
        "current_phase": ("base", "user"),
    }


def test_windows_line_endings_are_stored_as_plain_line_breaks(conn):
    save_about(conn, {"about_me": "one\r\ntwo\r\nthree"})
    assert values(conn)["about_me"][0] == "one\ntwo\nthree"


@pytest.mark.parametrize(
    ("field", "label"),
    [("about_me", "About me and my goals"), ("phase_base", "Base building"),
     ("phase_block", "A training block")],
)  # fmt: skip
def test_a_text_that_is_too_long_is_refused_and_nothing_at_all_is_saved(conn, field, label):
    save_about(conn, {"about_me": "kept", "in_block": "1"})
    before = about_values(conn)
    with pytest.raises(ProfileError, match=f"{label}: keep it under 2000 characters"):
        save_about(conn, {"about_me": "changed", "phase_base": "new", field: "x" * 2001})
    assert about_values(conn) == before  # not even the texts that were fine, or the phase


def test_exactly_two_thousand_characters_is_allowed(conn):
    save_about(conn, {"about_me": "x" * 2000})
    assert len(values(conn)["about_me"][0]) == 2000


def test_a_phase_value_that_is_not_base_or_block_reads_as_not_set(conn):
    profile.set_value(conn, "current_phase", "tapering", "user")
    assert get_phase(conn) is None


def test_saving_about_you_leaves_the_heart_rate_numbers_and_the_data_notes_alone(conn):
    save_athlete(conn, {"max_hr": "185", "data_notes": "a data note"})
    save_about(conn, {"about_me": "Goals."})
    assert (
        values(conn)["max_hr"] == ("185", "user") and values(conn)["data_notes"][0] == "a data note"
    )


def test_saving_the_athlete_form_leaves_about_you_alone(conn):
    save_about(conn, {"about_me": "Goals.", "in_block": "1"})
    save_athlete(conn, {"max_hr": "185", "data_notes": ""})
    assert values(conn)["about_me"][0] == "Goals." and get_phase(conn) == "block"


def test_a_value_you_typed_is_never_replaced_by_anything_garmin_sends(conn):
    save_about(conn, {"about_me": "Goals."})
    profile.set_from_garmin(conn, "about_me", "from garmin?")  # it would never, but if it did
    assert values(conn)["about_me"] == ("Goals.", "user")


# ---------------------------------------------------------------- the raw file and parse


def test_applying_the_saved_zones_writes_each_value_once(conn, tmp_path):
    store = RawStore(tmp_path / "raw")
    assert apply_heart_rate_zones(conn, store) == 0  # nothing fetched yet
    store.save_profile_data("heart_rate_zones", ZONES)
    assert apply_heart_rate_zones(conn, store) == 9
    assert apply_heart_rate_zones(conn, store) == 0  # nothing changed
    assert values(conn)["lthr"] == ("170", "garmin")


def test_parse_fills_the_profile_without_touching_values_you_set(conn, tmp_path):
    store = RawStore(tmp_path / "raw")
    store.save_activity_summary(11, make_full_summary(11, type_key="walking"))
    store.save_profile_data("heart_rate_zones", ZONES)
    profile.set_value(conn, "max_hr", "185", "user")
    conn.commit()
    result = parse_all(conn, store)
    assert result.failures == [] and result.profile_values == 8
    assert values(conn)["max_hr"] == ("185", "user")
    assert values(conn)["resting_hr"] == ("50", "garmin")
    assert parse_all(conn, store).profile_values == 0  # parsing again changes nothing


def test_a_broken_zones_file_is_reported_and_the_rest_still_parses(conn, tmp_path):
    store = RawStore(tmp_path / "raw")
    store.save_activity_summary(11, make_full_summary(11, type_key="walking"))
    store.profile_path("heart_rate_zones").parent.mkdir(parents=True)
    store.profile_path("heart_rate_zones").write_text(json.dumps([1, 2]), encoding="utf-8")
    result = parse_all(conn, store)
    assert result.activities == 1
    assert len(result.failures) == 1 and "heart rate zones" in result.failures[0]
