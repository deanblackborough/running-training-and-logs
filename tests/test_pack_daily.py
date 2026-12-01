"""Day by day: the last days one by one, so a rest day can be told from a missing export (M11).

A reader of a real pack saw 23 Nov (a day off) and 29 and 30 Nov with nothing, and could not tell
whether the two days were missing from the export. Every value here is made up.
"""

import json
from datetime import date

from runlog.export import build_pack, render_json, render_markdown
from seed import add_run, add_wellness

TODAY = date(2026, 12, 1)  # a Tuesday

STEPS = {
    "2026-11-18": 1751, "2026-11-19": 8805, "2026-11-20": 20113, "2026-11-21": 24410,
    "2026-11-22": 9458, "2026-11-23": 3616, "2026-11-24": 14861, "2026-11-25": 1331,
    "2026-11-26": 4877, "2026-11-27": 10211, "2026-11-28": 15873, "2026-11-29": 7351,
    "2026-11-30": 2629, "2026-12-01": 9168,
}  # fmt: skip


def pack_of(conn, **choice):
    return build_pack(conn, today=TODAY, **(choice or {"weeks": 1}))


def daily_of(conn, **choice):
    return pack_of(conn, **choice).daily


def the_reported_fortnight(conn):
    """Runs on 19-22, 24, 27 and 28 Nov and today, rides on 18, 25 and 26 Nov, the watch every day.

    23 Nov was a day off and 29 and 30 Nov had nothing: all three have steps.
    """
    for number, day in enumerate(
        ("2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22", "2026-11-24", "2026-11-27",
         "2026-11-28", "2026-12-01"),
        start=1,
    ):  # fmt: skip
        add_run(conn, number, day, distance=7460.0 if day == "2026-11-24" else 8000.0)
    for number, day in enumerate(("2026-11-18", "2026-11-25", "2026-11-26"), start=20):
        add_run(conn, number, day, type_key="indoor_cycling", is_run=0, distance=0.0,
                duration=1207.0)  # fmt: skip
    for day, steps in STEPS.items():
        add_wellness(conn, day, steps=steps)


def lines_of(conn, **choice):
    text = render_markdown(pack_of(conn, **choice))
    block = text.split("## Day by day\n")[1].split("\n\n")[0]
    return block.splitlines()


# ---------------------------------------------------------------- the days one by one


def test_the_last_14_days_are_listed_oldest_first_counted_back_from_today(conn):
    the_reported_fortnight(conn)
    days = daily_of(conn).days
    assert len(days) == 14
    assert (days[0].date, days[-1].date) == ("2026-11-18", "2026-12-01")
    assert [d.date for d in days] == sorted(d.date for d in days)


def test_a_day_off_with_the_watch_synced_is_nothing_recorded_and_has_its_steps(conn):
    the_reported_fortnight(conn)
    lines = lines_of(conn)
    assert "- Mon 2026-11-23: nothing recorded · 3,616 steps" in lines
    assert "- Sun 2026-11-29: nothing recorded · 7,351 steps" in lines
    assert "- Mon 2026-11-30: nothing recorded · 2,629 steps" in lines


def test_a_day_with_something_says_what_and_its_steps(conn):
    the_reported_fortnight(conn)
    lines = lines_of(conn)
    assert "- Tue 2026-11-24: running 7.46 km · 14,861 steps" in lines
    assert "- Wed 2026-11-25: indoor cycling 20:07 · 1,331 steps" in lines


def test_today_has_its_steps_so_far(conn):
    the_reported_fortnight(conn)
    assert "- Tue 2026-12-01: running 8.00 km · 9,168 steps so far" in lines_of(conn)


def test_today_with_nothing_yet_says_so(conn):
    the_reported_fortnight(conn)
    conn.execute("DELETE FROM activities WHERE local_date = '2026-12-01'")
    conn.commit()
    assert "- Tue 2026-12-01: nothing recorded yet · 9,168 steps so far" in lines_of(conn)


def test_several_activities_on_a_day_are_all_named(conn):
    add_run(conn, 1, "2026-11-30", distance=5000.0)
    add_run(conn, 2, "2026-11-30", hour=17, type_key="walking", is_run=0, distance=3000.0,
            duration=1800.0)  # fmt: skip
    add_wellness(conn, "2026-11-30", steps=9000)
    assert "- Mon 2026-11-30: running 5.00 km, walking 30:00 · 9,000 steps" in lines_of(conn)


def test_a_day_with_nothing_at_all_is_no_data_held_not_a_rest_day(conn):
    the_reported_fortnight(conn)
    conn.execute("DELETE FROM wellness_daily WHERE date = '2026-11-30'")
    conn.commit()
    assert "- Mon 2026-11-30: no data held" in lines_of(conn)
    daily = daily_of(conn)
    assert (daily.nothing_recorded_days, daily.no_data_days) == (2, 1)


def test_a_watch_row_with_no_figures_is_not_proof_the_watch_synced(conn):
    the_reported_fortnight(conn)
    conn.execute("DELETE FROM wellness_daily WHERE date = '2026-11-30'")
    conn.execute("INSERT INTO wellness_daily (date) VALUES ('2026-11-30')")
    conn.commit()
    assert "- Mon 2026-11-30: no data held" in lines_of(conn)


def test_a_day_with_a_watch_row_but_no_steps_is_still_nothing_recorded(conn):
    the_reported_fortnight(conn)
    conn.execute("UPDATE wellness_daily SET steps = NULL WHERE date = '2026-11-30'")
    conn.commit()
    assert "- Mon 2026-11-30: nothing recorded" in lines_of(conn)  # and no steps to give


def test_days_before_the_app_held_anything_are_not_listed(conn):
    add_run(conn, 1, "2026-11-27")
    add_wellness(conn, "2026-11-28", steps=500)
    days = daily_of(conn).days
    assert (days[0].date, len(days)) == ("2026-11-27", 5)


def test_a_log_with_nothing_has_no_days_and_says_so(conn):
    daily = daily_of(conn)
    assert (daily.days, daily.longest_idle, daily.last_run) == ([], None, None)
    assert lines_of(conn) == ["Nothing is held yet, so there is no day to list."]


def test_the_days_do_not_depend_on_the_window(conn):
    the_reported_fortnight(conn)
    first = [d.date for d in daily_of(conn, last=1).days]
    assert first == [d.date for d in daily_of(conn, weeks=1).days] == [d.date for d in daily_of(
        conn, since=date(2026, 11, 25)).days]  # fmt: skip


# ---------------------------------------------------------------- the longest idle stretch


def test_the_longest_stretch_with_no_activity_is_found(conn):
    the_reported_fortnight(conn)
    idle = daily_of(conn).longest_idle
    assert (idle.first_day, idle.last_day, idle.days, idle.ongoing) == (
        "2026-11-29", "2026-11-30", 2, False,
    )  # fmt: skip
    assert (
        "Longest stretch with no activity of any kind in the last 14 days: 2 days"
        " (Sun 2026-11-29 to Mon 2026-11-30)."
    ) in lines_of(conn)


def test_a_ride_or_a_walk_breaks_a_stretch_as_much_as_a_run(conn):
    for day in ("2026-11-24", "2026-11-28"):
        add_wellness(conn, day, steps=1000)
    add_run(conn, 1, "2026-11-24")
    add_run(conn, 2, "2026-11-26", type_key="walking", is_run=0, distance=2000.0, duration=900.0)
    add_run(conn, 3, "2026-11-28")
    idle = daily_of(conn).longest_idle
    assert idle.days == 3  # 29 Nov to 1 Dec, not the single days around the walk on the 26th
    assert (idle.first_day, idle.last_day) == ("2026-11-29", "2026-12-01")


def test_a_tie_goes_to_the_latest_stretch(conn):
    for number, day in enumerate(("2026-11-20", "2026-11-23", "2026-11-26", "2026-11-29"), start=1):
        add_run(conn, number, day)  # four stretches of two days each: 21-22, 24-25, 27-28, 30-1
    idle = daily_of(conn).longest_idle
    assert (idle.first_day, idle.last_day, idle.days) == ("2026-11-30", "2026-12-01", 2)


def test_a_stretch_that_reaches_today_is_marked_still_going(conn):
    add_run(conn, 1, "2026-11-27")
    idle = daily_of(conn).longest_idle
    assert (idle.first_day, idle.last_day, idle.days, idle.ongoing) == (
        "2026-11-28", "2026-12-01", 4, True,
    )  # fmt: skip
    assert any("(Sat 2026-11-28 to Tue 2026-12-01, still going)" in line for line in lines_of(conn))


def test_one_idle_day_is_named_once(conn):
    add_run(conn, 1, "2026-11-29")
    add_run(conn, 2, "2026-12-01")
    add_wellness(conn, "2026-11-30", steps=300)
    assert any("1 day (Mon 2026-11-30)." in line for line in lines_of(conn))


def test_the_stretch_is_looked_for_over_28_days_not_only_the_14_listed(conn):
    add_run(conn, 1, "2026-11-04")
    add_run(conn, 2, "2026-11-12")  # 7 idle days in between: 5 to 11 Nov, before the listed days
    for day in range(13, 31):
        add_run(conn, 100 + day, f"2026-11-{day:02d}")
    add_run(conn, 3, "2026-12-01")
    daily = daily_of(conn)
    assert (daily.longest_idle.first_day, daily.longest_idle.days) == ("2026-11-05", 7)
    assert daily.days[0].date == "2026-11-18"  # the list itself is the last 14


def test_no_idle_day_at_all_is_said_so(conn):
    for number, day in enumerate(range(18, 32), start=1):
        add_run(conn, number, f"2026-11-{day:02d}" if day <= 30 else "2026-12-01")
    daily = daily_of(conn)
    assert daily.longest_idle is None
    assert "No day without some activity in the last 14 days." in lines_of(conn)


# ---------------------------------------------------------------- since the last run


def test_days_since_the_last_run(conn):
    add_run(conn, 1, "2026-11-27")
    add_run(conn, 2, "2026-11-29", type_key="indoor_cycling", is_run=0)  # a ride is not a run
    daily = daily_of(conn)
    assert (daily.last_run, daily.days_since_last_run) == ("2026-11-27", 4)
    assert "Days since the last run: 4 (last run Fri 2026-11-27)." in lines_of(conn)


def test_a_run_today_is_zero_days(conn):
    add_run(conn, 1, "2026-12-01")
    assert daily_of(conn).days_since_last_run == 0
    assert "Days since the last run: 0 (a run today)." in lines_of(conn)


def test_a_run_long_ago_is_still_the_last_run(conn):
    add_run(conn, 1, "2026-06-01")
    assert daily_of(conn).days_since_last_run == 183


def test_no_run_at_all(conn):
    add_run(conn, 1, "2026-11-27", type_key="indoor_cycling", is_run=0)
    assert daily_of(conn).last_run is None
    assert "No run is held." in lines_of(conn)


# ---------------------------------------------------------------- the summary line


def test_the_summary_counts_the_empty_days(conn):
    the_reported_fortnight(conn)
    assert "3 of 14 days have nothing recorded." in lines_of(conn)


def test_the_summary_adds_the_days_with_no_data_only_when_there_are_some(conn):
    the_reported_fortnight(conn)
    assert not any("no data held." in line for line in lines_of(conn))
    conn.execute("DELETE FROM wellness_daily WHERE date IN ('2026-11-29', '2026-11-30')")
    conn.commit()
    assert "1 of 14 days have nothing recorded, 2 have no data held." in lines_of(conn)


# ---------------------------------------------------------------- the rest of the pack


def test_the_section_sits_after_the_rolling_totals_and_before_the_totals(conn):
    the_reported_fortnight(conn)
    headings = [
        line for line in render_markdown(pack_of(conn)).splitlines() if line.startswith("## ")
    ]
    assert headings.index("## Day by day") == headings.index("## Rolling totals") + 1
    assert headings.index("## Totals") == headings.index("## Day by day") + 1


def test_the_guide_explains_the_section(conn):
    the_reported_fortnight(conn)
    (line,) = [g for g in pack_of(conn).reading_guide if g.startswith("Day by day")]
    assert "Nothing recorded means the watch synced that day" in line
    assert "No data held means the app has nothing at all for the day" in line
    assert "(sitting and driving are not recorded)" in line


def test_steps_are_no_longer_listed_as_left_out(conn):
    the_reported_fortnight(conn)
    assert not any("daily steps" in item for item in pack_of(conn).not_recorded)


def test_the_json_carries_the_days_and_no_ids(conn):
    the_reported_fortnight(conn)
    text = render_json(pack_of(conn))
    data = json.loads(text)["daily"]
    assert data["as_of"] == "2026-12-01"
    assert (data["nothing_recorded_days"], data["no_data_days"]) == (3, 0)
    day = next(d for d in data["days"] if d["date"] == "2026-11-25")
    assert day == {
        "date": "2026-11-25", "weekday": "Wed", "status": "activity", "steps": 1331,
        "activities": [
            {"type": "indoor_cycling", "is_run": False, "duration": "20:07", "distance_km": None}
        ],
    }  # fmt: skip
    assert data["longest_idle"] == {
        "first_day": "2026-11-29", "last_day": "2026-11-30", "days": 2, "ongoing": False,
    }  # fmt: skip
    assert "garmin_activity_id" not in text
