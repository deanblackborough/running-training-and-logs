"""The `runlog` command. Run `runlog --help` to see what it can do.

More commands arrive with later milestones (fetch, sync, export and so on).
"""

import argparse
import logging
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from datetime import date
from pathlib import Path

from runlog.config import Settings, SettingsError, load_settings
from runlog.db import MigrationError, connect, migrate
from runlog.logging_setup import configure_logging

log = logging.getLogger(__name__)


def cmd_init_db(settings: Settings, args: argparse.Namespace) -> int:
    """Create the database if it doesn't exist and apply any new migrations. Safe to repeat."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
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


def cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    """Run the web app. One process only, because the scheduler arrives later (milestone M7)."""
    # Imported here so the other commands start fast and don't need the web libraries.
    import uvicorn

    from runlog.web.app import create_app

    log.info("Serving on http://%s:%s", args.host, args.port)
    uvicorn.run(
        create_app(settings),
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

    settings.data_dir.mkdir(parents=True, exist_ok=True)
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
        f"Wellness: {result.wellness_days} days. Database: {settings.db_path}"
    )
    for failure in result.failures:
        print(f"Problem: {failure}", file=sys.stderr)
    return 1 if result.failures else 0


def cmd_backup(settings: Settings, args: argparse.Namespace) -> int:
    """Copy the database into data/backups/ (and the second folder, if one is set)."""
    from runlog.backup import BackupError, backup_database

    destinations = [settings.backup_dir]
    if settings.backup_copy_dir is not None:
        destinations.append(settings.backup_copy_dir)
    try:
        for destination in destinations:
            target = backup_database(settings.db_path, destination, keep=args.keep)
            print(f"Backed up to {target}")
    except (BackupError, sqlite3.Error) as error:
        print(f"Backup failed: {error}", file=sys.stderr)
        return 1
    return 0


def cmd_export(settings: Settings, args: argparse.Namespace) -> int:
    """Print the export pack: your recent training, ready to paste into Claude."""
    # Imported here so the other commands start fast.
    from runlog.db import pending_versions
    from runlog.export import (
        MAX_WEEKS,
        PromptError,
        build_pack,
        load_prompt,
        render_json,
        render_markdown,
    )

    if not 1 <= args.weeks <= MAX_WEEKS:
        print(f"--weeks must be from 1 to {MAX_WEEKS}", file=sys.stderr)
        return 2
    if args.format == "json" and args.prompt:
        print("--prompt only works with the Markdown format", file=sys.stderr)
        return 2
    if not settings.db_path.exists():
        print("There is no database yet. Run `runlog init-db` first.", file=sys.stderr)
        return 1

    try:
        prompt = load_prompt(args.prompt) if args.prompt else None
        with closing(connect(settings.db_path)) as conn:
            if pending_versions(conn):
                print("The database needs updating. Run `runlog init-db` first.", file=sys.stderr)
                return 1
            pack = build_pack(conn, weeks=args.weeks, today=date.today())
    except PromptError as error:
        print(error, file=sys.stderr)
        return 2

    text = render_json(pack) if args.format == "json" else render_markdown(pack, prompt)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(text)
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

    export = commands.add_parser(
        "export", help="print your recent training as a pack to paste into Claude"
    )
    export.add_argument("--weeks", type=int, default=8, help="how many weeks back (default 8)")
    export.add_argument("--format", choices=("md", "json"), default="md", help="default md")
    export.add_argument(
        "--prompt",
        metavar="NAME",
        help="put a request for Claude in front of the pack, for example: analysis",
    )
    export.add_argument("--output", metavar="FILE", help="write to a file instead of printing")
    export.set_defaults(func=cmd_export)

    backup = commands.add_parser("backup", help="back up the database (safe while the app runs)")
    backup.add_argument(
        "--keep", type=int, default=14, help="how many backups to keep (default 14)"
    )
    backup.set_defaults(func=cmd_backup)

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
