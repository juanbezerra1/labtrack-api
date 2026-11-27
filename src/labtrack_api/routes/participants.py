"""Participants: pseudonymised people (a code, a birth year and nothing that identifies anyone)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response

from ..auth import require_read, require_write
from ..db import ReadDb, Where, WriteDb, snapshot
from ..errors import Problem, not_found
from ..models import ParticipantDetail, ParticipantIn, ParticipantOut
from ..pagination import CursorParam, Limit, Page, decode_cursor, page_of

router = APIRouter(prefix="/participants", tags=["participants"], dependencies=[Depends(require_read)])

Code = Annotated[str, Path(max_length=20, description="The participant code, such as P0042.", examples=["P0042"])]
NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": Problem, "description": "There is no such participant."}}

COLUMNS = "participant_id, code, birth_year, sex, dominant_hand, consent_signed_on, withdrawn_on"

PROGRESS_OF_PARTICIPANT = """
SELECT pp.study_code, pp.participant_code, pp.group_label, pp.enrolled_on, pp.planned_visits,
       pp.completed_visits, pp.scheduled_visits, pp.missed_visits, pp.last_completed_at, pp.progress
FROM lab.v_participant_progress AS pp
WHERE pp.participant_id = %s
ORDER BY pp.enrolled_on, pp.study_code
"""


@router.get("", response_model=Page[ParticipantOut], summary="List the participants, in the order they were registered")
def list_participants(
    db: ReadDb,
    limit: Limit = 50,
    cursor: CursorParam = None,
    withdrawn: Annotated[bool | None, Query(description="true: only who withdrew; false: only who did not.")] = None,
) -> dict[str, Any]:
    where = Where()
    if withdrawn is not None:
        where.add("withdrawn_on IS NOT NULL" if withdrawn else "withdrawn_on IS NULL")
    if cursor is not None:
        (after,) = decode_cursor(cursor, [int])
        where.add("participant_id > %(after)s", after=after)
    rows = db.execute(
        f"SELECT {COLUMNS} FROM lab.participant {where.sql()} ORDER BY participant_id LIMIT %(limit)s",
        {**where.params, "limit": limit + 1},
    ).fetchall()
    return page_of(rows, limit, lambda r: [r["participant_id"]])


@router.get(
    "/{code}", response_model=ParticipantDetail, responses=NOT_FOUND, summary="One participant and their studies"
)
def get_participant(code: Code, db: ReadDb) -> dict[str, Any]:
    with snapshot(db):
        row = db.execute(f"SELECT {COLUMNS} FROM lab.participant WHERE code = %s", (code,)).fetchone()
        if row is None:
            raise not_found("participant", code)
        enrollments = db.execute(PROGRESS_OF_PARTICIPANT, (row["participant_id"],)).fetchall()
    return {**row, "enrollments": enrollments}


@router.post(
    "",
    status_code=201,
    response_model=ParticipantOut,
    dependencies=[Depends(require_write)],
    summary="Register a participant",
    description="The code must be new (409 otherwise). The database checks the rest: birth year, sex, hand and dates.",
)
def create_participant(body: ParticipantIn, response: Response, db: WriteDb) -> dict[str, Any]:
    row = db.execute(
        f"""INSERT INTO lab.participant (code, birth_year, sex, dominant_hand, consent_signed_on)
            VALUES (%(code)s, %(birth_year)s, %(sex)s, %(dominant_hand)s, %(consent_signed_on)s)
            RETURNING {COLUMNS}""",
        body.model_dump(),
    ).fetchone()
    assert row is not None
    response.headers["Location"] = f"/participants/{row['code']}"
    return row
