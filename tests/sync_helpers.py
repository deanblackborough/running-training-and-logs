"""Made-up Garmin activities for the sync tests. Every value is invented."""

from datetime import date

from fakes import FakeSource, make_full_summary
from fit_factory import lap, make_fit_zip


def summary(activity_id, day: date | None = None, type_key="running", **overrides):
    """A made-up list entry for an activity on `day` (today when left out)."""
    day = day or date(2026, 11, 22)
    return make_full_summary(
        activity_id,
        type_key=type_key,
        startTimeLocal=f"{day} 08:30:00",
        startTimeGMT=f"{day} 07:30:00",
        **overrides,
    )


def detail(activity_id, feel=None, effort=None):
    """A made-up detail JSON. Self evaluation is only in here, and only once it was answered."""
    inner = {}
    if feel is not None:
        inner["directWorkoutFeel"] = feel
    if effort is not None:
        inner["directWorkoutRpe"] = effort
    return {"activityId": activity_id, "summaryDTO": inner, "splitSummaries": []}


def source_with(*activities, **kwargs):
    """A fake Garmin that lists these activities, each with a small valid FIT file."""
    source = FakeSource(activities=list(activities), **kwargs)
    for item in activities:
        source.files[item["activityId"]] = make_fit_zip([lap(), lap()])
    return source


def add_sync(conn, started, status="ok", *, kind="sync", message="", finished=None):
    """Put a finished sync (or backfill) into sync_runs. Times are UTC datetimes."""

    def stamp(moment):
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    from datetime import timedelta

    conn.execute(
        "INSERT INTO sync_runs (kind, started_at, finished_at, status, message)"
        " VALUES (?, ?, ?, ?, ?)",
        (kind, stamp(started), stamp(finished or started + timedelta(minutes=1)), status, message),
    )
    conn.commit()
