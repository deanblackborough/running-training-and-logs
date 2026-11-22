"""The web app: run list, run detail with its notes form, manage types, and settings."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from runlog.config import Settings, load_settings
from runlog.web.pages import TEMPLATES, register_pages
from runlog.web.security import add_security

STATIC_DIR = Path(__file__).parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    # No interactive API docs: this is a private local app, not a public API.
    app = FastAPI(title="runlog", docs_url=None, redoc_url=None, openapi_url=None)

    # Only answer requests addressed to localhost. This stops a web page open in another browser
    # tab from reaching the app through a look-alike hostname (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    # And refuse changes that a page on another origin sent, and add the security headers.
    add_security(app)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    register_pages(app, settings)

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
