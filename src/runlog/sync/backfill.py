"""Bring the whole history from Garmin into the database (plan M6): the `runlog backfill` command.

It asks Garmin for the complete activity list (the Personal API reaches the account's first
activity, Phase 0), saves each activity's list entry, detail JSON and original file the same way
`fetch` does, fetches the wellness data for a stretch of days, and then parses everything into the
database. Zone times and the run and walk split arrive with every old run (M5b).

It is safe to stop and run again. The raw store is the checkpoint: an activity whose detail and
file are already saved is not downloaded again, so a second run only does what is missing, and a
run with nothing missing changes nothing. It never deletes anything and never touches your notes.

A backfill takes half an hour or more at one request a second, so while it runs it touches its row
in `sync_runs` every few seconds (the heartbeat). That row is also the lock: a sync can't start
until it finishes, and the other way round.

`--dry-run` only asks for the list and says how much there is to do and roughly how long it would
take. Nothing is downloaded or changed.
"""

import logging
import math
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta

from runlog.config import Settings
from runlog.db import connect, pending_versions
from runlog.raw_store import RawStore
from runlog.run_types import is_run_type
from runlog.sync import runner
from runlog.sync.fetch import FetchResult, fetch_activity
from runlog.sync.parse import parse_all
from runlog.sync.reconcile import Reconciliation, build_report

log = logging.getLogger(__name__)

DEFAULT_WELLNESS_DAYS = 365  # wellness defaults to the last twelve months, and can be extended
WELLNESS_BLOCK_DAYS = 90  # fetched in blocks, so one failing stretch can't lose the others
WELLNESS_REQUESTS_PER_BLOCK = 15  # three 30-day chunks of five kinds of data
EXTRA_SECONDS_PER_REQUEST = 0.3  # what a request takes beyond the throttle pause
HEARTBEAT_EVERY_S = 20.0
PROGRESS_EVERY = 25  # a progress line after this many downloads

Say = Callable[[str], None]


@dataclass
class BackfillOutcome:
    """What a backfill (or a dry run) did. `status` is "ok", "failed" or "busy"."""

    status: str
    message: str
    error: str | None = None
    dry_run: bool = False
    listed: int = 0  # activities Garmin listed
    runs: int = 0  # of those, runs
    to_download: int = 0  # activities that still needed their detail or file
    estimated_minutes: int | None = None  # a dry run's guess
    wellness_asked: int = 0  # days of wellness data asked for (0: not fetched)
    wellness_days: int = 0  # days of it saved
    new_runs: int = 0
    new_other: int = 0
    updated: int = 0
    report: Reconciliation | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def run_backfill(
    settings: Settings,
    *,
    since: date | None = None,
    wellness_days: int = DEFAULT_WELLNESS_DAYS,
    dry_run: bool = False,
    parse: bool = True,
    today: date | None = None,
    say: Say = lambda text: None,
    clock: Callable[[], float] = time.monotonic,
) -> BackfillOutcome:
    """Run a backfill and say how it went. Never raises: a failure comes back as an outcome.

    `say` receives progress in plain words as it goes. `since` leaves out activities before a date.
    `wellness_days` is how many days of wellness data to fetch (0 for none).
    """
    if not settings.garmin_api_key:
        return BackfillOutcome("failed", runner.NO_KEY)
    if not settings.db_path.exists():
        return BackfillOutcome("failed", runner.NO_DATABASE)

    with closing(connect(settings.db_path)) as conn:
        if pending_versions(conn):
            return BackfillOutcome("failed", runner.NEEDS_UPDATE)

        if dry_run:  # it only reads, so it takes no lock
            return _guarded(
                conn, settings, None, since, wellness_days, True, parse, today, say, clock
            )

        run_id = runner.begin_run(conn, kind=runner.BACKFILL_KIND)
        if run_id is None:
            other = runner.running_kind(conn)
            return BackfillOutcome(
                "busy",
                "A sync is running right now. Try the backfill again in a minute or so."
                if other == runner.KIND
                else "A backfill is already running. If it has died, it is ignored ten minutes "
                "after its last sign of life.",
            )
        outcome = _guarded(
            conn, settings, run_id, since, wellness_days, False, parse, today, say, clock
        )
        runner.finish_run(conn, run_id, _as_row(outcome))
        log.info("Backfill %s: %s", outcome.status, outcome.message)
        return outcome


def _guarded(conn, settings, run_id, since, wellness_days, dry_run, parse, today, say, clock):
    """Run the backfill, turning a stop or a crash into an outcome so the lock is always freed."""
    try:
        return _backfill(
            conn,
            settings,
            run_id,
            since,
            wellness_days,
            dry_run,
            parse,
            today or date.today(),
            say,
            clock,
        )
    except KeyboardInterrupt:
        return BackfillOutcome(
            "failed", "Stopped. What was saved is kept: run it again to carry on.", error="stopped"
        )
    except Exception as error:  # a backfill must never leave its row saying "running"
        log.exception("The backfill failed unexpectedly")
        return BackfillOutcome(
            "failed",
            "Something went wrong during the backfill. What was saved is kept: run it again.",
            error=f"{type(error).__name__}: {error}",
        )


def _as_row(outcome: BackfillOutcome) -> runner.SyncOutcome:
    """The outcome in the shape `sync_runs` keeps."""
    return runner.SyncOutcome(
        outcome.status,
        outcome.message,
        error=outcome.error,
        seen=outcome.listed,
        new_runs=outcome.new_runs,
        new_other=outcome.new_other,
        updated=outcome.updated,
        wellness_days=outcome.wellness_days,
    )


def _backfill(
    conn: sqlite3.Connection,
    settings: Settings,
    run_id: int | None,
    since: date | None,
    wellness_days: int,
    dry_run: bool,
    parse: bool,
    today: date,
    say: Say,
    clock: Callable[[], float],
) -> BackfillOutcome:
    # Imported here so the commands that don't talk to Garmin don't need its libraries.
    from runlog.garmin import GarminAuthError, GarminError, open_source

    store = RawStore(settings.raw_dir)
    before = runner.snapshot(conn, date(1900, 1, 1))
    last_beat = clock()

    def beat() -> None:
        nonlocal last_beat
        if run_id is not None and clock() - last_beat >= HEARTBEAT_EVERY_S:
            runner.touch_run(conn, run_id)
            last_beat = clock()

    fetched = FetchResult()
    try:
        with open_source(
            settings.garmin_api_key,
            settings.bearer_token_file,
            throttle_s=settings.garmin_throttle_seconds,
        ) as source:
            say("Asking Garmin for the whole activity list...")
            listed = list(source.list_activities(start_date=since, end_date=today))
            if not listed:
                return BackfillOutcome(
                    "ok", "Garmin lists no activities in that window.", dry_run=dry_run
                )
            runs = sum(
                1 for a in listed if is_run_type((a.get("activityType") or {}).get("typeKey", ""))
            )
            days = sorted(a["startTimeLocal"][:10] for a in listed if a.get("startTimeLocal"))
            if not dry_run:  # a dry run's final message says the same thing
                say(
                    f"Garmin lists {len(listed)} activities ({runs} runs), {days[0]} to {days[-1]}."
                )

            missing_detail = [a for a in listed if not store.has_activity_detail(a["activityId"])]
            missing_file = [a for a in listed if not store.has_activity_file(a["activityId"])]
            todo = [
                a
                for a in listed
                if not store.has_activity_detail(a["activityId"])
                or not store.has_activity_file(a["activityId"])
            ]
            wellness_requests = (
                math.ceil(wellness_days / WELLNESS_BLOCK_DAYS) * WELLNESS_REQUESTS_PER_BLOCK
                if wellness_days > 0
                else 0
            )
            requests = len(missing_detail) + len(missing_file) + wellness_requests
            seconds_each = settings.garmin_throttle_seconds + EXTRA_SECONDS_PER_REQUEST
            minutes = math.ceil(requests * seconds_each / 60)

            if dry_run:
                return BackfillOutcome(
                    "ok",
                    f"Garmin lists {len(listed)} activities ({runs} runs), "
                    f"{days[0]} to {days[-1]}. "
                    f"{len(todo)} still need their detail or file: about {requests} requests, "
                    f"roughly {minutes} minutes at this pace, plus a minute or two to read the "
                    f"files into the database. Nothing was downloaded.",
                    dry_run=True,
                    listed=len(listed),
                    runs=runs,
                    to_download=len(todo),
                    estimated_minutes=minutes,
                )

            say(
                f"{len(todo)} of them still need a download: about {minutes} minutes. "
                "It is safe to stop and run it again."
            )
            started, done = clock(), 0
            needs = {a["activityId"] for a in todo}
            for number, summary in enumerate(listed, start=1):
                fetch_activity(source, store, summary, number, len(listed), False, False, fetched)
                beat()
                if summary["activityId"] in needs:
                    done += 1
                    if done % PROGRESS_EVERY == 0 and done < len(todo):
                        left = (clock() - started) / done * (len(todo) - done) / 60
                        minutes_left = math.ceil(left)
                        unit = "minute" if minutes_left == 1 else "minutes"
                        say(f"Downloaded {done} of {len(todo)}; about {minutes_left} {unit} left.")

            if wellness_days > 0:
                _fetch_wellness(source, store, today, wellness_days, fetched, say, beat)
            _fetch_zones(source, store, fetched)
    except GarminAuthError as error:
        return BackfillOutcome(
            "failed",
            "Garmin refused the key: it may have expired. What was saved so far is kept.",
            error=str(error),
        )
    except GarminError as error:
        return BackfillOutcome(
            "failed",
            f"Could not get the list from Garmin ({error}). What was saved so far is kept.",
            error=str(error),
        )

    problems = list(fetched.failures)
    if parse:
        say("Reading the files into the database...")
        parsed = parse_all(conn, store)
        problems += parsed.failures
        if run_id is not None:
            runner.touch_run(conn, run_id)

    after = runner.snapshot(conn, date(1900, 1, 1))
    new_ids = after.keys() - before.keys()
    report = build_report(conn, store, listed, since=since) if parse else None
    outcome = BackfillOutcome(
        "ok",
        "",
        listed=len(listed),
        runs=runs,
        to_download=len(todo),
        wellness_asked=wellness_days,
        wellness_days=fetched.wellness_days,
        new_runs=sum(1 for i in new_ids if after[i][0]),
        new_other=sum(1 for i in new_ids if not after[i][0]),
        updated=sum(1 for i in before.keys() & after.keys() if before[i] != after[i]),
        report=report,
    )
    if problems:
        outcome.status, outcome.error = "failed", "; ".join(problems)
    elif report is not None and not report.ok:
        outcome.status = "failed"
    outcome.message = _message(outcome, problems, days)
    return outcome


def _fetch_wellness(source, store: RawStore, today: date, wellness_days: int, fetched: FetchResult,
                    say: Say, beat: Callable[[], None]) -> None:  # fmt: skip
    """Wellness data for the last `wellness_days` days, newest block first, a block at a time.

    A block that fails is noted and the others carry on, so one bad stretch (a time before the
    watch existed, say) doesn't lose the rest. An authentication failure is raised.
    """
    from runlog.garmin import GarminAuthError, GarminError

    stop = today - timedelta(days=wellness_days - 1)
    end = today
    while end >= stop:
        start = max(stop, end - timedelta(days=WELLNESS_BLOCK_DAYS - 1))
        say(f"Wellness data {start} to {end}...")
        try:
            days = source.wellness_days(start, end)
        except GarminAuthError:
            raise
        except GarminError as error:
            fetched.failures.append(f"wellness data {start} to {end}: {error}")
            log.warning("Could not fetch wellness data %s to %s: %s", start, end, error)
        else:
            for day, data in days.items():
                store.save_wellness_day(day, data)
            fetched.wellness_days += len(days)
        beat()
        end = start - timedelta(days=1)


def _fetch_zones(source, store: RawStore, fetched: FetchResult) -> None:
    """Garmin's heart rate zones, as `fetch` does: one small request."""
    from runlog.garmin import GarminAuthError, GarminError

    try:
        zones = source.heart_rate_zones()
    except GarminAuthError:
        raise
    except GarminError as error:
        fetched.failures.append(f"heart rate zones: {error}")
        log.warning("Could not fetch the heart rate zones: %s", error)
    else:
        if zones is not None:
            store.save_profile_data("heart_rate_zones", zones)
            fetched.profile_saved = True


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number} {singular if number == 1 else plural}"


def _message(outcome: BackfillOutcome, problems: list[str], days: list[str]) -> str:
    """The result in plain words."""
    new = _count(outcome.new_runs, "new run", "new runs")
    if outcome.new_other:
        new += " and " + _count(outcome.new_other, "other activity", "other activities")
    wellness = (
        f"wellness for {_count(outcome.wellness_days, 'day', 'days')}"
        if outcome.wellness_asked
        else "wellness not fetched"
    )
    base = (
        f"Garmin lists {outcome.listed} activities ({outcome.runs} runs), {days[0]} to {days[-1]}. "
        f"Brought in {new}"
        + (f", updated {outcome.updated}" if outcome.updated else "")
        + f"; {wellness}"
    )
    if problems:
        count = len(problems)
        return (
            f"{base}. But {_count(count, 'thing', 'things')} could not be downloaded or read, so "
            f"run it again to retry {'them' if count != 1 else 'it'} ({problems[0]})."
        )
    report = outcome.report
    if report is None:
        return f"{base}. Not read into the database yet: run `runlog parse`."
    if not report.ok:
        years = ", ".join(str(year) for year in report.differing_years)
        return f"{base}. The counts differ for {years}: see the table."
    return f"{base}. The counts reconcile."
