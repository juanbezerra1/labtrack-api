"""Researchers: the people a session is booked with (POST /sessions asks for a researcher_id)."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from ..auth import require_read
from ..db import ReadDb, Where
from ..models import ResearcherOut
from ..pagination import CursorParam, Limit, Page, decode_cursor, page_of

router = APIRouter(prefix="/researchers", tags=["researchers"], dependencies=[Depends(require_read)])


@router.get(
    "",
    response_model=Page[ResearcherOut],
    summary="The researchers, optionally only those employed on a day",
    description=(
        "Use it to find the researcher_id that POST /sessions asks for. employed_on keeps the people who can run a "
        "session on that day: hired on or before it, and not yet gone (left_on is the first day they are not employed)."
    ),
)
def list_researchers(
    db: ReadDb,
    limit: Limit = 50,
    cursor: CursorParam = None,
    employed_on: Annotated[date | None, Query(description="A day, such as 2026-12-01.")] = None,
) -> dict[str, Any]:
    where = Where()
    if employed_on is not None:
        where.add("hired_on <= %(day)s AND (left_on IS NULL OR left_on > %(day)s)", day=employed_on)
    if cursor is not None:
        (after,) = decode_cursor(cursor, [int])
        where.add("researcher_id > %(after)s", after=after)
    rows = db.execute(
        f"""SELECT researcher_id, full_name, role::text AS role, hired_on, left_on
            FROM lab.researcher {where.sql()} ORDER BY researcher_id LIMIT %(limit)s""",
        {**where.params, "limit": limit + 1},
    ).fetchall()
    return page_of(rows, limit, lambda r: [r["researcher_id"]])
