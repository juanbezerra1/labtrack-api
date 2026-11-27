"""Test fixtures.

The tests need a real PostgreSQL server, a user that may create databases, and the sibling repository labtrack-db
installed (pip install -e ../labtrack-db): its migrations and its deterministic seed build the databases here.

    LABTRACK_TEST_DSN=postgresql://user:password@localhost:5432/postgres

Every database is created from scratch with a random name and dropped at the end, so nothing you already have in
the server is touched. The seeded database is built once and used as a TEMPLATE: copying a template is a file copy,
which is how every test that changes data gets its own database in a fraction of a second.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from labtrack_api.app import create_app
from labtrack_api.settings import Settings, parse_keys

from .helpers import READ_KEY, WRITE_KEY, Lab

ADMIN_DSN = os.environ.get("LABTRACK_TEST_DSN", "")
KEYS = f"reader:read:{READ_KEY},writer:write:{WRITE_KEY}"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if ADMIN_DSN:
        return
    skip = pytest.mark.skip(reason="set LABTRACK_TEST_DSN to a PostgreSQL server where databases may be created")
    for item in items:
        if "no_database" not in item.keywords:
            item.add_marker(skip)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "no_database: the test does not need a PostgreSQL server")


class Server:
    """Creates and drops databases on the test server."""

    def __init__(self) -> None:
        self.created: list[str] = []

    def create(self, template: str | None = None) -> str:
        from labtrack.db import with_dbname

        name = f"labtrack_api_t_{uuid.uuid4().hex[:10]}"
        statement = f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else "")
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(statement)
        self.created.append(name)
        return str(with_dbname(ADMIN_DSN, name))

    def drop(self, dsn: str) -> None:
        name = str(psycopg.conninfo.conninfo_to_dict(dsn)["dbname"])
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        self.created.remove(name)

    def close(self) -> None:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            for name in self.created:
                admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def server() -> Iterator[Server]:
    s = Server()
    yield s
    s.close()


@pytest.fixture(scope="session")
def template_name(server: Server) -> str:
    """A database at the latest migration with the tiny seed (20 participants), nobody connected to it."""
    from labtrack.db import connect
    from labtrack.migrate import migrate
    from labtrack.seed import seed

    dsn = server.create()
    with connect(dsn) as conn:
        migrate(conn, log=lambda _: None)
        seed(conn, scale="tiny", log=lambda _: None)
    return str(psycopg.conninfo.conninfo_to_dict(dsn)["dbname"])


@pytest.fixture(scope="session")
def empty_db(server: Server) -> Callable[[], str]:
    """A factory of databases with nothing in them (not even the schema)."""
    return server.create


def settings_for(dsn: str, **overrides: object) -> Settings:
    values: dict[str, object] = {"dsn": dsn, "keys": parse_keys(KEYS), "pool_max": 4}
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def shared_dsn(server: Server, template_name: str) -> str:
    """The seeded database that read-only tests share. Nothing may change it."""
    return server.create(template=template_name)


@pytest.fixture(scope="session")
def client(shared_dsn: str) -> Iterator[TestClient]:
    """A client of the shared database with a write key (it can read too). For tests that only read."""
    with TestClient(create_app(settings_for(shared_dsn)), headers={"X-API-Key": WRITE_KEY}) as c:
        yield c


@pytest.fixture(scope="session")
def shared_conn(shared_dsn: str) -> Iterator[psycopg.Connection[dict[str, object]]]:
    """A direct connection to the shared database, to compute the answer a test expects with plain SQL."""
    with psycopg.connect(shared_dsn, autocommit=True, row_factory=psycopg.rows.dict_row) as conn:
        conn.execute("SET TIME ZONE 'UTC'")
        yield conn


@pytest.fixture
def lab(server: Server, template_name: str) -> Iterator[Lab]:
    """A private copy of the seeded database, an app on top of it, and a little world of our own to book sessions in."""
    dsn = server.create(template=template_name)
    with TestClient(create_app(settings_for(dsn)), headers={"X-API-Key": WRITE_KEY}) as c:
        yield Lab(dsn, c)
    server.drop(dsn)
