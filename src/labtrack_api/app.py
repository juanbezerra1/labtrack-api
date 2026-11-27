"""The application: routes, error handlers, and the start-up and shutdown of the database pools."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from . import __version__
from .db import open_pools, verify_database
from .errors import install_handlers
from .routes import routers
from .settings import Settings

DESCRIPTION = """
A REST API over the [labtrack-db](https://github.com/juanbezerra1/labtrack-db) PostgreSQL schema: studies,
participants, sessions, recordings, trials and the devices that made them. All of it is synthetic.

**Authentication.** Send your key in the `X-API-Key` header. A *read* key can call every GET; a *write* key can also
create and change data.

**Errors** are problem documents (RFC 9457, `application/problem+json`). When the database refuses data, the
problem names the constraint that did (`constraint`), so `409 room-already-booked` and
`422 session-before-consent` come from PostgreSQL's own rules, not from a copy of them in Python.

**Lists** are paged with a cursor: pass the `next_cursor` of a page as `cursor` to get the next one.

**Times** carry a UTC offset (`2026-11-30T09:00:00-03:00`); the lab's calendar is `America/Sao_Paulo`.
"""

TAGS = [
    {"name": "health", "description": "Is the API up?"},
    {"name": "studies", "description": "Studies and their participants."},
    {"name": "participants", "description": "Pseudonymised people."},
    {"name": "researchers", "description": "The people a session is booked with."},
    {"name": "sessions", "description": "A visit to the lab: room, time, researcher, devices."},
    {"name": "recordings", "description": "Files recorded in a session, their channels, trials and features."},
    {"name": "devices", "description": "Amplifiers, dynamometers, stimulators and their calibration."},
    {"name": "reports", "description": "Two ready-made reports."},
]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Without arguments the settings come from the environment (see settings.py)."""
    settings = settings or Settings.from_env(os.environ)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        verify_database(settings)  # refuse to start against a database the API cannot use, and say why
        app.state.pools = open_pools(settings)
        try:
            yield
        finally:
            app.state.pools.close()

    app = FastAPI(
        title="LabTrack API",
        version=__version__,
        description=DESCRIPTION,
        openapi_tags=TAGS,
        license_info={"name": "MIT"},
        lifespan=lifespan,
    )
    app.state.settings = settings
    install_handlers(app)
    for router in routers:
        app.include_router(router)

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/docs")

    return app
