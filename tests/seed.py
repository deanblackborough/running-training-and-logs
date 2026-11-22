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
