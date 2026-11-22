"""Do the counts add up? A year-by-year comparison of what Garmin lists with what we hold (plan M6).

For each year it counts, side by side:
  * what Garmin lists (all activities, and how many of them are runs);
  * what is saved in the raw store (the list entry, the detail JSON, the original file);
  * what is in the database (all activities, runs, and the runs' total distance).

A year reconciles when Garmin's count, the saved list entries and the database rows are the same
and every activity has its detail. Files are only reported: Garmin has no original file for some
activities (a manual entry, for example), so there can be fewer files than activities. The runs'
total distance is there to compare with Garmin Connect's own yearly totals by eye.

Activities we hold that Garmin no longer lists (deleted or merged in Garmin Connect) are counted as
"kept" and are not a difference: a sync never deletes (plan D16).

This module only counts. Everything here works from rows and files already read, so it can be
tested without Garmin. With no Garmin list (`runlog reconcile --offline`) it compares the raw store
with the database alone.
"""

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from runlog.raw_store import RawStore
from runlog.run_types import is_run_type


@dataclass
class YearRow:
    year: int
    garmin: int | None  # activities Garmin lists for the year. None when we didn't ask Garmin
    garmin_runs: int | None
    saved: int  # list entries in the raw store
    details: int  # of those, how many have their detail JSON
    files: int  # and their original file
    database: int  # activities in the database
    runs: int  # of those, runs
    run_km: float  # the runs' total distance
    kept: int  # held by us but no longer listed by Garmin
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class Reconciliation:
    rows: list[YearRow]
    since: date | None  # only activities from this date on were compared
    offline: bool  # True when Garmin was not asked: the raw store is compared with the database

    @property
    def ok(self) -> bool:
        return all(row.ok for row in self.rows)

    @property
    def differing_years(self) -> list[int]:
        return [row.year for row in self.rows if not row.ok]


def _year(day: str | None) -> int | None:
    """2026-11-21 or '2026-11-21 08:30:00' -> 2026."""
    return int(day[:4]) if day and day[:4].isdigit() else None


def build_report(
    conn: sqlite3.Connection,
    store: RawStore,
    listed: list[dict[str, Any]] | None,
    *,
    since: date | None = None,
) -> Reconciliation:
    """Compare what Garmin listed (None: don't) with the raw store and the database, by year."""
    since_text = since.isoformat() if since else ""

    garmin = Counter[int]()
    garmin_runs = Counter[int]()
    listed_ids: set[int] = set()
    for item in listed or []:
        year = _year(item.get("startTimeLocal"))
        if year is None:
            continue
        garmin[year] += 1
        listed_ids.add(item["activityId"])
        type_key = (item.get("activityType") or {}).get("typeKey", "")
        if is_run_type(type_key):
            garmin_runs[year] += 1

    saved, details, files, kept = Counter[int](), Counter[int](), Counter[int](), Counter[int]()
    saved_ids: set[int] = set()
    for activity_id in store.activity_ids():
        start = (store.read_activity_summary(activity_id).get("startTimeLocal") or "")[:10]
        year = _year(start)
        if year is None or start < since_text:
            continue
        saved[year] += 1
        saved_ids.add(activity_id)
        details[year] += store.has_activity_detail(activity_id)
        files[year] += store.has_activity_file(activity_id)
        if listed is not None and activity_id not in listed_ids:
            kept[year] += 1

    database, runs, run_m = Counter[int](), Counter[int](), Counter[int]()
    for row in conn.execute(
        "SELECT substr(local_date, 1, 4) AS year, COUNT(*) AS activities, SUM(is_run) AS runs,"
        " COALESCE(SUM(CASE WHEN is_run = 1 THEN distance_m END), 0) AS metres"
        " FROM activities WHERE local_date >= ? GROUP BY year",
        (since_text,),
    ):
        year = _year(row["year"])
        if year is not None:
            database[year] = row["activities"]
            runs[year] = row["runs"] or 0
            run_m[year] = row["metres"]

    years = sorted({*garmin, *saved, *database})
    rows = []
    for year in years:
        row = YearRow(
            year=year,
            garmin=None if listed is None else garmin[year],
            garmin_runs=None if listed is None else garmin_runs[year],
            saved=saved[year],
            details=details[year],
            files=files[year],
            database=database[year],
            runs=runs[year],
            run_km=round(run_m[year] / 1000, 1),
            kept=kept[year],
        )
        row.problems = _problems(row)
        rows.append(row)
    return Reconciliation(rows, since, offline=listed is None)


def _problems(row: YearRow) -> list[str]:
    """What stops a year from reconciling, in words. Empty when it does."""
    problems = []
    if row.garmin is not None and row.saved - row.kept != row.garmin:
        missing = row.garmin - (row.saved - row.kept)
        problems.append(
            f"{missing} listed by Garmin but not saved" if missing > 0 else "more saved than listed"
        )
    if row.database != row.saved:
        gap = row.saved - row.database
        problems.append(
            f"{gap} saved but not in the database (run `runlog parse`)"
            if gap > 0
            else f"{-gap} in the database with no saved list entry"
        )
    if row.details != row.saved:
        problems.append(f"{row.saved - row.details} without their detail")
    return problems


# ---------------------------------------------------------------- as text


def render_report(report: Reconciliation) -> str:
    """The comparison as a plain table, for the terminal."""
    show_garmin = not report.offline
    header = ["Year"]
    if show_garmin:
        header += ["Garmin", "runs"]
    header += ["Saved", "details", "files", "Database", "runs", "run km", "kept", ""]
    body: list[list[str]] = []
    for row in report.rows:
        cells = [str(row.year)]
        if show_garmin:
            cells += [str(row.garmin), str(row.garmin_runs)]
        cells += [
            str(row.saved),
            str(row.details),
            str(row.files),
            str(row.database),
            str(row.runs),
            f"{row.run_km:,.1f}",
            str(row.kept) if row.kept else "",
            "ok" if row.ok else "DIFFERS",
        ]
        body.append(cells)
    if len(report.rows) > 1:
        cells = ["All"]
        if show_garmin:
            cells += [
                str(sum(r.garmin or 0 for r in report.rows)),
                str(sum(r.garmin_runs or 0 for r in report.rows)),
            ]
        cells += [
            str(sum(r.saved for r in report.rows)),
            str(sum(r.details for r in report.rows)),
            str(sum(r.files for r in report.rows)),
            str(sum(r.database for r in report.rows)),
            str(sum(r.runs for r in report.rows)),
            f"{sum(r.run_km for r in report.rows):,.1f}",
            str(sum(r.kept for r in report.rows)) if any(r.kept for r in report.rows) else "",
            "ok" if report.ok else "DIFFERS",
        ]
        body.append(cells)

    widths = [max(len(line[i]) for line in [header, *body]) for i in range(len(header))]

    def line(cells: list[str]) -> str:
        return "  ".join(c.rjust(w) for c, w in zip(cells, widths, strict=True)).rstrip()

    out = [line(header), line(["-" * w for w in widths])]
    out += [line(cells) for cells in body]
    out.append("")
    for row in report.rows:
        for problem in row.problems:
            out.append(f"{row.year}: {problem}")
    if report.offline:
        out.append("Garmin was not asked, so this compares the saved files with the database only.")
    notes = [
        "Files can be fewer than activities: Garmin has no file for some (manual entries).",
        "Run km is for checking against Garmin Connect's own yearly totals for running.",
    ]
    if any(row.kept for row in report.rows):
        notes.append(
            "Kept: no longer listed by Garmin (deleted or merged there). Never removed here."
        )
    if report.since:
        notes.append(f"Only activities from {report.since} on were compared.")
    return "\n".join(out + notes) + "\n"
