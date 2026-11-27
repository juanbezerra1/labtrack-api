"""The API goes on working after the database has been rude to it."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from labtrack_api.app import create_app

from .conftest import settings_for
from .helpers import WRITE_KEY, Lab


def kill_the_apis_connections(lab: Lab) -> int:
    """Terminate the API's connections to this test's own database (other tests may run on the same server)."""
    with lab.connect() as admin:
        row = admin.execute(
            """SELECT count(pg_terminate_backend(pid)) AS killed FROM pg_stat_activity
               WHERE application_name LIKE 'labtrack-api-%%' AND datname = current_database()
                 AND pid <> pg_backend_pid()"""
        ).fetchone()
    assert row is not None
    return int(row["killed"])


def test_the_api_recovers_when_the_server_closes_its_connections(lab: Lab) -> None:
    assert lab.client.get("/studies").status_code == 200
    assert lab.create_participant("P9001").status_code == 201
    assert kill_the_apis_connections(lab) >= 2  # at least one connection in each pool
    # The pools notice the dead connections when they hand one out, and replace it: the next requests just work.
    assert lab.client.get("/studies").status_code == 200
    assert lab.create_participant("P9002").status_code == 201
    assert lab.client.get("/participants/P9002").status_code == 200


def test_a_refused_write_does_not_spoil_the_connection_for_the_next_request(lab: Lab) -> None:
    # One connection only, so every request below uses the same one that the refusal just used.
    with TestClient(create_app(settings_for(lab.dsn, pool_max=1)), headers={"X-API-Key": WRITE_KEY}) as client:
        body = Lab.participant_body("P9001")
        for round_ in range(5):
            assert client.post("/participants", json=body | {"code": f"P91{round_:02d}"}).status_code == 201
            assert (
                client.post("/participants", json=body | {"code": f"P91{round_:02d}"}).status_code == 409
            )  # duplicate
            assert (
                client.post("/participants", json=body | {"code": "bad"}).status_code == 422
            )  # never reaches the database
            assert (
                client.post(
                    "/studies/NOPE-99/enrollments",
                    json={"participant_code": "P9100", "group_label": "control", "enrolled_on": "2026-10-05"},
                ).status_code
                == 404
            )
            assert client.get("/participants/P9100").status_code == 200


def connections(lab: Lab, name: str) -> int:
    row = lab.one(
        "SELECT count(*) AS n FROM pg_stat_activity WHERE application_name = %s AND datname = current_database()",
        (f"labtrack-api-{name}",),
    )
    return int(row["n"])


def test_many_requests_at_once_share_few_connections(lab: Lab) -> None:
    assert lab.client.get("/studies").status_code == 200  # the app of the fixture holds its own connection already
    before = connections(lab, "read")
    with TestClient(create_app(settings_for(lab.dsn, pool_max=2)), headers={"X-API-Key": WRITE_KEY}) as client:
        with ThreadPoolExecutor(max_workers=8) as workers:
            statuses = list(workers.map(lambda _: client.get("/sessions", params={"limit": 5}).status_code, range(40)))
        assert set(statuses) == {200}
        assert connections(lab, "read") - before <= 2  # eight requests at a time, two connections
