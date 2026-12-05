"""Which runs get a shoe when a sync brings them in, and what never does. Every value is made up."""

from datetime import date, timedelta

import pytest

from fit_factory import lap, make_fit_zip
from runlog import shoes
from runlog.cli import main
from runlog.sync.backfill import run_backfill
from runlog.sync.runner import run_sync
from sync_helpers import source_with, summary

TODAY = date(2026, 11, 22)


def days_ago(number):
    return TODAY - timedelta(days=number)


def add_shoe(conn, name="Pegasus", *, as_of="2026-11-01", default=True):
    form = {"name": name, "start_km": "100", "as_of_date": as_of}
    if default:
        form["is_default"] = "1"
    return shoes.create_shoe(conn, form, today=TODAY)


def shoe_of(conn, activity_id):
    return shoes.shoe_of(conn, activity_id)


def test_a_run_the_sync_brings_in_gets_the_default_shoe(conn, keyed, garmin):
    shoe_id = add_shoe(conn)
    garmin(source_with(summary(11, days_ago(2)), summary(12, days_ago(1))))
    assert run_sync(keyed, today=TODAY).status == "ok"
    assert shoe_of(conn, 11) == shoe_of(conn, 12) == shoe_id


def test_other_activities_do_not_get_a_shoe(conn, keyed, garmin):
    add_shoe(conn)
    garmin(source_with(summary(11, days_ago(2), type_key="indoor_cycling")))
    run_sync(keyed, today=TODAY)
    assert shoe_of(conn, 11) is None


def test_a_run_before_the_as_of_date_gets_none(conn, keyed, garmin):
    add_shoe(conn, as_of=days_ago(2).isoformat())
    garmin(
        source_with(summary(11, days_ago(3)), summary(12, days_ago(2)), summary(13, days_ago(1)))
    )
    run_sync(keyed, today=TODAY)
    assert (shoe_of(conn, 11), shoe_of(conn, 12)) == (None, None)  # in the starting mileage already
    assert shoe_of(conn, 13) is not None


def test_with_no_default_shoe_a_run_gets_none(conn, keyed, garmin):
    add_shoe(conn, default=False)
    garmin(source_with(summary(11, days_ago(2))))
    run_sync(keyed, today=TODAY)
    assert shoe_of(conn, 11) is None


def test_with_no_shoes_at_all_a_sync_is_just_a_sync(conn, keyed, garmin):
    garmin(source_with(summary(11, days_ago(2))))
    assert run_sync(keyed, today=TODAY).status == "ok"
    assert conn.execute("SELECT COUNT(*) FROM activity_shoes").fetchone()[0] == 0


def test_a_run_that_was_already_here_does_not_get_the_shoe_later(conn, keyed, garmin):
    garmin(source_with(summary(11, days_ago(2))))
    run_sync(keyed, today=TODAY)  # the run arrives before there is any shoe
    add_shoe(conn)
    run_sync(keyed, today=TODAY)  # it is listed again, but it is not new
    assert shoe_of(conn, 11) is None


def test_a_shoe_you_chose_is_never_changed_by_a_later_sync(conn, keyed, garmin):
    default = add_shoe(conn, "Default")
    chosen = add_shoe(conn, "Chosen", default=False)
    garmin(source_with(summary(11, days_ago(2))))
    run_sync(keyed, today=TODAY)
    assert shoe_of(conn, 11) == default
    shoes.set_run_shoe(conn, 11, chosen)  # worn something else
    for _ in range(2):
        run_sync(keyed, today=TODAY)
    assert shoe_of(conn, 11) == chosen


def test_a_run_you_cleared_is_not_given_the_shoe_again(conn, keyed, garmin):
    add_shoe(conn)
    garmin(source_with(summary(11, days_ago(2))))
    run_sync(keyed, today=TODAY)
    shoes.set_run_shoe(conn, 11, None)
    run_sync(keyed, today=TODAY)
    assert shoe_of(conn, 11) is None


def test_the_default_is_the_one_there_is_when_the_run_arrives(conn, keyed, garmin):
    first = add_shoe(conn, "First")
    source = source_with(summary(11, days_ago(3)))
    garmin(source)
    run_sync(keyed, today=TODAY)
    second = add_shoe(conn, "Second")  # the default changes
    source.activities.append(summary(12, days_ago(1)))
    source.files[12] = make_fit_zip([lap(), lap()])
    run_sync(keyed, today=TODAY)
    assert shoe_of(conn, 11) == first
    assert shoe_of(conn, 12) == second


@pytest.mark.parametrize("how", ["parse", "backfill"])
def test_parse_and_backfill_never_choose_a_shoe(conn, keyed, garmin, how):
    garmin(source_with(summary(11, days_ago(2))))
    run_sync(keyed, today=TODAY)  # the raw files are saved, with no shoe set up yet
    add_shoe(conn)
    conn.execute("DELETE FROM activities WHERE garmin_activity_id = 11")  # as if never parsed
    conn.commit()
    if how == "parse":
        assert main(["parse"]) == 0
    else:
        assert run_backfill(keyed, today=TODAY, wellness_days=0).status == "ok"
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1  # it is back...
    assert shoe_of(conn, 11) is None  # ...and still no shoe: only a sync gives one
