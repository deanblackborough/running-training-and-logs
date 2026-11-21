# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "garmin-connect-personal-api-python==1.1.0",
#     "garmin-fit-sdk==21.222.0",
# ]
# ///
"""Phase 0 probe for Garmin's Personal API (docs/PLAN.md, Phase 0).

Throwaway code: it answers questions about the API, it is not part of the app.
Run it from the repo root. uv installs the two libraries above on first use,
and --env-file loads GARMIN_PERSONAL_API_KEY from your gitignored .env file:

    uv run --env-file .env spikes/garmin_probe.py check
    uv run --env-file .env spikes/garmin_probe.py types
    uv run --env-file .env spikes/garmin_probe.py recent
    uv run --env-file .env spikes/garmin_probe.py detail <activity_id>
    uv run --env-file .env spikes/garmin_probe.py download <activity_id>
    uv run --env-file .env spikes/garmin_probe.py fit <activity_id>
    uv run --env-file .env spikes/garmin_probe.py history
    uv run --env-file .env spikes/garmin_probe.py window --start 2023-01-01 --end 2023-03-31
    uv run --env-file .env spikes/garmin_probe.py wellness

Privacy rules (the repo may go public one day, see D14 in the plan):
  * Raw responses are saved ONLY under data/spike/, which git ignores. The
    script refuses to run if that folder is not ignored.
  * What gets printed is field names and types, plus a short list of
    non-identifying values. No GPS, no names, no user ids, never the key or token.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import textwrap
import time
import zipfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SPIKE_DIR = REPO_ROOT / "data" / "spike"

# The only activity values this script prints. They are the fields the plan
# needs answers about: does the watch's self evaluation come through, and is
# training load there?
SELF_EVAL_FIELDS = ["directWorkoutFeel", "directWorkoutRpe", "perceivedWorkoutEffort"]
TRAINING_FIELDS = [
    "trainingEffect",
    "anaerobicTrainingEffect",
    "trainingEffectLabel",
    "activityTrainingLoad",
    "recoveryHeartRate",
]
FIT_SESSION_VALUES = [
    "workout_feel",
    "workout_rpe",
    "total_training_effect",
    "total_anaerobic_training_effect",
    "training_load_peak",
]

# Response headers worth showing, in case Garmin reports rate limits in them.
RATE_HEADER = re.compile(r"retry-after|ratelimit|rate-limit|limit|remaining", re.IGNORECASE)


# ---------------------------------------------------------------- helpers


def shape_lines(value, path=""):
    """Flatten JSON into 'path: type' lines. Values are never included.

    'null' means the field is present but empty. A field that is missing
    altogether does not appear at all, which is itself a useful fact.
    """
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            lines += shape_lines(item, f"{path}.{key}" if path else str(key))
        return lines or [f"{path}: empty object"]
    if isinstance(value, list):
        if not value:
            return [f"{path}[]: empty list"]
        # Describe the first item only: items in a list normally share one shape.
        return [f"{path}[]: list of {len(value)}"] + shape_lines(value[0], f"{path}[]")
    kind = "null" if value is None else type(value).__name__
    return [f"{path}: {kind}"]


def populated(mapping):
    """Names of the fields that have a real value (not null)."""
    return [str(key) for key, value in mapping.items() if value is not None]


def wrapped(label, names):
    return textwrap.fill(
        ", ".join(names), width=100, initial_indent=f"  {label}: ", subsequent_indent="    "
    )


def save_json(name, data):
    """Save a response, decoded and re-saved as JSON. Only ever under data/spike/."""
    SPIKE_DIR.mkdir(parents=True, exist_ok=True)
    (SPIKE_DIR / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def save_shape(name, data):
    """Save the field-name-and-type listing next to the raw file. Returns the line count."""
    lines = shape_lines(data)
    (SPIKE_DIR / f"{name}.shape.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


def require_gitignored(path):
    """Stop if git would not ignore this path, so real data can never be committed by accident."""
    result = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=REPO_ROOT)
    if result.returncode != 0:
        sys.exit(f"Refusing to run: {path} is not ignored by git. Fix .gitignore first.")


def log_response(response, *args, **kwargs):
    """One line per HTTP request: method, path, status, seconds, any rate-limit headers.

    Auth headers are never printed. This is how the probe learns about rate limits,
    because the wrapper hides response headers.
    """
    request = response.request
    line = f"  {request.method} {request.path_url} -> {response.status_code} in {response.elapsed.total_seconds():.2f}s"
    extras = {k: v for k, v in response.headers.items() if RATE_HEADER.search(k)}
    if extras:
        line += f"   rate-limit headers: {extras}"
    print(line, file=sys.stderr)


def connect():
    """Exchange the API key for a token and return (client, token)."""
    # Imported here so the helpers above can be tested without the libraries.
    import requests
    from garmin_personal_api import (
        GarminPersonalApiClient,
        GarminPersonalApiError,
        PersonalApiAuthenticator,
        resolve_api_key,
    )

    SPIKE_DIR.mkdir(parents=True, exist_ok=True)
    require_gitignored(SPIKE_DIR / "probe-check")

    try:
        api_key = resolve_api_key()  # reads GARMIN_PERSONAL_API_KEY
    except GarminPersonalApiError:
        sys.exit(
            "No Garmin API key found.\n"
            "Put GARMIN_PERSONAL_API_KEY=<your key> in .env and run with --env-file .env"
        )

    session = requests.Session()
    session.hooks["response"].append(log_response)
    # The wrapper caches the 24-hour token in a file. Keep it inside data/spike/.
    authenticator = PersonalApiAuthenticator(
        session=session, bearer_token_cache_file=SPIKE_DIR / "bearer-token.json"
    )
    token = authenticator.obtain_token(api_key)
    return GarminPersonalApiClient(token.access_token, session=session), token


def activity_rows(activities):
    """Reduce activity dicts to id, type key and local start time."""
    rows = []
    for item in activities:
        type_info = item.get("activityType") or item.get("activityTypeDTO") or {}
        start = item.get("startTimeLocal") or (item.get("summaryDTO") or {}).get("startTimeLocal")
        rows.append(
            {"id": item.get("activityId"), "type": type_info.get("typeKey"), "start": start}
        )
    return rows


def fetch_all(client, page_size, max_pages, pause, **filters):
    """Page through search_activities until an empty page. Returns (activities, reached_end)."""
    activities = []
    offset = 0
    for page_number in range(1, max_pages + 1):
        batch = client.search_activities(start=offset, limit=page_size, **filters)
        if not isinstance(batch, list):
            sys.exit(f"Expected a list from search_activities, got {type(batch).__name__}")
        print(f"  page {page_number}: asked for {page_size}, got {len(batch)} (offset {offset})")
        if not batch:
            return activities, True
        activities.extend(batch)
        offset += len(batch)
        time.sleep(pause)
    return activities, False


def print_activity_summary(activities, reached_end):
    rows = activity_rows(activities)
    ids = [row["id"] for row in rows]
    starts = sorted(row["start"] for row in rows if row["start"])
    print(f"\nTotal activities: {len(rows)} ({len(set(ids))} unique ids)")
    print(
        "Reached the end of the list"
        if reached_end
        else "STOPPED EARLY (hit --max-pages); there may be more"
    )
    if starts:
        print(f"Earliest: {starts[0][:10]}   Latest: {starts[-1][:10]}")
    by_year = Counter(row["start"][:4] for row in rows if row["start"])
    print("Per year:", ", ".join(f"{year}: {count}" for year, count in sorted(by_year.items())))
    by_type = Counter(row["type"] for row in rows)
    print("Per type:", ", ".join(f"{kind}: {count}" for kind, count in by_type.most_common()))


# ---------------------------------------------------------------- commands


def cmd_check(args):
    """Can we exchange the key for a token?"""
    _, token = connect()
    hours = (token.expires_at - time.time()) / 3600
    print(
        f"Token exchange worked. The token has {hours:.1f} hours left (the token itself is never printed)."
    )


def cmd_types(args):
    """Activity type keys, so we know which ones count as runs (decision D15)."""
    client, _ = connect()
    types = client.get_activity_types()
    save_json("activity_types.json", types)
    # The real response is a list of {"key": ...} objects. typeKey is accepted too, in case the shape varies.
    keys = sorted(
        {
            t.get("key") or t.get("typeKey")
            for t in types
            if isinstance(t, dict) and (t.get("key") or t.get("typeKey"))
        }
    )
    print(f"{len(keys)} activity types. Saved to data/spike/activity_types.json")
    print(wrapped("keys containing 'run'", [k for k in keys if "run" in k]))
    print(wrapped("all keys", keys))


def cmd_recent(args):
    """The newest few activities, so you can compare them with Garmin Connect."""
    client, _ = connect()
    activities = client.search_activities(start=0, limit=args.limit)
    if not isinstance(activities, list) or not activities:
        sys.exit(f"Unexpected or empty result: {type(activities).__name__}")
    save_json("activities_recent.json", activities)
    lines = save_shape("activities_recent", activities)
    print(
        f"{len(activities)} activities. Saved raw JSON and a {lines}-line shape file in data/spike/"
    )
    for item, row in zip(activities, activity_rows(activities)):
        km = (item.get("distance") or 0) / 1000
        minutes = (item.get("duration") or 0) / 60
        print(
            f"  id {row['id']}  {row['type']}  {str(row['start'])[:16]}  {km:.2f} km  {minutes:.1f} min"
        )
    print(wrapped("fields with a value in the first item", populated(activities[0])))


def cmd_detail(args):
    """One activity's detail JSON: which fields are filled, are splits there, self evaluation, training load."""
    client, _ = connect()
    detail = client.get_activity(args.activity_id)
    if not isinstance(detail, dict):
        sys.exit(f"Unexpected result: {type(detail).__name__}")
    name = f"activity_{args.activity_id}"
    save_json(f"{name}.json", detail)
    lines = save_shape(name, detail)
    summary = detail.get("summaryDTO") or {}
    splits = detail.get("splitSummaries") or []
    type_info = detail.get("activityTypeDTO") or {}
    print(f"Saved raw JSON and a {lines}-line shape file (data/spike/{name}.shape.txt)")
    print(f"  top-level fields: {', '.join(detail.keys())}")
    print(f"  activity type: {type_info.get('typeKey')}")
    print(f"  summaryDTO: {len(summary)} fields, {len(populated(summary))} with a value")
    print(wrapped("with a value", populated(summary)))
    print(
        "  Self evaluation and training fields (null = present but empty, MISSING = not returned):"
    )
    for field in SELF_EVAL_FIELDS + TRAINING_FIELDS:
        print(f"    {field}: {summary.get(field, 'MISSING')!r}")
    print(
        f"  splitSummaries: {len(splits)} items; splitType counts: {dict(Counter(s.get('splitType') for s in splits))}"
    )
    if splits:
        print(wrapped("first split, fields with a value", populated(splits[0])))


def cmd_download(args):
    """Download the activity file ZIP and list what is inside."""
    client, _ = connect()
    data = client.download_activity(args.activity_id)
    SPIKE_DIR.mkdir(parents=True, exist_ok=True)
    (SPIKE_DIR / f"activity_{args.activity_id}.zip").write_bytes(data)
    print(f"Saved data/spike/activity_{args.activity_id}.zip ({len(data):,} bytes)")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            print(f"  inside: {info.filename} ({info.file_size:,} bytes)")


def cmd_fit(args):
    """Parse the FIT file from a downloaded ZIP and compare it with the JSON detail. Needs no network."""
    from garmin_fit_sdk import Decoder, Stream

    zip_path = SPIKE_DIR / f"activity_{args.activity_id}.zip"
    if not zip_path.exists():
        sys.exit(f"{zip_path.name} not found. Run the download command first.")
    with zipfile.ZipFile(zip_path) as archive:
        fit_names = [n for n in archive.namelist() if n.lower().endswith(".fit")]
        if not fit_names:
            sys.exit(f"No .fit file inside the ZIP. Contents: {archive.namelist()}")
        fit_bytes = archive.read(fit_names[0])

    checker = Decoder(Stream.from_byte_array(bytearray(fit_bytes)))
    print(
        f"FIT file {fit_names[0]}: is_fit={checker.is_fit()}, integrity_ok={checker.check_integrity()}"
    )
    # A fresh decoder for the real read, so the checks above cannot affect it.
    messages, errors = Decoder(Stream.from_byte_array(bytearray(fit_bytes))).read()
    print(f"  decode errors: {len(errors)} {[str(e) for e in errors[:3]]}")
    print("  message types and counts:")
    for kind, items in sorted(messages.items()):
        print(f"    {kind}: {len(items)}")

    sessions = messages.get("session_mesgs") or []
    laps = messages.get("lap_mesgs") or []
    if sessions:
        print(
            wrapped(
                "session fields with a value",
                [str(k) for k, v in sessions[0].items() if v is not None],
            )
        )
        print("  Selected session values (MISSING = not in the file):")
        for field in FIT_SESSION_VALUES:
            print(f"    {field}: {sessions[0].get(field, 'MISSING')!r}")
    if laps:
        print(
            wrapped(
                "first lap, fields with a value",
                [str(k) for k, v in laps[0].items() if v is not None],
            )
        )

    json_path = SPIKE_DIR / f"activity_{args.activity_id}.json"
    if json_path.exists():
        splits = json.loads(json_path.read_text(encoding="utf-8")).get("splitSummaries") or []
        print(
            f"  Compare: {len(laps)} laps in the FIT file, {len(splits)} splitSummaries in the JSON detail"
        )
    else:
        print("  (Run the detail command first to compare lap counts with the JSON.)")


def cmd_history(args):
    """How far back does the activity list go? Pages until an empty page."""
    client, _ = connect()
    activities, reached_end = fetch_all(client, args.page_size, args.max_pages, args.pause)
    save_json("history_index.json", activity_rows(activities))
    print_activity_summary(activities, reached_end)
    print("Saved a compact index (id, type, start) to data/spike/history_index.json")


def cmd_window(args):
    """Activities inside a date window. Use it to test whether dates reach further back than paging does."""
    client, _ = connect()
    filters = {"start_date": args.start, "end_date": args.end}
    if args.type:
        filters["activity_type"] = args.type
    activities, reached_end = fetch_all(
        client, args.page_size, args.max_pages, args.pause, **filters
    )
    print_activity_summary(activities, reached_end)


def cmd_wellness(args):
    """Pull the last N days of each wellness endpoint and record the shapes."""
    client, _ = connect()
    end = date.today()
    start = end - timedelta(days=args.days - 1)
    yesterday = end - timedelta(days=1)
    calls = {
        "sleep_summaries": lambda: client.get_daily_sleep_summaries(start, end),
        "hrv_summaries": lambda: client.get_daily_hrv_summaries(start, end),
        "body_battery": lambda: client.get_daily_body_battery(start, end),
        "vo2_max": lambda: client.get_daily_vo2_max(start, end),
        "daily_summaries": lambda: client.get_daily_summaries(start, end),
        "wellness_activity_summaries": lambda: client.get_wellness_activity_summaries(start, end),
        "heart_rate_yesterday": lambda: client.get_daily_heart_rate(yesterday),
        "heart_rate_zones": client.get_heart_rate_zones,
        "fitness_age": lambda: client.get_fitness_age(end),
        "profile_settings": client.get_user_profile_settings,
    }
    from garmin_personal_api import HttpError

    for name, call in calls.items():
        try:
            data = call()
        except HttpError as error:
            print(f"{name}: FAILED with HTTP {error.status_code}")
            continue
        save_json(f"wellness_{name}.json", data)
        lines = save_shape(f"wellness_{name}", data)
        top = (
            list(data.keys())[:12]
            if isinstance(data, dict)
            else f"{type(data).__name__} of {len(data) if data else 0}"
        )
        print(f"{name}: OK, {lines} shape lines, top level: {top}")
        time.sleep(args.pause)


def count_entries(data):
    """How many entries came back: the list itself, or the first list inside an object."""
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                return len(value)
    return 0


def cmd_wellness_limits(args):
    """How long a date range does each wellness endpoint accept, and does it return one entry per day?"""
    client, _ = connect()
    from garmin_personal_api import HttpError

    end = date.today()
    calls = {
        "sleep_summaries": client.get_daily_sleep_summaries,
        "hrv_summaries": client.get_daily_hrv_summaries,
        "body_battery": client.get_daily_body_battery,
        "daily_summaries": client.get_daily_summaries,
        "vo2_max": client.get_daily_vo2_max,  # only reports days where the value changed
    }
    for name, call in calls.items():
        results = []
        for days in (7, 14, 30, 60, 90, 180, 365):
            start = end - timedelta(days=days - 1)
            try:
                results.append(f"{days}d={count_entries(call(start, end))}")
            except HttpError as error:
                results.append(f"{days}d=HTTP {error.status_code}")
                break  # longer ranges will not work either
            time.sleep(args.pause)
        print(f"{name}: {'  '.join(results)}")


# ---------------------------------------------------------------- entry point


def build_parser():
    parser = argparse.ArgumentParser(
        description="Phase 0 probe for Garmin's Personal API. See the file header."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, func, help_text):
        sub = commands.add_parser(name, help=help_text, description=help_text)
        sub.set_defaults(func=func)
        return sub

    add("check", cmd_check, "exchange the key for a token")
    add("types", cmd_types, "list activity type keys")
    add("recent", cmd_recent, "list the newest activities").add_argument(
        "--limit", type=int, default=5
    )
    for name, func, text in [
        ("detail", cmd_detail, "inspect one activity's detail JSON"),
        ("download", cmd_download, "download one activity's file ZIP"),
        ("fit", cmd_fit, "parse the FIT file from a downloaded ZIP (offline)"),
    ]:
        add(name, func, text).add_argument("activity_id", type=int)

    for name, func, text in [
        (
            "history",
            cmd_history,
            "page through the whole activity list to find how far back it goes",
        ),
        ("window", cmd_window, "list activities inside a date window"),
    ]:
        sub = add(name, func, text)
        sub.add_argument("--page-size", type=int, default=100)
        sub.add_argument("--max-pages", type=int, default=30)
        sub.add_argument("--pause", type=float, default=1.0, help="seconds between pages")
        if name == "window":
            sub.add_argument("--start", required=True, help="YYYY-MM-DD")
            sub.add_argument("--end", required=True, help="YYYY-MM-DD")
            sub.add_argument("--type", help="activity type key, for example running")

    wellness = add("wellness", cmd_wellness, "pull recent wellness data and record the shapes")
    wellness.add_argument("--days", type=int, default=7)
    wellness.add_argument("--pause", type=float, default=0.5, help="seconds between calls")
    limits = add(
        "wellness-limits",
        cmd_wellness_limits,
        "find the longest date range each wellness endpoint accepts",
    )
    limits.add_argument("--pause", type=float, default=0.5, help="seconds between calls")
    return parser


def main():
    args = build_parser().parse_args()
    from garmin_personal_api import HttpError

    try:
        args.func(args)
    except HttpError as error:
        sys.exit(
            f"Garmin returned HTTP {error.status_code} for {error.method} {error.url}\n{error.response_text[:300]}"
        )


if __name__ == "__main__":
    main()
