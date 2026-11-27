"""GET /health: for a load balancer or `docker compose` to ask whether the API works."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from .. import __version__
from ..db import ReadDb
from ..models import Health

router = APIRouter(tags=["health"])


@router.get("/health", response_model=Health, summary="Is the API up, and does the database answer?")
def health(db: ReadDb) -> dict[str, Any]:
    row = db.execute("SELECT current_database() AS name").fetchone()
    assert row is not None  # a SELECT without FROM always returns one row
    return {"status": "ok", "api_version": __version__, "database": row["name"]}
