"""The login: one shared password guards every page.

The rest of the suite runs with the gate switched off (see conftest.py). Everything here turns it
on, and starts from a request with no cookie.
"""

import io
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from conftest import add_activity
from go_program import back_up, needs_program, restore
from runlog import auth_store
from runlog.cli import main
from runlog.config import load_settings
from runlog.db import connect, migrate
from runlog.db.migrate import load_migrations
from runlog.web import auth
from runlog.web.app import create_app

PASSWORD = "correct horse battery staple"
OTHER = "a completely different passphrase"
PROXY_ORIGIN = "https://nas.example.ts.net"

# The only requests that may be answered without a login.
OPEN = {("GET", "/login"), ("POST", "/login"), ("GET", "/healthz")}


@pytest.fixture(autouse=True)
def gate_on(monkeypatch):
    monkeypatch.setattr("runlog.web.gate.ENFORCED", True)


@pytest.fixture
def app(settings, conn):
    """The app over a database that is fully set up, and has no password yet."""
    return create_app(settings)


@pytest.fixture
def client(app):
    return TestClient(app, base_url="http://localhost", follow_redirects=False)


@pytest.fixture
def password_set(conn):
    auth_store.set_password(conn, PASSWORD)


@pytest.fixture
def ready(client, password_set):
    """A client with a password set, who has not logged in."""
    return client


@pytest.fixture
def logged_in(ready):
    assert log_in(ready).status_code == 303
    return ready


def log_in(client, password=PASSWORD, next="/", headers=None):
    return client.post("/login", data={"password": password, "next": next}, headers=headers or {})


def attributes(reply) -> list[str]:
    """The parts of the Set-Cookie header after the name and value, in lower case."""
    return [part.strip().lower() for part in reply.headers["set-cookie"].split(";")[1:]]


def cookie_value(reply) -> str:
    return reply.headers["set-cookie"].split(";")[0].split("=", 1)[1]


def all_routes(app) -> list[tuple[str, str]]:
    """Every (method, path) the app answers, with each {parameter} filled in."""
    found = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                found.append((method, re.sub(r"\{[^}]+\}", "1", route.path)))
    return found


def sends_to_login(reply) -> bool:
    return (
        reply.status_code == 303
        and urlsplit(reply.headers["location"]).path == "/login"
        and reply.text == ""
    )


# ---------------------------------------------------------------- the walk: nothing is left open


def test_the_walk_finds_the_routes_it_should(app):
    routes = all_routes(app)
    assert len(routes) >= 29  # a new route is fine; fewer means the walk lost some
    assert OPEN <= set(routes)
    for known in [
        ("GET", "/"),
        ("POST", "/sync"),
        ("GET", "/export/download"),
        ("POST", "/logout"),
    ]:
        assert known in routes


def test_with_a_password_set_every_route_but_the_open_ones_sends_you_to_the_login(app, ready):
    guarded = [route for route in all_routes(app) if route not in OPEN]
    assert guarded
    for method, path in guarded:
        reply = ready.request(method, path)
        assert sends_to_login(reply), (method, path, reply.status_code)


def test_the_open_routes_are_exactly_the_login_the_health_check_and_the_static_files(app, ready):
    assert ready.get("/healthz").status_code == 200
    assert ready.get("/login").status_code == 200
    assert ready.get("/static/app.css").status_code == 200
    assert ready.get("/static/htmx.min.js").status_code == 200


@pytest.mark.parametrize("path", ["/no-such-page", "/login/", "/static", "/Login", "/healthz/"])
def test_other_addresses_do_not_get_in_by_looking_like_an_open_one(ready, path):
    reply = ready.get(path)
    assert sends_to_login(reply), path


def test_every_kind_of_request_is_guarded_not_just_get(ready):
    for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        assert sends_to_login(ready.request(method, "/settings")), method


def test_a_guarded_page_gives_away_nothing_of_the_data(conn, ready):
    add_activity(conn, 7)
    conn.execute(
        "UPDATE activities SET garmin_name = 'Secret Hill Reps' WHERE garmin_activity_id = 7"
    )
    conn.commit()
    for path in ("/", "/runs", "/activities/7", "/totals", "/export", "/settings", "/types"):
        reply = ready.get(path)
        assert sends_to_login(reply), path
        assert "Secret Hill Reps" not in reply.text and "Secret Hill Reps" not in str(reply.headers)


def test_before_a_password_is_set_every_route_but_the_open_ones_says_how_and_serves_nothing(
    app, client
):
    for method, path in [route for route in all_routes(app) if route not in OPEN]:
        reply = client.request(method, path)
        assert reply.status_code == 503, (method, path)
        assert "runlog set-password" in reply.text, (method, path)
    # the login itself too: no form that could be filled in before there is a password
    for reply in (client.get("/login"), client.post("/login", data={"password": PASSWORD})):
        assert reply.status_code == 503 and "runlog set-password" in reply.text
        assert 'type="password"' not in reply.text and "set-cookie" not in reply.headers


def test_before_a_password_is_set_the_health_check_and_static_files_still_answer(client):
    """Or Docker would see an unhealthy app and restart it again and again."""
    assert client.get("/healthz").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_nobody_can_claim_the_app_by_posting_a_password_before_there_is_one(conn, client):
    client.post("/login", data={"password": PASSWORD, "next": "/"})
    client.post("/login", data={"password": PASSWORD, "new_password": PASSWORD})
    assert conn.execute("SELECT COUNT(*) FROM auth").fetchone()[0] == 0
    assert client.get("/").status_code == 503


# ---------------------------------------------------------------- a database that is not ready


def test_with_no_database_the_home_page_still_says_to_run_init_db_and_nothing_else_is_served(
    settings,
):
    client = TestClient(create_app(settings), base_url="http://localhost", follow_redirects=False)
    home = client.get("/")
    assert home.status_code == 200 and "Database not set up yet" in home.text
    for path in ("/types", "/settings", "/runs", "/activities/1", "/export/download"):
        reply = client.get(path)
        assert reply.status_code == 503 and "runlog init-db" in reply.text, path
    assert client.post("/sync").status_code == 503
    assert client.get("/login").headers["location"] == "/"  # home says what is missing
    assert client.post("/login", data={"password": PASSWORD}).headers["location"] == "/"


@pytest.fixture
def before_login_existed(settings, tmp_path):
    """A database as the last version left it: set up, with runs, and no auth table."""
    old = tmp_path / "old-migrations"
    old.mkdir()
    for version, sql in load_migrations():
        if version != "0011_auth":
            (old / f"{version}.sql").write_text(sql)
    with closing(connect(settings.db_path)) as conn:
        migrate(conn, old)
        add_activity(conn, 7)
    return TestClient(create_app(settings), base_url="http://localhost", follow_redirects=False)


def test_after_an_upgrade_the_page_that_says_to_run_init_db_shows_first(before_login_existed):
    home = before_login_existed.get("/")
    assert home.status_code == 200 and "The database needs updating" in home.text
    assert "runlog init-db" in home.text


def test_after_an_upgrade_but_before_init_db_no_data_is_served(before_login_existed):
    for path in ("/runs", "/activities/7", "/activities/7/charts/pace.svg", "/export/download"):
        reply = before_login_existed.get(path)
        assert reply.status_code == 503 and "runlog init-db" in reply.text, path


def test_after_init_db_the_app_asks_for_a_password_to_be_set(before_login_existed, settings):
    assert main(["init-db"]) == 0
    reply = before_login_existed.get("/")
    assert reply.status_code == 503 and "runlog set-password" in reply.text


def test_a_database_that_cannot_be_read_is_never_the_same_as_no_password(ready, monkeypatch):
    def locked(path):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("runlog.auth_store.read_credentials", locked)
    for path in ("/", "/settings", "/login"):
        reply = ready.get(path)
        assert reply.status_code == 503 and "Try again" in reply.text, path
    reply = log_in(ready)
    assert reply.status_code == 503 and "set-cookie" not in reply.headers


# ---------------------------------------------------------------- the login form


def test_the_login_form_asks_for_a_password_and_nothing_else(ready):
    reply = ready.get("/login")
    assert reply.status_code == 200
    assert len(re.findall(r'<input type="password"[^>]*name="password"', reply.text)) == 1
    assert 'autocomplete="current-password"' in reply.text
    assert 'method="post" action="/login"' in reply.text
    assert not re.search(r'name="(username|email|user)"', reply.text)


def test_the_login_page_has_no_menu_notices_or_log_out_button(settings, conn, password_set):
    expiring = load_settings(
        {
            "RUNLOG_DATA_DIR": str(settings.data_dir),
            "GARMIN_PERSONAL_API_KEY": "made-up-key",
            "GARMIN_KEY_EXPIRES": (date.today() + timedelta(days=3)).isoformat(),
        }
    )
    client = TestClient(create_app(expiring), base_url="http://localhost", follow_redirects=False)
    page = client.get("/login").text
    for leak in ('href="/runs"', 'href="/settings"', "Garmin key", 'class="notices"', "Log out"):
        assert leak not in page, leak
    assert "runlog" in page  # the name is still there

    log_in(client)
    home = client.get("/")
    assert "Your Garmin key expires" in home.text  # the notice does show once you are in
    assert 'href="/settings"' in home.text


def test_the_set_a_password_page_has_no_menu_or_notices_either(client):
    page = client.get("/").text
    assert "runlog set-password" in page
    assert 'href="/runs"' not in page and 'class="notices"' not in page


def test_login_pages_may_not_be_kept_by_the_browser_or_a_proxy_and_carry_the_security_headers(
    ready,
):
    for reply in (ready.get("/login"), log_in(ready, "wrong password here"), ready.get("/")):
        assert reply.headers["cache-control"] == "no-store"
        assert "default-src 'self'" in reply.headers["content-security-policy"]
        assert reply.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------- logging in


def test_a_wrong_password_is_refused_in_words_and_sets_no_cookie(ready):
    for wrong in (OTHER, "", PASSWORD.upper(), PASSWORD + " ", "x" * 5000):
        reply = log_in(ready, wrong)
        assert reply.status_code == 401, wrong[:20]
        assert "That password is not right." in reply.text
        assert "set-cookie" not in reply.headers
    assert sends_to_login(ready.get("/"))


def test_a_missing_password_field_is_just_a_wrong_password(ready):
    reply = ready.post("/login", data={})
    assert reply.status_code == 401 and "set-cookie" not in reply.headers


def test_the_right_password_logs_you_in_and_the_cookie_is_signed_and_lasts_thirty_days(
    ready, settings
):
    reply = log_in(ready)
    assert reply.status_code == 303 and reply.headers["location"] == "/"
    assert reply.headers["set-cookie"].startswith(f"{auth.SESSION_COOKIE}=")
    flags = attributes(reply)
    assert "httponly" in flags and "samesite=lax" in flags and "path=/" in flags
    assert f"max-age={30 * 24 * 3600}" in flags
    assert "secure" not in flags  # this is plain http
    key = auth_store.read_credentials(settings.db_path).signing_key
    assert auth.session_is_valid(key, cookie_value(reply))
    assert ready.get("/").status_code == 200


def test_the_cookie_does_not_contain_the_password_or_its_hash(ready, conn):
    value = cookie_value(log_in(ready))
    stored = conn.execute("SELECT password_hash FROM auth").fetchone()[0]
    assert PASSWORD not in value and stored not in value


def test_a_password_with_spaces_and_accents_works_as_typed(conn, ready):
    unusual = "  Ünïcode pass phrase  ✓  "
    auth_store.set_password(conn, unusual)
    assert log_in(ready, unusual).status_code == 303


def test_the_login_goes_back_to_the_page_you_were_on(ready):
    reply = ready.get("/runs?from=2026-10-01&to=2026-10-31")
    assert reply.status_code == 303
    target = urlsplit(reply.headers["location"])
    assert target.path == "/login"
    assert parse_qs(target.query)["next"] == ["/runs?from=2026-10-01&to=2026-10-31"]

    form = ready.get(reply.headers["location"]).text
    assert 'name="next" value="/runs?from=2026-10-01&amp;to=2026-10-31"' in form
    back = log_in(ready, next="/runs?from=2026-10-01&to=2026-10-31")
    assert back.headers["location"] == "/runs?from=2026-10-01&to=2026-10-31"


def test_a_page_with_odd_characters_in_its_address_is_not_copied_into_the_login(ready):
    reply = ready.get('/runs?from="><script>alert(1)</script>')
    assert reply.headers["location"] == "/login?next=%2Fruns"  # the odd part is left out
    assert "script" not in reply.headers["location"]


@pytest.mark.parametrize(
    "wanted",
    [
        "//evil.example",
        "https://evil.example/",
        "http://localhost.evil.example/",
        "/\\evil.example",
        "javascript:alert(1)",
        "evil.example",
        "",
        "/\nevil",
    ],
)
def test_the_login_never_sends_you_to_another_site(ready, wanted):
    assert log_in(ready, next=wanted).headers["location"] == "/"


def test_a_form_that_is_posted_with_a_bad_next_still_logs_in_and_goes_home(ready):
    assert log_in(ready, next="https://evil.example/").headers["location"] == "/"
    assert ready.get("/").status_code == 200


def test_visiting_the_login_when_already_logged_in_goes_on_to_the_app(logged_in):
    reply = logged_in.get("/login?next=/totals")
    assert reply.status_code == 303 and reply.headers["location"] == "/totals"


# ---------------------------------------------------------------- the cookie is checked every time


def with_cookie(client, value):
    client.cookies.clear()
    client.cookies.set(auth.SESSION_COOKIE, value)
    return client


def signing_key(conn) -> bytes:
    return bytes(conn.execute("SELECT signing_key FROM auth").fetchone()[0])


def test_a_cookie_signed_with_the_real_key_is_accepted(ready, conn):
    assert with_cookie(ready, auth.sign_session(signing_key(conn))).get("/").status_code == 200


@pytest.mark.parametrize("make", ["tampered", "expired", "wrong key", "junk", "empty", "no dot"])
def test_a_cookie_that_is_not_right_is_not_accepted(ready, conn, make):
    key = signing_key(conn)
    good = auth.sign_session(key)
    value = {
        "tampered": good[:-1] + ("0" if good[-1] != "0" else "1"),
        "expired": auth.sign_session(key, now=1_000_000),
        "wrong key": auth.sign_session(b"x" * 32),
        "junk": "a" * 60,
        "empty": "",
        "no dot": good.replace(".", ""),
    }[make]
    assert sends_to_login(with_cookie(ready, value).get("/"))


def test_setting_a_new_password_logs_every_browser_out_at_once(conn, logged_in):
    assert logged_in.get("/").status_code == 200
    auth_store.set_password(conn, OTHER)  # what `runlog set-password` does; no restart
    assert sends_to_login(logged_in.get("/"))
    assert log_in(logged_in, PASSWORD).status_code == 401  # the old password is gone
    assert log_in(logged_in, OTHER).status_code == 303
    assert logged_in.get("/").status_code == 200


def test_the_same_password_set_again_still_logs_everyone_out(conn, logged_in):
    auth_store.set_password(conn, PASSWORD)
    assert sends_to_login(logged_in.get("/"))


def test_logging_in_twice_gives_two_working_cookies(app, password_set):
    one = TestClient(app, base_url="http://localhost", follow_redirects=False)
    two = TestClient(app, base_url="http://localhost", follow_redirects=False)
    log_in(one)
    log_in(two)
    assert one.get("/").status_code == 200 and two.get("/").status_code == 200


# ---------------------------------------------------------------- logging out


def test_log_out_shows_in_the_menu_only_when_logged_in(ready):
    assert "Log out" not in ready.get("/login").text
    log_in(ready)
    page = ready.get("/").text
    assert re.search(r'<form class="logout" method="post" action="/logout">', page)


def test_logging_out_forgets_the_cookie_and_the_next_page_asks_for_the_password(logged_in):
    reply = logged_in.post("/logout")
    assert reply.status_code == 303 and reply.headers["location"] == "/login"
    assert "max-age=0" in attributes(reply)
    assert sends_to_login(logged_in.get("/"))


def test_logging_out_when_not_logged_in_just_goes_to_the_login(ready):
    assert sends_to_login(ready.post("/logout"))


def test_log_out_is_a_post_so_a_link_or_an_image_on_another_page_cannot_do_it(logged_in):
    assert logged_in.get("/logout").status_code == 405
    assert logged_in.get("/").status_code == 200  # a GET did nothing


# ---------------------------------------------------------------- behind an https proxy


@pytest.fixture
def behind_tailscale(settings, conn, password_set):
    """The app as `tailscale serve` shows it: https outside, plain http and a loopback Host inside."""
    behind = load_settings(
        {"RUNLOG_DATA_DIR": str(settings.data_dir), "RUNLOG_TRUSTED_ORIGINS": PROXY_ORIGIN}
    )
    return TestClient(create_app(behind), base_url="http://127.0.0.1:8000", follow_redirects=False)


def test_the_cookie_is_secure_when_the_browser_came_over_https_through_a_proxy(
    behind_tailscale, conn
):
    reply = log_in(behind_tailscale, headers={"Origin": PROXY_ORIGIN})
    assert reply.status_code == 303
    assert "secure" in attributes(reply)
    # (the test client won't send a Secure cookie over plain http, so put a good one back by hand)
    with_cookie(behind_tailscale, auth.sign_session(signing_key(conn)))
    out = behind_tailscale.post("/logout", headers={"Origin": PROXY_ORIGIN})
    assert "secure" in attributes(out)  # removing it is done the same way


def test_the_cookie_is_not_secure_on_plain_http(behind_tailscale):
    reply = log_in(behind_tailscale, headers={"Origin": "http://127.0.0.1:8000"})
    assert reply.status_code == 303 and "secure" not in attributes(reply)


def test_the_theme_cookie_and_the_login_cookie_agree_about_secure(behind_tailscale, conn):
    https = {"Origin": PROXY_ORIGIN}
    assert sends_to_login(behind_tailscale.post("/theme", data={"theme": "dark"}, headers=https))
    with_cookie(behind_tailscale, auth.sign_session(signing_key(conn)))
    chosen = behind_tailscale.post("/theme", data={"theme": "dark"}, headers=https)
    assert chosen.status_code == 303 and "secure" in attributes(chosen)


# ---------------------------------------------------------------- the checks that come first


def test_a_post_from_another_site_is_refused_before_it_reaches_the_login(ready):
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}):
        reply = log_in(ready, headers=headers)
        assert reply.status_code == 403 and "set-cookie" not in reply.headers


def test_a_browser_that_says_the_post_is_cross_site_is_refused_too(ready):
    reply = log_in(ready, headers={"Sec-Fetch-Site": "cross-site"})
    assert reply.status_code == 403


def test_a_look_alike_hostname_is_refused_before_the_gate(ready):
    for path in ("/", "/login", "/healthz", "/static/app.css"):
        assert ready.get(path, headers={"host": "evil.example"}).status_code == 400, path


def test_a_cross_site_log_out_is_refused(logged_in):
    assert logged_in.post("/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert logged_in.get("/").status_code == 200  # still logged in


# ---------------------------------------------------------------- the Sync now box


def test_the_sync_box_polling_gets_a_401_that_sends_the_whole_window_to_the_login(ready):
    reply = ready.get(
        "/sync/status", headers={"HX-Request": "true", "HX-Current-URL": "http://localhost/runs"}
    )
    assert reply.status_code == 401 and reply.text == ""
    target = urlsplit(reply.headers["hx-redirect"])
    assert target.path == "/login" and parse_qs(target.query)["next"] == ["/runs"]


def test_an_htmx_post_is_sent_to_the_login_too_and_starts_nothing(ready, app, monkeypatch):
    started = []
    monkeypatch.setattr(app.state.background_sync, "start", lambda: started.append(1))
    reply = ready.post("/sync", headers={"HX-Request": "true"})
    assert reply.status_code == 401 and reply.headers["hx-redirect"] == "/login"
    assert started == []


def test_an_htmx_request_cannot_make_the_login_redirect_to_another_site(ready):
    reply = ready.get(
        "/sync/status",
        headers={"HX-Request": "true", "HX-Current-URL": "https://evil.example//evil.example/x"},
    )
    assert reply.status_code == 401
    assert parse_qs(urlsplit(reply.headers["hx-redirect"]).query)["next"] != ["//evil.example/x"]
    assert not reply.headers["hx-redirect"].startswith(("http", "//"))


def test_once_logged_in_the_sync_box_polling_works(logged_in):
    reply = logged_in.get("/sync/status", headers={"HX-Request": "true"})
    assert reply.status_code == 200 and 'id="sync"' in reply.text


# ---------------------------------------------------------------- slowing down guessing


class Clock:
    now = 5000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(app):
    clock = Clock()
    app.state.throttle = auth.Throttle(clock=clock)
    return clock


def test_five_wrong_passwords_pause_logins_even_for_the_right_one(ready, clock):
    for _ in range(5):
        assert log_in(ready, OTHER).status_code == 401
    reply = log_in(ready, PASSWORD)
    assert reply.status_code == 429
    assert reply.headers["retry-after"] == "60" and "Too many wrong passwords" in reply.text
    assert "set-cookie" not in reply.headers
    clock.now += 61
    assert log_in(ready, PASSWORD).status_code == 303


def test_the_pause_is_for_everyone_not_one_browser(app, ready, clock):
    for _ in range(5):
        log_in(ready, OTHER)
    someone_else = TestClient(app, base_url="http://localhost", follow_redirects=False)
    assert log_in(someone_else, PASSWORD).status_code == 429


def test_a_right_password_in_between_clears_the_count(ready, clock):
    for _ in range(4):
        log_in(ready, OTHER)
    assert log_in(ready, PASSWORD).status_code == 303
    ready.cookies.clear()
    for _ in range(4):
        assert log_in(ready, OTHER).status_code == 401  # not 429: the four were forgotten


def test_a_refused_try_does_not_even_check_the_password(ready, clock, monkeypatch):
    for _ in range(5):
        log_in(ready, OTHER)
    checked = []
    monkeypatch.setattr(auth, "check_password", lambda *args: checked.append(args) or True)
    assert log_in(ready, PASSWORD).status_code == 429
    assert checked == []


def test_the_pause_does_not_stop_people_who_are_already_logged_in(ready, clock):
    log_in(ready)
    for _ in range(6):
        log_in(TestClient(ready.app, base_url="http://localhost", follow_redirects=False), OTHER)
    assert ready.get("/").status_code == 200


# ---------------------------------------------------------------- where the password lives


def test_the_database_holds_a_hash_and_never_the_password(settings, conn, password_set):
    row = conn.execute("SELECT password_hash, signing_key, changed_at FROM auth").fetchone()
    assert row["password_hash"].startswith("scrypt$") and PASSWORD not in row["password_hash"]
    assert len(row["signing_key"]) == 32
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["changed_at"])
    assert PASSWORD.encode() not in settings.db_path.read_bytes()


def test_there_can_only_ever_be_one_password(conn, password_set):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO auth (id, password_hash, signing_key, changed_at)"
            " VALUES (2, 'x', zeroblob(32), 'now')"
        )
    auth_store.set_password(conn, OTHER)
    assert conn.execute("SELECT COUNT(*) FROM auth").fetchone()[0] == 1


def test_a_signing_key_that_is_too_short_is_refused_by_the_database(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO auth (id, password_hash, signing_key, changed_at)"
            " VALUES (1, 'x', zeroblob(8), 'now')"
        )


def test_the_password_check_reads_the_database_read_only(settings, conn):
    """Looking can never create the file or the table."""
    gone = settings.data_dir / "nothing" / "runlog.db"
    with pytest.raises(auth_store.NotReady):
        auth_store.read_credentials(gone)
    assert not gone.parent.exists()


@needs_program
def test_a_backup_carries_the_login_and_a_restore_brings_it_back(settings, conn, tmp_path):
    auth_store.set_password(conn, PASSWORD)
    back_up(settings.data_dir, tmp_path / "backups")
    fresh = tmp_path / "fresh"
    restore(tmp_path / "backups", fresh)
    restored = auth_store.read_credentials(fresh / "runlog.db")
    assert restored == auth_store.read_credentials(settings.db_path)
    assert auth.check_password(PASSWORD, restored.password_hash)


def test_the_data_export_has_no_table_that_could_hold_the_password():
    from runlog.export import dashboard_data

    assert "auth" not in dashboard_data.TABLES


def test_the_credentials_do_not_show_in_a_repr_or_a_traceback(password_set, settings):
    assert repr(auth_store.read_credentials(settings.db_path)) == "Credentials()"


# ---------------------------------------------------------------- `runlog set-password`


def run_set_password(monkeypatch, capsys, text, *extra):
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    code = main(["set-password", "--stdin", *extra])
    shown = capsys.readouterr()
    return code, shown.out + shown.err


def stored(settings):
    with closing(sqlite3.connect(settings.db_path)) as db:
        return db.execute("SELECT password_hash, signing_key FROM auth").fetchall()


def test_set_password_from_stdin_keeps_a_hash_and_says_nothing_of_the_password(
    settings, conn, monkeypatch, capsys
):
    code, shown = run_set_password(monkeypatch, capsys, PASSWORD + "\n")
    assert code == 0 and "The password is set" in shown
    assert PASSWORD not in shown
    ((hash_, key),) = stored(settings)
    assert auth.check_password(PASSWORD, hash_) and len(key) == 32


def test_a_line_ending_is_not_part_of_the_password_but_spaces_are(
    settings, conn, monkeypatch, capsys
):
    for ending in ("\n", "\r\n", ""):
        run_set_password(monkeypatch, capsys, f" {PASSWORD} {ending}")
        ((hash_, _),) = stored(settings)
        assert auth.check_password(f" {PASSWORD} ", hash_), repr(ending)


def test_set_password_again_changes_the_password_and_the_key(settings, conn, monkeypatch, capsys):
    run_set_password(monkeypatch, capsys, PASSWORD)
    ((first_hash, first_key),) = stored(settings)
    code, _ = run_set_password(monkeypatch, capsys, OTHER)
    ((second_hash, second_key),) = stored(settings)
    assert code == 0
    assert auth.check_password(OTHER, second_hash) and not auth.check_password(
        PASSWORD, second_hash
    )
    assert second_key != first_key  # so every browser is logged out


@pytest.mark.parametrize("text", ["", "\n", "short", "x" * 15 + "\n"])
def test_a_password_that_is_too_short_changes_nothing(settings, conn, monkeypatch, capsys, text):
    run_set_password(monkeypatch, capsys, PASSWORD)
    before = stored(settings)
    code, shown = run_set_password(monkeypatch, capsys, text)
    assert code == 2 and "at least 16 characters" in shown and "Nothing was changed" in shown
    assert stored(settings) == before


def test_asked_at_the_terminal_the_two_entries_must_match(settings, conn, monkeypatch, capsys):
    answers = iter([PASSWORD, OTHER])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert main(["set-password"]) == 2
    assert "not the same" in capsys.readouterr().err
    assert stored(settings) == []


def test_asked_at_the_terminal_matching_entries_set_it(settings, conn, monkeypatch, capsys):
    prompts = []

    def typed(prompt=""):
        prompts.append(prompt)
        return PASSWORD

    monkeypatch.setattr("getpass.getpass", typed)
    assert main(["set-password"]) == 0
    assert len(prompts) == 2  # it asks twice
    ((hash_, _),) = stored(settings)
    assert auth.check_password(PASSWORD, hash_)


def test_set_password_needs_a_database(settings, monkeypatch, capsys):
    code, shown = run_set_password(monkeypatch, capsys, PASSWORD)
    assert code == 1 and "runlog init-db" in shown
    assert not settings.db_path.exists()  # and it did not create one


def test_set_password_needs_the_database_to_be_up_to_date(settings, tmp_path, monkeypatch, capsys):
    old = tmp_path / "old"
    old.mkdir()
    for version, sql in load_migrations():
        if version != "0011_auth":
            (old / f"{version}.sql").write_text(sql)
    with closing(connect(settings.db_path)) as conn:
        migrate(conn, old)
    code, shown = run_set_password(monkeypatch, capsys, PASSWORD)
    assert code == 1 and "needs updating" in shown and "runlog init-db" in shown


def test_the_running_app_takes_the_new_password_at_once(settings, conn, monkeypatch, capsys):
    client = TestClient(create_app(settings), base_url="http://localhost", follow_redirects=False)
    assert client.get("/").status_code == 503  # nothing set yet
    run_set_password(monkeypatch, capsys, PASSWORD)  # from a terminal: no restart of the app
    assert sends_to_login(client.get("/"))
    assert log_in(client).status_code == 303
    run_set_password(monkeypatch, capsys, OTHER)
    assert sends_to_login(client.get("/"))
