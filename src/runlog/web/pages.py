"""The pages. Each one reads the database through the modules in runlog/, and fills a template."""

import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from runlog import (
    backup,
    charts,
    dashboard,
    diary,
    enrichment,
    notices,
    plan,
    plan_view,
    profile,
    runs,
    shoes,
    workouts,
)
from runlog.config import Settings
from runlog.db import connect, read_status
from runlog.export import (
    MAX_HISTORY_MONTHS,
    MAX_RUNS,
    MAX_WEEKS,
    available_prompts,
    build_pack,
    build_run,
    check_choice,
    dashboard_data,
    dashboard_render,
    describe_prompt,
    describe_sections,
    find_run,
    put_request_first,
    recent_runs,
    render_json,
    render_markdown,
    render_run_json,
    render_run_markdown,
    request_text,
)
from runlog.formatting import (
    format_date,
    format_duration,
    format_km,
    format_long_date,
    format_number,
    format_pace,
    format_training_label,
    format_type,
    format_when,
)
from runlog.garmin.fit import FitError, Recording, fit_from_zip, read_recording
from runlog.raw_store import RawStore
from runlog.rollups import monday_of
from runlog.sync import background, runner
from runlog.sync.parse import apply_heart_rate_zones
from runlog.web.security import is_https

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


NEEDS_UPDATE = "The database needs updating after an upgrade. Run: runlog init-db"


@lru_cache(maxsize=8)
def read_saved_recording(path: str, modified_ns: int) -> Recording | None:
    """The readings in one saved activity file, or None when it can't be read.

    Opening a run's page asks for the file once for its charts and once more for each picture, and
    reading it takes a fraction of a second. The file's modification time is part of the key, so a
    file that is downloaded again is read again.
    """
    try:
        return read_recording(fit_from_zip(Path(path).read_bytes()))
    except (OSError, FitError):
        return None


# The list of runs behind a week, month or year takes two dates. Anything outside these years is
# a typo, and keeps date arithmetic well away from the ends of the calendar.
RANGE_YEARS = (1970, 2100)


def checked_range(first_text: str, last_text: str) -> tuple[date, date]:
    """The two dates of a list of runs, or a 400 error that says what is wrong."""
    try:
        first, last = date.fromisoformat(first_text), date.fromisoformat(last_text)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="A list of runs needs two dates like 2026-10-01 and 2026-10-31, "
            "for example /runs?from=2026-10-01&to=2026-10-31.",
        ) from None
    if first > last:
        raise HTTPException(status_code=400, detail="The start date is after the end date.")
    if not all(RANGE_YEARS[0] <= day.year <= RANGE_YEARS[1] for day in (first, last)):
        raise HTTPException(
            status_code=400, detail=f"Choose dates between {RANGE_YEARS[0]} and {RANGE_YEARS[1]}."
        )
    return first, last


def checked_day(text: str) -> date:
    """One date from the address, or a 400 error that says what is wrong."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise HTTPException(
            status_code=400, detail="Weeks are asked for with a date like 2026-10-01."
        ) from None
    if not RANGE_YEARS[0] <= day.year <= RANGE_YEARS[1]:
        raise HTTPException(
            status_code=400, detail=f"Choose a date between {RANGE_YEARS[0]} and {RANGE_YEARS[1]}."
        )
    return day


def notices_for(request: Request) -> list[notices.Notice]:
    """The notices for the top of a page: the key running out, a failed or out-of-date sync."""
    settings = getattr(request.app.state, "settings", None)
    return notices.collect(settings) if settings is not None else []


TEMPLATES.env.globals["notices_for"] = notices_for
# Dates for the pages: one from a date, one from the ISO text the database holds.
TEMPLATES.env.filters["nice_date"] = lambda day: format_date(day.isoformat())
TEMPLATES.env.filters["nice_date_text"] = format_date

# The colour theme is a choice kept in a cookie: "light" or "dark". With no cookie (the default,
# "Auto") the page follows the device's own setting. The server reads it, rather than a script in
# the browser, so the first paint already has the right colours and the charts can be the right
# pictures: the page's security policy allows no inline script, and a script in a file would run
# after the first paint.
THEME_COOKIE = "theme"
THEME_CHOICES = ("light", "dark")
ONE_YEAR_S = 365 * 24 * 3600


def theme_for(request: Request) -> str | None:
    """ "light" or "dark" when the reader has chosen one; None for Auto. Anything else is Auto."""
    choice = request.cookies.get(THEME_COOKIE)
    return choice if choice in THEME_CHOICES else None


TEMPLATES.env.globals["theme_for"] = theme_for

# What the app's own addresses are made of. The switch carries the current address so that
# choosing a theme comes back to the same page, and an address with anything else in it (what
# someone typed into a bad date, a path that doesn't exist) is not copied into the page: it goes
# back to the home page instead, as with every other place that refuses to echo what was typed.
_PLAIN_PATH = re.compile(r"/[A-Za-z0-9/_.-]*")
_PLAIN_QUERY = re.compile(r"[A-Za-z0-9=&:._-]*")


def return_address(request: Request) -> str:
    """This page's address, for the theme switch to come back to; "/" if it isn't a plain one."""
    path, query = request.url.path, request.url.query
    if not _PLAIN_PATH.fullmatch(path):
        return "/"
    return path + (f"?{query}" if query and _PLAIN_QUERY.fullmatch(query) else "")


TEMPLATES.env.globals["return_address"] = return_address


def checked_next(text: str) -> str:
    """Where to go back to after choosing a theme: a path on this app, or the home page.

    Never another site, however the address is written. A browser reads a second slash, or a
    backslash after the first, as the start of another host, so only a plain path (and its query)
    is let through.
    """
    parts = urlsplit(text)
    odd = text.startswith(("//", "/" + chr(92))) or any(ord(letter) < 32 for letter in text)
    if parts.scheme or parts.netloc or not text.startswith("/") or odd:
        return "/"
    return parts.path + (f"?{parts.query}" if parts.query else "")


def is_htmx(request: Request) -> bool:
    """htmx marks the requests it makes. Plain form posts (without JavaScript) don't have this."""
    return request.headers.get("hx-request") == "true"


def register_pages(app: FastAPI, settings: Settings) -> None:
    @contextmanager
    def database() -> Iterator[sqlite3.Connection]:
        """A connection for one request. The database must already be set up."""
        status = read_status(settings.db_path)
        if status is None:
            raise HTTPException(
                status_code=503, detail="The database isn't set up yet. Run: runlog init-db"
            )
        if status["pending_migrations"]:
            raise HTTPException(status_code=503, detail=NEEDS_UPDATE)
        conn = connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    app.state.database = database  # the plan pages open the database the same way

    # Sync now: one background runner for the whole app. It lives on the app so tests can reach it.
    sync_runner = background.BackgroundSync(settings)
    app.state.background_sync = sync_runner

    def sync_view(conn: sqlite3.Connection, note: str | None = None) -> dict[str, Any]:
        """What the Sync now box shows: the button, and how the last sync went, in words."""
        last, last_ok = runner.latest_runs(conn)

        def describe(record: runner.SyncRecord | None) -> dict[str, str] | None:
            if record is None:
                return None
            return {
                "when": format_when(record.started_at),
                "message": record.message,
                "status": record.status,
            }

        kind = runner.running_kind(conn)
        return {
            "enabled": bool(settings.garmin_api_key),
            "running": sync_runner.is_running(conn),
            "running_backfill": kind == runner.BACKFILL_KIND,  # a `runlog backfill` in a terminal
            "note": note,
            "last": describe(last),
            "last_ok": describe(last_ok),
        }

    def activity_or_404(conn: sqlite3.Connection, activity_id: int) -> sqlite3.Row:
        activity = runs.get_activity(conn, activity_id)
        if activity is None:
            raise HTTPException(status_code=404, detail="No such activity")
        return activity

    def recording_of(activity_id: int) -> Recording | None:
        """The second-by-second readings of an activity, from its saved file (not the database)."""
        path = RawStore(settings.raw_dir).activity_dir(activity_id) / "original.zip"
        try:
            modified = path.stat().st_mtime_ns
        except OSError:
            return None  # no file was saved for this activity
        return read_saved_recording(str(path), modified)

    # ------------------------------------------------------------ the diary (home page)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, before: str = "") -> HTMLResponse:
        """The weeks as rows and the runs as dots. `before` pages back to earlier weeks."""
        status = read_status(settings.db_path)
        if status is None or status["pending_migrations"]:
            return TEMPLATES.TemplateResponse(
                request, "setup.html", {"needs_update": status is not None}
            )
        before_day = checked_day(before) if before else None
        with database() as conn:
            log = diary.build(conn, date.today(), before=before_day)
            sync = sync_view(conn)
            worn = shoes.near_limit(conn)
        return TEMPLATES.TemplateResponse(
            request,
            "home.html",
            {
                "diary": log,
                "sync": sync,
                "shoe_alerts": worn,
                # The Sync now box on this page already says a sync failed, so the notice doesn't.
                "hide_notices": (notices.FAILED,),
            },
        )

    # ------------------------------------------------------------ the totals

    @app.get("/totals", response_class=HTMLResponse)
    def totals_page(request: Request) -> HTMLResponse:
        """The tiles and the weeks, months and Easy tables: every figure the old main page had."""
        with database() as conn:
            totals = dashboard.build(conn, date.today())
        return TEMPLATES.TemplateResponse(
            request, "totals.html", {"dashboard": totals if totals.has_runs else None}
        )

    # ------------------------------------------------------------ the list of runs

    @app.get("/runs", response_class=HTMLResponse)
    def runs_in_range(
        request: Request,
        page: int = 1,
        show: str = "runs",
        first_text: str = Query("", alias="from"),
        last_text: str = Query("", alias="to"),
    ) -> HTMLResponse:
        """Every run, newest first; or, with two dates, the runs from one to the other.

        The dates are what a row of the tables or a week of the diary adds up, both days included.
        """
        show = "all" if show == "all" else "runs"  # runs unless all activities were asked for
        if not first_text and not last_text:
            with database() as conn:
                start = profile.get_enrichment_start_date(conn)
                result = runs.list_page(conn, page=page, runs_only=show == "runs", start=start)
            return TEMPLATES.TemplateResponse(
                request,
                "runs.html",
                {
                    "rows": result.rows,
                    "page": result.page,
                    "result": result,
                    "show": show,
                    "start": start,
                },
            )
        first, last = checked_range(first_text, last_text)
        today = date.today()
        with database() as conn:
            start = profile.get_enrichment_start_date(conn)
            result = runs.list_page(
                conn, page=page, runs_only=show == "runs", start=start, first=first, last=last
            )
            summary = dashboard.range_row(conn, first, last, today)
        base = dashboard.runs_link(first, last)
        return TEMPLATES.TemplateResponse(
            request,
            "runs_range.html",
            {
                "rows": result.rows,
                "page": result.page,
                "result": result,
                "show": show,
                "heading": dashboard.range_heading(first, last, today),
                "summary": summary,
                "runs_url": base,
                "all_url": f"{base}&show=all",
                "pager_base": f"{base}&",
                "activity_query": f"?from={first.isoformat()}&to={last.isoformat()}",
            },
        )

    # ------------------------------------------------------------ the colour theme

    @app.post("/theme")
    async def choose_theme(request: Request) -> Response:
        """Keep the reader's choice of Light, Dark or Auto, and go back to the page they were on."""
        form = await request.form()
        choice = str(form.get("theme", ""))
        if choice not in (*THEME_CHOICES, "auto"):
            raise HTTPException(status_code=400, detail="Choose Auto, Light or Dark.")
        response = RedirectResponse(checked_next(str(form.get("next", "/"))), status_code=303)
        secure = is_https(request)
        if choice == "auto":
            response.delete_cookie(THEME_COOKIE, path="/", secure=secure)
        else:
            response.set_cookie(
                THEME_COOKIE,
                choice,
                max_age=ONE_YEAR_S,
                path="/",
                samesite="lax",
                httponly=True,
                secure=secure,
            )
        return response

    # ------------------------------------------------------------ sync now

    @app.post("/sync", response_class=HTMLResponse)
    def start_sync(request: Request) -> Response:
        """Start a sync in the background. The origin check covers this like every other POST."""
        started = sync_runner.start()
        if not is_htmx(request):
            return RedirectResponse("/", status_code=303)  # the page then shows it running
        with database() as conn:
            busy = runner.busy_message(runner.running_kind(conn))
            note = {background.BUSY: busy, background.NO_KEY: runner.NO_KEY}.get(started)
            return TEMPLATES.TemplateResponse(
                request, "_sync.html", {"sync": sync_view(conn, note=note)}
            )

    @app.get("/sync/status", response_class=HTMLResponse)
    def sync_status(request: Request) -> Response:
        """The Sync now box, asked for every couple of seconds while a sync is running."""
        with database() as conn:
            view = sync_view(conn)
        response = TEMPLATES.TemplateResponse(request, "_sync.html", {"sync": view})
        if not view["running"]:
            response.headers["HX-Refresh"] = "true"  # finished: reload, so the list shows the runs
        return response

    # ------------------------------------------------------------ one run

    def pace_and_laps(
        conn: sqlite3.Connection, activity: sqlite3.Row, run_plan: plan_view.RunPlan | None
    ) -> dict[str, Any]:
        """The pace picture and the laps, and where they go: up the page for a run done against a
        planned session (its pace and laps matter most), in "More about this run" for any other.

        The page and the plan box (which moves them when a link is made or taken away) both ask.
        """
        activity_id = activity["garmin_activity_id"]
        is_run = bool(activity["is_run"])
        linked = run_plan.linked if run_plan else None
        return {
            "laps": runs.get_laps(conn, activity_id) if is_run else [],
            "charts": charts.charts_for(recording_of(activity_id), is_run=is_run),
            "pace_up": linked is not None,
            "lap_goals": (
                plan_view.lap_goals(conn, activity_id, linked.hr_max)
                if linked is not None and is_run
                else {}
            ),
        }

    def activity_context(
        conn: sqlite3.Connection,
        activity: sqlite3.Row,
        *,
        submission: enrichment.Submission | None = None,
        message: str | None = None,
        oob: bool = False,
        back: dict[str, str] | None = None,
        shoe_message: str | None = None,
        shoe_error: str | None = None,
        plan_message: str | None = None,
        plan_error: str | None = None,
    ) -> dict[str, Any]:
        """Everything the run page and its form need, already turned into display text."""
        activity_id = activity["garmin_activity_id"]
        is_run = bool(activity["is_run"])
        start = profile.get_enrichment_start_date(conn)
        title = runs.get_title(conn, activity_id)
        type_label = format_type(activity["type"])
        hero = _hero(activity)
        older, newer = runs.neighbours(conn, activity)
        view = {
            "id": activity_id,
            "title": title or activity["garmin_name"] or type_label,
            "garmin_name": activity["garmin_name"] if title else None,
            "date_label": format_long_date(activity["local_date"], date.today()),
            # An ordinary run isn't labelled "Running" on every page: only the other kinds are.
            "type_note": type_label if type_label != "Running" else None,
            "is_run": is_run,
            "hero": hero,
            "older": older,
            "newer": newer,
            "missing_since": (
                format_when(activity["missing_from_garmin_at"])
                if activity["missing_from_garmin_at"]
                else None
            ),
            "needs_notes": runs.needs_notes(
                is_run, activity["local_date"], runs.has_notes(conn, activity_id), start
            ),
            "easy": runs.easy_breakdown(activity) if is_run else None,
            "meta": _meta(activity, is_run, time_is_hero=bool(hero and hero["is_time"])),
            "more": _more(activity, is_run),
        }
        zone_rows = runs.zone_rows(activity) if is_run else []
        run_plan = plan_view.run_plan(conn, activity)
        return {
            "view": view,
            "back": back or {"url": "/", "label": "Back to the log"},
            **pace_and_laps(conn, activity, run_plan),
            "workout": workouts.view_of(conn, activity_id),
            "shoe": shoes.run_shoe(conn, activity),
            "shoe_message": shoe_message,
            "shoe_error": shoe_error,
            "plan": run_plan,
            "plan_message": plan_message,
            "plan_error": plan_error,
            "zones": zone_rows,
            "zones_have_ranges": any(zone.heart_rate for zone in zone_rows),
            "form": enrichment.build_form(conn, activity, submission),
            "has_errors": bool(submission and submission.errors),
            "message": message,
            "oob": oob,
            "next_id": (
                runs.next_needing_notes(
                    conn, before_start_time=activity["start_time_utc"], start=start
                )
                if message
                else None
            ),
        }

    def _has_distance(activity: sqlite3.Row) -> bool:
        return bool(activity["distance_m"] and activity["distance_m"] > 0)

    def _hero(activity: sqlite3.Row) -> dict[str, Any] | None:
        """The big figure at the top: the distance, or the time when there is no distance.

        An indoor ride has no distance, and a dash in type that size is just a black bar. None
        when there is neither, so the page leaves the space out.
        """
        if _has_distance(activity):
            value, _, unit = format_km(activity["distance_m"]).partition(" ")
            return {"value": value, "unit": unit, "is_time": False}
        if activity["duration_s"]:
            unit = "h" if activity["duration_s"] >= 3600 else "min"
            return {"value": format_duration(activity["duration_s"]), "unit": unit, "is_time": True}
        return None

    def _meta(
        activity: sqlite3.Row, is_run: bool, *, time_is_hero: bool = False
    ) -> list[tuple[str, str]]:
        """The figures under Easy as (value, label): time, pace, heart rate and climb.

        The time is left out when the big figure above already is the time, and so is a pace
        for an activity with no distance, which could only be a dash.
        """
        meta = [] if time_is_hero else [(format_duration(activity["duration_s"]), "time")]
        if is_run and _has_distance(activity):
            pace = format_pace(activity["distance_m"], activity["duration_s"])
            meta.append((pace.removesuffix(" /km"), "pace /km"))
        if activity["avg_hr"] is not None:
            highest = f" · {activity['max_hr']} max" if activity["max_hr"] is not None else ""
            meta.append((format_number(activity["avg_hr"]), f"average heart rate{highest}"))
        if activity["elev_gain_m"] is not None:
            meta.append((f"{activity['elev_gain_m']:.0f} m", "climb"))
        return meta

    def _more(activity: sqlite3.Row, is_run: bool) -> list[tuple[str, str]]:
        """The other numbers, shown under "More about this run" as (label, value)."""
        more = runs.run_walk_stats(activity) if is_run else []
        if activity["avg_cadence"] is not None:
            more.append(("Cadence", f"{activity['avg_cadence']:.0f} steps/min"))
        if activity["aerobic_training_effect"] is not None:
            more.append(
                (
                    "Training effect",
                    f"{format_number(activity['aerobic_training_effect'], 1)} aerobic, "
                    f"{format_number(activity['anaerobic_training_effect'], 1)} anaerobic",
                )
            )
        if activity["training_effect_label"]:
            more.append(
                ("Garmin's label", format_training_label(activity["training_effect_label"]))
            )
        if activity["training_load"] is not None:
            more.append(("Training load", format_number(activity["training_load"])))
        return more

    def render_run(request: Request, context: dict[str, Any]) -> HTMLResponse:
        """The whole page, or just the form (and the title it may have changed) for htmx."""
        name = "_enrichment_form.html" if is_htmx(request) else "activity.html"
        return TEMPLATES.TemplateResponse(request, name, context)

    @app.get("/activities/{activity_id}", response_class=HTMLResponse)
    def run_detail(
        request: Request,
        activity_id: int,
        first_text: str = Query("", alias="from"),
        last_text: str = Query("", alias="to"),
        plan_text: str = Query("", alias="plan"),
    ) -> HTMLResponse:
        """One run. Opened from a list of runs or from the plan, its back link returns there."""
        back = None
        if plan_text:
            try:
                week = monday_of(date.fromisoformat(plan_text))
            except ValueError:
                pass  # a bad date only loses the way back, never the run
            else:
                back = {"url": plan_view.week_url(week), "label": "Back to the plan"}
        elif first_text and last_text:
            try:
                first, last = checked_range(first_text, last_text)
            except HTTPException:
                pass  # a bad range only loses the way back, never the run
            else:
                heading = dashboard.range_heading(first, last, date.today())
                back = {"url": dashboard.runs_link(first, last), "label": f"Back to {heading}"}
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
            return TEMPLATES.TemplateResponse(
                request, "activity.html", activity_context(conn, activity, back=back)
            )

    @app.get("/activities/{activity_id}/charts/{kind}.svg")
    def run_chart(activity_id: int, kind: str, theme: str = "light") -> Response:
        """One of an activity's charts as a picture, in the light or the dark theme's colours."""
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
        svg = None
        if kind != charts.PACE or activity["is_run"]:  # a pace means nothing on a bike
            svg = charts.draw(recording_of(activity_id), kind, theme)
        if svg is None:
            raise HTTPException(status_code=404, detail="No such chart")
        return Response(svg, media_type="image/svg+xml")

    @app.get("/activities/{activity_id}/charts/{kind}.json")
    def run_chart_hover(activity_id: int, kind: str) -> Response:
        """The numbers behind a chart's picture: they name the point under the pointer."""
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
        data = None
        if kind != charts.PACE or activity["is_run"]:  # a pace means nothing on a bike
            data = charts.hover_data(recording_of(activity_id), kind)
        if data is None:
            raise HTTPException(status_code=404, detail="No such chart")
        return JSONResponse(data)

    @app.post("/activities/{activity_id}/enrichments", response_class=HTMLResponse)
    async def save_enrichments(request: Request, activity_id: int) -> Response:
        form = await request.form()
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
            types = enrichment.editable_types(conn, activity_id)
            submission = enrichment.parse_submission(types, form)
            if submission.errors:
                # Nothing is saved. Show the form again with what was typed and what is wrong.
                # htmx doesn't swap error status codes, so this is an ordinary 200 reply.
                context = activity_context(
                    conn, activity, submission=submission, oob=is_htmx(request)
                )
                return render_run(request, context)

            enrichment.save_enrichments(conn, activity_id, submission.entries, today=date.today())
            if not is_htmx(request):
                return RedirectResponse(f"/activities/{activity_id}", status_code=303)
            context = activity_context(conn, activity, message="Saved.", oob=is_htmx(request))
            return render_run(request, context)

    @app.get("/activities/{activity_id}/field", response_class=HTMLResponse)
    def add_field(request: Request, activity_id: int, type_id: str = "") -> Response:
        """One more field for the form, chosen with the "add another" control."""
        if not type_id.isdecimal():
            return Response(status_code=204)  # the placeholder option was chosen: do nothing
        with database() as conn:
            activity_or_404(conn, activity_id)
            enrichment_type = enrichment.get_type(conn, int(type_id))
            if (
                enrichment_type is None
                or not enrichment_type.active
                or enrichment_type.id in enrichment.load_saved(conn, activity_id)
            ):
                raise HTTPException(status_code=404, detail="No such field")
        return TEMPLATES.TemplateResponse(
            request, "_field_added.html", {"form_field": enrichment.FormField(type=enrichment_type)}
        )

    @app.post("/activities/{activity_id}/shoe", response_class=HTMLResponse)
    async def save_shoe(request: Request, activity_id: int) -> Response:
        """Record which shoe a run was done in (or that it has none)."""
        form = {key: str(value) for key, value in (await request.form()).items()}
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
            if not activity["is_run"]:
                raise HTTPException(status_code=400, detail="A shoe is only kept for a run.")
            try:
                shoes.set_run_shoe(conn, activity_id, shoes.choose_shoe(form.get("shoe_id", "")))
            except shoes.ShoeError as error:
                # Nothing is saved. htmx doesn't swap error status codes, so this is a plain 200.
                if is_htmx(request):
                    return TEMPLATES.TemplateResponse(
                        request,
                        "_shoe_box.html",
                        {
                            "view": {"id": activity_id},
                            "shoe": shoes.run_shoe(conn, activity),
                            "shoe_error": str(error),
                        },
                    )
                context = activity_context(conn, activity, shoe_error=str(error))
                return TEMPLATES.TemplateResponse(request, "activity.html", context)
            if not is_htmx(request):
                return RedirectResponse(f"/activities/{activity_id}", status_code=303)
            return TEMPLATES.TemplateResponse(
                request,
                "_shoe_box.html",
                {
                    "view": {"id": activity_id},
                    "shoe": shoes.run_shoe(conn, activity),
                    "shoe_message": "Saved.",
                },
            )

    def plan_box(
        request: Request, conn: sqlite3.Connection, activity: sqlite3.Row, **extra: str
    ) -> HTMLResponse:
        """Just the plan box of a run's page, for htmx to put in its place.

        A run done against a session has its pace and laps further up the page, so the box brings
        them along (out of band) when a link is made or taken away: no reload to see them move.
        """
        run_plan = plan_view.run_plan(conn, activity)
        context = {
            "view": {"id": activity["garmin_activity_id"], "is_run": bool(activity["is_run"])},
            "plan": run_plan,
            "move_pace": True,
            **pace_and_laps(conn, activity, run_plan),
            **extra,
        }
        return TEMPLATES.TemplateResponse(request, "_plan_box.html", context)

    @app.post("/activities/{activity_id}/plan", response_class=HTMLResponse)
    async def save_plan_link(request: Request, activity_id: int) -> Response:
        """Link a run to a planned session, or (with no session chosen) take its link away.

        Only ever asked for by the person, with the button or the list on the run's page: the app
        never links a run by itself.
        """
        form = {key: str(value) for key, value in (await request.form()).items()}
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
            try:
                session_id = plan.choose_session(form.get("session_id", ""))
                plan.link_activity(conn, activity_id, session_id)
            except plan.PlanError as error:
                # Nothing is changed. htmx doesn't swap error status codes, so this is a plain 200.
                if is_htmx(request):
                    return plan_box(request, conn, activity, plan_error=str(error))
                context = activity_context(conn, activity, plan_error=str(error))
                return TEMPLATES.TemplateResponse(request, "activity.html", context)
            if not is_htmx(request):
                return RedirectResponse(f"/activities/{activity_id}", status_code=303)
            message = "Linked to the plan." if session_id is not None else "Unlinked."
            return plan_box(request, conn, activity, plan_message=message)

    # ------------------------------------------------------------ shoes

    def shoes_context(conn: sqlite3.Connection, **extra: Any) -> dict[str, Any]:
        uses = shoes.list_uses(conn)
        return {
            "uses": uses,
            "has_default": any(use.shoe.is_default and use.shoe.active for use in uses),
            "today": date.today().isoformat(),
            "error": None,
            "typed": {},
            "done": None,
            **extra,
        }

    def shoe_edit_context(
        conn: sqlite3.Connection, use: shoes.ShoeUse, **extra: Any
    ) -> dict[str, Any]:
        return {
            "use": use,
            "runs": shoes.run_count(conn, use.shoe.id),
            "today": date.today().isoformat(),
            "error": None,
            "typed": None,
            **extra,
        }

    @app.get("/shoes", response_class=HTMLResponse)
    def shoes_page(request: Request, done: str | None = None) -> HTMLResponse:
        with database() as conn:
            context = shoes_context(
                conn, done=done if done in ("added", "saved", "deleted") else None
            )
        return TEMPLATES.TemplateResponse(request, "shoes.html", context)

    @app.post("/shoes", response_class=HTMLResponse)
    async def add_shoe(request: Request) -> Response:
        form = {key: str(value) for key, value in (await request.form()).items()}
        with database() as conn:
            try:
                shoes.create_shoe(conn, form, today=date.today())
            except shoes.ShoeError as error:
                context = shoes_context(conn, error=str(error), typed=form)
                return TEMPLATES.TemplateResponse(request, "shoes.html", context)
        return RedirectResponse("/shoes?done=added", status_code=303)

    @app.get("/shoes/{shoe_id}", response_class=HTMLResponse)
    def edit_shoe_page(request: Request, shoe_id: int) -> HTMLResponse:
        with database() as conn:
            use = shoes.get_use(conn, shoe_id)
            if use is None:
                raise HTTPException(status_code=404, detail="No such shoe")
            context = shoe_edit_context(conn, use)
        return TEMPLATES.TemplateResponse(request, "shoe_edit.html", context)

    @app.post("/shoes/{shoe_id}", response_class=HTMLResponse)
    async def save_shoe_details(request: Request, shoe_id: int) -> Response:
        form = {key: str(value) for key, value in (await request.form()).items()}
        with database() as conn:
            use = shoes.get_use(conn, shoe_id)
            if use is None:
                raise HTTPException(status_code=404, detail="No such shoe")
            try:
                shoes.update_shoe(conn, shoe_id, form, today=date.today())
            except shoes.ShoeError as error:
                context = shoe_edit_context(conn, use, error=str(error), typed=form)
                return TEMPLATES.TemplateResponse(request, "shoe_edit.html", context)
        return RedirectResponse("/shoes?done=saved", status_code=303)

    @app.post("/shoes/{shoe_id}/delete", response_class=HTMLResponse)
    def delete_shoe(request: Request, shoe_id: int) -> Response:
        with database() as conn:
            use = shoes.get_use(conn, shoe_id)
            if use is None:
                raise HTTPException(status_code=404, detail="No such shoe")
            try:
                shoes.delete_shoe(conn, shoe_id)
            except shoes.ShoeError as error:
                context = shoe_edit_context(conn, use, error=str(error))
                return TEMPLATES.TemplateResponse(request, "shoe_edit.html", context)
        return RedirectResponse("/shoes?done=deleted", status_code=303)

    # ------------------------------------------------------------ manage types

    def types_context(conn: sqlite3.Connection, **extra: Any) -> dict[str, Any]:
        return {
            "types": enrichment.list_types(conn),
            "uses": enrichment.type_use_counts(conn),
            "kinds": enrichment.KINDS,
            "error": None,
            "typed": {},
            "done": None,
            **extra,
        }

    @app.get("/types", response_class=HTMLResponse)
    def types_page(request: Request, done: str | None = None) -> HTMLResponse:
        with database() as conn:
            context = types_context(conn, done=done if done in ("added", "saved") else None)
        return TEMPLATES.TemplateResponse(request, "types.html", context)

    @app.post("/types", response_class=HTMLResponse)
    async def add_type(request: Request) -> Response:
        form = await request.form()
        with database() as conn:
            try:
                enrichment.create_type(conn, form)
            except enrichment.EnrichmentError as error:
                context = types_context(conn, error=str(error), typed=dict(form))
                return TEMPLATES.TemplateResponse(request, "types.html", context)
        return RedirectResponse("/types?done=added", status_code=303)

    @app.get("/types/{type_id}", response_class=HTMLResponse)
    def edit_type_page(request: Request, type_id: int) -> HTMLResponse:
        with database() as conn:
            enrichment_type = enrichment.get_type(conn, type_id)
            if enrichment_type is None:
                raise HTTPException(status_code=404, detail="No such type")
            context = {
                "type": enrichment_type,
                "uses": enrichment.type_use_counts(conn).get(type_id, 0),
                "error": None,
                "typed": None,
            }
        return TEMPLATES.TemplateResponse(request, "type_edit.html", context)

    @app.post("/types/{type_id}", response_class=HTMLResponse)
    async def save_type(request: Request, type_id: int) -> Response:
        form = await request.form()
        with database() as conn:
            enrichment_type = enrichment.get_type(conn, type_id)
            if enrichment_type is None:
                raise HTTPException(status_code=404, detail="No such type")
            try:
                enrichment.update_type(conn, type_id, form)
            except enrichment.EnrichmentError as error:
                context = {
                    "type": enrichment_type,
                    "uses": enrichment.type_use_counts(conn).get(type_id, 0),
                    "error": str(error),
                    "typed": dict(form),
                }
                return TEMPLATES.TemplateResponse(request, "type_edit.html", context)
        return RedirectResponse("/types?done=saved", status_code=303)

    # ------------------------------------------------------------ settings

    def when(moment: datetime | None) -> str | None:
        return format_when(moment.strftime("%Y-%m-%dT%H:%M:%SZ")) if moment else None

    def service_summary(folder: Path) -> dict[str, Any]:
        """What the backup service has written in its folder, for the Settings page."""
        status = backup.read_status(folder)
        run = check = unreadable = None
        if status is not None and not status.readable:
            unreadable = status.why_unreadable
        elif status is not None:
            run = {
                "when": when(status.finished),
                "ok": status.ok,
                "problems": list(status.problems),
                "warnings": list(status.warnings),
            }
            if status.verify is not None:
                check = {
                    "when": when(status.verify.finished),
                    "ok": status.verify.ok,
                    "problem": status.verify.problem,
                }
        return {
            "newest": when(backup.latest_backup_time(folder)),
            "count": len(backup.list_backups(folder)),
            "run": run,
            "check": check,
            "unreadable": unreadable,
        }

    def backup_summary() -> dict[str, Any]:
        """What the app knows about backups, shown read-only on the Settings page. With
        RUNLOG_BACKUPS_DIR set they are the backup service's, and that is all it shows."""
        if settings.backups_dir is not None:
            return {"service": service_summary(settings.backups_dir)}
        made = backup.latest_backup_time(settings.backup_dir)
        second = settings.backup_copy_dir
        copied = backup.latest_backup_time(second) if second else None
        return {
            "service": None,
            "daily_at": settings.backup_time.strftime("%H:%M") if settings.backup_time else None,
            "keep": settings.backup_keep,
            "newest": when(made),
            "count": len(backup.list_backups(settings.backup_dir)),
            "copy_set": second is not None,
            "copy_newest": when(copied),
        }

    def settings_context(conn: sqlite3.Connection, **extra: Any) -> dict[str, Any]:
        start = profile.get_enrichment_start_date(conn)
        values = profile.all_values(conn)
        fields = [
            {
                "key": key,
                "label": label,
                "value": values.get(key, ""),
                "source": profile.get_source(conn, key),
            }
            for key, label in profile.HEART_RATE_FIELDS
        ]
        expires = settings.garmin_key_expires
        return {
            # What the app knows about the Garmin key and its own syncing, shown read-only.
            "garmin": {
                "key_set": bool(settings.garmin_api_key),
                "expires": format_date(expires.isoformat()) if expires else None,
                "days_left": (expires - date.today()).days if expires else None,
                "daily_at": settings.sync_time.strftime("%H:%M") if settings.sync_time else None,
            },
            "backups": backup_summary(),
            "start": start.isoformat() if start else "",
            "error": None,
            "saved": None,
            "fields": fields,
            "zone_method": values.get(profile.HR_ZONE_METHOD, ""),
            "data_notes": values.get(profile.DATA_NOTES, ""),
            "profile_error": None,
            # About you and your training: the texts, and which phase the runner is in.
            "about_me": values.get(profile.ABOUT_ME, ""),
            "phase_base": values.get(profile.PHASE_BASE, ""),
            "phase_block": values.get(profile.PHASE_BLOCK, ""),
            "in_block": values.get(profile.CURRENT_PHASE) == profile.BLOCK,
            "phase_is_set": values.get(profile.CURRENT_PHASE) in (profile.BASE, profile.BLOCK),
            "about_error": None,
            "max_about_length": profile.MAX_DATA_NOTES_LENGTH,
            # Limits and fixed points: two texts, and how many dated lines are already past.
            "limits": values.get(profile.LIMITS, ""),
            "fixed_points": values.get(profile.FIXED_POINTS, ""),
            "past_fixed_points": sum(
                1
                for point in profile.parse_fixed_points(
                    values.get(profile.FIXED_POINTS, ""), strict=False
                )
                if point.is_past(date.today())
            ),
            "plan_error": None,
            "has_user_values": any(field["source"] == "user" for field in fields),
            **extra,
        }

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: str | None = None) -> HTMLResponse:
        with database() as conn:
            context = settings_context(conn, saved=saved)
        return TEMPLATES.TemplateResponse(request, "settings.html", context)

    @app.post("/settings", response_class=HTMLResponse)
    async def save_settings(request: Request) -> Response:
        form: Mapping[str, str] = await request.form()
        text = form.get("enrichment_start_date", "").strip()
        with database() as conn:
            try:
                chosen = date.fromisoformat(text)
            except ValueError:
                context = settings_context(
                    conn, error="Enter a date, for example 2026-11-22.", start=text
                )
                return TEMPLATES.TemplateResponse(request, "settings.html", context)
            with conn:
                profile.set_value(conn, profile.ENRICHMENT_START_DATE, chosen.isoformat(), "user")
        return RedirectResponse("/settings?saved=start", status_code=303)

    @app.post("/settings/profile", response_class=HTMLResponse)
    async def save_athlete(request: Request) -> Response:
        form: Mapping[str, str] = await request.form()
        with database() as conn:
            try:
                profile.save_athlete(conn, form)
            except profile.ProfileError as error:
                # Show the page again with what was typed, not what was saved.
                context = settings_context(conn, profile_error=str(error))
                for field in context["fields"]:
                    field["value"] = form.get(field["key"], field["value"])
                context["data_notes"] = form.get("data_notes", context["data_notes"])
                return TEMPLATES.TemplateResponse(request, "settings.html", context)
        return RedirectResponse("/settings?saved=profile", status_code=303)

    @app.post("/settings/about", response_class=HTMLResponse)
    async def save_about(request: Request) -> Response:
        """Save "About you and your training": the texts, and which phase you are in."""
        form: Mapping[str, str] = await request.form()
        with database() as conn:
            try:
                profile.save_about(conn, form)
            except profile.ProfileError as error:
                # Show the page again with what was typed, not what was saved.
                context = settings_context(conn, about_error=str(error))
                for key in (profile.ABOUT_ME, profile.PHASE_BASE, profile.PHASE_BLOCK):
                    context[key] = form.get(key, "")
                context["in_block"] = form.get("in_block", "") in ("1", "on", "true", "yes")
                return TEMPLATES.TemplateResponse(request, "settings.html", context)
        return RedirectResponse("/settings?saved=about", status_code=303)

    @app.post("/settings/limits", response_class=HTMLResponse)
    async def save_limits(request: Request) -> Response:
        """Save "Limits and fixed points": the runner's own caps and what to plan around."""
        form = {key: str(value) for key, value in (await request.form()).items()}
        with database() as conn:
            try:
                profile.save_plan(conn, form)
            except profile.ProfileError as error:
                # Show the page again with what was typed, not what was saved.
                context = settings_context(conn, plan_error=str(error))
                for key in (profile.LIMITS, profile.FIXED_POINTS):
                    context[key] = form.get(key, "")
                return TEMPLATES.TemplateResponse(request, "settings.html", context)
        return RedirectResponse("/settings?saved=limits", status_code=303)

    @app.post("/settings/profile/reset", response_class=HTMLResponse)
    def reset_profile() -> Response:
        """Forget the heart rate numbers you typed, and take Garmin's again."""
        with database() as conn:
            with conn:
                profile.delete_user_values(conn, [key for key, _ in profile.HEART_RATE_FIELDS])
            apply_heart_rate_zones(conn, RawStore(settings.raw_dir))
        return RedirectResponse("/settings?saved=reset", status_code=303)

    # ------------------------------------------------------------ export

    def export_parts(
        conn: sqlite3.Connection,
        choice: dict[str, Any],
        prompt: str,
        output_format: str,
        history_months: int = 0,
    ) -> tuple[str, list[Any], int]:
        """The text, the parts the pack is made of with their sizes, and the size of the request.

        The parts and the request are for Markdown only: JSON has neither.
        """
        pack = build_pack(conn, today=date.today(), history_months=history_months, **choice)
        if output_format == "json":
            return render_json(pack), [], 0
        body = render_markdown(pack)
        text = put_request_first(request_text(prompt) if prompt != "none" else None, body)
        return text, describe_sections(body), len(text) - len(body)

    def export_text(
        conn: sqlite3.Connection,
        choice: dict[str, Any],
        prompt: str,
        output_format: str,
        history_months: int = 0,
    ) -> str:
        return export_parts(conn, choice, prompt, output_format, history_months)[0]

    def export_by(params: Mapping[str, str]) -> str:
        """Which choice was made: the last runs, the last weeks, or since a date.

        Older links only have `weeks=4`, so without a `by` the choice follows what is there.
        """
        by = params.get("by")
        if by is not None:
            return by
        if "weeks" in params:
            return "weeks"
        return "since" if params.get("since") else "last"

    def export_choice(by: str, last: str, weeks: str, since: str) -> dict[str, Any]:
        """Check the choice from the page. Raises ValueError with a message for the person."""
        if by == "last":
            if not last.strip().isdecimal() or not 1 <= int(last) <= MAX_RUNS:
                raise ValueError(f"Choose a number of runs from 1 to {MAX_RUNS}.")
            choice: dict[str, Any] = {"last": int(last)}
        elif by == "weeks":
            if not weeks.strip().isdecimal() or not 1 <= int(weeks) <= MAX_WEEKS:
                raise ValueError(f"Choose a number of weeks from 1 to {MAX_WEEKS}.")
            choice = {"weeks": int(weeks)}
        elif by == "since":
            try:
                day = date.fromisoformat(since.strip())
            except ValueError:
                raise ValueError("Enter a date, for example 2026-11-01.") from None
            if day > date.today():
                raise ValueError("That date is in the future.")
            if (date.today() - day).days >= MAX_WEEKS * 7:
                raise ValueError(f"Choose a date within the last {MAX_WEEKS} weeks.")
            choice = {"since": day}
        else:
            raise ValueError("Choose the last runs, the last weeks, or a date to start from.")
        check_choice(today=date.today(), **choice)
        return choice

    def export_history(history: str) -> int:
        """The months of earlier history asked for: none, a number of months, or all of it."""
        if history.strip().lower() == "all":
            return MAX_HISTORY_MONTHS
        if not history.strip().isdecimal() or not 0 <= int(history) <= MAX_HISTORY_MONTHS:
            raise ValueError("Choose how much earlier history to add: none, some months or all.")
        return int(history)

    def export_options(prompt: str, output_format: str) -> tuple[str, str]:
        if output_format not in ("md", "json"):
            raise ValueError("Choose Markdown or JSON.")
        if prompt != "none" and prompt not in available_prompts():
            raise ValueError("Choose one of the listed requests, or none.")
        return prompt, output_format

    @app.get("/export", response_class=HTMLResponse)
    def export_page(
        request: Request,
        last: str = "2",
        weeks: str = "8",
        since: str = "",
        history: str = "0",
        prompt: str = "analysis",
        format: str = "md",
    ) -> HTMLResponse:
        by = export_by(request.query_params)
        context: dict[str, Any] = {
            "by": by,
            "last": last,
            "weeks": weeks,
            "since": since,
            "history": history,
            "prompt": prompt,
            "format": format,
            "prompts": [(name, describe_prompt(name)) for name in available_prompts()],
            "text": None,
            "sections": [],
            "request_size": 0,
            "error": None,
            "download": None,
        }
        with database() as conn:
            try:
                choice = export_choice(by, last, weeks, since)
                chosen_prompt, chosen_format = export_options(prompt, format)
                months = export_history(history)
                context["text"], context["sections"], context["request_size"] = export_parts(
                    conn, choice, chosen_prompt, chosen_format, months
                )
                # Only the choice made goes in the link, so it stays short.
                link = {"by": by, by: {"last": last, "weeks": weeks, "since": since}[by]}
                if months:
                    link["history"] = history
                context["download"] = urlencode({**link, "prompt": prompt, "format": format})
            except ValueError as error:
                context["error"] = str(error)
        return TEMPLATES.TemplateResponse(request, "export.html", context)

    @app.get("/export/download")
    def export_download(
        request: Request,
        last: str = "2",
        weeks: str = "8",
        since: str = "",
        history: str = "0",
        prompt: str = "analysis",
        format: str = "md",
    ) -> Response:
        try:
            choice = export_choice(export_by(request.query_params), last, weeks, since)
            chosen_prompt, chosen_format = export_options(prompt, format)
            months = export_history(history)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        with database() as conn:
            text = export_text(conn, choice, chosen_prompt, chosen_format, months)
        extension, media_type = (
            ("json", "application/json") if chosen_format == "json" else ("md", "text/markdown")
        )
        filename = f"training-pack-{date.today()}.{extension}"
        return Response(
            text,
            media_type=f"{media_type}; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------ export: one run

    def run_export(
        conn: sqlite3.Connection, which: str, output_format: str
    ) -> tuple[int, Any, str]:
        """The run asked for, on its own: its id, the run and its text. Raises ValueError."""
        if output_format not in ("md", "json"):
            raise ValueError("Choose Markdown or JSON.")
        today = date.today()
        activity_id = find_run(conn, which, today=today)
        export = build_run(conn, today=today, activity_id=activity_id)
        render = render_run_json if output_format == "json" else render_run_markdown
        return activity_id, export, render(export)

    def run_choices(conn: sqlite3.Connection, chosen: int | None) -> list[dict[str, Any]]:
        """The runs to pick from, newest first, the chosen one among them even if it is old."""
        return [
            {
                "id": choice.id,
                "label": " · ".join(
                    part
                    for part in (
                        format_date(choice.date),
                        f"{choice.distance_km:.2f} km" if choice.distance_km else "",
                        choice.duration,
                    )
                    if part
                ),
            }
            for choice in recent_runs(conn, today=date.today(), include=chosen)
        ]

    @app.get("/export/run", response_class=HTMLResponse)
    def export_run_page(request: Request, run: str = "latest", format: str = "md") -> HTMLResponse:
        context: dict[str, Any] = {
            "format": format,
            "text": None,
            "error": None,
            "download": None,
            "runs": [],
            "chosen": None,
        }
        with database() as conn:
            try:
                context["chosen"], _, context["text"] = run_export(conn, run, format)
                context["download"] = urlencode({"run": context["chosen"], "format": format})
            except ValueError as error:
                context["error"] = str(error)
            context["runs"] = run_choices(conn, context["chosen"])
        return TEMPLATES.TemplateResponse(request, "export_run.html", context)

    @app.get("/export/run/download")
    def export_run_download(run: str = "latest", format: str = "md") -> Response:
        with database() as conn:
            try:
                _, export, text = run_export(conn, run, format)
            except ValueError as error:
                raise HTTPException(status_code=400, detail=str(error)) from None
        extension, media_type = (
            ("json", "application/json") if format == "json" else ("md", "text/markdown")
        )
        return Response(
            text,
            media_type=f"{media_type}; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="run-{export.run.date}.{extension}"'
            },
        )

    # ------------------------------------------------------------ export: dashboard data

    def data_request(params: Mapping[str, str], names: list[str]) -> tuple[Any, ...]:
        """Check what the Dashboard data form asked for. Raises ValueError with a message."""
        tables = dashboard_data.check_tables(names)
        output_format = params.get("format", "md")
        if output_format not in dashboard_render.FORMATS:
            raise ValueError("Choose CSV, JSON or Markdown.")
        kind = params.get("scope", "all")
        since: date | None = None
        last: int | None = None
        if kind == "since":
            try:
                since = date.fromisoformat(params.get("since", "").strip())
            except ValueError:
                raise ValueError("Enter a date, for example 2026-01-01.") from None
        elif kind == "last":
            text = params.get("last", "").strip()
            last = int(text) if text.isdecimal() else None
        scope = dashboard_data.Scope(kind, since, last)
        dashboard_data.check_scope(scope, date.today())
        return tables, scope, output_format

    def data_download_query(tables: list[str], params: Mapping[str, str]) -> str:
        """The choice made, as a link's query: only what the chosen scope needs."""
        pairs = [("table", name) for name in tables] + [("format", params.get("format", "md"))]
        kind = params.get("scope", "all")
        pairs.append(("scope", kind))
        if kind in ("since", "last"):
            pairs.append((kind, params.get(kind, "")))
        return urlencode(pairs)

    @app.get("/export/data", response_class=HTMLResponse)
    def export_data_page(request: Request) -> HTMLResponse:
        params = request.query_params
        first_visit = "format" not in params  # nothing chosen yet: offer every table
        names = list(dashboard_data.TABLES) if first_visit else params.getlist("table")
        context: dict[str, Any] = {
            "tables": dashboard_data.TABLES,
            "selected": names,
            "format": params.get("format", "md"),
            "scope": params.get("scope", "all"),
            "since": params.get("since", ""),
            "last": params.get("last", "20"),
            "text": None,
            "error": None,
            "download": None,
            "is_csv": False,
        }
        if not first_visit:
            try:
                tables, scope, output_format = data_request(params, names)
                with database() as conn:
                    data = dashboard_data.build(conn, tables, date.today(), scope)
                context["download"] = data_download_query(tables, params)
                context["is_csv"] = output_format == "csv"
                context["csv_files"] = len(tables)
                if output_format == "json":
                    context["text"] = dashboard_render.render_json(data)
                elif output_format == "md":
                    context["text"] = dashboard_render.render_markdown(data)
            except ValueError as error:
                context["error"] = str(error)
        return TEMPLATES.TemplateResponse(request, "export_data.html", context)

    @app.get("/export/data/download")
    def export_data_download(request: Request) -> Response:
        params = request.query_params
        try:
            tables, scope, output_format = data_request(params, params.getlist("table"))
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        with database() as conn:
            data = dashboard_data.build(conn, tables, date.today(), scope)
        content, media_type, filename = dashboard_render.render(data, output_format)
        if media_type != "application/zip":
            media_type += "; charset=utf-8"
        return Response(
            content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
