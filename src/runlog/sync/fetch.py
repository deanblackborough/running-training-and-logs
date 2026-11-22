"""Download recent Garmin data into the raw store (the `runlog fetch` command)."""

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from runlog.garmin import GarminAuthError, GarminError, GarminNoFileError, GarminSource
from runlog.raw_store import RawStore

log = logging.getLogger(__name__)


@dataclass
class FetchResult:
    activities_seen: int = 0
    activities_new: int = 0  # activities we had never saved before
    details_saved: int = 0
    files_saved: int = 0
    files_missing: int = 0  # activities Garmin has no original file for
    wellness_days: int = 0
    profile_saved: bool = False  # Garmin's heart rate zones
    seen_ids: list[int] = field(default_factory=list)  # every activity Garmin listed, in order
    wellness_dates: list[date] = field(default_factory=list)  # the days of wellness data saved
    failures: list[str] = field(default_factory=list)


def fetch_recent(
    source: GarminSource,
    store: RawStore,
    *,
    days: int,
    wellness_days: int | None = None,
    today: date | None = None,
    refresh: bool = False,
    refresh_details: bool = False,
) -> FetchResult:
    """Save the last `days` calendar days of activities and wellness data (today included).

    Safe to repeat. An activity's summary comes with the list, so it is always rewritten. Its
    detail and file are only downloaded if we don't have them yet, unless `refresh` is True.
    `refresh_details` downloads just the details again: a run's self evaluation (how it felt) is
    only in the detail, and can be answered on the watch after the run was first fetched.
    `wellness_days` makes the wellness window shorter than the activity window. One activity
    failing doesn't stop the others. An authentication failure stops everything, because every
    later request would fail the same way.
    """
    today = today or date.today()
    start = today - timedelta(days=days - 1)
    wellness_start = today - timedelta(days=(wellness_days or days) - 1)
    result = FetchResult()
    log.info("Fetching %d days: %s to %s", days, start, today)

    activities = list(source.list_activities(start_date=start, end_date=today))
    log.info("Garmin lists %d activities in that window", len(activities))
    for number, summary in enumerate(activities, start=1):
        fetch_activity(
            source, store, summary, number, len(activities), refresh, refresh_details, result
        )

    try:
        wellness = source.wellness_days(wellness_start, today)
    except GarminAuthError:
        raise
    except GarminError as error:
        result.failures.append(f"wellness data: {error}")
        log.warning("Could not fetch wellness data: %s", error)
    else:
        for day, data in wellness.items():
            store.save_wellness_day(day, data)
        result.wellness_days = len(wellness)
        result.wellness_dates = sorted(wellness)
        log.info("Saved wellness data for %d days", len(wellness))

    try:
        zones = source.heart_rate_zones()
    except GarminAuthError:
        raise
    except GarminError as error:
        result.failures.append(f"heart rate zones: {error}")
        log.warning("Could not fetch the heart rate zones: %s", error)
    else:
        if zones is not None:
            store.save_profile_data("heart_rate_zones", zones)
            result.profile_saved = True

    return result


def fetch_activity(
    source: GarminSource,
    store: RawStore,
    summary: dict,
    number: int,
    total: int,
    refresh: bool,
    refresh_details: bool,
    result: FetchResult,
) -> None:
    """Save one activity from the list: its summary, and its detail and file if we lack them.

    Used by `fetch` and `sync` for the recent days and by `backfill` for the whole history. A
    failed download is added to `result.failures` and doesn't stop anything, but an authentication
    failure is raised, because every later request would fail the same way.
    """
    activity_id = summary["activityId"]
    result.activities_seen += 1
    result.seen_ids.append(activity_id)
    if not store.has_activity_summary(activity_id):
        result.activities_new += 1
    store.save_activity_summary(activity_id, summary)

    if refresh or refresh_details or not store.has_activity_detail(activity_id):
        try:
            store.save_activity_detail(activity_id, source.activity_detail(activity_id))
            result.details_saved += 1
        except GarminAuthError:
            raise
        except GarminError as error:
            result.failures.append(f"activity {activity_id} detail: {error}")
            log.warning("Activity %s: could not fetch the detail: %s", activity_id, error)

    if refresh or not store.has_activity_file(activity_id):
        try:
            store.save_activity_file(activity_id, source.activity_file(activity_id))
            result.files_saved += 1
        except GarminAuthError:
            raise
        except GarminNoFileError:
            result.files_missing += 1
            log.info("Activity %s has no original file", activity_id)
        except GarminError as error:
            result.failures.append(f"activity {activity_id} file: {error}")
            log.warning("Activity %s: could not fetch the file: %s", activity_id, error)

    log.info("Activity %s done (%d of %d)", activity_id, number, total)
