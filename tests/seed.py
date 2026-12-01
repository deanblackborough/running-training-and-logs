"""A small made-up training log for the export tests. Every value is invented.

Garmin's own name for each run is deliberately a place ("Sandwell Running"), like the real ones,
so the tests can check that it never reaches the export.
"""

import sqlite3

from runlog import profile

GARMIN_NAME = "Sandwell Running"


def add_run(conn, activity_id, day, *, hour=7, type_key="running", is_run=1, distance=8000.0,
            duration=2700.0, avg_hr=150, max_hr=170, **extra):  # fmt: skip
    """Insert an activity. Extra keyword arguments set other columns (watch_feel, avg_cadence...)."""
    columns = {
        "garmin_activity_id": activity_id,
        "start_time_utc": f"{day}T{hour:02d}:30:00Z",
        "local_date": day,
        "type": type_key,
        "is_run": is_run,
        "garmin_name": GARMIN_NAME,
        "distance_m": distance,
        "duration_s": duration,
        "avg_hr": avg_hr,
        "max_hr": max_hr,
        **extra,
    }
    conn.execute(
        f"INSERT INTO activities ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        list(columns.values()),
    )
    conn.commit()


def add_laps(conn, activity_id, *laps):
    """Each lap is (distance_m, seconds, avg_hr, is_partial), and optionally the climb in metres."""
    for index, (distance, seconds, heart_rate, partial, *climb) in enumerate(laps):
        conn.execute(
            "INSERT INTO laps (activity_id, lap_index, distance_m, duration_s, avg_hr, is_partial,"
            " elev_gain_m) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (activity_id, index, distance, seconds, heart_rate, int(partial), *(climb or [None])),
        )
    conn.commit()


def save(conn, activity_id, key, num=None, text=None, note=None):
    """Save one enrichment value, by type key, straight into the database."""
    type_id = conn.execute("SELECT id FROM enrichment_types WHERE key = ?", (key,)).fetchone()[0]
    conn.execute(
        "INSERT INTO enrichments (activity_id, type_id, value_num, value_text, note)"
        " VALUES (?, ?, ?, ?, ?)",
        (activity_id, type_id, num, text, note),
    )
    conn.commit()


def set_profile(conn: sqlite3.Connection, **values: str):
    for key, value in values.items():
        profile.set_value(conn, key, value, "user")
    conn.commit()


def make_training_log(conn):
    """Six activities around 2026-11-22. With weeks=4 the window starts on 2026-10-26.

    1  2026-11-01  run, before the notes start date, no notes
    2  2026-11-12  run, after the start date, no notes
    3  2026-11-15  run, full notes, three full laps and a leftover
    4  2026-11-20  run, the watch recorded feel and effort but nothing is saved
    5  2026-11-16  indoor cycling
    6  2026-01-01  run, outside the window
    """
    set_profile(conn, enrichment_start_date="2026-11-10")
    add_run(conn, 1, "2026-11-01", distance=10000.0, duration=3600.0, avg_hr=140)
    add_run(conn, 2, "2026-11-12", distance=5000.0, duration=1500.0, avg_hr=145)
    add_run(conn, 3, "2026-11-15", distance=8200.0, duration=2830.0, avg_hr=151, max_hr=170,
            avg_cadence=160.4, elev_gain_m=55.2, aerobic_training_effect=3.14,
            anaerobic_training_effect=0.42, training_load=119.6)  # fmt: skip
    add_laps(conn, 3, (1000.0, 360.0, 140, False), (1000.0, 340.0, 150, False),
             (1000.0, 350.0, 155, False), (700.0, 245.0, 150, True))  # fmt: skip
    add_run(conn, 4, "2026-11-20", distance=6990.0, duration=2725.0, avg_hr=138,
            watch_feel=50, watch_rpe=40)  # fmt: skip
    add_run(conn, 5, "2026-11-16", type_key="indoor_cycling", is_run=0, distance=0.0,
            duration=1011.0, avg_hr=111)  # fmt: skip
    add_run(conn, 6, "2026-01-01")
    save(conn, 3, "title", text="Hill reps by the canal")
    save(conn, 3, "notes", text="stiff after\nsitting all day")
    save(conn, 3, "feel", num=3)
    save(conn, 3, "rpe", num=6)
    save(conn, 3, "back", num=4, note="from km 5")
    save(conn, 3, "achilles", num=0)


# ---------------------------------------------------------------- a longer made-up log (M8)

ZONES_A = dict(zone1_low_bpm=98, zone2_low_bpm=123, zone3_low_bpm=139, zone4_low_bpm=151,
               zone5_low_bpm=165, zone5_high_bpm=177)  # fmt: skip
ZONES_B = dict(zone1_low_bpm=103, zone2_low_bpm=128, zone3_low_bpm=144, zone4_low_bpm=156,
               zone5_low_bpm=170, zone5_high_bpm=182)  # fmt: skip


def in_zones(z1, z2, z3, z4, z5, below=0, **ranges):
    """The columns for a run's time in each zone, and its zone ranges (ZONES_A or ZONES_B)."""
    return {"zone1_s": z1, "zone2_s": z2, "zone3_s": z3, "zone4_s": z4, "zone5_s": z5,
            "below_zone1_s": below, **ranges}  # fmt: skip


def add_wellness(conn, day, *, resting_hr=50, hrv=60, sleep_s=26000, sleep_score=75, steps=None):
    conn.execute(
        "INSERT INTO wellness_daily (date, resting_hr, hrv_last_night, sleep_duration_s,"
        " sleep_score, steps) VALUES (?, ?, ?, ?, ?, ?)",
        (day, resting_hr, hrv, sleep_s, sleep_score, steps),
    )
    conn.commit()


def make_long_log(conn):
    """Eleven runs and two other activities from 2 September to 22 November 2026, all invented.

    With today = 2026-11-22 (a Sunday), weeks=4 starts the window on 2026-10-26, so September and
    October are history. It has two sets of heart rate zones (A, then B, then A and B again), a
    quality session in every part, a run with no zone times, a run with the watch's answers only,
    saved ratings, and wellness from 18 October with gaps on 5 to 8 and 12 to 13 November.
    """
    set_profile(conn, enrichment_start_date="2026-10-01")
    # September: the first run is on the 2nd. Zones A.
    add_run(conn, 10, "2026-09-02", distance=8000.0, duration=2700.0, avg_hr=148,
            elev_gain_m=40.0, **in_zones(300, 1100, 900, 350, 50, below=0, **ZONES_A))  # fmt: skip
    add_run(conn, 11, "2026-09-13", distance=16000.0, duration=5400.0, avg_hr=150,
            elev_gain_m=120.0, **in_zones(600, 2400, 1500, 800, 100, **ZONES_A))  # fmt: skip
    add_run(conn, 12, "2026-09-20", distance=6000.0, duration=1800.0, avg_hr=165,
            elev_gain_m=10.0, **in_zones(50, 50, 300, 900, 500, **ZONES_A))  # fmt: skip
    # October, before the window. Notes start on the 1st; zones move to B on the 18th.
    add_run(conn, 13, "2026-10-04", distance=7000.0, duration=2400.0, avg_hr=146,
            **in_zones(400, 1300, 600, 100, 0, **ZONES_A))  # fmt: skip
    add_run(conn, 14, "2026-10-18", distance=12000.0, duration=4200.0, avg_hr=149,
            **in_zones(300, 1800, 1500, 600, 0, **ZONES_B))  # fmt: skip
    save(conn, 13, "back", num=2)
    save(conn, 14, "back", num=3)
    save(conn, 14, "achilles", num=1)
    # The window: the weeks of 26 Oct and 2 Nov are compact when two weeks are shown in full.
    add_run(conn, 20, "2026-10-27", distance=8000.0, duration=2760.0, avg_hr=147,
            **in_zones(300, 1500, 800, 160, 0, **ZONES_B))  # fmt: skip
    add_run(conn, 21, "2026-11-03", distance=9000.0, duration=3200.0, avg_hr=149,
            **in_zones(300, 1700, 900, 300, 0, **ZONES_B))  # fmt: skip
    add_run(conn, 22, "2026-11-10", distance=6500.0, duration=2100.0, avg_hr=163,
            **in_zones(100, 200, 400, 1100, 300, **ZONES_B))  # fmt: skip
    add_laps(conn, 22, (1000.0, 330.0, 150, False, 5.0), (1000.0, 320.0, 165, False, 3.0),
             (500.0, 150.0, 170, True, 0.0))  # fmt: skip
    add_run(conn, 23, "2026-11-14", distance=10000.0, duration=3500.0, avg_hr=146,
            **in_zones(400, 2000, 900, 200, 0, **ZONES_B))  # fmt: skip
    add_laps(conn, 23, (1000.0, 350.0, 144, False, 4.0), (1000.0, 345.0, 147, False, 6.0))
    add_run(conn, 24, "2026-11-17", distance=5000.0, duration=1700.0, avg_hr=150)  # no zone times
    add_run(conn, 25, "2026-11-21", distance=14000.0, duration=5000.0, avg_hr=148,
            **in_zones(500, 2600, 1500, 400, 0, **ZONES_A))  # fmt: skip
    add_run(conn, 26, "2026-11-22", distance=5000.0, duration=1650.0, avg_hr=151,
            watch_feel=75, watch_rpe=50, **in_zones(200, 700, 500, 250, 0, **ZONES_B))  # fmt: skip
    save(conn, 22, "feel", num=3)
    save(conn, 22, "rpe", num=8)
    save(conn, 23, "back", num=4, note="from km 5")
    save(conn, 25, "title", text="Long one by the river")
    save(conn, 25, "notes", text="felt strong\nlast 3 km easy")
    add_run(conn, 30, "2026-11-04", type_key="strength_training", is_run=0, distance=0.0,
            duration=2400.0, avg_hr=None)  # fmt: skip
    add_run(conn, 31, "2026-11-18", type_key="indoor_cycling", is_run=0, distance=0.0,
            duration=3000.0, avg_hr=120)  # fmt: skip
    # Wellness from 18 October, with no figures for 5 to 8 November and 12 to 13 November.
    for number in range(18):
        day = f"2026-10-{18 + number:02d}" if number < 14 else f"2026-11-{number - 13:02d}"
        add_wellness(conn, day, resting_hr=50 + number % 3, hrv=60 + number % 5,
                     sleep_s=26000 + number * 60, sleep_score=75 + number % 4)  # fmt: skip
    for number in range(9, 23):
        if number not in (12, 13):
            add_wellness(conn, f"2026-11-{number:02d}", resting_hr=48 + number % 4,
                         hrv=62 + number % 6, sleep_s=25500 + number * 30,
                         sleep_score=78 + number % 3)  # fmt: skip


# ---------------------------------------------------------------- planned workouts (M10)


def plan_step(index, *, seconds=None, metres=None, hr=None, speed=None, cadence=None, zone=None,
              zone_of="heart_rate", intensity="active", name=None, repeat=None):  # fmt: skip
    """The columns of one planned step. A repeat marker is `repeat=(back_to_step, rounds)`.

    The duration is `seconds`, `metres`, or neither (until the lap button). The target is a range
    `hr` (bpm), `speed` (metres per second) or `cadence`, or a `zone` of kind `zone_of`.
    """
    column = {"step_index": index, "name": name, "intensity": intensity, "target_type": "open"}
    if repeat is not None:
        return {**column, "intensity": None, "duration_type": "repeat",
                "repeat_from": repeat[0], "repeat_times": repeat[1]}  # fmt: skip
    if seconds is not None:
        column.update(duration_type="time", duration_s=seconds)
    elif metres is not None:
        column.update(duration_type="distance", duration_m=metres)
    else:
        column["duration_type"] = "open"
    for kind, bounds in (("heart_rate", hr), ("speed", speed), ("cadence", cadence)):
        if bounds is not None:
            column.update(target_type=kind, target_low=bounds[0], target_high=bounds[1])
    if zone is not None:
        column.update(target_type=zone_of, target_zone=zone)
    return column


def plan_lap(step=None, seconds=300.0, *, avg_hr=None, max_hr=None, distance=None,
             inside=None, below=None, above=None):  # fmt: skip
    """One lap done against a planned step (or none): what it came to, and its seconds in range."""
    return {"planned_step": step, "duration_s": seconds, "avg_hr": avg_hr, "max_hr": max_hr,
            "distance_m": distance, "in_range_s": inside, "below_range_s": below,
            "above_range_s": above}  # fmt: skip


def add_workout(conn, activity_id, steps, laps=(), *, name="Easy 20 mins", sport="cycling",
                compliance=None):  # fmt: skip
    """Save a made-up planned workout for an activity, straight into the database."""
    conn.execute("INSERT INTO workouts (activity_id, name, sport) VALUES (?, ?, ?)",
                 (activity_id, name, sport))  # fmt: skip
    for step in steps:
        columns = {
            "activity_id": activity_id,
            "duration_type": "open",
            "target_type": "open",
            **step,
        }
        conn.execute(
            f"INSERT INTO workout_steps ({', '.join(columns)})"
            f" VALUES ({', '.join('?' for _ in columns)})",
            list(columns.values()),
        )
    for index, lap in enumerate(laps):
        columns = {"activity_id": activity_id, "lap_index": index, **lap}
        conn.execute(
            f"INSERT INTO laps ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            list(columns.values()),
        )
    conn.execute("UPDATE activities SET workout_compliance = ? WHERE garmin_activity_id = ?",
                 (compliance, activity_id))  # fmt: skip
    conn.commit()
