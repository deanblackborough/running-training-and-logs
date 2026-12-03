"""Protecting a private local web app that has no login.

Anything on this computer can reach http://localhost:8000, including a web page open in another
browser tab. Two checks stop such a page from using the app:
  * the Host check (in app.py) refuses look-alike hostnames (DNS rebinding);
  * the origin check here refuses a POST that a page on another origin sent to us (CSRF).
Browsers always say where a POST came from, in the Origin header.

Behind a proxy that adds https (such as `tailscale serve`), the browser's Origin is
https://the-public-name while the app itself sees plain http and maybe another Host. The owner
lists such addresses in RUNLOG_TRUSTED_ORIGINS, and only those exact addresses are let through.
"""

from collections.abc import Collection, Mapping
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

# Everything comes from this app itself: no CDNs, no inline scripts or styles, no framing.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    # Not "no-referrer": with that, browsers send "Origin: null" on ordinary same-site form posts,
    # which the origin check below (rightly) refuses. "same-origin" sends nothing to other sites.
    "Referrer-Policy": "same-origin",
    # Nothing here uses the camera, the microphone, the location or payments, so no page may ask.
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    # No other site may keep a handle on a window of this app, or embed one of its pictures.
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def is_same_origin(
    headers: Mapping[str, str], scheme: str = "http", trusted_origins: Collection[str] = ()
) -> bool:
    """Did this request come from a page this app served?

    With an Origin header (every browser sends one on a POST), it must be exactly this app's own
    address, port included, so a page on another local port is refused too, or one of the
    `trusted_origins` the owner listed (compared whole: scheme, host and port). Without an Origin,
    the request must not be marked cross-site by the browser. Tools such as curl send neither.
    """
    origin = headers.get("origin")
    if origin is None:
        return headers.get("sec-fetch-site") in (None, "same-origin", "none")
    if origin.lower() in trusted_origins:
        return True
    parts = urlsplit(origin)
    return parts.scheme == scheme and parts.netloc.lower() == headers.get("host", "").lower()


def is_https(request: Request) -> bool:
    """Is the browser talking to this app over https? For the `Secure` flag on a cookie.

    Behind a proxy that adds https (`tailscale serve`) the app itself sees plain http, but the
    browser's Origin header, which the origin check has already vetted, says https. A browser
    sends Origin on every POST, and cookies are only ever set in answer to one.
    """
    return request.url.scheme == "https" or request.headers.get("origin", "").lower().startswith(
        "https://"
    )


def add_security(app: FastAPI, trusted_origins: Collection[str] = ()) -> None:
    """Refuse cross-origin changes, and add the security headers to every response."""

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.method not in SAFE_METHODS and not is_same_origin(
            request.headers, request.url.scheme, trusted_origins
        ):
            response = PlainTextResponse(
                "Refused: this request did not come from this app.", status_code=403
            )
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if request.url.path.startswith("/static/"):
            # Always check with the server (a cheap 304 if nothing changed), so that after an
            # upgrade the browser picks up the new stylesheet and scripts straight away.
            response.headers["Cache-Control"] = "no-cache"
        else:
            # Everything else is the owner's health data: a page, a chart, an export. Neither the
            # browser nor a proxy on the way may keep a copy.
            response.headers["Cache-Control"] = "no-store"
        return response
