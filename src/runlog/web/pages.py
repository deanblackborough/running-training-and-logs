"""The pages. Each one reads the database through the modules in runlog/, and fills a template."""

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from runlog import enrichment, profile, runs
from runlog.config import Settings
from runlog.db import connect, read_status
from runlog.formatting import (
    format_date,
    format_duration,
    format_km,
    format_number,
    format_pace,
    format_type,
)

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


NEEDS_UPDATE = "The database needs updating after an upgrade. Run: runlog init-db"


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

    def activity_or_404(conn: sqlite3.Connection, activity_id: int) -> sqlite3.Row:
        activity = runs.get_activity(conn, activity_id)
        if activity is None:
            raise HTTPException(status_code=404, detail="No such activity")
        return activity

    # ------------------------------------------------------------ run list

    @app.get("/", response_class=HTMLResponse)
    def run_list(request: Request, page: int = 1, show: str = "all") -> HTMLResponse:
        status = read_status(settings.db_path)
        if status is None or status["pending_migrations"]:
            return TEMPLATES.TemplateResponse(
                request, "setup.html", {"needs_update": status is not None}
            )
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

    # ------------------------------------------------------------ one run

    def activity_context(
        conn: sqlite3.Connection,
        activity: sqlite3.Row,
        *,
        submission: enrichment.Submission | None = None,
        message: str | None = None,
        oob: bool = False,
    ) -> dict[str, Any]:
        """Everything the run page and its form need, already turned into display text."""
        activity_id = activity["garmin_activity_id"]
        is_run = bool(activity["is_run"])
        start = profile.get_enrichment_start_date(conn)
        title = runs.get_title(conn, activity_id)
        view = {
            "id": activity_id,
            "title": title or activity["garmin_name"] or format_type(activity["type"]),
            "garmin_name": activity["garmin_name"] if title else None,
            "date_label": format_date(activity["local_date"]),
            "type_label": format_type(activity["type"]),
            "is_run": is_run,
            "needs_enrichment": runs.needs_enrichment(
                is_run, activity["local_date"], runs.has_enrichment(conn, activity_id), start
            ),
            "stats": _stats(activity, is_run),
        }
        return {
            "view": view,
            "laps": runs.get_laps(conn, activity_id) if is_run else [],
            "form": enrichment.build_form(conn, activity, submission),
            "has_errors": bool(submission and submission.errors),
            "message": message,
            "oob": oob,
            "next_id": (
                runs.next_needing_enrichment(
                    conn, before_start_time=activity["start_time_utc"], start=start
                )
                if message
                else None
            ),
        }

    def _stats(activity: sqlite3.Row, is_run: bool) -> list[tuple[str, str]]:
        stats = [
            ("Distance", format_km(activity["distance_m"])),
            ("Time", format_duration(activity["duration_s"])),
        ]
        if is_run:
            stats.append(("Pace", format_pace(activity["distance_m"], activity["duration_s"])))
        stats += [
            ("Average heart rate", format_number(activity["avg_hr"])),
            ("Max heart rate", format_number(activity["max_hr"])),
        ]
        if activity["avg_cadence"] is not None:
            stats.append(("Cadence", f"{activity['avg_cadence']:.0f} steps/min"))
        if activity["elev_gain_m"] is not None:
            stats.append(("Elevation gain", f"{activity['elev_gain_m']:.0f} m"))
        if activity["aerobic_training_effect"] is not None:
            stats.append(
                (
                    "Training effect",
                    f"{format_number(activity['aerobic_training_effect'], 1)} aerobic, "
                    f"{format_number(activity['anaerobic_training_effect'], 1)} anaerobic",
                )
            )
        if activity["training_load"] is not None:
            stats.append(("Training load", format_number(activity["training_load"])))
        return stats

    def render_run(request: Request, context: dict[str, Any]) -> HTMLResponse:
        """The whole page, or just the form (and the title it may have changed) for htmx."""
        name = "_enrichment_form.html" if is_htmx(request) else "activity.html"
        return TEMPLATES.TemplateResponse(request, name, context)

    @app.get("/activities/{activity_id}", response_class=HTMLResponse)
    def run_detail(request: Request, activity_id: int) -> HTMLResponse:
        with database() as conn:
            activity = activity_or_404(conn, activity_id)
            return TEMPLATES.TemplateResponse(
                request, "activity.html", activity_context(conn, activity)
            )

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

    def settings_context(conn: sqlite3.Connection, **extra: Any) -> dict[str, Any]:
        start = profile.get_enrichment_start_date(conn)
        return {"start": start.isoformat() if start else "", "error": None, "saved": False, **extra}

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: bool = False) -> HTMLResponse:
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
        return RedirectResponse("/settings?saved=true", status_code=303)
