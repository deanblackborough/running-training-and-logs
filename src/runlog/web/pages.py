"""The pages. Each one reads the database through the modules in runlog/, and fills a template."""

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from runlog import dashboard, enrichment, profile, runs
from runlog.config import Settings
from runlog.db import connect, read_status
from runlog.export import (
    MAX_RUNS,
    MAX_WEEKS,
    available_prompts,
    build_pack,
    check_choice,
    load_prompt,
    render_json,
    render_markdown,
)
from runlog.formatting import (
    format_date,
    format_duration,
    format_km,
    format_number,
    format_pace,
    format_type,
    format_when,
)
from runlog.raw_store import RawStore
from runlog.sync import background, runner
from runlog.sync.parse import apply_heart_rate_zones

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

    # ------------------------------------------------------------ run list

    @app.get("/", response_class=HTMLResponse)
    def run_list(request: Request, page: int = 1, show: str = "runs") -> HTMLResponse:
        show = "all" if show == "all" else "runs"  # runs unless all activities were asked for
        status = read_status(settings.db_path)
        if status is None or status["pending_migrations"]:
            return TEMPLATES.TemplateResponse(
                request, "setup.html", {"needs_update": status is not None}
            )
        with database() as conn:
            start = profile.get_enrichment_start_date(conn)
            result = runs.list_page(conn, page=page, runs_only=show == "runs", start=start)
            # The totals go above the first page only, not above every page of older runs.
            totals = dashboard.build(conn, date.today()) if result.page == 1 else None
            sync = sync_view(conn)
        return TEMPLATES.TemplateResponse(
            request,
            "runs.html",
            {
                "rows": result.rows,
                "page": result.page,
                "result": result,
                "show": show,
                "start": start,
                "dashboard": totals if totals and totals.has_runs else None,
                "sync": sync,
            },
        )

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
            "needs_notes": runs.needs_notes(
                is_run, activity["local_date"], runs.has_notes(conn, activity_id), start
            ),
            "stats": _stats(activity, is_run),
        }
        zone_rows = runs.zone_rows(activity) if is_run else []
        return {
            "view": view,
            "laps": runs.get_laps(conn, activity_id) if is_run else [],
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

    def _stats(activity: sqlite3.Row, is_run: bool) -> list[tuple[str, str]]:
        stats = [
            ("Distance", format_km(activity["distance_m"])),
            ("Time", format_duration(activity["duration_s"])),
        ]
        if is_run:
            stats.append(("Pace", format_pace(activity["distance_m"], activity["duration_s"])))
            stats += runs.run_walk_stats(activity)
            stats += runs.zone2_stat(activity)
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
        return {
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

    @app.post("/settings/profile/reset", response_class=HTMLResponse)
    def reset_profile() -> Response:
        """Forget the heart rate numbers you typed, and take Garmin's again."""
        with database() as conn:
            with conn:
                profile.delete_user_values(conn, [key for key, _ in profile.HEART_RATE_FIELDS])
            apply_heart_rate_zones(conn, RawStore(settings.raw_dir))
        return RedirectResponse("/settings?saved=reset", status_code=303)

    # ------------------------------------------------------------ export

    def export_text(
        conn: sqlite3.Connection, choice: dict[str, Any], prompt: str, output_format: str
    ) -> str:
        pack = build_pack(conn, today=date.today(), **choice)
        if output_format == "json":
            return render_json(pack)
        return render_markdown(pack, load_prompt(prompt) if prompt != "none" else None)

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
        prompt: str = "analysis",
        format: str = "md",
    ) -> HTMLResponse:
        by = export_by(request.query_params)
        context: dict[str, Any] = {
            "by": by,
            "last": last,
            "weeks": weeks,
            "since": since,
            "prompt": prompt,
            "format": format,
            "prompts": available_prompts(),
            "text": None,
            "error": None,
            "download": None,
        }
        with database() as conn:
            try:
                choice = export_choice(by, last, weeks, since)
                chosen_prompt, chosen_format = export_options(prompt, format)
                context["text"] = export_text(conn, choice, chosen_prompt, chosen_format)
                # Only the choice made goes in the link, so it stays short.
                context["download"] = urlencode(
                    {
                        "by": by,
                        by: {"last": last, "weeks": weeks, "since": since}[by],
                        "prompt": prompt,
                        "format": format,
                    }
                )
            except ValueError as error:
                context["error"] = str(error)
        return TEMPLATES.TemplateResponse(request, "export.html", context)

    @app.get("/export/download")
    def export_download(
        request: Request,
        last: str = "2",
        weeks: str = "8",
        since: str = "",
        prompt: str = "analysis",
        format: str = "md",
    ) -> Response:
        try:
            choice = export_choice(export_by(request.query_params), last, weeks, since)
            chosen_prompt, chosen_format = export_options(prompt, format)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        with database() as conn:
            text = export_text(conn, choice, chosen_prompt, chosen_format)
        extension, media_type = (
            ("json", "application/json") if chosen_format == "json" else ("md", "text/markdown")
        )
        filename = f"training-pack-{date.today()}.{extension}"
        return Response(
            text,
            media_type=f"{media_type}; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
