"""The home page as a diary (M12, D55): weeks as rows, runs as dots. Every value is made up.

The adding up is `rollups`' (tested there and on the Totals page), so these tests are about what
the diary picks and how it draws it: which dot, what size and colour, which runs get a dashed ring,
how the weeks page back, and the rail beside them.
"""

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from runlog import diary, runs
from runlog.web.app import create_app
from seed import ZONES_A, ZONES_B, add_run, in_zones, save, set_profile

TODAY = date(2026, 12, 2)  # a Wednesday: the week of 30 November, with Thursday to Sunday to come


@pytest.fixture
def client(settings, conn):
    return TestClient(create_app(settings), base_url="http://localhost")


def build(conn, **arguments):
    return diary.build(conn, TODAY, **arguments)


def days_of(log):
    """Every day on the page, by date."""
    return {day.day: day for month in log.months for week in month.weeks for day in week.days}


def weeks_of(log):
    return [week for month in log.months for week in month.weeks]


# ---------------------------------------------------------------- the weeks


def test_the_weeks_are_rows_newest_first_each_with_seven_days_from_monday(conn):
    add_run(conn, 1, "2026-11-24")
    weeks = weeks_of(build(conn))
    assert len(weeks) == diary.WEEKS_PER_PAGE
    assert weeks[0].label == "30 Nov – 6 Dec" and weeks[1].label == "23–29 Nov"
    assert [day.day for day in weeks[0].days] == [
        date(2026, 11, 30) + timedelta(days=n) for n in range(7)
    ]
    assert all(len(week.days) == 7 for week in weeks)


def test_the_week_still_going_says_so_and_its_days_to_come_are_empty(conn):
    add_run(conn, 1, "2026-12-01")
    log = build(conn)
    this_week, last_week = weeks_of(log)[:2]
    assert this_week.so_far and not last_week.so_far
    days = days_of(log)
    assert [days[date(2026, 12, n)].is_future for n in (2, 3, 4, 5, 6)] == [
        False,
        True,
        True,
        True,
        True,
    ]
    assert days[date(2026, 12, 2)].is_today and not days[date(2026, 12, 1)].is_today
    assert days[date(2026, 12, 2)].runs == 0  # today has no run yet, and is still marked


def test_weeks_belong_to_the_month_of_their_thursday_and_the_year_shows_when_it_is_not_this_one(
    conn,
):
    add_run(conn, 1, "2026-12-01")
    headings = [
        (month.heading, [week.label for week in month.weeks]) for month in build(conn).months
    ]
    assert headings[0] == ("December", ["30 Nov – 6 Dec"])  # its Thursday is the 3rd
    assert (
        headings[1][0] == "November" and "26 Oct – 1 Nov" not in headings[1][1]
    )  # that is October's
    assert headings[2][0] == "October" and "26 Oct – 1 Nov" in headings[2][1]
    earlier = [month.heading for month in diary.build(conn, TODAY, before=date(2025, 3, 3)).months]
    assert earlier[0] == "February 2025"  # not this year: the year is named


def test_a_week_has_its_distance_its_runs_and_its_cross_training(conn):
    add_run(conn, 1, "2026-11-24", distance=8000.0)
    add_run(conn, 2, "2026-11-26", distance=5500.0)
    add_run(conn, 3, "2026-11-25", type_key="indoor_cycling", is_run=0, distance=0.0)
    week = next(week for week in weeks_of(build(conn)) if week.label == "23–29 Nov")
    assert (week.distance, week.runs, week.other) == ("13.5", "2 runs", "1 other")
    assert week.link == "/runs?from=2026-11-23&to=2026-11-29"
    quiet = next(week for week in weeks_of(build(conn)) if week.label == "16–22 Nov")
    assert (quiet.distance, quiet.runs, quiet.link) == ("0.0", "0 runs", "")
    add_run(conn, 4, "2026-11-30")
    assert weeks_of(build(conn))[0].runs == "1 run"  # one run is not "1 runs"


def test_a_weeks_mix_is_easy_zone_3_and_zones_4_and_up_adding_to_the_whole(conn):
    # 500 + 1500 below the top of zone 2, 1000 in zone 3, 500 in zones 4 and 5: of 3500 s.
    add_run(
        conn, 1, "2026-11-24", duration=3500.0, **in_zones(500, 1500, 1000, 400, 100, **ZONES_A)
    )
    week = next(week for week in weeks_of(build(conn)) if week.label == "23–29 Nov")
    assert [round(share) for share, _ in week.segments] == [57, 29, 14]
    assert [tone for _, tone in week.segments] == ["zone-2", "zone-3", "zone-4"]
    assert week.mix == "Easy 57%, zone 3 29%, zones 4 and up 14%"
    add_run(conn, 2, "2026-11-16")  # a week with a run but no zone times
    other = next(week for week in weeks_of(build(conn)) if week.label == "16–22 Nov")
    assert other.segments == [] and other.mix == "no zone times"


# ---------------------------------------------------------------- the dots


def only_day(conn, day="2026-11-24", **run):
    """Add one run on `day` and give back that day as the diary draws it."""
    next_id = conn.execute(
        "SELECT COALESCE(MAX(garmin_activity_id), 0) + 1 FROM activities"
    ).fetchone()[0]
    add_run(conn, next_id, day, **run)
    return days_of(build(conn))[date.fromisoformat(day)]


@pytest.mark.parametrize(
    ("avg_hr", "tone"),
    [
        (95, "zone-2"),
        (122, "zone-2"),
        (138, "zone-2"),
        (139, "zone-3"),
        (150, "zone-3"),
        (151, "zone-4"),
        (172, "zone-4"),
    ],  # fmt: skip
)
def test_a_dot_is_coloured_by_the_zone_of_the_runs_average_heart_rate(conn, avg_hr, tone):
    """Easy is zone 2 and below, so below zone 1 and zone 1 are the easy colour too."""
    assert only_day(conn, avg_hr=avg_hr, **in_zones(1, 1, 1, 1, 1, **ZONES_A)).tone == tone


def test_a_dot_uses_the_zones_that_run_kept_never_todays(conn):
    run = {"avg_hr": 142, **in_zones(1, 1, 1, 1, 1)}
    assert only_day(conn, **run, **ZONES_A).tone == "zone-3"  # zone 3 began at 139
    add_run(
        conn, 2, "2026-11-25", **run, **ZONES_B
    )  # the same heart rate, when zone 3 began at 144
    assert days_of(build(conn))[date(2026, 11, 25)].tone == "zone-2"


def test_a_run_with_no_saved_zones_or_no_heart_rate_gets_a_grey_dot(conn):
    assert only_day(conn, avg_hr=150).tone == "none"  # no zones were saved for it
    add_run(conn, 2, "2026-11-25", avg_hr=None, **in_zones(1, 1, 1, 1, 1, **ZONES_A))
    assert days_of(build(conn))[date(2026, 11, 25)].tone == "none"


def test_a_dot_grows_with_the_distance_but_stops_growing(conn):
    radii = []
    for number, km in enumerate((2, 5, 10, 25, 40), start=1):
        add_run(conn, number, f"2026-11-{23 + number}", distance=km * 1000.0)
        radii.append(days_of(build(conn))[date(2026, 11, 23 + number)].radius)
    assert radii == sorted(radii) and radii[0] < radii[1] < radii[2]
    assert radii[3] == radii[4] == diary.MAX_RADIUS  # a 40 km run is no bigger than a 25 km one
    assert radii[4] + diary.RING_GAP < diary.DOT_CELL / 2  # and, with its ring, it still fits


def test_a_day_with_one_run_links_to_it_and_a_day_with_two_links_to_the_day(conn):
    add_run(
        conn, 1, "2026-11-24", distance=7000.0, avg_hr=140, **in_zones(1, 1, 1, 1, 1, **ZONES_A)
    )
    add_run(
        conn,
        2,
        "2026-11-25",
        hour=7,
        distance=3000.0,
        avg_hr=120,
        **in_zones(1, 1, 1, 1, 1, **ZONES_A),
    )
    add_run(
        conn,
        3,
        "2026-11-25",
        hour=17,
        distance=1000.0,
        avg_hr=150,
        **in_zones(1, 1, 1, 1, 1, **ZONES_A),
    )
    days = days_of(build(conn))
    assert days[date(2026, 11, 24)].link == "/activities/1" and days[date(2026, 11, 24)].runs == 1
    two = days[date(2026, 11, 25)]
    assert (two.runs, two.link) == (2, "/runs?from=2026-11-25&to=2026-11-25")
    assert "4.0 km" in two.text and "2 runs" in two.text
    # Weighted by distance: (120 x 3 + 150 x 1) / 4 = 127.5, so 128, which is easy.
    assert "average heart rate 128 (easy range)" in two.text and two.tone == "zone-2"


def test_every_dot_says_its_figures_in_words_because_colour_is_never_the_only_thing(conn):
    day = only_day(conn, distance=7510.0, avg_hr=139, **in_zones(1, 1, 1, 1, 1, **ZONES_A))
    assert day.text == "Tue 24 Nov: 7.5 km, average heart rate 139 (zone 3)"
    grey = only_day(conn, "2026-11-26", avg_hr=150)
    assert "no zones saved for this run" in grey.text


# ---------------------------------------------------------------- other activities


def add_other(conn, activity_id, day, kind="walking", *, distance=3000.0, duration=2400.0, **extra):
    """A walk, a ride or a gym session: an activity that is not a run."""
    add_run(
        conn,
        activity_id,
        day,
        type_key=kind,
        is_run=0,
        distance=distance,
        duration=duration,
        avg_hr=None,
        **extra,
    )


def radii(day):
    """What the day draws, biggest first, as (colour class, radius) pairs."""
    return [(circle.tone, circle.radius) for circle in day.circles]


def test_a_day_with_only_a_walk_is_a_small_grey_circle_that_links_to_the_walk(conn):
    add_run(conn, 1, "2026-11-20")  # the log needs a first run
    add_other(conn, 2, "2026-11-25", distance=3500.0)
    day = days_of(build(conn))[date(2026, 11, 25)]
    assert (day.runs, day.others, day.link) == (0, 1, "/activities/2")
    assert [(circle.tone, circle.is_run) for circle in day.circles] == [("other", False)]
    assert radii(day) == [("other", diary.other_radius(3.5))]
    assert not day.no_feel and day.radius == 0  # there is no run to ring
    assert day.text == "Wed 25 Nov: no run; walking 3.5 km"


def test_a_day_with_no_activity_at_all_still_says_no_run(conn):
    add_run(conn, 1, "2026-11-20")
    day = days_of(build(conn))[date(2026, 11, 25)]
    assert (day.circles, day.others, day.text) == ([], 0, "Wed 25 Nov: no run")


def test_a_grey_circle_on_its_own_is_big_enough_to_notice_and_still_grows_a_little_with_distance():
    assert diary.OTHER_MIN_RADIUS >= 7  # most are indoor sessions with no distance at all
    assert diary.other_radius(0) == diary.OTHER_MIN_RADIUS
    assert diary.other_radius(2) < diary.other_radius(5)
    assert diary.other_radius(60) == diary.other_radius(200) == diary.OTHER_MAX_RADIUS
    assert diary.OTHER_MAX_RADIUS < diary.MAX_RADIUS  # never as big as a run's biggest dot


def test_an_activity_with_no_distance_gets_the_smallest_circle_and_says_how_long_it_was(conn):
    add_run(conn, 1, "2026-11-20")
    add_other(conn, 2, "2026-11-25", "strength_training", distance=0.0, duration=2712.0)
    day = days_of(build(conn))[date(2026, 11, 25)]
    assert radii(day) == [("other", diary.OTHER_MIN_RADIUS)]
    assert day.text == "Wed 25 Nov: no run; strength training 45:12"


def test_on_a_run_day_the_grey_circle_is_a_core_in_the_runs_dot_so_the_zone_colour_shows(conn):
    add_run(conn, 1, "2026-11-25", distance=8000.0, **in_zones(1, 1, 1, 1, 1, **ZONES_A))
    add_other(conn, 2, "2026-11-25", "cycling", distance=47000.0)  # a big ride: own size 10
    day = days_of(build(conn))[date(2026, 11, 25)]
    run, core = day.circles
    assert (run.is_run, core.is_run) == (True, False)  # the run is underneath, the core on top
    assert core.radius == pytest.approx(run.radius * diary.OTHER_SHARE_OF_RUN)
    assert run.radius - core.radius >= 4  # a band of the run's colour you can see
    assert core.radius < diary.other_radius(47.0)  # held down to fit: the run keeps its colour


def test_a_core_is_never_bigger_than_the_grey_circle_would_be_on_its_own(conn):
    add_run(conn, 1, "2026-11-25", distance=25000.0)  # the run's biggest dot, 17
    add_other(conn, 2, "2026-11-25", "walking", distance=0.0)
    core = days_of(build(conn))[date(2026, 11, 25)].circles[1]
    assert core.radius == diary.OTHER_MIN_RADIUS  # 7, not 55% of 17


def test_a_very_short_run_leaves_no_room_for_a_core_so_the_run_is_what_shows(conn):
    add_run(conn, 1, "2026-11-25", distance=100.0)  # a dot of about 4
    add_other(conn, 2, "2026-11-25", "walking", distance=3000.0)
    day = days_of(build(conn))[date(2026, 11, 25)]
    assert [circle.is_run for circle in day.circles] == [True]
    assert day.others == 1 and "walking 3.0 km" in day.text  # but the day still says so


def test_the_runs_stay_one_circle_and_the_other_activities_are_counted_and_named(conn):
    add_run(conn, 1, "2026-11-25", hour=7, distance=3000.0)
    add_run(conn, 2, "2026-11-25", hour=18, distance=2000.0)
    add_other(conn, 3, "2026-11-25", "walking", distance=15000.0)
    add_other(conn, 4, "2026-11-25", "indoor_cycling", distance=0.0)
    day = days_of(build(conn))[date(2026, 11, 25)]
    # Both grey circles are held to the same core, so one is drawn and the day still counts both.
    assert (day.runs, day.others, len(day.circles)) == (2, 2, 2)
    assert sum(circle.is_run for circle in day.circles) == 1
    assert day.radius == diary.dot_radius(5.0)  # the two runs add up, as they always did
    assert day.text == (
        "Wed 25 Nov: 5.0 km, 2 runs, average heart rate 150 (no zones saved for this run); "
        "walking 15.0 km; indoor cycling 40:00"
    )


def test_a_big_run_leaves_room_for_two_grey_circles_one_on_top_of_the_other(conn):
    add_run(conn, 1, "2026-11-25", distance=25000.0)  # 17: a core of up to 9.35
    add_other(conn, 2, "2026-11-25", "walking", distance=15000.0)  # own size 10, held to 9.35
    add_other(conn, 3, "2026-11-25", "yoga", distance=0.0)  # own size 7
    sizes = [circle.radius for circle in days_of(build(conn))[date(2026, 11, 25)].circles]
    assert sizes == [17.0, pytest.approx(9.35), 7.0]  # biggest first, each on top of the last


def test_two_circles_the_same_size_show_only_one_but_the_day_still_names_both(conn):
    add_other(conn, 1, "2026-11-25", "walking", distance=3000.0)
    add_other(conn, 2, "2026-11-25", "rowing", distance=3000.0)
    add_other(conn, 3, "2026-11-25", "tennis_v2", distance=3000.0)
    day = days_of(build(conn))[date(2026, 11, 25)]
    assert radii(day) == [("other", diary.other_radius(3.0))]  # one circle, not three
    assert day.others == 3  # the day still knows, and says so
    assert day.text == "Wed 25 Nov: no run; walking 3.0 km; rowing 3.0 km; tennis v2 3.0 km"
    assert day.link == "/runs?from=2026-11-25&to=2026-11-25&show=all"  # one click to all three


def test_at_the_same_size_the_run_is_drawn_and_the_other_activity_is_not():
    run = diary.Circle(6.0, "zone-2", is_run=True)
    walk = diary.Circle(6.0, "other", is_run=False)
    for order in ([run, walk], [walk, run]):
        assert diary.stack(list(order)) == [run]


def test_a_circle_less_than_a_step_smaller_is_left_out_because_it_would_be_a_hairline():
    base = diary.Circle(6.0, "zone-3", is_run=True)
    hairline = diary.Circle(6.0 - diary.MIN_STEP + 0.1, "other", is_run=False)
    far_enough = diary.Circle(6.0 - diary.MIN_STEP, "other", is_run=False)
    assert diary.stack([base, hairline]) == [base]
    assert diary.stack([base, far_enough]) == [base, far_enough]


def test_a_circle_is_left_out_when_it_is_close_to_the_one_drawn_not_to_one_that_was_left_out():
    sizes = [7.0, 6.0, 5.2, 4.9]  # 6.0 and 5.2 are close to 7.0, so they go; 4.9 is not
    walks = [diary.Circle(size, "other", is_run=False) for size in sizes]
    assert [circle.radius for circle in diary.stack(walks)] == [7.0, 4.9]


def test_a_run_is_never_the_circle_left_out_a_grey_one_it_nearly_matches_goes_instead():
    run = diary.Circle(6.0, "zone-2", is_run=True)
    ride = diary.Circle(7.0, "other", is_run=False)  # a long ride's biggest circle
    assert diary.stack([ride, run]) == [run]
    gym = diary.Circle(3.5, "other", is_run=False)
    assert diary.stack([ride, run, gym]) == [run, gym]


def test_stacking_leaves_the_circles_it_was_given_as_they_were():
    walk = diary.Circle(6.0, "other", is_run=False)
    run = diary.Circle(6.0, "zone-2", is_run=True)
    diary.stack([walk, run])
    assert (walk.radius, run.radius) == (6.0, 6.0)


def test_a_ring_goes_round_the_runs_circle_as_drawn_and_other_activities_never_get_one(conn):
    set_profile(conn, enrichment_start_date="2020-01-01")
    add_run(conn, 1, "2026-11-25", distance=1000.0)
    add_other(conn, 2, "2026-11-25", "cycling", distance=47000.0)
    add_other(conn, 3, "2026-11-26", "walking")
    days = days_of(build(conn))
    ridden = days[date(2026, 11, 25)]
    run_circle = next(circle for circle in ridden.circles if circle.is_run)
    assert ridden.no_feel and ridden.radius == run_circle.radius
    assert ridden.ring_radius == run_circle.radius + diary.RING_GAP
    assert not days[date(2026, 11, 26)].no_feel


def test_a_day_with_a_run_and_something_else_links_to_the_days_whole_list(conn):
    add_run(conn, 1, "2026-11-24")
    add_run(conn, 2, "2026-11-25")
    add_other(conn, 3, "2026-11-25")
    add_other(conn, 4, "2026-11-26")
    days = days_of(build(conn))
    assert days[date(2026, 11, 24)].link == "/activities/1"
    assert days[date(2026, 11, 25)].link == "/runs?from=2026-11-25&to=2026-11-25&show=all"
    assert days[date(2026, 11, 26)].link == "/activities/4"  # a lone walk is just that walk


def test_the_weeks_figures_still_count_only_runs_so_other_activities_change_no_total(conn):
    add_run(conn, 1, "2026-11-24", distance=8000.0)
    before = next(week for week in weeks_of(build(conn)) if week.label == "23–29 Nov")
    add_other(conn, 2, "2026-11-24", "cycling", distance=40000.0)
    add_other(conn, 3, "2026-11-25", "walking")
    after = next(week for week in weeks_of(build(conn)) if week.label == "23–29 Nov")
    assert (after.distance, after.runs, after.segments, after.link) == (
        before.distance,
        before.runs,
        before.segments,
        before.link,
    )
    assert (before.other, after.other) == ("", "2 other")


def test_the_page_draws_the_biggest_circle_first_and_keeps_a_runs_dot_as_it_was(client, conn):
    add_run(
        conn, 1, "2026-11-24", distance=8000.0, avg_hr=141, **in_zones(1, 1, 1, 1, 1, **ZONES_A)
    )
    add_run(conn, 2, "2026-11-25", distance=8000.0, **in_zones(1, 1, 1, 1, 1, **ZONES_A))
    add_other(conn, 3, "2026-11-25", "walking", distance=2000.0)
    add_other(conn, 4, "2026-11-26", "yoga", distance=0.0)
    table = client.get("/?before=2026-12-01").text.split('<table class="calendar">')[1]
    cells = re.findall(r'<td class="day[^"]*">(.*?)</td>', table, re.S)
    drawn = [
        re.findall(r'<circle class="(dot [a-z0-9-]+)"', cell) for cell in cells if "<svg" in cell
    ]
    assert ["dot zone-3"] in drawn  # the lone run's dot is as it always was
    assert ["dot zone-2", "dot other"] in drawn or ["dot zone-3", "dot other"] in drawn
    assert ["dot other"] in drawn  # the lone yoga session
    assert (
        'class="dot other"' in table
        and 'class="swatch round other"' in client.get("/?before=2026-12-01").text
    )


def test_the_key_explains_the_grey_circle(client, conn):
    add_run(conn, 1, "2026-11-24")
    assert "other activity, inside the run's dot on a run day" in client.get("/").text


# ---------------------------------------------------------------- the dashed ring


def ringed(conn):
    """The days with a dashed ring."""
    return sorted(day.day.isoformat() for day in days_of(build(conn)).values() if day.no_feel)


def test_a_run_with_no_feel_or_effort_that_has_been_started_on_gets_a_ring(conn):
    """The owner's three: back and Achilles saved on 19 to 21 Nov, but no feel and no effort."""
    set_profile(conn, enrichment_start_date="2026-11-22")
    for number, day in enumerate(("2026-11-19", "2026-11-20", "2026-11-21"), start=1):
        add_run(conn, number, day)
        save(conn, number, "back", num=0)
        save(conn, number, "achilles", num=0)
    add_run(conn, 4, "2026-11-22")  # on the start date, with nothing: it is waiting too
    add_run(conn, 5, "2026-11-24")
    save(conn, 5, "feel", num=4)  # feel alone is enough: it has an answer
    add_run(conn, 6, "2026-11-25")
    save(conn, 6, "rpe", num=3)  # and so is effort alone
    assert ringed(conn) == ["2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22"]


def test_history_from_before_logging_began_gets_no_ring(conn):
    """Every run before the start date has no feel or effort: marking them would swamp the page."""
    set_profile(conn, enrichment_start_date="2026-11-22")
    add_run(conn, 1, "2026-11-10")
    add_run(conn, 2, "2026-11-12")
    assert ringed(conn) == []


def test_without_a_start_date_only_runs_already_started_on_are_marked(conn):
    add_run(conn, 1, "2026-11-24")  # nothing saved, and no start date: history
    add_run(conn, 2, "2026-11-25")
    save(conn, 2, "back", num=1)  # started on, but no feel or effort
    assert ringed(conn) == ["2026-11-25"]


def test_the_runs_without_feel_or_effort_are_listed_newest_first_for_the_strip(conn):
    set_profile(conn, enrichment_start_date="2026-11-19")
    for number, day in enumerate(("2026-11-19", "2026-11-20", "2026-11-21"), start=1):
        add_run(conn, number, day)
    rows = runs.without_feel_or_effort(conn, start=date(2026, 11, 19))
    assert [row["garmin_activity_id"] for row in rows] == [3, 2, 1]
    log = build(conn)
    assert log.to_note_count == 3 and log.note_link == "/activities/3"
    assert log.to_note_text == "Thu 19 Nov, Fri 20 Nov and Sat 21 Nov"


@pytest.mark.parametrize(
    ("days", "words"),
    [
        (["2026-11-19"], "Thu 19 Nov"),
        (["2026-11-20", "2026-11-19"], "Thu 19 Nov and Fri 20 Nov"),
        (["2026-11-21", "2026-11-20", "2026-11-19"], "Thu 19 Nov, Fri 20 Nov and Sat 21 Nov"),
    ],
)
def test_the_strip_names_the_dates_in_words_oldest_first(days, words):
    assert diary._dates_in_words(days) == words


def test_the_strip_names_only_the_newest_five_and_counts_the_rest():
    days = [f"2026-11-{number}" for number in range(26, 18, -1)]  # eight runs, newest first
    assert diary._dates_in_words(days) == (
        "Sun 22 Nov, Mon 23 Nov, Tue 24 Nov, Wed 25 Nov, Thu 26 Nov and 3 earlier"
    )


# ---------------------------------------------------------------- the latest entry


def test_the_latest_entry_is_the_newest_run_with_its_easy_and_its_feel(conn):
    add_run(conn, 1, "2026-11-20")
    add_run(conn, 2, "2026-12-01", distance=7510.0, duration=2787.0, avg_hr=134,
            **in_zones(227, 1100, 1078, 0, 0, **ZONES_A))  # fmt: skip
    save(conn, 2, "feel", num=4)
    latest = build(conn).latest
    assert (latest.id, latest.date_label, latest.distance) == (2, "Tue 1 Dec", "7.51 km")
    assert latest.details == "46:27 · 6:11 /km · HR 134"
    assert latest.easy.share == "55%" and (latest.feel, latest.feel_out_of) == (4, 5)


def test_the_latest_entry_has_no_feel_when_none_was_saved_and_only_the_first_page_has_one(conn):
    add_run(conn, 1, "2026-12-01")
    assert build(conn).latest.feel is None
    assert diary.build(conn, TODAY, before=date(2026, 11, 30)).latest is None


# ---------------------------------------------------------------- paging back through the weeks


def test_the_first_page_has_twelve_weeks_and_a_link_to_the_twelve_before(conn):
    add_run(conn, 1, "2025-01-06")
    log = build(conn)
    assert log.newer_link == ""
    assert log.older_link == "/?before=2026-09-14"  # the Monday the first page starts on
    earlier = diary.build(conn, TODAY, before=date(2026, 9, 14))
    assert weeks_of(earlier)[0].label == "7–13 Sep" and weeks_of(earlier)[-1].label == "22–28 Jun"
    assert len(weeks_of(earlier)) == 12
    assert earlier.newer_link == "/"  # the page after it is the first page


def test_paging_back_has_no_gaps_and_no_overlaps(conn):
    add_run(conn, 1, "2025-01-06")
    mondays, pages = [], 0
    log = build(conn)
    while True:
        mondays += [week.days[0].day for week in weeks_of(log)]
        pages += 1
        if not log.older_link:
            break
        log = diary.build(conn, TODAY, before=date.fromisoformat(log.older_link.split("=")[1]))
    assert pages == 9 and len(mondays) == 9 * diary.WEEKS_PER_PAGE
    # Newest first, each exactly a week before the one above it: nothing missing, nothing twice.
    assert all(
        later - earlier == timedelta(weeks=1)
        for earlier, later in zip(mondays[::-1], mondays[::-1][1:], strict=False)
    )
    assert date(2025, 1, 6) in mondays  # and it reaches the first run's week


def test_the_page_before_a_middle_page_links_forward_to_the_page_after_it(conn):
    add_run(conn, 1, "2024-01-01")
    middle = diary.build(conn, TODAY, before=date(2026, 6, 22))
    assert weeks_of(middle)[0].label == "15–21 Jun"
    newer = diary.build(conn, TODAY, before=date.fromisoformat(middle.newer_link.split("=")[1]))
    assert weeks_of(newer)[-1].label == "22–28 Jun"  # it starts the week after the middle one ends
    assert weeks_of(newer)[0].label == "7–13 Sep"


def test_a_date_in_the_future_gives_the_first_page_and_a_date_that_is_not_a_monday_is_snapped(conn):
    add_run(conn, 1, "2026-11-24")
    assert weeks_of(diary.build(conn, TODAY, before=date(2027, 6, 1)))[0].label == "30 Nov – 6 Dec"
    assert weeks_of(diary.build(conn, TODAY, before=date(2026, 9, 17)))[0].label == "7–13 Sep"


def test_there_is_no_older_link_once_the_first_run_is_in_view(conn):
    add_run(conn, 1, "2026-10-05")
    assert build(conn).older_link == ""


# ---------------------------------------------------------------- the rail


def test_the_rail_has_this_year_the_years_and_the_last_four_full_weeks(conn):
    add_run(conn, 1, "2025-06-01", distance=100000.0, duration=36000.0)
    add_run(conn, 2, "2026-03-01", distance=20000.0, duration=7200.0)
    # The last four full weeks before 30 Nov are 2 Nov to 29 Nov. This run is in the week still going.
    add_run(conn, 3, "2026-12-01", distance=5000.0, duration=1800.0)
    add_run(conn, 4, "2026-11-10", duration=2000.0, **in_zones(0, 1000, 500, 500, 0, **ZONES_A))
    add_run(
        conn, 5, "2026-11-01", duration=2000.0, **in_zones(0, 0, 0, 2000, 0, **ZONES_A)
    )  # too early
    rail = build(conn).rail
    assert rail.year_title == "2026 so far" and rail.year_distance == "41.0"
    assert rail.year_line.startswith("4 runs ·")
    assert rail.last_year_line == "2025 in full: 100.0 km in 1 run"
    assert [(year.label, year.distance) for year in rail.years] == [("2026", "41"), ("2025", "100")]
    assert rail.longest_year_km == 100.0
    assert rail.effort_text == "Easy 50% · Zone 3 25% · Zone 4 and up 25%"
    assert [tone for _, tone in rail.effort_segments] == ["zone-2", "zone-3", "zone-4"]


def test_the_rail_says_when_the_zones_moved_this_year_and_stays_quiet_when_they_did_not(conn):
    add_run(conn, 1, "2026-03-01", **in_zones(1, 1, 1, 1, 1, **ZONES_A))
    assert build(conn).rail.zones_note == ""
    add_run(conn, 2, "2026-04-01", **in_zones(1, 1, 1, 1, 1, **ZONES_B))
    note = build(conn).rail.zones_note
    assert note.startswith("The zones moved 1 time this year")


def test_a_log_with_no_runs_says_so(conn):
    add_run(conn, 1, "2026-11-24", type_key="walking", is_run=0)
    assert build(conn).has_runs is False


# ---------------------------------------------------------------- the page itself


def test_an_empty_home_page_says_how_to_load_data_and_shows_no_calendar(client):
    page = client.get("/").text
    assert "Nothing here yet" in page and "<table" not in page


def recent(conn, **extra):
    today = date.today()
    add_run(conn, 1, (today - timedelta(days=1)).isoformat(), distance=8000.0, **extra)


def test_the_home_page_has_a_calendar_a_latest_entry_a_rail_and_no_tables_of_totals(client, conn):
    recent(conn)
    page = client.get("/").text
    assert (
        '<table class="calendar">' in page and 'class="latest"' in page and 'class="rail"' in page
    )
    assert page.count('<tr class="week">') == diary.WEEKS_PER_PAGE
    assert 'class="tile"' not in page and '<table class="easy"' not in page
    assert 'href="/totals">All the tables' in page and 'href="/runs">All runs' in page


def test_a_dot_is_a_link_with_its_figures_as_its_name_and_a_hover(client, conn):
    recent(conn, avg_hr=141, **in_zones(1, 1, 1, 1, 1, **ZONES_A))
    link = re.search(
        r'<td class="day[^"]*"><a href="(/activities/1)" title="([^"]+)" aria-label="([^"]+)"',
        client.get("/").text,
    )
    assert link, "the run's dot is not a link"
    assert link.group(2) == link.group(
        3
    ) and "8.0 km, average heart rate 141 (zone 3)" in link.group(2)
    assert 'class="dot zone-3"' in client.get("/").text


def test_the_ring_the_strip_and_the_key_come_together(client, conn):
    set_profile(conn, enrichment_start_date="2020-01-01")
    recent(conn)
    page = client.get("/").text
    assert 'class="ring"' in page
    assert "1 run has no feel or effort yet." in page and 'href="/activities/1">Add notes' in page
    save(conn, 1, "feel", num=3)
    page = client.get("/").text
    assert 'class="ring"' not in page.split('<table class="calendar">')[1].split("</table>")[0]
    assert 'class="strip"' not in page


def test_today_is_marked_even_without_a_run(client, conn):
    add_run(conn, 1, (date.today() - timedelta(days=30)).isoformat())
    assert client.get("/").text.count('class="day today"') == 1


def test_the_weeks_pager_goes_back_and_forward(client, conn):
    add_run(conn, 1, (date.today() - timedelta(days=400)).isoformat())
    page = client.get("/").text
    assert "Earlier weeks →" in page and "Later weeks" not in page
    older = re.search(r'href="(/\?before=[\d-]+)">Earlier weeks', page).group(1)
    second = client.get(older).text
    assert 'href="/">← Later weeks' in second and "Latest entry" not in second


@pytest.mark.parametrize("bad", ["yesterday", "2026-13-01", "0001-01-01", "9999-12-31"])
def test_a_bad_date_for_the_weeks_is_refused_in_words_and_not_echoed(client, conn, bad):
    page = client.get(f"/?before={bad}")
    assert page.status_code == 400
    assert "Something went wrong" in page.text and bad not in page.text.split("<main")[1]


def test_the_home_page_names_its_menu_entry_and_no_other(client, conn):
    page = client.get("/").text
    assert re.findall(r'<a href="[^"]*" aria-current="page">([^<]+)</a>', page) == ["Log"]
    assert re.findall(
        r'<a href="[^"]*" aria-current="page">([^<]+)</a>', client.get("/totals").text
    ) == ["Totals"]
    assert re.findall(
        r'<a href="[^"]*" aria-current="page">([^<]+)</a>', client.get("/runs").text
    ) == ["Runs"]
    assert re.findall(
        r'<a href="[^"]*" aria-current="page">([^<]+)</a>', client.get("/settings").text
    ) == ["Settings"]


# ---------------------------------------------------------------- the entries either side of a run


def test_a_run_links_to_the_run_before_and_the_run_after_it(client, conn):
    add_run(conn, 1, "2026-11-20")
    add_run(conn, 2, "2026-11-24")
    add_run(conn, 3, "2026-11-28")
    add_run(conn, 9, "2026-11-26", type_key="indoor_cycling", is_run=0)  # never in the way
    middle = client.get("/activities/2").text
    assert '<a href="/activities/1">← Fri 20 Nov</a>' in middle
    assert '<a href="/activities/3">Sat 28 Nov →</a>' in middle
    # The first entry has nothing before it, and the last has nothing after it.
    assert "←" not in re.search(
        r'<nav class="entry-nav".*?</nav>', client.get("/activities/1").text, re.S
    ).group(0)
    assert "→" not in re.search(
        r'<nav class="entry-nav".*?</nav>', client.get("/activities/3").text, re.S
    ).group(0)
    older, newer = runs.neighbours(conn, runs.get_activity(conn, 1))
    assert older is None and newer.id == 2
    older, newer = runs.neighbours(conn, runs.get_activity(conn, 3))
    assert older.id == 2 and newer is None


def test_other_activities_step_through_other_activities(conn):
    add_run(conn, 1, "2026-11-20")
    add_run(conn, 2, "2026-11-21", type_key="indoor_cycling", is_run=0)
    add_run(conn, 3, "2026-11-22", type_key="walking", is_run=0)
    older, newer = runs.neighbours(conn, runs.get_activity(conn, 3))
    assert older.id == 2 and newer is None


def test_the_latest_entry_wraps_instead_of_squeezing_its_figures_at_a_laptops_width():
    """A grid of five columns left the run's figures 31 px wide at 1024 px, with the rail showing."""
    from runlog.web.app import STATIC_DIR

    css = (STATIC_DIR / "app.css").read_text()
    wide = css.split("@media (min-width: 48rem) {", 1)[1].split("\n}", 1)[
        0
    ]  # the card's wide rules
    assert ".latest { display: flex; flex-wrap: wrap;" in wide
    assert "grid-template-columns" not in wide  # the five-column grid is what starved the run
    assert ".latest-run { flex: 1 1 11rem;" in wide  # the run's figures always get room to read
