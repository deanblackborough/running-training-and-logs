"""Writing the dashboard's tables out as CSV, JSON or Markdown (plan M6b).

CSV is for a spreadsheet: one table is one file, and several tables are a zip with a file each.
JSON and Markdown hold any number of tables in one document, and the Markdown is for pasting
into Claude. Every format says what the columns mean and how to read the flags. The numbers are
plain: a decimal point, no thousands separators, ISO dates, and an empty cell (null in JSON) for
"not recorded", which is never zero.
"""

import csv
import io
import json
import zipfile
from typing import Any

from runlog.export.dashboard_data import COLUMNS, SCHEMA_VERSION, DashboardData, DataTable

FORMATS = ("csv", "json", "md")

NOTES = [
    "Weeks run Monday to Sunday, months and years are calendar months and years, and dates are "
    "local dates. Rows run from the oldest period to the newest.",
    "Only runs are in the figures. Cross-training is kept apart, in the other_* columns.",
    'An empty value (null in JSON) means "not recorded". It never means zero.',
    "Periods before the first activity are not listed. A period with so_far true is still going, "
    "so only the days up to the date this was made are counted. A period with data_from set "
    "counts only the days from that date (our data starts then, or you asked for it).",
    "Zone figures cover only the runs that have zone times (zone_runs). Percentages are of the "
    "time with a heart rate reading, so easy, zone 3 and zones 4 and 5 add up to 100%. Easy is "
    "everything below the top of zone 2: below zone 1, zone 1 and zone 2.",
    "The heart rate zones move now and then (see the zone changes table). Percentages either side "
    "of a change use different zones, so they are not directly comparable.",
    "Only totals are here: no names, places, ids, GPS or notes.",
]


def render_json(data: DashboardData) -> str:
    """One JSON document: notes, then each table with its column meanings and one row per line."""
    head = {
        "schema_version": SCHEMA_VERSION,
        "generated_on": data.generated_on.isoformat(),
        "scope": {
            "kind": data.scope.kind,
            "since": data.scope.since.isoformat() if data.scope.since else None,
            "last": data.scope.last,
        },
        "notes": NOTES,
    }
    lines = ["{"]
    for key, value in head.items():
        lines.append(f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)},")
    lines.append('  "tables": {')
    tables = []
    for table in data.tables:
        meaning = [{"name": name, "meaning": COLUMNS[name]} for name in table.columns]
        rows = [f"        {_one_line(row)}" for row in table.rows]
        body = [
            f"    {json.dumps(table.name)}: {{",
            f'      "title": {json.dumps(table.title)},',
            f'      "columns": {json.dumps(meaning, ensure_ascii=False)},',
            '      "rows": [' + ("\n" + ",\n".join(rows) + "\n      ]" if rows else "]"),
            "    }",
        ]
        tables.append("\n".join(body))
    lines.append(",\n".join(tables))
    lines += ["  }", "}"]
    return "\n".join(lines) + "\n"


def _one_line(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(", ", ": "))


def render_markdown(data: DashboardData) -> str:
    """A document to paste into Claude: how to read it, a pipe table per table, the columns."""
    names = ", ".join(table.title for table in data.tables)
    lines = [
        "# Dashboard data",
        "",
        f"Made on {data.generated_on.isoformat()}. {data.scope.label().capitalize()}."
        f" Tables: {names}.",
        "",
        "## How to read this",
        "",
        *[f"- {note}" for note in NOTES],
    ]
    for table in data.tables:
        lines += ["", f"## {table.title}", ""]
        if not table.rows:
            lines.append("No rows.")
            continue
        lines.append("| " + " | ".join(table.columns) + " |")
        lines.append("|" + "|".join("---" for _ in table.columns) + "|")
        for row in table.rows:
            lines.append("| " + " | ".join(_cell(row[column]) for column in table.columns) + " |")
    used = [name for name in COLUMNS if any(name in table.columns for table in data.tables)]
    lines += ["", "## Columns", ""]
    lines += [f"- `{name}`: {COLUMNS[name]}" for name in used]
    return "\n".join(lines) + "\n"


def render_csv(table: DataTable) -> str:
    """One table as CSV: a header row, then a row per period. Empty cells for 'not recorded'."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(table.columns)
    for row in table.rows:
        writer.writerow([_cell(row[column]) for column in table.columns])
    return out.getvalue()


def _cell(value: Any) -> str:
    """A value as text: true or false, a plain number, an ISO date, or nothing at all."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# ---------------------------------------------------------------- files


def file_name(data: DashboardData, output_format: str, table: DataTable | None = None) -> str:
    """runlog-months-2026-11-22.csv, or runlog-dashboard-2026-11-22.json for several tables.

    A zip of CSV files, and a Markdown or JSON document of several tables, are "dashboard".
    """
    single = table or (data.tables[0] if len(data.tables) == 1 else None)
    stem = single.name if single else "dashboard"
    extension = "zip" if output_format == "csv" and not single else output_format
    return f"runlog-{stem}-{data.generated_on.isoformat()}.{extension}"


def csv_files(data: DashboardData) -> dict[str, str]:
    """A CSV file for each table, by file name."""
    return {file_name(data, "csv", table): render_csv(table) for table in data.tables}


def csv_zip(data: DashboardData) -> bytes:
    """All the CSV files in one zip. The same tables on the same day give the same bytes."""
    buffer = io.BytesIO()
    stamp = (data.generated_on.year, data.generated_on.month, data.generated_on.day, 0, 0, 0)
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in csv_files(data).items():
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text.encode("utf-8"))
    return buffer.getvalue()


def render(data: DashboardData, output_format: str) -> tuple[bytes, str, str]:
    """The download: its bytes, its media type and its file name."""
    if output_format == "json":
        return render_json(data).encode("utf-8"), "application/json", file_name(data, "json")
    if output_format == "md":
        return (
            render_markdown(data).encode("utf-8"),
            "text/markdown",
            file_name(data, "md"),
        )
    if output_format == "csv":
        if len(data.tables) == 1:
            text = render_csv(data.tables[0]).encode("utf-8")
            return text, "text/csv", file_name(data, "csv")
        return csv_zip(data), "application/zip", file_name(data, "csv")
    raise ValueError("Choose CSV, JSON or Markdown.")
