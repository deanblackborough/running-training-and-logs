import pytest
from fastapi.testclient import TestClient

from runlog.web.app import create_app


@pytest.fixture
def client(settings):
    # The test client talks to "localhost", one of the allowed hosts.
    return TestClient(create_app(settings), base_url="http://localhost")


def test_health_check(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_home_page_says_when_the_database_is_missing(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "runlog" in response.text
    assert "Database not set up yet" in response.text
    assert "runlog init-db" in response.text


def test_other_pages_say_the_database_is_missing_instead_of_crashing(client):
    for path in ("/types", "/settings", "/activities/1"):
        response = client.get(path)
        assert response.status_code == 503, path
        assert "runlog init-db" in response.text


def test_home_page_lists_runs_once_the_database_exists(client, conn):
    response = client.get("/")
    assert response.status_code == 200
    assert "<h1>Training log</h1>" in response.text
    assert "Database not set up yet" not in response.text


def test_requests_for_other_hostnames_are_refused(client):
    response = client.get("/", headers={"host": "evil.example"})
    assert response.status_code == 400


def test_the_interactive_api_docs_are_switched_off(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


# ---------------------------------------------------------------- a database that needs updating


def pretend_the_last_migration_is_new(conn):
    conn.execute("DELETE FROM schema_migrations WHERE version = '0004_zones_and_run_walk'")
    conn.commit()


def test_a_database_with_pending_migrations_is_reported_not_crashed_on(client, conn):
    pretend_the_last_migration_is_new(conn)
    home = client.get("/")
    assert home.status_code == 200
    assert "The database needs updating" in home.text and "runlog init-db" in home.text
    assert "Database not set up yet" not in home.text
    for path in ("/types", "/settings", "/activities/1"):
        response = client.get(path)
        assert response.status_code == 503, path
        assert "needs updating" in response.text and "runlog init-db" in response.text


def test_posting_to_a_database_that_needs_updating_changes_nothing(client, conn):
    pretend_the_last_migration_is_new(conn)
    response = client.post("/settings", data={"enrichment_start_date": "2026-11-22"})
    assert response.status_code == 503
    assert conn.execute("SELECT COUNT(*) FROM profile").fetchone()[0] == 0


def test_errors_are_readable_pages_not_raw_json(client, conn):
    missing = client.get("/activities/999")
    assert missing.status_code == 404 and "text/html" in missing.headers["content-type"]
    assert (
        "Not found" in missing.text
        and "No such activity" in missing.text
        and "<html" in missing.text
    )
    unknown_page = client.get("/no-such-page")
    assert unknown_page.status_code == 404 and "Not found" in unknown_page.text
