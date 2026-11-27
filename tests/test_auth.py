"""API keys: who may call what."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from labtrack_api.app import create_app
from labtrack_api.settings import Settings

from .conftest import settings_for
from .helpers import READ_KEY, WRITE_KEY


def test_a_request_without_a_key_is_a_problem_document(client: TestClient) -> None:
    response = client.get("/studies", headers={"X-API-Key": ""})
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["www-authenticate"] == "ApiKey"
    body = response.json()
    assert body["type"] == "urn:labtrack-api:problem:missing-api-key"
    assert body["instance"] == "/studies"


def test_a_wrong_key_is_refused_and_the_key_is_not_echoed(client: TestClient) -> None:
    response = client.get("/studies", headers={"X-API-Key": "not-a-key-of-this-server"})
    assert response.status_code == 401
    assert response.json()["type"].endswith("invalid-api-key")
    assert "not-a-key-of-this-server" not in response.text


def test_the_key_is_only_read_from_its_own_header(client: TestClient) -> None:
    response = client.get("/studies", headers={"X-API-Key": "", "Authorization": f"Bearer {WRITE_KEY}"})
    assert response.status_code == 401


@pytest.mark.parametrize("path", ["/studies", "/participants", "/sessions", "/devices", "/reports/monthly-throughput"])
def test_a_read_key_reads(client: TestClient, path: str) -> None:
    assert client.get(path, headers={"X-API-Key": READ_KEY}).status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/participants", {}),
        ("POST", "/studies/FFB-01/enrollments", {}),
        ("POST", "/sessions", {}),
        ("PATCH", "/sessions/1", {}),
        ("POST", "/sessions/1/complete", {}),
        ("POST", "/sessions/1/recordings", {}),
        ("PATCH", "/recordings/1", {}),
        ("POST", "/recordings/1/trials", {}),
    ],
)
def test_a_read_key_cannot_write_and_is_told_before_the_body_is_looked_at(
    client: TestClient, method: str, path: str, body: dict[str, object]
) -> None:
    # The empty body would be a 422 if it were examined first: the key is judged before anything else.
    response = client.request(method, path, json=body, headers={"X-API-Key": READ_KEY})
    assert response.status_code == 403
    assert response.json()["type"].endswith("read-only-key")
    assert "reader" in response.json()["detail"]  # the name of the key, so the person knows which one to change


@pytest.mark.parametrize("path", ["/health", "/docs", "/openapi.json"])
def test_health_and_the_documentation_need_no_key(client: TestClient, path: str) -> None:
    assert client.get(path, headers={"X-API-Key": ""}).status_code == 200


def test_with_auth_off_everything_is_open(shared_dsn: str) -> None:
    settings = Settings(dsn=shared_dsn, keys=(), auth=False, pool_max=2)
    with TestClient(create_app(settings)) as open_client:
        assert open_client.get("/studies").status_code == 200
        # It is the same API: a write is judged by the database, not turned away.
        assert open_client.post("/participants", json={}).status_code == 422


def test_the_second_key_of_the_list_works_too(shared_dsn: str) -> None:
    # The comparison must not stop at the first key it looks at.
    with TestClient(create_app(settings_for(shared_dsn))) as c:
        assert c.get("/studies", headers={"X-API-Key": WRITE_KEY}).status_code == 200
        assert c.get("/studies", headers={"X-API-Key": READ_KEY}).status_code == 200
