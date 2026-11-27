"""The API looks at its database before it serves anything, and says what is wrong in one message."""

from __future__ import annotations

from collections.abc import Callable

import psycopg
import pytest
from fastapi.testclient import TestClient

from labtrack_api import __main__ as entry
from labtrack_api.app import create_app
from labtrack_api.db import StartupError, safe_dsn, verify_database

from .conftest import ADMIN_DSN, Server, settings_for
from .helpers import Lab


def test_health_names_the_database(client: TestClient, shared_dsn: str) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["database"] == psycopg.conninfo.conninfo_to_dict(shared_dsn)["dbname"]


def test_a_database_without_the_schema_is_refused_and_the_message_lists_what_is_missing(
    empty_db: Callable[[], str],
) -> None:
    dsn = empty_db()
    with pytest.raises(StartupError) as info, TestClient(create_app(settings_for(dsn))):
        pass
    message = str(info.value)
    assert "lab.study does not exist" in message
    assert "labtrack migrate" in message
    assert "bi.fact_recording does not exist" in message  # every problem at once, not only the first


def test_a_missing_column_is_named(lab: Lab) -> None:
    # What migration 0008 added, taken away: an API built for the latest schema must notice.
    with lab.connect() as conn:
        conn.execute("ALTER TABLE lab.session DROP COLUMN protocol_version")
    with pytest.raises(StartupError, match=r"lab\.session has no column protocol_version"):
        verify_database(settings_for(lab.dsn))


def test_a_missing_role_is_named_with_the_way_out(lab: Lab) -> None:
    with pytest.raises(StartupError) as info:
        verify_database(settings_for(lab.dsn, read_role="role_that_does_not_exist"))
    assert "role_that_does_not_exist does not exist" in str(info.value)
    assert "migration 0007" in str(info.value)


def test_the_roles_can_be_switched_off(lab: Lab) -> None:
    # No SET ROLE at all: both pools run as the login user (what you want where roles cannot be created).
    settings = settings_for(lab.dsn, read_role=None, write_role=None)
    with TestClient(create_app(settings), headers={"X-API-Key": "write-key-for-the-tests-000"}) as c:
        assert c.get("/studies").status_code == 200


def test_a_login_user_that_may_not_use_a_role_is_told_so(lab: Lab, server: Server) -> None:
    with lab.connect() as conn:
        conn.execute("CREATE ROLE api_outsider LOGIN PASSWORD 'outsider'")
    try:
        info = psycopg.conninfo.conninfo_to_dict(lab.dsn)
        dsn = psycopg.conninfo.make_conninfo("", **{**info, "user": "api_outsider", "password": "outsider"})
        with pytest.raises(StartupError, match="may not SET ROLE labtrack_reader"):
            verify_database(settings_for(dsn))
    finally:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute("DROP ROLE api_outsider")


def test_no_server_at_all_gives_a_clear_message_without_the_password() -> None:
    dsn = "postgresql://someone:s3cret-pw@127.0.0.1:1/nothing"
    with pytest.raises(StartupError) as info:
        verify_database(settings_for(dsn))
    assert "cannot connect to the database" in str(info.value)
    assert "s3cret-pw" not in str(info.value)
    assert "s3cret-pw" not in safe_dsn(dsn)


@pytest.mark.no_database
def test_the_command_reports_settings_errors_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LABTRACK_API_KEYS", raising=False)
    monkeypatch.delenv("LABTRACK_API_AUTH", raising=False)
    assert entry.main([]) == 1
    error = capsys.readouterr().err
    assert error.startswith("error: no API key is configured")
    assert "Traceback" not in error


@pytest.mark.no_database
def test_the_command_reports_an_unreachable_database_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LABTRACK_API_AUTH", "off")
    monkeypatch.setenv("LABTRACK_DSN", "postgresql://u:pw-not-shown@127.0.0.1:1/x")
    assert entry.main([]) == 1
    error = capsys.readouterr().err
    assert "cannot connect to the database" in error
    assert "pw-not-shown" not in error
