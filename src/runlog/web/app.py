"""The web app. For now it is a placeholder page plus a health check (milestone M1)."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from runlog.config import Settings, load_settings
from runlog.db import read_status

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    # No interactive API docs: this is a private local app, not a public API.
    app = FastAPI(title="runlog", docs_url=None, redoc_url=None, openapi_url=None)

    # Only answer requests addressed to localhost. This stops a web page open in another browser
    # tab from reaching the app through a look-alike hostname (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        status = read_status(settings.db_path)
        return TEMPLATES.TemplateResponse(request, "index.html", {"status": status})

    return app
