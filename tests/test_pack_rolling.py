"""Rolling totals: the recent load, counted back from today whatever window the pack covers (M11).

The week of 16 November really held 4 runs and 38.9 km. A pack of the last five runs started on
Sunday 22 November and showed that week as 7.0 km, so a reader took it for a light week. Every
value here is made up.
"""

import json
from datetime import date

import pytest

from runlog.export import build_pack, render_json, render_markdown
from seed import ZONES_A, add_run, in_zones

TODAY = date(2026, 12, 1)  # a Tuesday


def pack_of(conn, **choice):
    return build_pack(conn, today=TODAY, **(choice or {"weeks": 1}))


def total_of(totals, label_start):
    return next(t for t in totals if t.label.startswith(label_start))


def a_busy_month(conn):
    """The week of Mon 16 Nov held four runs and 38.9 km. Today is Tue 1 Dec, with a run."""
    add_run(conn, 1, "2026-11-19", distance=5800.0, duration=2000.0)
    add_run(conn, 2, "2026-11-20", distance=8100.0, duration=2800.0)
    add_run(conn, 3, "2026-11-21", distance=18000.0, duration=6600.0)
    add_run(conn, 4, "2026-11-22", distance=7000.0, duration=2700.0)  # a Sunday
    add_run(conn, 5, "2026-11-24", distance=7500.0, duration=2700.0)
    add_run(conn, 6, "2026-12-01", distance=7500.0, duration=2700.0)  # today


def a_run_every_week(conn):
    """One run on the Wednesday of each week from 14 Oct to 25 Nov."""
    for number, wednesday in enumerate(
        ("2026-10-14", "2026-10-21", "2026-10-28", "2026-11-04", "2026-11-11", "2026-11-18",
         "2026-11-25"),
        start=1,
    ):  # fmt: skip
        add_run(conn, number, wednesday, distance=6000.0, duration=2400.0)


# ---------------------------------------------------------------- the last 7 and 28 days


@pytest.mark.parametrize("choice", [{"last": 1}, {"weeks": 1}, {"since": date(2026, 11, 22)}])
def test_the_last_7_and_28_days_end_today_and_do_not_depend_on_the_window(conn, choice):
    a_busy_month(conn)
    seven, twenty_eight = build_pack(conn, today=TODAY, **choice).rolling.days
    assert (seven.first_day, seven.last_day) == ("2026-11-25", "2026-12-01")
    assert (twenty_eight.first_day, twenty_eight.last_day) == ("2026-11-04", "2026-12-01")
    assert (seven.runs, seven.distance_km) == (1, 7.5)
    assert (twenty_eight.runs, twenty_eight.distance_km) == (6, 53.9)


def test_the_28_days_say_the_kilometres_a_week_and_the_7_days_do_not(conn):
    a_busy_month(conn)
    seven, twenty_eight = pack_of(conn).rolling.days
    assert twenty_eight.km_per_week == 13.5  # 53.9 km over four weeks
    assert seven.km_per_week is None


def test_the_labels_name_the_days_and_the_longest_run_is_the_greatest_distance(conn):
    a_busy_month(conn)
    seven, twenty_eight = pack_of(conn).rolling.days
    assert seven.label == "Last 7 days (Wed 2026-11-25 to Tue 2026-12-01)"
    assert twenty_eight.label == "Last 28 days (Wed 2026-11-04 to Tue 2026-12-01)"
    assert (seven.longest_run_km, twenty_eight.longest_run_km) == (7.5, 18.0)


def test_the_seven_days_start_six_days_before_today_and_include_today(conn):
    add_run(conn, 1, "2026-11-24", distance=5000.0)  # 7 days before today: outside
    add_run(conn, 2, "2026-11-25", distance=6000.0)  # 6 days before: the first day
    add_run(conn, 3, "2026-12-01", distance=7000.0)  # today
    seven = pack_of(conn).rolling.days[0]
    assert (seven.runs, seven.distance_km) == (2, 13.0)


def test_cross_training_is_not_counted_as_running(conn):
    add_run(conn, 1, "2026-11-30", distance=5000.0)
    add_run(conn, 2, "2026-11-30", type_key="indoor_cycling", is_run=0, distance=0.0,
            duration=1200.0)  # fmt: skip
    seven = pack_of(conn).rolling.days[0]
    assert (seven.runs, seven.distance_km) == (1, 5.0)


def test_no_runs_is_a_line_that_says_so_not_an_error(conn):
    add_run(conn, 1, "2026-06-01")  # an old run, so the log has begun
    seven = pack_of(conn).rolling.days[0]
    assert (seven.runs, seven.distance_km, seven.longest_run_km) == (0, 0.0, None)
    assert seven.easy_pct is None
    text = render_markdown(pack_of(conn))
    assert "- Last 7 days (Wed 2026-11-25 to Tue 2026-12-01): 0 runs\n" in text


def test_a_log_with_nothing_in_it_still_has_the_block(conn):
    rolling = pack_of(conn).rolling
    assert [t.runs for t in rolling.days] == [0, 0] and rolling.weeks == []


def test_the_easy_share_is_over_the_runs_that_have_zone_times(conn):
    add_run(conn, 1, "2026-11-29", duration=3000.0, **in_zones(600, 1800, 600, 0, 0, **ZONES_A))
    add_run(conn, 2, "2026-11-30")  # no zone times
    seven = pack_of(conn).rolling.days[0]
    assert (seven.easy_pct, seven.zones_runs, seven.runs) == (80.0, 1, 2)
    assert "easy 80% (zone times for 1 of 2 runs)" in render_markdown(pack_of(conn))


def test_the_easy_share_has_no_remark_when_every_run_has_zone_times(conn):
    add_run(conn, 1, "2026-11-29", duration=3000.0, **in_zones(600, 1800, 600, 0, 0, **ZONES_A))
    text = render_markdown(pack_of(conn))
    assert "· easy 80% ·" in text or "· easy 80%\n" in text
    assert "zone times for" not in text.split("## Rolling totals")[1].split("## Totals")[0]


# ---------------------------------------------------------------- whole weeks


def test_a_week_the_window_cuts_is_given_whole_with_a_note(conn):
    """The reported case: the week of 16 Nov was 38.9 km, the pack showed 7.0 km."""
    a_busy_month(conn)
    pack = pack_of(conn, since=date(2026, 11, 22))
    cut = pack.weeks[0]
    assert (cut.week_start, cut.totals.runs, cut.totals.distance_km) == ("2026-11-16", 1, 7.0)
    (whole,) = pack.rolling.weeks
    assert whole.label == "Week of Mon 2026-11-16"
    assert (whole.runs, whole.distance_km, whole.longest_run_km) == (4, 38.9, 18.0)
    assert (whole.first_day, whole.last_day) == ("2026-11-16", "2026-11-22")
    assert whole.note == "this pack's weeks count only from Sun 2026-11-22"


def test_a_week_before_the_window_is_listed_whole_oldest_first(conn):
    a_run_every_week(conn)
    pack = pack_of(conn, weeks=2)  # from Wed 18 Nov: the week of 16 Nov is cut
    assert [w.label for w in pack.rolling.weeks] == [
        "Week of Mon 2026-10-12",
        "Week of Mon 2026-10-19",
        "Week of Mon 2026-10-26",
        "Week of Mon 2026-11-02",
        "Week of Mon 2026-11-09",
        "Week of Mon 2026-11-16",
    ]
    assert all(w.runs == 1 and w.distance_km == 6.0 for w in pack.rolling.weeks)
    notes = [w.note for w in pack.rolling.weeks]
    assert notes[:-1] == [None] * 5
    assert notes[-1] == "this pack's weeks count only from Wed 2026-11-18"


def test_a_week_the_pack_gives_in_full_from_its_first_day_is_not_repeated(conn):
    a_run_every_week(conn)
    labels = [w.label for w in pack_of(conn, weeks=2).rolling.weeks]
    assert "Week of Mon 2026-11-23" not in labels  # whole in the pack
    assert "Week of Mon 2026-11-30" not in labels  # this week so far, from its Monday


def test_a_pack_that_covers_every_week_has_no_week_lines(conn):
    a_run_every_week(conn)
    pack = pack_of(conn, weeks=9)  # from before 12 Oct: every week the block could list is in it
    assert pack.rolling.weeks == []
    text = render_markdown(pack)
    assert "Whole Monday-to-Sunday weeks" not in text


def test_the_weeks_stop_eight_weeks_back_this_one_included(conn):
    add_run(conn, 99, "2026-08-05", distance=6000.0)  # long before
    a_run_every_week(conn)
    labels = [w.label for w in pack_of(conn, weeks=1).rolling.weeks]
    assert labels[0] == "Week of Mon 2026-10-12"  # 12 Oct is seven weeks before Mon 30 Nov
    assert not any("2026-08" in label or "2026-10-05" in label for label in labels)


def test_weeks_before_the_first_run_are_left_out(conn):
    a_busy_month(conn)  # the first run is on 19 Nov
    pack = pack_of(conn, since=date(2026, 11, 22))
    assert [w.label for w in pack.rolling.weeks] == ["Week of Mon 2026-11-16"]


def test_the_week_of_the_first_run_is_listed_even_when_it_was_on_the_last_day(conn):
    add_run(conn, 1, "2026-11-15", distance=6000.0)  # a Sunday: the last day of its week
    add_run(conn, 2, "2026-11-25")
    labels = [w.label for w in pack_of(conn, weeks=1).rolling.weeks]
    assert labels[0] == "Week of Mon 2026-11-09"  # and the week before it has nothing to count
    assert "Week of Mon 2026-11-02" not in labels


def test_a_week_with_no_runs_after_the_first_run_is_a_line_not_a_gap(conn):
    add_run(conn, 1, "2026-10-14")
    add_run(conn, 2, "2026-11-25")
    weeks = pack_of(conn, weeks=1).rolling.weeks
    resting = total_of(weeks, "Week of Mon 2026-11-02")
    assert (resting.runs, resting.distance_km) == (0, 0.0)


def test_this_week_is_given_so_far_when_the_pack_starts_part_way_through_it(conn):
    add_run(conn, 1, "2026-11-30", distance=5000.0)  # Monday
    add_run(conn, 2, "2026-12-01", distance=6000.0)  # today
    pack = pack_of(conn, last=1)  # just today's run
    (week,) = [w for w in pack.rolling.weeks if w.label.startswith("Week of Mon 2026-11-30")]
    assert week.label == "Week of Mon 2026-11-30 (so far)"
    assert (week.runs, week.distance_km) == (2, 11.0)
    assert (week.first_day, week.last_day) == ("2026-11-30", "2026-12-01")
    assert week.note == "this pack's weeks count only from Tue 2026-12-01"


def test_a_week_figure_matches_the_pack_week_total_when_the_pack_has_it_whole(conn):
    a_run_every_week(conn)
    whole_pack = pack_of(conn, weeks=9)
    cut_pack = pack_of(conn, weeks=2)
    for week in cut_pack.rolling.weeks:
        shown = next(w for w in whole_pack.weeks if w.week_start == week.label[-10:])
        assert (week.runs, week.distance_km) == (shown.totals.runs, shown.totals.distance_km)


# ---------------------------------------------------------------- in the Markdown and the JSON


def test_the_block_reads_like_this(conn):
    a_busy_month(conn)
    text = render_markdown(pack_of(conn, since=date(2026, 11, 22)))
    block = text.split("## Rolling totals\n")[1].split("\n\n")[0]
    assert block == (
        "Counted back from 2026-12-01, whatever this pack covers.\n"
        "- Last 7 days (Wed 2026-11-25 to Tue 2026-12-01): 1 run · 7.5 km · 45:00"
        " · longest run 7.50 km\n"
        "- Last 28 days (Wed 2026-11-04 to Tue 2026-12-01): 6 runs · 53.9 km · 5:25:00"
        " · longest run 18.00 km · 13.5 km a week\n"
        "Whole Monday-to-Sunday weeks from before this pack's window, or that it cuts short,"
        " oldest first:\n"
        "- Week of Mon 2026-11-16: 4 runs · 38.9 km · 3:55:00 · longest run 18.00 km"
        " (this pack's weeks count only from Sun 2026-11-22)"
    )


def test_the_block_sits_after_what_each_rating_means_and_before_the_day_by_day(conn):
    a_busy_month(conn)
    headings = [
        line for line in render_markdown(pack_of(conn)).splitlines() if line.startswith("## ")
    ]
    assert headings.index("## Rolling totals") == headings.index("## Day by day") - 1
    assert headings.index("## Day by day") == headings.index("## Totals") - 1


def test_the_guide_explains_the_block(conn):
    a_busy_month(conn)
    guide = " ".join(pack_of(conn).reading_guide)
    assert "Rolling totals count back from the day the pack was made" in guide
    assert "the pack's own week totals count only the days inside it" in guide


def test_the_json_carries_the_block_without_any_id(conn):
    a_busy_month(conn)
    text = render_json(pack_of(conn, since=date(2026, 11, 22)))
    rolling = json.loads(text)["rolling"]
    assert rolling["as_of"] == "2026-12-01"
    assert [t["runs"] for t in rolling["days"]] == [1, 6]
    assert rolling["weeks"][0].keys() == {
        "label", "first_day", "last_day", "runs", "distance_km", "duration_s", "duration",
        "easy_pct", "zones_runs", "longest_run_km", "km_per_week", "note",
    }  # fmt: skip
    assert "garmin_activity_id" not in text


def test_the_totals_of_the_pack_itself_are_unchanged_by_the_block(conn):
    a_busy_month(conn)
    pack = pack_of(conn, since=date(2026, 11, 22))
    assert (pack.totals.runs, pack.totals.distance_km) == (3, 22.0)  # 22 Nov, 24 Nov, today
