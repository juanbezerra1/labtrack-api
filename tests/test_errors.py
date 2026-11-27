"""How things go wrong: every error is a problem document, and none gives away more than the client should know."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import PoolClosed, PoolTimeout

from labtrack_api.app import create_app
from labtrack_api.db import ReadDb, WriteDb
from labtrack_api.errors import BY_CONSTRAINT, BY_SQLSTATE

from .conftest import settings_for
from .helpers import WRITE_KEY, Lab, refused

# ---------------------------------------------------------------- the translation table


def test_every_constraint_the_api_translates_still_exists_in_the_database(lab: Lab) -> None:
    """The names come from labtrack-db's migrations. If one is renamed there, the answer here would silently degrade."""
    constraints = {
        r["conname"]
        for r in lab.rows(
            "SELECT conname FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname = 'lab'"
        )
    }
    functions = " ".join(
        r["source"]
        for r in lab.rows(
            "SELECT prosrc AS source FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'lab'"
        )
    )
    # A trigger raises its own "constraint" names; they are in the source of its function, not in pg_constraint.
    missing = [
        name
        for name, rule in BY_CONSTRAINT.items()
        if (name not in functions if rule.detail == "message" else name not in constraints)
    ]
    assert missing == []


def test_the_translation_tables_only_use_statuses_a_client_can_act_on() -> None:
    allowed = {409, 422, 503}
    assert {rule.status for rule in BY_CONSTRAINT.values()} <= {409, 422}
    assert {rule.status for rule in BY_SQLSTATE.values()} <= allowed
    for slug in [rule.slug for rule in (*BY_CONSTRAINT.values(), *BY_SQLSTATE.values())]:
        assert slug == slug.lower() and " " not in slug


# ---------------------------------------------------------------- what the client sent


def test_an_address_or_a_method_that_does_not_exist(client: TestClient) -> None:
    missing = refused(client.get("/nope"), 404, "http-404")
    assert missing["instance"] == "/nope" and "detail" not in missing
    wrong = client.delete("/studies")
    refused(wrong, 405, "http-405")
    assert wrong.headers["allow"] == "GET"


def test_a_missing_thing_keeps_its_title_and_names_itself_in_the_detail(client: TestClient) -> None:
    # RFC 9457: the title of a type is the same every time; what changes from one occurrence to the next is the detail.
    one = refused(client.get("/sessions/9999991"), 404, "session-not-found")
    two = refused(client.get("/sessions/9999992"), 404, "session-not-found")
    assert one["title"] == two["title"] == "There is no such session"
    assert (one["detail"], two["detail"]) == ("There is no session 9999991.", "There is no session 9999992.")


def test_a_validation_error_says_where_and_never_repeats_what_was_sent(client: TestClient) -> None:
    body = {
        "code": "SECRET-VALUE-123",
        "birth_year": "SECRET-YEAR",
        "sex": "F",
        "dominant_hand": "left",
        "consent_signed_on": "2026-01-01",
    }
    response = client.post("/participants", json=body)
    problem = refused(response, 422, "validation-error")
    assert [e["where"] for e in problem["errors"]] == ["body.code", "body.birth_year"]
    assert set(problem["errors"][0]) == {"where", "message", "type"}
    assert "SECRET" not in response.text


@pytest.mark.parametrize(
    ("content", "where", "kinds"),
    [
        ("{", "body.1", {"json_invalid"}),
        ("[]", "body", {"model_attributes_type"}),
        # FastAPI 0.115 calls a null body "missing"; the newer ones say what was sent instead of an object.
        ("null", "body", {"model_attributes_type", "missing"}),
    ],
)
def test_a_body_that_is_not_an_object_is_refused(client: TestClient, content: str, where: str, kinds: set[str]) -> None:
    response = client.post("/participants", content=content, headers={"content-type": "application/json"})
    error = refused(response, 422, "validation-error")["errors"][0]
    assert error["where"] == where
    assert error["type"] in kinds


def test_a_form_instead_of_json_is_refused_the_same_way(client: TestClient) -> None:
    response = client.post(
        "/participants", content="code=P1", headers={"content-type": "application/x-www-form-urlencoded"}
    )
    assert refused(response, 422, "validation-error")["errors"][0]["where"] == "body"


def test_a_nul_character_in_a_path_is_a_client_error_not_a_server_error(client: TestClient) -> None:
    response = client.get("/studies/ab%00cd")
    refused(response, 422, "invalid-value")


def test_a_plus_sign_in_a_query_is_a_space_and_says_so(client: TestClient) -> None:
    # The README says to write %2B: this is what happens to anyone who forgets.
    assert (
        client.get("/sessions", params={"starts_from": "2026-12-01T09:00:00+03:00"}).status_code == 200
    )  # the test client escapes it
    response = client.get("/sessions?starts_from=2026-12-01T09:00:00+03:00")
    assert refused(response, 422, "validation-error")["errors"][0]["where"] == "query.starts_from"


# ---------------------------------------------------------------- what went wrong inside


@pytest.fixture
def boom(lab: Lab) -> Iterator[TestClient]:
    """The app with a few extra routes that fail on purpose, on a private database."""
    app: FastAPI = create_app(settings_for(lab.dsn))

    @app.get("/boom/table")
    def table(db: ReadDb) -> None:
        db.execute("SELECT * FROM lab.no_such_table")

    @app.get("/boom/zero")
    def zero() -> float:
        return 1 / 0

    @app.get("/boom/pool-timeout")
    def pool_timeout() -> None:
        raise PoolTimeout("couldn't get a connection after 5.00 sec")

    @app.get("/boom/pool-closed")
    def pool_closed() -> None:
        raise PoolClosed("the pool 'x' is already closed")

    @app.get("/boom/down")
    def down() -> None:
        raise psycopg.OperationalError("connection to server at 10.1.2.3, port 5432 failed: Connection refused")

    @app.get("/boom/slow")
    def slow(db: ReadDb) -> None:
        with db.transaction():
            db.execute("SET LOCAL statement_timeout = 100")
            db.execute("SELECT pg_sleep(3)")

    @app.get("/boom/retry")
    def retry(db: WriteDb) -> None:
        db.execute("DO $$ BEGIN RAISE EXCEPTION 'secret detail' USING ERRCODE = '40001'; END $$")

    @app.get("/boom/nul")
    def nul(db: ReadDb) -> None:
        db.execute("SELECT %s", ("a\x00b",))

    @app.get("/boom/overflow")
    def overflow(db: ReadDb) -> None:
        db.execute("SELECT 100000::int2 * 100000::int2")

    with TestClient(app, headers={"X-API-Key": WRITE_KEY}, raise_server_exceptions=False) as c:
        yield c


def test_an_unexpected_error_tells_the_client_nothing(boom: TestClient) -> None:
    for path, secret in (("/boom/table", "no_such_table"), ("/boom/zero", "division")):
        response = boom.get(path)
        problem = refused(response, 500, "internal-error")
        assert problem["title"] == "Something went wrong on the server"
        assert set(problem) == {"type", "title", "status", "instance"}
        assert secret not in response.text and "Traceback" not in response.text


def test_no_connection_available_is_a_503_that_says_when_to_come_back(boom: TestClient) -> None:
    for path in ("/boom/pool-timeout", "/boom/pool-closed", "/boom/down"):
        response = boom.get(path)
        refused(response, 503, "database-unavailable")
        assert response.headers["retry-after"] in {"1", "5"}
        assert "10.1.2.3" not in response.text and "5.00 sec" not in response.text


def test_a_query_that_takes_too_long_is_cancelled_and_reported(boom: TestClient) -> None:
    response = boom.get("/boom/slow")
    refused(response, 503, "query-timeout")
    assert response.headers["retry-after"] == "1"
    assert boom.get("/studies").status_code == 200  # the connection that was cancelled works again


def test_a_failure_the_client_can_retry_is_a_503_without_the_database_message(boom: TestClient) -> None:
    response = boom.get("/boom/retry")
    refused(response, 503, "try-again")
    assert "secret detail" not in response.text


def test_a_value_the_database_cannot_take_is_a_422(boom: TestClient) -> None:
    refused(boom.get("/boom/nul"), 422, "invalid-value")
    refused(boom.get("/boom/overflow"), 422, "number-out-of-range")


def test_every_error_is_a_problem_document_with_the_same_fields(boom: TestClient) -> None:
    seen: list[dict[str, Any]] = []
    for method, path in [("GET", "/nope"), ("GET", "/boom/zero"), ("GET", "/boom/slow"), ("POST", "/participants")]:
        response = boom.request(method, path)
        assert response.headers["content-type"] == "application/problem+json"
        seen.append(json.loads(response.text))
    for problem in seen:
        assert {"type", "title", "status", "instance"} <= set(problem)
        assert problem["type"].startswith("urn:labtrack-api:problem:")
