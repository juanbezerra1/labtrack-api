"""What the database lets each of the two pools do.

The API logs in once and then `SET ROLE`s into labtrack_reader or labtrack_writer, the two roles that labtrack-db's
migration 0007 creates. These tests do not trust the API's routes to behave: they use the pooled connections directly
and try what a mistake in the code could try.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

import psycopg
import pytest
from fastapi import FastAPI

from labtrack_api.db import Conn, Pools

from .helpers import Lab

NEW_RESEARCHER = "INSERT INTO lab.researcher (full_name, role, email, hired_on) VALUES ('Role Test', 'msc', 'x@lab.example', '2025-01-01')"


def pools(lab: Lab) -> Pools:
    return cast(Pools, cast(FastAPI, lab.client.app).state.pools)


@contextmanager
def reader(lab: Lab) -> Iterator[Conn]:
    with pools(lab).read.connection() as conn:
        yield conn


@contextmanager
def writer(lab: Lab) -> Iterator[Conn]:
    with pools(lab).write.connection() as conn:
        yield conn


def settings_of(conn: Conn) -> dict[str, str]:
    row = conn.execute(
        """SELECT current_user AS role, current_setting('default_transaction_read_only') AS read_only,
                  current_setting('TimeZone') AS time_zone, current_setting('statement_timeout') AS timeout"""
    ).fetchone()
    assert row is not None
    return {key: str(value) for key, value in row.items()}


def test_each_pool_is_logged_in_as_its_own_role(lab: Lab) -> None:
    with reader(lab) as conn:
        assert settings_of(conn) == {"role": "labtrack_reader", "read_only": "on", "time_zone": "UTC", "timeout": "15s"}
    with writer(lab) as conn:
        assert settings_of(conn) == {
            "role": "labtrack_writer",
            "read_only": "off",
            "time_zone": "UTC",
            "timeout": "15s",
        }


def test_the_reader_reads_the_lab_and_the_reporting_views(lab: Lab) -> None:
    with reader(lab) as conn:
        for relation in ("lab.session", "lab.v_recording_summary", "lab.mv_monthly_throughput", "bi.fact_recording"):
            row = conn.execute(f"SELECT count(*) AS n FROM {relation}").fetchone()  # noqa: S608
            assert row is not None and row["n"] > 0, relation


def test_the_reader_cannot_write_even_after_asking_for_a_read_write_transaction(lab: Lab) -> None:
    with reader(lab) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), conn.transaction():
            conn.execute(NEW_RESEARCHER)
        # Switching the transaction to read-write is allowed; the privileges are what stop the write.
        for statement in (NEW_RESEARCHER, "UPDATE lab.session SET notes = '{}'", "DELETE FROM lab.trial"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute("SET TRANSACTION READ WRITE")
                conn.execute(statement)
    assert lab.count("researcher", "email = 'x@lab.example'") == 0


def test_the_writer_writes_inside_the_rules_the_triggers_and_the_constraints_set(lab: Lab) -> None:
    with writer(lab) as conn, conn.transaction(force_rollback=True):
        conn.execute(NEW_RESEARCHER)
        found = conn.execute("SELECT count(*) AS n FROM lab.researcher WHERE email = 'x@lab.example'").fetchone()
        assert found is not None and found["n"] == 1
    assert lab.count("researcher", "email = 'x@lab.example'") == 0  # rolled back


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE lab.scratch (a int)",
        "DROP TABLE lab.study CASCADE",
        "TRUNCATE lab.session CASCADE",
        "ALTER TABLE lab.session DISABLE TRIGGER USER",  # the rules of the lab are not the writer's to switch off
        "ALTER TABLE lab.session DROP CONSTRAINT session_room_no_overlap",
        "REFRESH MATERIALIZED VIEW lab.mv_monthly_throughput",  # only its owner can; see the README
        "CREATE SCHEMA scratch",
        "DROP SCHEMA lab CASCADE",
    ],
)
def test_the_writer_cannot_change_the_schema_or_the_rules(lab: Lab, statement: str) -> None:
    with writer(lab) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute(statement)
    assert lab.count("study", "code = %s", (lab.study,)) == 1  # nothing happened
