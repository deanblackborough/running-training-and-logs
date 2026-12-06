"""The `runlog` command. Run `runlog --help` to see what it can do.

More commands arrive with later milestones.
"""

import argparse
import logging
import os
import sys
import tempfile
from collections.abc import Sequence
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from runlog.config import Settings, SettingsError, load_settings
from runlog.db import MigrationError, connect, migrate
from runlog.db.connection import PRIVATE_FOLDER
from runlog.logging_setup import configure_logging

log = logging.getLogger(__name__)


DEFAULT_EXPORT_WEEKS = 8


def iso_date(text: str) -> date:
    """An argument like 2026-11-01, as a date."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a date like 2026-11-01") from None


def history_months(text: str) -> int:
    """An argument like 12, or 'all', as a number of months of earlier history."""
    from runlog.export import MAX_HISTORY_MONTHS

    if text.lower() == "all":
        return MAX_HISTORY_MONTHS
    if not text.isdecimal() or not 0 <= int(text) <= MAX_HISTORY_MONTHS:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a number of months from 0 to {MAX_HISTORY_MONTHS}, or 'all'"
        )
    return int(text)


def data_dir_problem(folder: Path) -> str | None:
    """Why the app can't write to its data folder, in words, or None when it can.

    In Docker this is the usual first-run failure on Linux or a NAS: the folder belongs to someone
    other than the user the container runs as, and SQLite then says only "unable to open database
    file". The message names the real fix, so nobody reaches for chmod 777. It tries a real file
    rather than asking the permission bits, which ACLs and read-only mounts can contradict.
    """
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=PRIVATE_FOLDER)
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".write-test-"):
            pass
    except OSError as error:
        who = f" (user id {os.getuid()})" if hasattr(os, "getuid") else ""
        return (
            f"The data folder {folder} is not writable by this process{who}: {error.strerror}. "
            "In Docker, set RUNLOG_UID and RUNLOG_GID in .env to the user and group that own the "
            "data folder (`id -u` and `id -g` print yours), then start again. Do not make the "
            "folder writable by everyone."
        )
    return None


def cmd_init_db(settings: Settings, args: argparse.Namespace) -> int:
    """Create the database if it doesn't exist and apply any new migrations. Safe to repeat."""
    if problem := data_dir_problem(settings.data_dir):
        print(problem, file=sys.stderr)
        return 1
    try:
        with closing(connect(settings.db_path)) as conn:
            applied = migrate(conn)
    except MigrationError as error:
        print(f"Could not set up the database: {error}", file=sys.stderr)
        return 1

    if applied:
        print(f"Applied {len(applied)} migration(s): {', '.join(applied)}")
    else:
        print("The database is already up to date.")
    print(f"Database: {settings.db_path}")
    return 0


def read_new_password(from_stdin: bool) -> str | None:
    """The new password, typed twice at the terminal (nothing is shown), or read from stdin.

    None means the two did not match, or none was given: the reason has been printed.
    """
    if from_stdin:
        # One line, minus its line ending and nothing else: spaces are part of a passphrase.
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        import getpass

        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Same password again: "):
            print("The two passwords were not the same. Nothing was changed.", file=sys.stderr)
            return None
    return password


def cmd_set_password(settings: Settings, args: argparse.Namespace) -> int:
    """Set the one password that guards the web app, or change it.

    It keeps only a hash, in the database, and starts a new cookie-signing key, so every browser
    that was logged in is logged out. The running app notices at once: no restart is needed.
    """
    from runlog import auth_store
    from runlog.db import pending_versions

    if not settings.db_path.exists():
        print("There is no database yet. Run `runlog init-db` first.", file=sys.stderr)
        return 1
    password = read_new_password(args.stdin)
    if password is None:
        return 2
    try:
        with closing(connect(settings.db_path)) as conn:
            if pending_versions(conn):
                print("The database needs updating. Run `runlog init-db` first.", file=sys.stderr)
                return 1
            auth_store.set_password(conn, password)
    except ValueError as error:  # a password that is not allowed
        print(f"{error} Nothing was changed.", file=sys.stderr)
        return 2
    print("The password is set. Every browser that was logged in has been logged out.")
    return 0


def cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    """Run the web app. One process only: it also holds the daily sync (milestone M7)."""
    # Imported here so the other commands start fast and don't need the web libraries.
    import uvicorn

    from runlog.web.app import create_app

    if problem := data_dir_problem(settings.data_dir):
        print(problem, file=sys.stderr)
        return 1
    log.info("Serving on http://%s:%s", args.host, args.port)
    uvicorn.run(
        create_app(settings, schedule=True),
        host=args.host,
        port=args.port,
        log_level=settings.log_level.lower(),
    )
    return 0


def cmd_fetch(settings: Settings, args: argparse.Namespace) -> int:
    """Download recent Garmin data into data/raw/. Safe to repeat: saved files are kept."""
    if args.days < 1:
        print("--days must be at least 1", file=sys.stderr)
        return 2
    if not settings.garmin_api_key:
        print(
            "No Garmin API key. Put GARMIN_PERSONAL_API_KEY=<your key> in .env (see .env.example).",
            file=sys.stderr,
        )
        return 2

    # Imported here so the other commands start fast and don't need the Garmin libraries.
    from runlog.garmin import GarminError, open_source
    from runlog.raw_store import RawStore
    from runlog.sync.fetch import fetch_recent

    try:
        with open_source(
            settings.garmin_api_key,
            settings.bearer_token_file,
            throttle_s=settings.garmin_throttle_seconds,
        ) as source:
            result = fetch_recent(
                source, RawStore(settings.raw_dir), days=args.days, refresh=args.refresh
            )
    except GarminError as error:
        print(f"Fetch stopped: {error}", file=sys.stderr)
        return 1

    print(
        f"Activities: {result.activities_seen} listed, {result.activities_new} new. "
        f"Saved {result.details_saved} details and {result.files_saved} files "
        f"({result.files_missing} had no file). "
        f"Wellness: {result.wellness_days} days. Raw files are in {settings.raw_dir}"
    )
    for failure in result.failures:
        print(f"Problem: {failure}", file=sys.stderr)
    return 1 if result.failures else 0


def cmd_parse(settings: Settings, args: argparse.Namespace) -> int:
    """Turn the raw files in data/raw/ into database rows. Safe to repeat."""
    # Imported here so the other commands start fast and don't need the FIT library.
    from runlog.raw_store import RawStore
    from runlog.sync.parse import parse_all

    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=PRIVATE_FOLDER)
    try:
        with closing(connect(settings.db_path)) as conn:
            migrate(conn)  # so parse also works on a fresh clone
            result = parse_all(conn, RawStore(settings.raw_dir))
    except MigrationError as error:
        print(f"Could not set up the database: {error}", file=sys.stderr)
        return 1

    print(
        f"Activities: {result.activities} parsed ({result.runs} runs; laps read for "
        f"{result.runs_with_laps}, {result.runs_without_file} had no file). "
        f"Planned workouts: {result.workouts}. "
        f"Wellness: {result.wellness_days} days. Database: {settings.db_path}"
    )
    for failure in result.failures:
        print(f"Problem: {failure}", file=sys.stderr)
    return 1 if result.failures else 0


def cmd_sync(settings: Settings, args: argparse.Namespace) -> int:
    """Bring the recent days from Garmin into the database: a fetch, then a parse.

    The same code as the Sync now button and the daily sync. It reaches back to 14 days before
    the last good sync, so days the computer was off are caught up on. It never deletes anything
    and never touches your notes.
    """
    # Imported here so the other commands start fast and don't need the Garmin libraries.
    from runlog.notices import key_notice
    from runlog.sync.runner import run_sync

    outcome = run_sync(settings)
    print(outcome.message, file=sys.stdout if outcome.ok else sys.stderr)
    warning = key_notice(settings, date.today())
    if warning is not None:  # the same warning the pages show: the key is running out
        print(warning.text, file=sys.stderr)
    return 0 if outcome.ok else 1


def cmd_backfill(settings: Settings, args: argparse.Namespace) -> int:
    """Bring all of the history from Garmin into the database. Safe to stop and run again."""
    if args.wellness_days < 0:
        print("--wellness-days must be 0 or more", file=sys.stderr)
        return 2
    # Imported here so the other commands start fast and don't need the Garmin libraries.
    from runlog.sync.backfill import run_backfill
    from runlog.sync.reconcile import render_report

    outcome = run_backfill(
        settings,
        since=args.since,
        wellness_days=args.wellness_days,
        dry_run=args.dry_run,
        parse=not args.no_parse,
        say=lambda text: print(text, flush=True),
    )
    print(outcome.message, file=sys.stdout if outcome.ok else sys.stderr)
    if outcome.report is not None:
        print()
        print(render_report(outcome.report), end="")
    return 0 if outcome.ok else 1


def cmd_reconcile(settings: Settings, args: argparse.Namespace) -> int:
    """Compare what Garmin lists with what is saved and in the database, year by year."""
    from runlog.db import pending_versions
    from runlog.raw_store import RawStore
    from runlog.sync.reconcile import build_report, render_report

    if not settings.db_path.exists():
        print("There is no database yet. Run `runlog init-db` first.", file=sys.stderr)
        return 1
    listed = None
    if not args.offline:
        if not settings.garmin_api_key:
            print(
                "No Garmin key. Put GARMIN_PERSONAL_API_KEY=<your key> in .env, or use --offline.",
                file=sys.stderr,
            )
            return 2
        from runlog.garmin import GarminError, open_source

        try:
            with open_source(
                settings.garmin_api_key,
                settings.bearer_token_file,
                throttle_s=settings.garmin_throttle_seconds,
            ) as source:
                listed = list(source.list_activities(start_date=args.since, end_date=date.today()))
        except GarminError as error:
            print(f"Could not get the list from Garmin: {error}", file=sys.stderr)
            return 1

    with closing(connect(settings.db_path)) as conn:
        if pending_versions(conn):
            print("The database needs updating. Run `runlog init-db` first.", file=sys.stderr)
            return 1
        report = build_report(conn, RawStore(settings.raw_dir), listed, since=args.since)
    print(render_report(report), end="")
    return 0 if report.ok else 1


def cmd_backup(settings: Settings, args: argparse.Namespace) -> int:
    """Back up the database into data/backups/, and into the second folder if one is set.

    The second folder (RUNLOG_BACKUP_COPY_DIR) also gets a copy of data/raw/. The app does the
    same by itself every day; this is for when you want one now.
    """
    from runlog.backup import run_backup

    report = run_backup(settings, keep=args.keep)
    for path in (report.database, report.copy):
        if path is not None:
            print(f"Backed up to {path}")
    if report.raw is not None:
        raw = report.raw
        print(
            f"Raw files in {settings.backup_copy_dir / 'raw'}: {raw.copied} copied "
            f"({raw.bytes_copied / 1_000_000:.1f} MB), {raw.unchanged} already there"
        )
    for problem in report.problems:
        print(f"Backup failed: {problem}", file=sys.stderr)
    return 0 if report.ok else 1


def cmd_restore(settings: Settings, args: argparse.Namespace) -> int:
    """Fill an empty data folder from a backup: the database, and the raw files if there are any.

    It will not replace a database that is already there.
    """
    from runlog.backup import BackupError, find_backup, restore_database

    try:
        backup, raw_found = find_backup(Path(args.source))
        raw_from = Path(args.raw) if args.raw else raw_found
        if raw_from is not None and not raw_from.is_dir():
            raise BackupError(f"There is no raw folder at {raw_from}.")
        restored = restore_database(backup, settings.data_dir, raw_from=raw_from)
    except BackupError as error:
        print(f"Restore failed: {error}", file=sys.stderr)
        return 1
    counts = restored.counts
    print(f"Restored {backup.name} to {restored.database}")
    print(
        f"{counts['activities']} activities, {counts['laps']} laps, {counts['wellness_daily']} "
        f"wellness days, {counts['enrichments']} notes and ratings, {counts['profile']} settings"
        + (f", {counts['shoes']} shoes." if "shoes" in counts else ".")
    )
    if restored.raw is not None:
        print(f"Raw files: {restored.raw.copied} copied, {restored.raw.unchanged} already there.")
    elif raw_from is None:
        print("No raw files were restored. `runlog backfill` fetches them from Garmin again.")
    print("Next: `runlog init-db` brings it up to date if the app is newer than the backup.")
    return 0


def write_export(text: str, args: argparse.Namespace) -> None:
    """Print an export, or write it to the file asked for."""
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Wrote {args.output} ({len(text):,} characters)", file=sys.stderr)
    else:
        sys.stdout.write(text)


def cmd_export(settings: Settings, args: argparse.Namespace) -> int:
    """Print the export pack: your recent training, ready to paste into Claude."""
    if args.run is not None:
        return cmd_export_run(settings, args)
    # Imported here so the other commands start fast.
    from runlog.db import pending_versions
    from runlog.export import (
        DEFAULT_DETAIL_WEEKS,
        PackTooLarge,
        PromptError,
        build_pack,
        build_within,
        check_choice,
        render_json,
        render_markdown,
        request_text,
    )

    # One of --last, --weeks or --since. With none of them, the last 8 weeks.
    choice: dict[str, Any] = {"weeks": DEFAULT_EXPORT_WEEKS}
    if args.last is not None:
        choice = {"last": args.last}
    elif args.since is not None:
        choice = {"since": args.since}
    elif args.weeks is not None:
        choice = {"weeks": args.weeks}
    detail = {
        "history_months": 0 if args.history is None else args.history,
        "detail_weeks": DEFAULT_DETAIL_WEEKS if args.detail_weeks is None else args.detail_weeks,
    }
    try:
        check_choice(today=date.today(), **choice, **detail)
        if args.max_chars is not None and args.max_chars < 1:
            raise ValueError("max-chars must be at least 1")
    except ValueError as error:
        print(f"--{error}", file=sys.stderr)
        return 2
    if args.format == "json" and args.prompt:
        print("--prompt only works with the Markdown format", file=sys.stderr)
        return 2
    if not settings.db_path.exists():
        print("There is no database yet. Run `runlog init-db` first.", file=sys.stderr)
        return 1

    try:
        prompt = request_text(args.prompt) if args.prompt else None
        with closing(connect(settings.db_path)) as conn:
            if pending_versions(conn):
                print("The database needs updating. Run `runlog init-db` first.", file=sys.stderr)
                return 1

            def render(pack):
                return render_json(pack) if args.format == "json" else render_markdown(pack, prompt)

            if args.max_chars is None:
                text = render(build_pack(conn, today=date.today(), **choice, **detail))
            else:
                fitted = build_within(
                    conn, today=date.today(), max_chars=args.max_chars, render=render,
                    **choice, **detail,
                )  # fmt: skip
                text = fitted.text
                if fitted.trimmed:
                    print(fitted.trimmed, file=sys.stderr)
    except PromptError as error:
        print(error, file=sys.stderr)
        return 2
    except PackTooLarge as error:
        print(error, file=sys.stderr)
        return 1

    write_export(text, args)
    return 0


def cmd_export_run(settings: Settings, args: argparse.Namespace) -> int:
    """Print one run on its own, for an AI that already has the context."""
    from runlog.db import pending_versions
    from runlog.export import build_run, find_run, render_run_json, render_run_markdown

    # Everything below belongs to a pack. Saying so beats quietly ignoring it.
    clash = [
        flag
        for flag, value in (
            ("--history", args.history),
            ("--detail-weeks", args.detail_weeks),
            ("--max-chars", args.max_chars),
            ("--prompt", args.prompt),
        )
        if value is not None
    ]
    if clash:
        print(
            f"--run gives the run alone, so {' and '.join(clash)} "
            f"{'does' if len(clash) == 1 else 'do'}n't apply to it",
            file=sys.stderr,
        )
        return 2
    if not settings.db_path.exists():
        print("There is no database yet. Run `runlog init-db` first.", file=sys.stderr)
        return 1

    with closing(connect(settings.db_path)) as conn:
        if pending_versions(conn):
            print("The database needs updating. Run `runlog init-db` first.", file=sys.stderr)
            return 1
        try:
            today = date.today()
            export = build_run(conn, today=today, activity_id=find_run(conn, args.run, today=today))
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
    write_export(
        render_run_json(export) if args.format == "json" else render_run_markdown(export), args
    )
    return 0


def cmd_export_data(settings: Settings, args: argparse.Namespace) -> int:
    """Write the dashboard's tables as numbers: CSV, JSON or Markdown, the whole history."""
    from runlog.db import pending_versions
    from runlog.export import dashboard_data, dashboard_render

    names = list(dashboard_data.TABLES) if args.tables == "all" else args.tables.split(",")
    scope = dashboard_data.Scope("all")
    if args.since is not None:
        scope = dashboard_data.Scope("since", since=args.since)
    elif args.last is not None:
        scope = dashboard_data.Scope("last", last=args.last)
    try:
        names = dashboard_data.check_tables([name.strip() for name in names])
        dashboard_data.check_scope(scope, date.today())
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    if args.format == "csv" and len(names) > 1 and not args.output:
        print("CSV is one file per table: give --output FOLDER.", file=sys.stderr)
        return 2
    if not settings.db_path.exists():
        print("There is no database yet. Run `runlog init-db` first.", file=sys.stderr)
        return 1

    with closing(connect(settings.db_path)) as conn:
        if pending_versions(conn):
            print("The database needs updating. Run `runlog init-db` first.", file=sys.stderr)
            return 1
        data = dashboard_data.build(conn, names, date.today(), scope)

    if not args.output:  # one document, or one CSV table, to the screen
        text = {
            "json": dashboard_render.render_json,
            "md": dashboard_render.render_markdown,
            "csv": lambda document: dashboard_render.render_csv(document.tables[0]),
        }[args.format](data)
        sys.stdout.write(text)
        return 0

    folder = Path(args.output)
    folder.mkdir(parents=True, exist_ok=True)
    if args.format == "csv":
        files = dashboard_render.csv_files(data)
    else:
        content, _, name = dashboard_render.render(data, args.format)
        files = {name: content.decode("utf-8")}
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
        print(f"Wrote {folder / name}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="runlog", description="Personal running log.")
    commands = parser.add_subparsers(dest="command", required=True)

    init_db = commands.add_parser("init-db", help="create the database and apply migrations")
    init_db.set_defaults(func=cmd_init_db)

    fetch = commands.add_parser("fetch", help="download recent Garmin data into data/raw/")
    fetch.add_argument("--days", type=int, default=56, help="how many days back (default 56)")
    fetch.add_argument(
        "--refresh",
        action="store_true",
        help="download details and files again, even if they are already saved",
    )
    fetch.set_defaults(func=cmd_fetch)

    parse = commands.add_parser("parse", help="turn the raw files in data/raw/ into database rows")
    parse.set_defaults(func=cmd_parse)

    sync = commands.add_parser(
        "sync", help="bring the last two weeks from Garmin into the database (fetch, then parse)"
    )
    sync.set_defaults(func=cmd_sync)

    backfill = commands.add_parser(
        "backfill",
        help="bring all of the history from Garmin into the database (safe to stop and run again)",
    )
    backfill.add_argument(
        "--since", type=iso_date, metavar="DATE", help="only activities from this date on"
    )
    backfill.add_argument(
        "--wellness-days",
        type=int,
        default=365,
        metavar="N",
        help="days of sleep, HRV and other wellness data to fetch (default 365, 0 for none)",
    )
    backfill.add_argument(
        "--dry-run",
        action="store_true",
        help="only ask for the list: say how much there is to do and how long it would take",
    )
    backfill.add_argument(
        "--no-parse",
        action="store_true",
        help="download only: don't read the files into the database",
    )
    backfill.set_defaults(func=cmd_backfill)

    reconcile = commands.add_parser(
        "reconcile", help="compare what Garmin lists with what you hold, year by year"
    )
    reconcile.add_argument(
        "--since", type=iso_date, metavar="DATE", help="only activities from this date on"
    )
    reconcile.add_argument(
        "--offline",
        action="store_true",
        help="don't ask Garmin: compare the saved files with the database only",
    )
    reconcile.set_defaults(func=cmd_reconcile)

    export = commands.add_parser(
        "export",
        help="print training as text to paste into Claude: one run, or a pack of many",
        description="Print your training as text for Claude. There are two kinds.\n"
        "\n"
        "A single run (--run) is the run itself, about 300 characters: for an AI that already\n"
        "has your context.\n"
        "\n"
        "A pack is the default: the runs you choose plus what an AI with no context needs to\n"
        "read them (your profile, a guide to the figures, rolling totals and the last 14 days),\n"
        "so even one run is around 10,000 characters.\n"
        "\n"
        "Your titles and notes go in exactly as you typed them, so read the text before you\n"
        "share it.",
        epilog="examples:\n"
        "  runlog export --run                           the latest run, on its own\n"
        "  runlog export --run 2026-11-22                one day's run, on its own\n"
        "  runlog export --last 2 --prompt analysis      a pack of 2 runs plus a request\n"
        "  runlog export --weeks 12 --history 12         12 weeks, then 12 months of totals\n"
        "  runlog export --weeks 12 --max-chars 40000    keep the pack under a size",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # What goes in: one run on its own, or for a pack the last few runs, some weeks, or
    # everything since a date.
    what = export.add_mutually_exclusive_group()
    what.add_argument(
        "--run",
        nargs="?",
        const="latest",
        metavar="WHICH",
        help="one run on its own and nothing around it: no profile, guide, totals or days. "
        "WHICH is latest (the default), a date like 2026-11-22, or a run's id (the number in "
        "its page address in the app). Only --format and --output go with it",
    )
    what.add_argument(
        "--last",
        type=int,
        metavar="N",
        help="a pack of the last N runs, each in full, plus other activities since the oldest "
        "so the load is complete (for example 1)",
    )
    what.add_argument(
        "--weeks",
        type=int,
        metavar="N",
        help=f"a pack of the last N weeks (the default is {DEFAULT_EXPORT_WEEKS})",
    )
    what.add_argument(
        "--since",
        type=iso_date,
        metavar="DATE",
        help="a pack of everything since a date, like 2026-11-01",
    )
    export.add_argument(
        "--history",
        type=history_months,
        default=None,
        metavar="MONTHS",
        help="pack only: add this many calendar months from before the pack's runs, as one line "
        "of totals per month and no individual runs, or 'all' (default: none)",
    )
    export.add_argument(
        "--detail-weeks",
        type=int,
        default=None,
        metavar="N",
        help="pack only: how many of the newest weeks show every lap and zone, older weeks get "
        "one line per run (default 12)",
    )
    export.add_argument(
        "--max-chars",
        type=int,
        metavar="N",
        help="pack only: keep the pack under this many characters, cutting detail from the "
        "oldest weeks and months first, or fail saying how big it is",
    )
    export.add_argument(
        "--format",
        choices=("md", "json"),
        default="md",
        help="md reads best when pasted into Claude (the default). json is the same facts as "
        "structured data, for a script, and takes no --prompt",
    )
    export.add_argument(
        "--prompt",
        metavar="NAME",
        help="pack only, md only: put a ready-written request in front of the pack. analysis "
        "reviews the training and outlines the next two weeks. plan writes a training plan "
        "(you fill in the [brackets])",
    )
    export.add_argument("--output", metavar="FILE", help="write to a file instead of printing")
    export.set_defaults(func=cmd_export)

    export_data = commands.add_parser(
        "export-data",
        help="write the dashboard's tables as numbers (CSV, JSON or Markdown), whole history",
    )
    export_data.add_argument(
        "--tables",
        default="all",
        metavar="LIST",
        help="comma separated: weeks, months, years, easy_weeks, easy_months, easy_years, "
        "zone_changes (default: all of them)",
    )
    how_much = export_data.add_mutually_exclusive_group()
    how_much.add_argument(
        "--since", type=iso_date, metavar="DATE", help="only from a date, like 2026-01-01"
    )
    how_much.add_argument(
        "--last", type=int, metavar="N", help="only the last N weeks, months or years of each table"
    )
    export_data.add_argument(
        "--format", choices=("csv", "json", "md"), default="csv", help="default csv"
    )
    export_data.add_argument(
        "--output",
        metavar="FOLDER",
        help="write the files into this folder (made if needed) instead of printing",
    )
    export_data.set_defaults(func=cmd_export_data)

    backup = commands.add_parser(
        "backup",
        help="back up the database, and copy data/raw/ too if a second folder is set "
        "(safe while the app runs)",
    )
    backup.add_argument(
        "--keep",
        type=int,
        metavar="N",
        help="how many backups to keep in each folder (default 14, or RUNLOG_BACKUP_KEEP)",
    )
    backup.set_defaults(func=cmd_backup)

    restore = commands.add_parser(
        "restore",
        help="fill an empty data folder from a backup (never replaces an existing database)",
    )
    restore.add_argument(
        "--from",
        dest="source",
        required=True,
        metavar="PLACE",
        help="a backup file, or a folder of backups: the newest is used, with its raw/ folder",
    )
    restore.add_argument(
        "--raw", metavar="FOLDER", help="a copy of data/raw/ to put back (if not in the folder)"
    )
    restore.set_defaults(func=cmd_restore)

    set_password = commands.add_parser(
        "set-password",
        help="set or change the password that guards the web app",
        description="Set or change the one password that guards the web app. It asks twice and "
        "shows nothing as you type. Changing it logs every browser out.",
    )
    set_password.add_argument(
        "--stdin",
        action="store_true",
        help="read the password from one line of standard input (for scripts)",
    )
    set_password.set_defaults(func=cmd_set_password)

    serve = commands.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="127.0.0.1", help="default 127.0.0.1 (this machine only)")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except SettingsError as error:
        print(f"Settings problem: {error}", file=sys.stderr)
        return 2
    configure_logging(settings.log_level)
    return args.func(settings, args)


if __name__ == "__main__":
    sys.exit(main())
