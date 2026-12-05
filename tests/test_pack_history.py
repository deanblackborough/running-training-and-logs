"""Months of earlier history, compact older weeks, zone sets and what is missing (M8)."""

import re
from datetime import date

import pytest

from runlog import rollups
from runlog.export import build_pack, render_json, render_markdown
from seed import ZONES_A, ZONES_B, add_laps, add_run, in_zones, make_long_log

TODAY = date(2026, 11, 22)  # a Sunday. With weeks=4 the window starts on 2026-10-26.


@pytest.fixture
def log(conn):
    make_long_log(conn)
    return conn


def long_pack(conn, **choice):
    return build_pack(conn, today=TODAY, **({"weeks": 4, "history_months": 2} | choice))


# ---------------------------------------------------------------- the months of history


def test_the_history_is_the_months_before_the_window_oldest_first(log):
    pack = long_pack(log)
    assert [month.month for month in pack.history] == ["2026-09", "2026-10"]
    assert pack.window_start == "2026-10-26"


def test_history_ends_the_day_before_the_window_and_says_where_it_stops(log):
    october = long_pack(log).history[1]
    assert (october.counted_from, october.counted_to) == ("2026-10-01", "2026-10-25")
    assert october.partial == "to Sun 2026-10-25"  # not "so far": that is for today


def test_the_first_month_starts_at_the_first_run_and_says_so(log):
    september = long_pack(log).history[0]
    assert (september.month_start, september.counted_from) == ("2026-09-01", "2026-09-02")
    assert september.partial == "from Wed 2026-09-02"


def test_a_months_totals_are_the_main_pages_totals_for_the_same_days(log):
    september = long_pack(log).history[0].totals
    rows = rollups.load_activities(log, date(2026, 9, 2), date(2026, 9, 30))
    expected = rollups.months(rows, date(2026, 9, 2), date(2026, 9, 30))[0]
    assert september.runs == expected.runs == 3
    assert september.distance_km == round(expected.distance_m / 1000, 1) == 30.0
    assert september.climb_m == round(expected.climb_m) == 170


def test_a_month_has_the_same_extras_as_a_week(log):
    september = long_pack(log).history[0].totals
    assert september.quality_sessions == ["2026-09-20"]
    assert september.longest_run.date == "2026-09-13"
    assert september.easy_mix is not None


def test_a_months_ratings_cover_only_that_months_runs(log):
    october = long_pack(log).history[1].totals
    stats = {stat.key: stat for stat in october.ratings}
    assert (stats["back"].runs, stats["back"].average, stats["back"].maximum) == (2, 2.5, 3)
    assert stats["achilles"].runs == 1


def test_a_months_notes_count_what_the_runner_wrote(log):
    assert [month.totals.runs_with_notes for month in long_pack(log).history] == [0, 2]


def test_the_history_never_changes_the_totals_of_the_weeks(log):
    with_history = long_pack(log)
    without = long_pack(log, history_months=0)
    assert with_history.totals == without.totals
    assert [w.totals for w in with_history.weeks] == [w.totals for w in without.weeks]


def test_no_history_unless_asked_for(log):
    assert long_pack(log, history_months=0).history == []


def test_asking_for_fewer_months_than_exist_gives_the_nearest(log):
    pack = long_pack(log, history_months=1)
    assert [month.month for month in pack.history] == ["2026-10"]
    assert (
        pack.history[0].partial == "to Sun 2026-10-25"
    )  # nothing to say it is cut by the first run


def test_history_never_reaches_before_the_first_run(conn):
    add_run(conn, 1, "2026-10-20")
    pack = build_pack(conn, today=TODAY, weeks=2, history_months=240)
    assert [month.month for month in pack.history] == ["2026-10", "2026-11"]
    assert pack.history[0].partial == "from Tue 2026-10-20"


def test_a_gap_in_the_running_is_a_month_with_no_runs_not_a_missing_month(conn):
    add_run(conn, 1, "2026-06-10")
    add_run(conn, 2, "2026-09-10")
    pack = build_pack(conn, today=TODAY, weeks=2, history_months=12)
    assert [(month.month, month.totals.runs) for month in pack.history] == [
        ("2026-06", 1),
        ("2026-07", 0),
        ("2026-08", 0),
        ("2026-09", 1),
        ("2026-10", 0),
        ("2026-11", 0),
    ]


def test_the_cross_training_of_a_month_is_counted_apart_from_its_runs(log):
    log.execute("DELETE FROM activities WHERE garmin_activity_id = 31")  # keep November simple
    add_run(
        log, 40, "2026-09-25", type_key="indoor_cycling", is_run=0, distance=0.0, duration=3000.0
    )
    september = long_pack(log).history[0].totals
    assert (september.runs, september.other_activities, september.other_duration_s) == (3, 1, 3000)


def test_with_no_runs_before_the_window_there_is_no_history(conn):
    add_run(conn, 1, "2026-11-20")
    assert build_pack(conn, today=TODAY, weeks=4, history_months=12).history == []


def test_history_goes_in_front_of_the_weeks_in_markdown(log):
    text = render_markdown(long_pack(log))
    assert text.index("## Earlier history, month by month") < text.index("## Totals")
    assert text.index("## Totals") < text.index("## Week of")
    assert (
        "# Training pack: 2026-10-26 to 2026-11-22 (last 4 weeks, with 2 months of earlier" in text
    )
    assert "The weeks from 2026-10-26 to 2026-11-22, not the earlier history." in text


def test_a_month_reads_like_a_week_without_its_runs(log):
    text = render_markdown(long_pack(log))
    month = text.split("### 2026-09 (from Wed 2026-09-02)\n")[1].split("\n\n")[0]
    assert month.splitlines()[0].startswith("3 runs · 30.0 km · 2:45:00")
    assert any(line.startswith("Mix: easy ") for line in month.splitlines())
    assert "1 quality session (2026-09-20)" in month
    assert "Zones:" not in month  # a month gives the mix, not the time in each zone
    assert "###" not in month


def test_without_history_the_markdown_has_no_history_section(log):
    text = render_markdown(long_pack(log, history_months=0))
    assert "Earlier history" not in text and "not the earlier history" not in text


def test_history_is_in_the_json(log):
    import json

    data = json.loads(render_json(long_pack(log)))
    assert [month["month"] for month in data["history"]] == ["2026-09", "2026-10"]
    assert data["history"][0]["totals"]["runs"] == 3
    assert "runs" not in data["history"][0]  # totals only: no single runs
    assert data["schema_version"] == 6


# ---------------------------------------------------------------- compact older weeks


def test_the_newest_weeks_are_in_full_and_older_ones_compact(log):
    pack = long_pack(log, detail_weeks=2)
    assert [(week.week_start, week.detail) for week in pack.weeks] == [
        ("2026-10-26", "compact"),
        ("2026-11-02", "compact"),
        ("2026-11-09", "full"),
        ("2026-11-16", "full"),
    ]
    assert pack.detail_weeks == 2


def test_by_default_twelve_weeks_are_in_full(log):
    assert {week.detail for week in long_pack(log).weeks} == {"full"}
    deeper = build_pack(log, today=TODAY, weeks=20)
    assert [week.detail for week in deeper.weeks].count("full") == 12


def test_a_compact_run_keeps_its_summary_and_its_ratings_but_not_its_detail(log):
    add_laps(log, 20, (1000.0, 330.0, 150, False, 5.0))
    pack = long_pack(log, detail_weeks=2)
    compact = next(run for run in pack.runs if run.date == "2026-10-27")
    assert compact.detail == "compact"
    assert (compact.distance_km, compact.duration, compact.avg_hr) == (8.0, "46:00", 147)
    assert compact.easy_pct is not None
    assert (compact.laps, compact.zones, compact.zone_set, compact.run_walk) == ([], [], None, None)
    full = next(run for run in pack.runs if run.date == "2026-11-10")
    assert full.detail == "full" and full.laps and full.zones


def test_a_compact_weeks_totals_are_complete(log):
    compact = long_pack(log, detail_weeks=2).weeks[0].totals
    full = long_pack(log, detail_weeks=12).weeks[0].totals
    assert compact == full  # only the runs' own detail differs, never the week's figures


def test_a_compact_week_is_marked_and_lists_one_line_per_run(log):
    text = render_markdown(long_pack(log, detail_weeks=2))
    week = text.split("## Week of Mon 2026-11-02 (compact)")[1].split("## Week of")[0]
    assert "- 2026-11-03 Tue: 9.00 km · 53:20 · 5:56/km · avg HR 149 · easy " in week
    assert "###" not in week and "Laps" not in week
    assert "Other activities:\n- 2026-11-04 (Wed) strength training, 40:00" in week
    assert "## Week of Mon 2026-11-09\n" in text  # a full week has no mark


def test_a_compact_run_line_keeps_what_the_runner_wrote(log):
    from seed import save

    save(log, 20, "notes", text="legs\nheavy")
    save(log, 20, "title", text="Out and back")
    text = render_markdown(long_pack(log, detail_weeks=2))
    assert '- 2026-10-27 Tue "Out and back": ' in text and "notes: legs heavy" in text


def test_a_compact_run_with_no_notes_says_so_briefly(log):
    text = render_markdown(long_pack(log, detail_weeks=2))
    compact = text.split("## Week of Mon 2026-11-09")[0]
    assert "- 2026-10-27 Tue: " in compact and compact.count(" · notes not recorded") == 2
    assert "(title, notes, back, achilles): not recorded" not in compact


def test_the_watchs_answers_show_on_a_compact_line(log):
    log.execute("UPDATE activities SET watch_feel = 50 WHERE garmin_activity_id = 20")
    assert "feel 3 (watch)" in render_markdown(long_pack(log, detail_weeks=2))


def test_the_reading_guide_explains_compact_weeks_and_history_only_when_present(log):
    both = " ".join(long_pack(log, detail_weeks=2).reading_guide)
    assert "A week marked compact" in both and "Earlier history lists" in both
    neither = " ".join(long_pack(log, history_months=0).reading_guide)
    assert "marked compact" not in neither and "Earlier history" not in neither


@pytest.mark.parametrize("detail", [0, -1, 105])
def test_a_silly_number_of_detailed_weeks_is_refused(conn, detail):
    with pytest.raises(ValueError, match="detail-weeks"):
        build_pack(conn, today=TODAY, weeks=4, detail_weeks=detail)


@pytest.mark.parametrize("months", [-1, 241])
def test_a_silly_number_of_history_months_is_refused(conn, months):
    with pytest.raises(ValueError, match="history"):
        build_pack(conn, today=TODAY, weeks=4, history_months=months)


# ---------------------------------------------------------------- zone ranges, once


def test_each_distinct_set_of_ranges_is_kept_once_and_runs_say_which(log):
    pack = long_pack(log)
    assert [(zone_set.number, zone_set.zones[0].low_bpm) for zone_set in pack.zone_sets] == [
        (1, 103),  # B, the first full run with ranges
        (2, 98),  # A, on 21 November
    ]
    assert [(run.date, run.zone_set) for run in pack.runs if run.zones] == [
        ("2026-10-27", 1),
        ("2026-11-03", 1),
        ("2026-11-10", 1),
        ("2026-11-14", 1),
        ("2026-11-21", 2),
        ("2026-11-22", 1),  # the ranges are back to the first set: the same number again
    ]


def test_a_set_says_when_its_first_and_last_runs_were(log):
    first = long_pack(log).zone_sets[0]
    assert (first.first_date, first.last_date, first.below_zone1_under_bpm) == (
        "2026-10-27",
        "2026-11-22",
        103,
    )
    assert [(band.zone, band.low_bpm, band.high_bpm) for band in first.zones] == [
        (1, 103, 127),
        (2, 128, 143),
        (3, 144, 155),
        (4, 156, 169),
        (5, 170, 182),
    ]


def test_only_runs_shown_in_full_have_zone_sets(log):
    pack = long_pack(log, detail_weeks=2)
    assert [run.date for run in pack.runs if run.zone_set is not None] == [
        "2026-11-10",
        "2026-11-14",
        "2026-11-21",
        "2026-11-22",
    ]
    assert pack.zone_sets[0].first_date == "2026-11-10"


def test_a_run_with_no_saved_ranges_has_no_set_and_is_never_given_one(log):
    run = next(run for run in long_pack(log).runs if run.date == "2026-11-17")
    assert (run.zones, run.zone_set) == ([], None)  # it has no zone times either


def ranges_said_by_each_run(text):
    """The Zone ranges line of every run in the Markdown, by date. None: it has no such line."""
    runs = re.finditer(r"(?ms)^### (\d{4}-\d\d-\d\d)(.*?)(?=^#|\Z)", text)
    return {
        run[1]: next((x for x in run[2].splitlines() if x.startswith("Zone ranges")), None)
        for run in runs
    }


def test_the_ranges_are_printed_in_full_once_and_every_later_run_says_which_it_had(log):
    text = render_markdown(long_pack(log))
    first = (
        "Zone ranges (bpm): Z1 103-127 · Z2 128-143 · Z3 144-155 · Z4 156-169 · Z5 170-182"
        " · below Z1 under 103"
    )
    second = (
        "Zone ranges (bpm): Z1 98-122 · Z2 123-138 · Z3 139-150 · Z4 151-164 · Z5 165-177"
        " · below Z1 under 98"
    )
    same_as_first = "Zone ranges: same as 2026-10-27"
    assert ranges_said_by_each_run(text) == {
        "2026-10-27": first,
        "2026-11-03": same_as_first,
        "2026-11-10": same_as_first,
        "2026-11-14": same_as_first,
        "2026-11-17": None,  # no zone times at all, so no ranges to say
        "2026-11-21": second,
        "2026-11-22": first,  # the first set is back, so it is printed again, not "same as"
    }
    assert text.count("\nEasy: ") == 6  # and every run with zone times keeps its own


def test_a_run_with_zone_times_but_no_ranges_says_so_and_the_next_run_repeats_them(conn):
    add_run(conn, 1, "2026-11-18", **in_zones(300, 1500, 800, 100, 0, **ZONES_A))
    add_run(conn, 2, "2026-11-19", **in_zones(300, 1500, 800, 100, 0))
    add_run(conn, 3, "2026-11-20", **in_zones(300, 1500, 800, 100, 0, **ZONES_A))
    text = render_markdown(build_pack(conn, today=TODAY, weeks=1))
    lines = [line for line in text.splitlines() if line.startswith("Zone ranges")]
    assert [line.split(":")[0] for line in lines] == ["Zone ranges (bpm)", "Zone ranges",
                                                      "Zone ranges (bpm)"]  # fmt: skip
    assert lines[1] == "Zone ranges: not saved for this run"


def test_the_json_keeps_the_ranges_once_not_on_every_run(log):
    import json

    data = json.loads(render_json(long_pack(log)))
    assert len(data["zone_sets"]) == 2
    run = next(r for week in data["weeks"] for r in week["runs"] if r["date"] == "2026-11-10")
    assert run["zone_set"] == 1 and "low_bpm" not in run["zones"][0]


# ---------------------------------------------------------------- zone changes in a period


def test_a_period_in_which_the_zones_moved_says_so(log):
    pack = long_pack(log)
    october = pack.history[1]
    assert october.zone_note == (
        "The heart rate zones moved (2026-10-18: easy ran up to 138 bpm before, up to 143 bpm "
        "after). Shares either side use different zones."
    )
    assert pack.history[0].zone_note is None
    week = next(w for w in pack.weeks if w.week_start == "2026-11-16")
    assert "2026-11-21" in week.zone_note  # back to the first ranges: another move


def test_zone_notes_are_in_the_markdown_under_the_totals(log):
    text = render_markdown(long_pack(log))
    month = text.split("### 2026-10")[1].split("\n\n")[0]
    assert "The heart rate zones moved (2026-10-18" in month


def test_many_moves_in_a_period_are_summed_up(conn):
    for number in range(4):  # the zones move by 5 bpm every other day
        ranges = ZONES_A if number % 2 == 0 else ZONES_B
        add_run(
            conn,
            number + 1,
            f"2026-11-{16 + number:02d}",
            **in_zones(300, 1500, 800, 100, 0, **ranges),
        )
    note = build_pack(conn, today=TODAY, weeks=1).weeks[0].zone_note
    assert note.startswith("The heart rate zones moved 3 times: easy ran up to between 138 and 143")


# ---------------------------------------------------------------- what is missing


def test_missing_data_says_what_runs_lack_and_what_that_does_to_the_figures(log):
    notes = long_pack(log, history_months=0).missing_data
    assert (
        "Zone times are missing for 1 of 7 runs, so those runs are left out of every easy, zone and quality figure."
        in notes
    )
    assert any("run and walk split is missing for 7 of 7 runs" in note for note in notes)
    assert any(note.startswith("Laps are missing for") for note in notes)


def test_a_complete_log_has_no_missing_data_lines_for_zones_or_split(conn):
    add_run(conn, 1, "2026-11-20", run_s=2400.0, walk_s=300.0, stand_s=0.0,
            run_distance_m=7500.0, walk_distance_m=500.0,
            **in_zones(300, 1500, 800, 100, 0, **ZONES_A))  # fmt: skip
    add_laps(conn, 1, (1000.0, 330.0, 150, False, 5.0))
    notes = build_pack(conn, today=TODAY, weeks=1).missing_data
    assert all(
        "Zone times" not in note and "split" not in note and "Laps" not in note for note in notes
    )


def test_history_runs_count_in_the_missing_data(log):
    notes = long_pack(log).missing_data  # 7 runs in the weeks and 5 in the history
    assert any("run and walk split is missing for 12 of 12 runs" in note for note in notes)


def test_wellness_gaps_are_named_with_their_dates(log):
    notes = long_pack(log, history_months=0).missing_data
    assert (
        "Wellness data (resting heart rate, HRV and sleep) is only held from 2026-10-18. Anything earlier has none."
        not in notes
    )  # the window starts after it
    assert any(
        "Wellness has no figures for 6 of the 28 days from 2026-10-26 to 2026-11-22" in note
        for note in notes
    )


def test_wellness_that_starts_inside_the_span_says_where(log):
    notes = long_pack(log).missing_data
    assert any("only held from 2026-10-18. Anything earlier has none." in note for note in notes)


def test_no_wellness_at_all_is_said_plainly(conn):
    add_run(conn, 1, "2026-11-20")
    notes = build_pack(conn, today=TODAY, weeks=1).missing_data
    assert (
        "No wellness data (resting heart rate, HRV and sleep) is held, so the pack has none."
        in notes
    )


def test_reaching_the_first_run_is_noted_only_when_the_history_gets_there(log):
    assert any("first run in the log is on 2026-09-02" in n for n in long_pack(log).missing_data)
    assert not any(
        "first run in the log" in n for n in long_pack(log, history_months=1).missing_data
    )
    assert not any(
        "first run in the log" in n for n in long_pack(log, history_months=0).missing_data
    )


def test_missing_data_has_its_own_section_when_there_is_something_to_say(log):
    assert "## What is missing from the data" in render_markdown(long_pack(log))


def test_a_complete_log_still_has_the_section_and_says_no_gaps_were_found(conn):
    add_run(conn, 1, "2026-11-20", run_s=2400.0, walk_s=300.0, stand_s=0.0,
            run_distance_m=7500.0, walk_distance_m=500.0,
            **in_zones(300, 1500, 800, 100, 0, **ZONES_A))  # fmt: skip
    add_laps(conn, 1, (1000.0, 330.0, 150, False, 5.0))
    for day in range(16, 23):
        conn.execute(
            "INSERT INTO wellness_daily (date, resting_hr) VALUES (?, 50)", (f"2026-11-{day}",)
        )
    text = render_markdown(build_pack(conn, today=TODAY, weeks=1))
    section = text.split("## What is missing from the data\n")[1].split("\n\n")[0]
    assert section.splitlines()[0].startswith("- No gaps found in what the app holds")
    assert "shoes" in section and "time spent sitting or driving" in section
