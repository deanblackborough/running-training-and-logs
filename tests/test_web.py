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


def test_home_page_shows_the_database_once_it_exists(client, conn):
    response = client.get("/")
    assert response.status_code == 200
    assert "0002_seed_enrichment_types" in response.text
    assert "Enrichment types" in response.text


def test_requests_for_other_hostnames_are_refused(client):
    response = client.get("/", headers={"host": "evil.example"})
    assert response.status_code == 400


def test_the_interactive_api_docs_are_switched_off(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
