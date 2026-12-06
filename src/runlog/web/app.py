"""The web app: run list, run detail with its notes form, manage types, and settings."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from runlog.config import Settings, load_settings
from runlog.sync.schedule import Scheduler
from runlog.web.gate import add_gate
from runlog.web.pages import TEMPLATES, register_pages
from runlog.web.plan_pages import register_plan_pages
from runlog.web.security import add_security

STATIC_DIR = Path(__file__).parent / "static"


def create_app(settings: Settings | None = None, *, schedule: bool = False) -> FastAPI:
    """The app. With `schedule=True` (what `runlog serve` does) it also syncs by itself, when it
    starts and every day at RUNLOG_SYNC_TIME, and backs up every day at RUNLOG_BACKUP_TIME. Tests
    leave it off, so no thread runs behind them."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        scheduler = None
        syncs = bool(settings.garmin_api_key) and settings.sync_time is not None
        if schedule and (syncs or settings.backup_time is not None):
            scheduler = Scheduler(settings)
            scheduler.start()
            app.state.scheduler = scheduler
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.stop()

    # No interactive API docs: this is a private local app, not a public API.
    app = FastAPI(
        title="runlog", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings  # the notices at the top of every page read it

    # The three layers below wrap one another, and the one added last is the outermost, so a request
    # meets them in this order: the origin check, the Host check, then the login gate.
    #
    # The login gate: every page needs the signed cookie that /login hands out. It is added first
    # so that it sits inside the two checks: a cross-site POST or a look-alike hostname never
    # reaches even the login form.
    add_gate(app, settings)
    # Only answer requests addressed to localhost. This stops a web page open in another browser
    # tab from reaching the app through a look-alike hostname (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    # And refuse changes that a page on another origin sent, and add the security headers.
    add_security(app, settings.trusted_origins)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    register_pages(app, settings)
    register_plan_pages(app, app.state.database)

    @app.exception_handler(StarletteHTTPException)
    async def error_page(request: Request, error: StarletteHTTPException) -> HTMLResponse:
        """A readable page instead of raw JSON when something is missing or not ready."""
        return TEMPLATES.TemplateResponse(
            request,
            "error.html",
            {"status": error.status_code, "message": error.detail},
            status_code=error.status_code,
        )

    return app
