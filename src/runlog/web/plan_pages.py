"""The plan pages: a week of sessions beside the runs done, a session to add or edit, and a plan to
paste in. The rules are in `plan`, the paste in `plan_import` and the figures in `plan_view`; this
only reads what was asked for, calls them and fills a template.

Every write goes back to a page with a short confirmation (a redirect, so a reload doesn't post
again), and every refusal shows the same page again with what was typed and what is wrong.
"""

import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from runlog import plan, plan_import, plan_view
from runlog.rollups import monday_of
from runlog.web.pages import TEMPLATES, checked_day

# What the address's `done` says, in words. Only these are ever shown: nothing typed is echoed.
MESSAGES = {
    "added": "Session added.",
    "saved": "Session saved.",
    "deleted": "Session deleted. Any runs that were linked to it are kept.",
    "imported": "Plan saved.",
    "label": "Week name saved.",
    "linked": "Run linked.",
    "unlinked": "Run unlinked.",
    "moved": "Session moved.",
    "exchanged": "Session moved, and the rest day took the place it left.",
    "swapped": "The two days are swapped.",
}

Database = Callable[[], AbstractContextManager[sqlite3.Connection]]


def register_plan_pages(app: FastAPI, database: Database) -> None:
    async def form_of(request: Request) -> dict[str, str]:
        return {key: str(value) for key, value in (await request.form()).items()}

    def session_or_404(conn: sqlite3.Connection, session_id: int) -> plan.Session:
        session = plan.get_session(conn, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="No such session")
        return session

    def to_week(day: date, done: str) -> RedirectResponse:
        address = f"{plan_view.week_url(monday_of(day))}&done={done}"
        return RedirectResponse(address, status_code=303)

    # ------------------------------------------------------------ the week

    def week_context(conn: sqlite3.Connection, monday: date, **extra: Any) -> dict[str, Any]:
        today = date.today()
        week = plan_view.week_view(conn, monday, today)
        return {
            "week": week,
            # A new session starts on today when the week in view is this one, else on its Monday.
            "add_date": (today if week.is_this_week else week.monday).isoformat(),
            "message": None,
            "move_error": None,
            **extra,
        }

    @app.get("/plan", response_class=HTMLResponse)
    def plan_page(request: Request, week: str = "", done: str | None = None) -> HTMLResponse:
        """One week of the plan, from its Monday, beside the runs done in it."""
        monday = monday_of(checked_day(week)) if week else monday_of(date.today())
        with database() as conn:
            context = week_context(conn, monday, message=MESSAGES.get(done or ""))
        return TEMPLATES.TemplateResponse(request, "plan.html", context)

    @app.post("/plan/weeks/{week_start}/label", response_class=HTMLResponse)
    async def save_week_label(request: Request, week_start: str) -> Response:
        """Name a week ("test", "step-back"), or take its name away with an empty box."""
        monday = monday_of(checked_day(week_start))
        form = await form_of(request)
        with database() as conn:
            try:
                plan.set_week_label(conn, monday, form.get("label", ""))
            except plan.PlanError as error:
                context = week_context(
                    conn, monday, label_error=str(error), typed_label=form.get("label", "")
                )
                return TEMPLATES.TemplateResponse(request, "plan.html", context)
        return to_week(monday, "label")

    # ------------------------------------------------------------ a session

    def session_context(
        conn: sqlite3.Connection, session: plan.Session | None, **extra: Any
    ) -> dict[str, Any]:
        context: dict[str, Any] = {
            "session": session,
            "types": [(kind, plan.label_of(kind)) for kind in plan.TYPES],
            "typed": None,
            "message": None,
            "error": None,
            "link_error": None,
            "values": plan_view.form_values(session) if session is not None else {},
            **extra,
        }
        if session is not None:
            context["page"] = plan_view.session_page(conn, session)
        return context

    @app.get("/plan/sessions/new", response_class=HTMLResponse)
    def new_session_page(request: Request, day_text: str = Query("", alias="date")) -> HTMLResponse:
        """The empty form. The date is filled in when the address has one that is a real date."""
        try:
            start = plan.clean_date(day_text).isoformat()
        except plan.PlanError:
            start = date.today().isoformat()
        with database() as conn:
            context = session_context(conn, None, values={"date": start, "type": "easy"})
        return TEMPLATES.TemplateResponse(request, "plan_session.html", context)

    @app.post("/plan/sessions", response_class=HTMLResponse)
    async def add_session(request: Request) -> Response:
        form = await form_of(request)
        with database() as conn:
            try:
                plan.create_session(conn, form)
                day = plan.clean_date(form.get("date", ""))
            except plan.PlanError as error:
                context = session_context(conn, None, error=str(error), typed=form)
                return TEMPLATES.TemplateResponse(request, "plan_session.html", context)
        return to_week(day, "added")

    @app.get("/plan/sessions/{session_id}", response_class=HTMLResponse)
    def session_page(request: Request, session_id: int, done: str | None = None) -> HTMLResponse:
        with database() as conn:
            session = session_or_404(conn, session_id)
            context = session_context(conn, session, message=MESSAGES.get(done or ""))
        return TEMPLATES.TemplateResponse(request, "plan_session.html", context)

    @app.post("/plan/sessions/{session_id}", response_class=HTMLResponse)
    async def save_session(request: Request, session_id: int) -> Response:
        form = await form_of(request)
        with database() as conn:
            session = session_or_404(conn, session_id)
            try:
                plan.update_session(conn, session_id, form)
                day = plan.clean_date(form.get("date", ""))
            except plan.PlanError as error:
                context = session_context(conn, session, error=str(error), typed=form)
                return TEMPLATES.TemplateResponse(request, "plan_session.html", context)
        return to_week(day, "saved")

    @app.post("/plan/sessions/{session_id}/move", response_class=HTMLResponse)
    async def move_session(request: Request, session_id: int) -> Response:
        """Move a session to another day, or swap its day with another. Back to the day it went to.

        The day comes from the week's list, or from the date box when that has something in it
        (for another week). Nothing is echoed back but a fixed sentence about what was done.
        """
        form = await form_of(request)
        with database() as conn:
            session = session_or_404(conn, session_id)
            try:
                target = plan.clean_date(form.get("other_date", "").strip() or form.get("day", ""))
                done = plan.move_session(
                    conn, session_id, target, swap=form.get("action") == "swap"
                )
            except plan.PlanError as error:
                context = week_context(conn, monday_of(session.day), move_error=str(error))
                return TEMPLATES.TemplateResponse(request, "plan.html", context)
        return to_week(target, done)

    @app.post("/plan/sessions/{session_id}/delete", response_class=HTMLResponse)
    def delete_session(session_id: int) -> Response:
        with database() as conn:
            session = session_or_404(conn, session_id)
            plan.delete_session(conn, session_id)
        return to_week(session.day, "deleted")

    def activity_id_of(text: str) -> int:
        text = text.strip()
        if not text or not text.isascii() or not text.isdecimal():
            raise plan.PlanError("Choose a run from the list.")
        return int(text)

    @app.post("/plan/sessions/{session_id}/link", response_class=HTMLResponse)
    async def link_run(request: Request, session_id: int) -> Response:
        """Link a run (or a ride, for a bike session) that the person chose to this session."""
        form = await form_of(request)
        with database() as conn:
            session = session_or_404(conn, session_id)
            try:
                plan.link_activity(conn, activity_id_of(form.get("activity_id", "")), session_id)
            except plan.PlanError as error:
                context = session_context(conn, session, link_error=str(error))
                return TEMPLATES.TemplateResponse(request, "plan_session.html", context)
        return RedirectResponse(f"/plan/sessions/{session_id}?done=linked#link", status_code=303)

    @app.post("/plan/sessions/{session_id}/unlink", response_class=HTMLResponse)
    async def unlink_run(request: Request, session_id: int) -> Response:
        """Take a run off this session. The run and what was written about it are kept."""
        form = await form_of(request)
        with database() as conn:
            session_or_404(conn, session_id)
            try:
                activity_id = activity_id_of(form.get("activity_id", ""))
                if plan.session_of(conn, activity_id) == session_id:  # only this session's runs
                    plan.link_activity(conn, activity_id, None)
            except plan.PlanError as error:
                context = session_context(
                    conn, session_or_404(conn, session_id), link_error=str(error)
                )
                return TEMPLATES.TemplateResponse(request, "plan_session.html", context)
        return RedirectResponse(f"/plan/sessions/{session_id}?done=unlinked#link", status_code=303)

    # ------------------------------------------------------------ pasting a plan in

    def import_context(**extra: Any) -> dict[str, Any]:
        return {
            "format_text": plan_import.format_request(),
            "text": "",
            "mode": plan_import.REPLACE,
            "preview": None,
            "error": None,
            "max_chars": plan_import.MAX_CHARS,
            **extra,
        }

    def checked_mode(form: dict[str, str]) -> str:
        mode = form.get("mode", plan_import.REPLACE)
        return mode if mode in plan_import.MODES else plan_import.REPLACE

    @app.get("/plan/import", response_class=HTMLResponse)
    def import_page(request: Request) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request, "plan_import.html", import_context())

    @app.post("/plan/import", response_class=HTMLResponse)
    async def preview_import(request: Request) -> Response:
        """Read the pasted table and show what saving it would do. Nothing is written."""
        form = await form_of(request)
        text, mode = form.get("text", ""), checked_mode(form)
        if not text.strip():
            context = import_context(text=text, mode=mode, error="Paste the plan first.")
            return TEMPLATES.TemplateResponse(request, "plan_import.html", context)
        with database() as conn:
            preview = plan_import.build_preview(conn, text, mode)
        context = import_context(text=text, mode=mode, preview=preview)
        return TEMPLATES.TemplateResponse(request, "plan_import.html", context)

    @app.post("/plan/import/save", response_class=HTMLResponse)
    async def save_import(request: Request) -> Response:
        """Save the pasted plan, all of it. The text is read again, so what is saved is what the
        preview showed even if the database changed in between."""
        form = await form_of(request)
        text, mode = form.get("text", ""), checked_mode(form)
        with database() as conn:
            try:
                saved = plan_import.save(conn, text, mode)
            except plan.PlanError as error:
                preview = plan_import.build_preview(conn, text, mode)
                context = import_context(text=text, mode=mode, preview=preview, error=str(error))
                return TEMPLATES.TemplateResponse(request, "plan_import.html", context)
        return to_week(saved.first_week, "imported")
