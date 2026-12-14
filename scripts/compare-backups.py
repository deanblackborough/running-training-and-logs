"""Compare the app's newest backup with the backup service's, and with the live database.

For the week both run side by side (docs/backup-service-plan.md, step 5), and deleted with the app's
own backup when that goes (step 6). On the NAS, from the project folder:

    sudo docker compose exec -T app python - < scripts/compare-backups.py

The app image does not hold scripts/, so the file is sent to Python on its standard input. It only
reads. It looks in the places the app container sees them: the live database and the app's backups
in /data, the service's backups in /backups. To look somewhere else, or to run it on a computer
with Python and no Docker, give the folders:

    python3 scripts/compare-backups.py --live data/runlog.db --app-backups data/backups \\
        --service-backups backups [--restored /path/to/restored/runlog.db]

For every table it prints the number of rows in each, and marks a table where the two backups differ
with `*`. A difference is not a fault by itself: they were made at different times, and a sync in
between adds rows. What would be a fault is a table that is far smaller in one backup than the other
at about the same time, an integrity check that is not `ok`, or a backup that is missing or old.
Exits 1 when a backup is missing or fails the integrity check, so it can be scripted.
"""

import argparse
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

PATTERN = re.compile(r"^runlog-(\d{8})-(\d{6})\.db$")


def newest(folder: Path) -> Path | None:
    """The newest runlog-YYYYMMDD-HHMMSS.db in `folder`, or None (also when it is not there)."""
    try:
        names = sorted((p for p in folder.iterdir() if PATTERN.match(p.name)), reverse=True)
    except OSError:
        return None
    return names[0] if names else None


def made_at(path: Path) -> datetime | None:
    """When a backup was made, from its name (UTC), or None for a file not named like one."""
    found = PATTERN.match(path.name)
    if not found:
        return None
    try:
        return datetime.strptime("".join(found.groups()), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError:  # named like a backup, but not a time that exists
        return None


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def inspect(path: Path) -> dict:
    """Open `path` read-only and report: `integrity` (what SQLite said) and `counts` per table.

    Read-only matters: the service's folder is a read-only mount in the app container. The app keeps
    SQLite's default rollback journal, so a finished backup has no -wal or -shm file to make.
    """
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            tables = [
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            counts = {
                name: db.execute(f"SELECT count(*) FROM {quote(name)}").fetchone()[0]
                for name in tables
            }
        finally:
            db.close()
    except sqlite3.Error as error:
        return {"integrity": f"could not be read ({error})", "counts": {}}
    return {"integrity": integrity, "counts": counts}


def age(moment: datetime, now: datetime) -> str:
    seconds = int((now - moment).total_seconds())
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def build(
    args: argparse.Namespace, now: datetime
) -> tuple[list[tuple[str, str, dict | None]], int]:
    """The columns to show: (heading, description, what inspect() found or None), and how many
    problems there were."""
    columns: list[tuple[str, str, dict | None]] = []
    problems = 0

    live = Path(args.live)
    if live.is_file():
        columns.append(("live", str(live), inspect(live)))
    else:
        columns.append(("live", f"{live} (not there)", None))

    for heading, folder in (
        ("app", Path(args.app_backups)),
        ("service", Path(args.service_backups)),
    ):
        found = newest(folder)
        if found is None:
            columns.append((heading, f"no backup in {folder}", None))
            problems += 1
            continue
        moment = made_at(found)
        when = f" (made {age(moment, now)})" if moment else ""
        columns.append((heading, f"{found.name}{when}", inspect(found)))

    if args.restored:
        restored = Path(args.restored)
        if restored.is_file():
            columns.append(("restored", str(restored), inspect(restored)))
        else:
            columns.append(("restored", f"{restored} (not there)", None))
            problems += 1

    for _, _, found in columns[1:]:
        if found is not None and found["integrity"] != "ok":
            problems += 1
    return columns, problems


def render(columns: list[tuple[str, str, dict | None]], now: datetime) -> list[str]:
    lines = [f"Compared {now:%Y-%m-%d %H:%M} UTC", ""]
    for heading, description, found in columns:
        check = "" if found is None else f"   integrity: {found['integrity']}"
        lines.append(f"  {heading:<9} {description}{check}")
    lines.append("")

    shown = [(h, f["counts"]) for h, _, f in columns if f is not None]
    unreadable = [h for h, _, f in columns[1:] if f is not None and f["integrity"] != "ok"]
    tables = sorted({name for _, counts in shown for name in counts})
    width = max([len(t) for t in tables] + [5])
    lines.append(f"  {'table':<{width}}  " + "  ".join(f"{h:>9}" for h, _ in shown))
    app = dict(shown).get("app")
    service = dict(shown).get("service")
    comparable = app is not None and service is not None and not unreadable
    differing = []
    for name in tables:
        cells = "  ".join(f"{counts.get(name, '-'):>9}" for _, counts in shown)
        mark = ""
        if comparable and app.get(name) != service.get(name):
            mark = "  *"
            differing.append(name)
        lines.append(f"  {name:<{width}}  {cells}{mark}")
    lines.append("")

    if app is None or service is None:
        lines.append("There is not a backup from each to compare.")
    elif unreadable:
        lines.append(
            f"The {' and '.join(unreadable)} backup failed its integrity check, "
            "so the rows were not compared."
        )
    elif not differing:
        lines.append(
            "The app's backup and the service's hold the same number of rows in every table."
        )
    else:
        lines.append(
            f"They differ in {len(differing)} of {len(tables)} tables (*): {', '.join(differing)}. "
            "That is fine if the live database changed between the two backups (compare the times "
            "above and the live column), and not if a table is far smaller in one."
        )
    return lines


def main(argv: list[str], now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare the app's and the backup service's backups."
    )
    parser.add_argument("--live", default="/data/runlog.db", help="the live database")
    parser.add_argument("--app-backups", default="/data/backups", help="the app's backup folder")
    parser.add_argument("--service-backups", default="/backups", help="the backup service's folder")
    parser.add_argument("--restored", help="a database restored from a backup, to compare as well")
    args = parser.parse_args(argv)

    now = now or datetime.now(UTC)
    columns, problems = build(args, now)
    print("\n".join(render(columns, now)))
    if problems:
        print(f"\n{problems} problem(s) above: a backup is missing, or failed the integrity check.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
