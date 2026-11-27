"""Studies and who takes part in them."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response

from ..auth import require_read, require_write
from ..db import ReadDb, Where, WriteDb, snapshot
from ..errors import Problem, ProblemError, not_found
from ..models import EnrollmentIn, Group, Progress, ProgressOut, StudyOut
from ..pagination import CursorParam, Limit, Page, decode_cursor, page_of

router = APIRouter(prefix="/studies", tags=["studies"], dependencies=[Depends(require_read)])

NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": Problem, "description": "There is no such study."}}
Code = Annotated[str, Path(max_length=20, description="The study code, such as FFB-01.", examples=["FFB-01"])]

# One row per study, counting its enrollments by the progress label that lab.v_participant_progress computes.
# LEFT JOIN: a study nobody joined yet still appears, with zeros (count(pp.participant_id) skips the NULLs
# that the outer join makes; FILTER does the same for each label).
STUDY_SQL = """
SELECT st.code, st.title, st.started_on, st.ended_on, st.planned_visits, st.target_n,
       count(pp.participant_id)                            AS enrolled,
       count(*) FILTER (WHERE pp.progress = 'finished')    AS finished,
       count(*) FILTER (WHERE pp.progress = 'in_progress') AS in_progress,
       count(*) FILTER (WHERE pp.progress = 'not_started') AS not_started,
       count(*) FILTER (WHERE pp.progress = 'withdrawn')   AS withdrawn
FROM lab.study AS st
LEFT JOIN lab.v_participant_progress AS pp USING (study_id)
{where}
GROUP BY st.study_id
ORDER BY st.code
"""


@router.get("", response_model=list[StudyOut], summary="List the studies, with how many participants are where")
def list_studies(db: ReadDb) -> list[dict[str, Any]]:
    return db.execute(STUDY_SQL.format(where="")).fetchall()


@router.get("/{code}", response_model=StudyOut, responses=NOT_FOUND, summary="One study")
def get_study(code: Code, db: ReadDb) -> dict[str, Any]:
    row = db.execute(STUDY_SQL.format(where="WHERE st.code = %(code)s"), {"code": code}).fetchone()
    if row is None:
        raise not_found("study", code)
    return row


@router.get(
    "/{code}/participants",
    response_model=Page[ProgressOut],
    responses=NOT_FOUND,
    summary="The participants of a study and how far each one is",
)
def study_participants(
    code: Code,
    db: ReadDb,
    limit: Limit = 50,
    cursor: CursorParam = None,
    group: Annotated[Group | None, Query(description="Only this group.")] = None,
    progress: Annotated[Progress | None, Query(description="Only this progress label.")] = None,
) -> dict[str, Any]:
    where = Where()
    where.add("pp.study_code = %(code)s", code=code)
    if group is not None:
        where.add("pp.group_label = %(group)s", group=group)
    if progress is not None:
        where.add("pp.progress = %(progress)s", progress=progress)
    if cursor is not None:
        (after,) = decode_cursor(cursor, [int])
        where.add("pp.participant_id > %(after)s", after=after)
    query = f"""
        SELECT pp.participant_id, pp.study_code, pp.participant_code, pp.group_label, pp.enrolled_on,
               pp.planned_visits, pp.completed_visits, pp.scheduled_visits, pp.missed_visits,
               pp.last_completed_at, pp.progress
        FROM lab.v_participant_progress AS pp
        {where.sql()}
        ORDER BY pp.participant_id
        LIMIT %(limit)s"""
    with snapshot(db):
        if db.execute("SELECT 1 FROM lab.study WHERE code = %s", (code,)).fetchone() is None:
            raise not_found("study", code)
        rows = db.execute(query, {**where.params, "limit": limit + 1}).fetchall()
    return page_of(rows, limit, lambda r: [r["participant_id"]])


@router.post(
    "/{code}/enrollments",
    status_code=201,
    response_model=ProgressOut,
    dependencies=[Depends(require_write)],
    responses={
        **NOT_FOUND,
        409: {"model": Problem, "description": "The participant is already enrolled in this study."},
        422: {"model": Problem, "description": "The request is not valid, or the participant does not exist."},
    },
    summary="Enroll a participant in a study",
)
def enroll(code: Code, body: EnrollmentIn, response: Response, db: WriteDb) -> dict[str, Any]:
    # INSERT ... SELECT looks the two codes up and inserts in one statement; no row comes back when one is unknown.
    row = db.execute(
        """INSERT INTO lab.enrollment (study_id, participant_id, group_label, enrolled_on)
           SELECT st.study_id, p.participant_id, %(group)s, %(on)s
           FROM lab.study AS st, lab.participant AS p
           WHERE st.code = %(study)s AND p.code = %(participant)s
           RETURNING study_id, participant_id""",
        {"group": body.group_label, "on": body.enrolled_on, "study": code, "participant": body.participant_code},
    ).fetchone()
    if row is None:
        if db.execute("SELECT 1 FROM lab.study WHERE code = %s", (code,)).fetchone() is None:
            raise not_found("study", code)
        raise ProblemError(
            422,
            "unknown-participant",
            "That participant does not exist",
            f"There is no participant {body.participant_code}.",
        )
    progress = db.execute(
        """SELECT pp.study_code, pp.participant_code, pp.group_label, pp.enrolled_on, pp.planned_visits,
                  pp.completed_visits, pp.scheduled_visits, pp.missed_visits, pp.last_completed_at, pp.progress
           FROM lab.v_participant_progress AS pp
           WHERE pp.study_id = %s AND pp.participant_id = %s""",
        (row["study_id"], row["participant_id"]),
    ).fetchone()
    assert progress is not None
    response.headers["Location"] = f"/studies/{code}/participants"
    return progress
