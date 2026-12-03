"""The login gate: every request needs a signed cookie, except the few that cannot.

The order of a request is: the Host check, the origin check (both in app.py and security.py), and
then this gate. So a look-alike hostname or a cross-site POST is refused before it can even reach
the login form, and the login form itself is protected from cross-site posts.

What it does, by what the database says (read afresh on every request, so `runlog set-password`
takes effect at once and a new password ends every login):
  * no database, or one that has not been updated to have the `auth` table: the home page still
    shows its "run init-db" page, and everything else says the same, so an upgrade explains itself;
  * no password set yet: one page that says how to set it, and nothing else is served;
  * a password set: a valid cookie goes through, anything else is sent to the login form.

Nothing in settings or the environment turns the login off, on purpose. `ENFORCED` below is the one
switch, and only the test suite's fixture flips it.
"""

import logging
import math
import sqlite3
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from runlog import auth_store
from runlog.config import Settings
from runlog.db import read_status
from runlog.web import auth
from runlog.web.pages import NEEDS_UPDATE, TEMPLATES, checked_next, return_address
from runlog.web.security import is_https

log = logging.getLogger(__name__)

# True means the gate is on. Tests that are not about the login turn it off (see conftest.py); the
# login's own tests turn it back on. Nothing else may touch it.
ENFORCED = True

NOT_SET_UP = "The database isn't set up yet. Run: runlog init-db"

# The only paths that need no login: the login form itself, the health check Docker asks, and the
# stylesheet and scripts (none of which holds anything of the owner's).
LOGIN_PATH = "/login"
OPEN_PATHS = (LOGIN_PATH, "/healthz")
OPEN_PREFIX = "/static/"


def needs_login(path: str) -> bool:
    return path not in OPEN_PATHS and not path.startswith(OPEN_PREFIX)


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def login_address(request: Request) -> str:
    """The login form's address, remembering the page to come back to (a page, not a POST)."""
    if is_htmx(request):
        # A background request (the Sync now box asking how it is going) is a piece of a page, not
        # somewhere to come back to: the page that made it is.
        shown = urlsplit(request.headers.get("hx-current-url", ""))
        if shown.path:
            back = checked_next(shown.path + (f"?{shown.query}" if shown.query else ""))
            return f"{LOGIN_PATH}?next={quote(back, safe='')}"
        return LOGIN_PATH
    if request.method in ("GET", "HEAD"):
        return f"{LOGIN_PATH}?next={quote(return_address(request), safe='')}"
    return LOGIN_PATH


def send_to_login(request: Request) -> Response:
    """Where a request without a valid cookie goes."""
    address = login_address(request)
    if is_htmx(request):
        # htmx doesn't follow a redirect into a page it would swap into a corner of this one. It
        # does obey this header, even on an error status, and moves the whole window.
        return Response(status_code=401, headers={"HX-Redirect": address})
    return RedirectResponse(address, status_code=303)


def set_up_page(request: Request) -> Response:
    """No password has been set: say how, and serve nothing else."""
    return TEMPLATES.TemplateResponse(request, "login_setup.html", {}, status_code=503)


def database_message(settings: Settings) -> str:
    return NEEDS_UPDATE if read_status(settings.db_path) is not None else NOT_SET_UP


def database_not_ready(request: Request, settings: Settings) -> Response:
    """The same page every route gives when the database isn't ready (see `database()` in pages)."""
    return TEMPLATES.TemplateResponse(
        request,
        "error.html",
        {"status": 503, "message": database_message(settings)},
        status_code=503,
    )


def add_gate(app: FastAPI, settings: Settings) -> None:
    """Guard every route, and add /login and /logout. Call before the Host and origin checks are
    added, so that the gate sits inside them."""
    app.state.throttle = auth.Throttle()

    @app.middleware("http")
    async def gate(request: Request, call_next) -> Response:
        if not ENFORCED or not needs_login(request.url.path):
            return await call_next(request)
        try:
            credentials = await run_in_threadpool(auth_store.read_credentials, settings.db_path)
        except auth_store.NotReady:
            if request.method in ("GET", "HEAD") and request.url.path == "/":
                return await call_next(request)  # shows its own "run init-db" page
            return database_not_ready(request, settings)
        except sqlite3.Error:
            # Can't tell whether there is a password (the file is locked, or damaged): the answer
            # is "not now", never "come in".
            log.exception("The login gate could not read the database")
            return Response("Try again in a moment.", status_code=503, media_type="text/plain")
        if credentials is None:
            return set_up_page(request)
        if auth.session_is_valid(credentials.signing_key, request.cookies.get(auth.SESSION_COOKIE)):
            request.state.logged_in = True  # the menu shows Log out
            return await call_next(request)
        return send_to_login(request)

    def form(request: Request, *, next_to: str, message: str | None = None, status: int = 200):
        return TEMPLATES.TemplateResponse(
            request, "login.html", {"next": next_to, "message": message}, status_code=status
        )

    async def credentials_or_page(request: Request) -> auth_store.Credentials | Response:
        """The stored password, or the page to show instead when there is none to check against."""
        try:
            found = await run_in_threadpool(auth_store.read_credentials, settings.db_path)
        except auth_store.NotReady:
            return RedirectResponse("/", status_code=303)  # home says what is missing
        except sqlite3.Error:
            log.exception("The login could not read the database")
            return Response("Try again in a moment.", status_code=503, media_type="text/plain")
        return found if found is not None else set_up_page(request)

    @app.get(LOGIN_PATH, response_class=HTMLResponse)
    async def login_form(request: Request, next: str = "/") -> Response:
        found = await credentials_or_page(request)
        if isinstance(found, Response):
            return found
        back = checked_next(next)
        if auth.session_is_valid(found.signing_key, request.cookies.get(auth.SESSION_COOKIE)):
            return RedirectResponse(back, status_code=303)  # already logged in
        return form(request, next_to=back)

    @app.post(LOGIN_PATH, response_class=HTMLResponse)
    async def log_in(request: Request) -> Response:
        found = await credentials_or_page(request)
        if isinstance(found, Response):
            return found
        fields = await request.form()
        back = checked_next(str(fields.get("next", "/")))
        wait = app.state.throttle.start_try()
        if wait:
            log.warning("Login refused: too many wrong passwords just now")
            seconds = math.ceil(wait)
            response = form(
                request,
                next_to=back,
                message=f"Too many wrong passwords. Try again in {seconds} seconds.",
                status=429,
            )
            response.headers["Retry-After"] = str(seconds)
            return response
        # scrypt takes tens of milliseconds and a lot of memory: not on the event loop.
        right = await run_in_threadpool(
            auth.check_password, str(fields.get("password", "")), found.password_hash
        )
        if not right:
            log.warning("Login failed: wrong password")
            return form(request, next_to=back, message="That password is not right.", status=401)
        app.state.throttle.clear()
        log.info("Logged in")
        response = RedirectResponse(back, status_code=303)
        response.set_cookie(
            auth.SESSION_COOKIE,
            auth.sign_session(found.signing_key),
            max_age=auth.SESSION_SECONDS,
            path="/",
            samesite="lax",
            httponly=True,
            secure=is_https(request),
        )
        return response

    @app.post("/logout")
    async def log_out(request: Request) -> Response:
        """Forget the cookie in this browser. A cookie someone copied stays good until it runs out
        or the password is changed: there is no list of logins on the server to cross it off."""
        response = RedirectResponse(LOGIN_PATH, status_code=303)
        response.delete_cookie(
            auth.SESSION_COOKIE,
            path="/",
            samesite="lax",
            httponly=True,
            secure=is_https(request),
        )
        return response
