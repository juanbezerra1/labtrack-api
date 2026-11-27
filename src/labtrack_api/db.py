"""Connection pools, the checks made before the API accepts its first request, and the per-request helpers.

Two pools, because reading and writing are different jobs:

  read   runs as the role labtrack_reader and every transaction is read-only, so a bug in a GET route
         cannot change data: PostgreSQL itself refuses.
  write  runs as labtrack_writer: INSERT, UPDATE and DELETE on the data tables, no DDL, no ownership.

Both roles come from labtrack-db's migration 0007. Connections are in autocommit mode: a statement that
stands alone is its own transaction, and anything that needs several statements to be one unit of work
says so with `with conn.transaction():` right where it happens, so a reader of a route sees the boundary.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Annotated

import psycopg
from fastapi import Depends, Request
from psycopg import Connection, conninfo, sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from .settings import Settings

log = logging.getLogger("labtrack_api")

Conn = Connection[DictRow]
Pool = ConnectionPool[Conn]

STATEMENT_TIMEOUT_MS = 15_000

# What the API's SQL touches. If the database lacks one of these, the API says so when it starts instead of
# failing on the first request that needs it. (labtrack-db's migrations 0001 to 0013 provide all of it.)
REQUIRED: dict[str, tuple[str, ...]] = {
    "lab.study": ("study_id", "code", "title", "started_on", "ended_on", "planned_visits", "target_n"),
    "lab.researcher": ("researcher_id", "full_name", "role", "hired_on", "left_on"),
    "lab.participant": (
        "participant_id",
        "code",
        "birth_year",
        "sex",
        "dominant_hand",
        "consent_signed_on",
        "withdrawn_on",
    ),
    "lab.enrollment": ("study_id", "participant_id", "group_label", "enrolled_on"),
    "lab.device": ("device_id", "kind", "model", "serial_no", "home_room", "acquired_on", "retired_on"),
    "lab.calibration": (
        "calibration_id",
        "device_id",
        "performed_on",
        "performed_by",
        "passed",
        "valid_until",
        "notes",
    ),
    "lab.session": (
        "session_id",
        "study_id",
        "participant_id",
        "researcher_id",
        "visit_no",
        "room",
        "starts_at",
        "ends_at",
        "status",
        "notes",
        "duration_min",
        "protocol_version",
        "created_at",
        "updated_at",
    ),
    "lab.session_device": ("session_id", "device_id"),
    "lab.recording": (
        "recording_id",
        "session_id",
        "device_id",
        "modality",
        "block_no",
        "sampling_rate_hz",
        "n_channels",
        "recorded_at",
        "duration_s",
        "size_bytes",
        "sha256",
        "storage_uri",
        "qc",
    ),
    "lab.channel": ("recording_id", "channel_no", "label", "unit"),
    "lab.trial": (
        "trial_id",
        "recording_id",
        "trial_no",
        "condition",
        "onset_s",
        "duration_s",
        "valid",
        "reject_reason",
    ),
    "lab.feature_def": ("feature_id", "modality", "name", "unit"),
    "lab.trial_feature": ("trial_id", "channel_no", "feature_id", "value"),
    "lab.v_session_detail": (
        "session_id",
        "study_code",
        "participant_code",
        "group_label",
        "visit_no",
        "researcher",
        "room",
        "starts_at",
        "ends_at",
        "duration_min",
        "status",
    ),
    "lab.v_device_status": (
        "device_id",
        "kind",
        "model",
        "serial_no",
        "home_room",
        "last_passed_on",
        "valid_until",
        "calibration_status",
        "days_overdue",
    ),
    "lab.v_recording_summary": ("recording_id", "n_trials", "n_valid_trials", "valid_pct"),
    "lab.v_participant_progress": (
        "study_id",
        "study_code",
        "participant_id",
        "participant_code",
        "group_label",
        "enrolled_on",
        "planned_visits",
        "completed_visits",
        "scheduled_visits",
        "missed_visits",
        "last_completed_at",
        "progress",
    ),
    "lab.mv_monthly_throughput": (
        "month",
        "study_code",
        "sessions_completed",
        "sessions_missed",
        "recordings",
        "hours_recorded",
    ),
    "bi.fact_recording": ("recording_key", "device_key", "date_key", "device_calibrated"),
}


class StartupError(Exception):
    """The database is not ready for the API; the message lists everything that is wrong."""


def safe_dsn(dsn: str) -> str:
    """The DSN without the password, for messages."""
    info = conninfo.conninfo_to_dict(dsn)
    info.pop("password", None)
    return conninfo.make_conninfo("", **info)


def verify_database(settings: Settings) -> None:
    """Connect once, as the login user, and check what the API needs: the roles and the schema."""
    try:
        conn = psycopg.connect(settings.dsn, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        raise StartupError(
            f"cannot connect to the database ({safe_dsn(settings.dsn)}): {str(exc).strip()}\n"
            "Start PostgreSQL and set LABTRACK_DSN (see the README, section Quick start)."
        ) from exc
    problems: list[str] = []
    with conn:
        for role in (settings.read_role, settings.write_role):
            if role is not None:
                problems.extend(_check_role(conn, role))
        problems.extend(_check_schema(conn))
    if problems:
        raise StartupError("the database is not ready for the API:\n" + "\n".join(f"  - {p}" for p in problems))


def _check_role(conn: psycopg.Connection[tuple[object, ...]], role: str) -> list[str]:
    if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is None:
        return [
            f"the role {role} does not exist. labtrack-db's migration 0007 creates it (the user that runs "
            "`labtrack migrate` needs CREATEROLE); or set LABTRACK_API_READ_ROLE and LABTRACK_API_WRITE_ROLE to "
            "nothing to run as the login user"
        ]
    try:
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        conn.execute("RESET ROLE")
    except psycopg.Error as exc:
        return [f"this login user may not SET ROLE {role} (GRANT {role} TO it): {str(exc).strip()}"]
    return []


def _check_schema(conn: psycopg.Connection[tuple[object, ...]]) -> list[str]:
    rows = conn.execute(
        """SELECT n.nspname || '.' || c.relname, a.attname
           FROM pg_attribute AS a
           JOIN pg_class     AS c ON c.oid = a.attrelid
           JOIN pg_namespace AS n ON n.oid = c.relnamespace
           WHERE n.nspname IN ('lab', 'bi') AND a.attnum > 0 AND NOT a.attisdropped"""
    ).fetchall()
    have: dict[str, set[str]] = {}
    for relation, column in rows:
        have.setdefault(str(relation), set()).add(str(column))
    problems: list[str] = []
    for relation, columns in REQUIRED.items():
        if relation not in have:
            problems.append(f"{relation} does not exist (run: labtrack migrate)")
            continue
        missing = [c for c in columns if c not in have[relation]]
        if missing:
            problems.append(f"{relation} has no column {', '.join(missing)} (is the database at the latest migration?)")
    return problems


@dataclass
class Pools:
    read: Pool
    write: Pool

    def close(self) -> None:
        self.read.close()
        self.write.close()


def _pool(settings: Settings, role: str | None, *, read_only: bool, name: str) -> Pool:
    def configure(conn: Conn) -> None:
        # Session settings, one round trip. The connection must leave this function idle (not in a transaction).
        conn.execute(
            "SELECT set_config('TimeZone', 'UTC', false), set_config('statement_timeout', %s, false),"
            " set_config('default_transaction_read_only', %s, false)",
            (str(STATEMENT_TIMEOUT_MS), "on" if read_only else "off"),
        )
        if role is not None:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))

    return ConnectionPool[Conn](
        settings.dsn,
        min_size=1,
        max_size=settings.pool_max,
        kwargs={"autocommit": True, "row_factory": dict_row, "application_name": f"labtrack-api-{name}"},
        configure=configure,
        check=ConnectionPool.check_connection,  # a connection the server closed is replaced, not handed out
        timeout=5,
        name=f"labtrack-api-{name}",
        open=False,
    )


def open_pools(settings: Settings) -> Pools:
    pools = Pools(
        read=_pool(settings, settings.read_role, read_only=True, name="read"),
        write=_pool(settings, settings.write_role, read_only=False, name="write"),
    )
    try:
        pools.read.open(wait=True, timeout=10)
        pools.write.open(wait=True, timeout=10)
    except Exception:
        pools.close()
        raise
    return pools


def read_conn(request: Request) -> Iterator[Conn]:
    with request.app.state.pools.read.connection() as conn:
        yield conn


def write_conn(request: Request) -> Iterator[Conn]:
    with request.app.state.pools.write.connection() as conn:
        yield conn


ReadDb = Annotated[Conn, Depends(read_conn)]
WriteDb = Annotated[Conn, Depends(write_conn)]


@contextmanager
def snapshot(conn: Conn, as_of: date | None = None) -> Iterator[None]:
    """One transaction for a route that reads more than once, so the answers agree with each other.

    `as_of` changes what "today" means for the lab's views (overdue, due soon): see lab.reference_date().
    It is set with is_local = true, so it ends with the transaction and never leaks to the next request.
    """
    with conn.transaction():
        if as_of is not None:
            conn.execute("SELECT set_config('labtrack.as_of', %s, true)", (as_of.isoformat(),))
        yield


class Where:
    """Builds a WHERE clause from optional filters without ever putting a value into the SQL text."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self.params: dict[str, object] = {}

    def add(self, condition: str, **params: object) -> None:
        """`condition` is SQL written by us, with %(name)s placeholders; the values go in `params`."""
        self._parts.append(condition)
        self.params.update(params)

    def sql(self) -> str:
        return ("WHERE " + " AND ".join(self._parts)) if self._parts else ""
