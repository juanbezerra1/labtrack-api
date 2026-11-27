"""Sessions: one visit of one participant to the lab, in a room, with devices booked.

Which rules live where
  * The database refuses: a room used twice at once (EXCLUDE), a visit number used twice, a session before the
    consent or after the withdrawal (trigger), a participant who is not enrolled (foreign key).
  * This module checks what a constraint cannot see, because it compares a row with other rows or with a
    calendar: the researcher was employed that day, no device was retired, and visit n+1 comes after visit n.
    These are the same rules `labtrack check` verifies afterwards (researcher_not_employed,
    device_used_after_retirement, visits_out_of_order); here they are refused before the row exists.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime

from ..auth import require_read, require_write
from ..db import Conn, ReadDb, Where, WriteDb, snapshot
from ..errors import Problem, ProblemError, not_found
from ..models import ROOM, CompleteIn, SessionDetail, SessionIn, SessionPatch, SessionRow, SessionStatus
from ..pagination import CursorParam, Limit, Page, decode_cursor, page_of
from .recordings import insert_recording

router = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=[Depends(require_read)])

SessionId = Annotated[int, Path(ge=1, le=9_223_372_036_854_775_807, description="The session number.")]
LAB_TIME_ZONE = "America/Sao_Paulo"  # the lab's calendar: "the day of a session" means the day there

NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": Problem, "description": "There is no such session."}}
REFUSED: dict[int | str, dict[str, Any]] = {
    409: {
        "model": Problem,
        "description": "The data conflicts with the current state: a room or a visit already taken.",
    },
    422: {"model": Problem, "description": "The request is not valid, or the data breaks a rule of the lab."},
}

SESSION_SQL = """
SELECT s.session_id, st.code AS study_code, p.code AS participant_code, e.group_label, s.visit_no,
       s.researcher_id, r.full_name AS researcher, s.room, s.starts_at, s.ends_at, s.duration_min, s.status,
       s.protocol_version, s.notes, s.created_at, s.updated_at
FROM lab.session AS s
JOIN lab.study       AS st USING (study_id)
JOIN lab.participant AS p  USING (participant_id)
JOIN lab.enrollment  AS e  USING (study_id, participant_id)
JOIN lab.researcher  AS r  USING (researcher_id)
WHERE s.session_id = %s
"""

DEVICES_SQL = """
SELECT d.device_id, d.kind, d.model, d.serial_no
FROM lab.session_device AS sd JOIN lab.device AS d USING (device_id)
WHERE sd.session_id = %s
ORDER BY d.device_id
"""

RECORDINGS_SQL = """
SELECT rec.recording_id, rec.device_id, rec.modality, rec.block_no, rec.recorded_at, rec.duration_s, rec.qc,
       v.n_trials, v.n_valid_trials, v.valid_pct
FROM lab.recording AS rec JOIN lab.v_recording_summary AS v USING (recording_id)
WHERE rec.session_id = %s
ORDER BY rec.modality, rec.block_no
"""


def fetch_session(db: Conn, session_id: int) -> dict[str, Any] | None:
    """A session with its devices and recordings, read in one transaction so the three parts agree."""
    with snapshot(db):
        session = db.execute(SESSION_SQL, (session_id,)).fetchone()
        if session is None:
            return None
        devices = db.execute(DEVICES_SQL, (session_id,)).fetchall()
        recordings = db.execute(RECORDINGS_SQL, (session_id,)).fetchall()
    return {**session, "devices": devices, "recordings": recordings}


@router.get("", response_model=Page[SessionRow], summary="List sessions, newest first, with filters")
def list_sessions(
    db: ReadDb,
    limit: Limit = 50,
    cursor: CursorParam = None,
    study: Annotated[str | None, Query(max_length=20, description="Study code, such as FFB-01.")] = None,
    participant: Annotated[str | None, Query(max_length=20, description="Participant code, such as P0042.")] = None,
    status: Annotated[SessionStatus | None, Query(description="Only this status.")] = None,
    room: Annotated[str | None, Query(pattern=ROOM, description="Only this room, such as R03.")] = None,
    starts_from: Annotated[
        AwareDatetime | None,
        Query(description="Only sessions that start at or after this moment. Needs a UTC offset; write + as %2B."),
    ] = None,
    starts_to: Annotated[
        AwareDatetime | None, Query(description="Only sessions that start before this moment (same format).")
    ] = None,
) -> dict[str, Any]:
    where = Where()
    for column, value in (("study_code", study), ("participant_code", participant), ("status", status), ("room", room)):
        if value is not None:
            where.add(f"{column} = %({column})s", **{column: value})
    if starts_from is not None:
        where.add("starts_at >= %(starts_from)s", starts_from=starts_from)
    if starts_to is not None:
        where.add("starts_at < %(starts_to)s", starts_to=starts_to)
    if cursor is not None:
        after_starts, after_id = decode_cursor(cursor, [datetime.fromisoformat, int])
        # Row comparison: "(starts_at, session_id) < (a, b)" is "earlier, or the same moment with a lower id".
        where.add(
            "(starts_at, session_id) < (%(after_starts)s, %(after_id)s)", after_starts=after_starts, after_id=after_id
        )
    rows = db.execute(
        f"""SELECT session_id, study_code, participant_code, group_label, visit_no, researcher, room,
                   starts_at, ends_at, duration_min, status
            FROM lab.v_session_detail
            {where.sql()}
            ORDER BY starts_at DESC, session_id DESC
            LIMIT %(limit)s""",
        {**where.params, "limit": limit + 1},
    ).fetchall()
    return page_of(rows, limit, lambda r: [r["starts_at"], r["session_id"]])


@router.get(
    "/{session_id}",
    response_model=SessionDetail,
    responses=NOT_FOUND,
    summary="One session, with devices and recordings",
)
def get_session(session_id: SessionId, db: ReadDb) -> dict[str, Any]:
    session = fetch_session(db, session_id)
    if session is None:
        raise not_found("session", session_id)
    return session


@router.post(
    "",
    status_code=201,
    response_model=SessionDetail,
    dependencies=[Depends(require_write)],
    responses=REFUSED,
    summary="Schedule a session",
    description=(
        "Books a room and devices for a visit. Refused with 409 when the room is taken at that time or the visit "
        "number exists, and with 422 when the participant is not enrolled, the session is outside the consent, "
        "enrollment or study dates, the researcher was not employed that day, a device was retired, or the visit "
        "would start before an earlier visit."
    ),
)
def create_session(body: SessionIn, response: Response, db: WriteDb) -> dict[str, Any]:
    with db.transaction():
        ref = db.execute(
            """SELECT st.study_id, p.participant_id, e.group_label IS NOT NULL AS enrolled,
                      (%(starts)s::timestamptz AT TIME ZONE %(zone)s)::date AS day
               FROM lab.study AS st
               CROSS JOIN lab.participant AS p
               LEFT JOIN lab.enrollment AS e ON e.study_id = st.study_id AND e.participant_id = p.participant_id
               WHERE st.code = %(study)s AND p.code = %(participant)s""",
            {
                "starts": body.starts_at,
                "zone": LAB_TIME_ZONE,
                "study": body.study_code,
                "participant": body.participant_code,
            },
        ).fetchone()
        if ref is None:
            known = db.execute("SELECT 1 FROM lab.study WHERE code = %s", (body.study_code,)).fetchone()
            if known is None:
                raise ProblemError(
                    422, "unknown-study", "That study does not exist", f"There is no study {body.study_code}."
                )
            raise ProblemError(
                422,
                "unknown-participant",
                "That participant does not exist",
                f"There is no participant {body.participant_code}.",
            )
        if not ref["enrolled"]:
            raise ProblemError(
                422,
                "not-enrolled",
                "The participant is not enrolled in this study",
                f"{body.participant_code} is not enrolled in {body.study_code}; "
                f"POST /studies/{body.study_code}/enrollments first.",
            )
        day = ref["day"]

        # Two requests for the same participant must not both pass the visit-order check below and then both insert:
        # the row lock makes the second wait until the first has committed.
        db.execute("SELECT 1 FROM lab.participant WHERE participant_id = %s FOR UPDATE", (ref["participant_id"],))

        researcher = db.execute(
            "SELECT full_name, hired_on, left_on FROM lab.researcher WHERE researcher_id = %s", (body.researcher_id,)
        ).fetchone()
        if researcher is None:
            raise ProblemError(
                422,
                "unknown-researcher",
                "That researcher does not exist",
                f"There is no researcher {body.researcher_id}.",
            )
        if day < researcher["hired_on"] or (researcher["left_on"] is not None and day >= researcher["left_on"]):
            until = researcher["left_on"] or "today"
            raise ProblemError(
                422,
                "researcher-not-employed",
                "The researcher was not employed on the day of the session",
                f"{researcher['full_name']} worked in the lab from {researcher['hired_on']} until {until}; "
                f"the session is on {day}.",
            )

        devices = db.execute(
            "SELECT device_id, serial_no, retired_on FROM lab.device WHERE device_id = ANY(%s)", (body.device_ids,)
        ).fetchall()
        missing = sorted(set(body.device_ids) - {d["device_id"] for d in devices})
        if missing:
            raise ProblemError(
                422,
                "unknown-device",
                "A device of the list does not exist",
                f"There is no device {', '.join(map(str, missing))}.",
            )
        for device in devices:
            if device["retired_on"] is not None and day >= device["retired_on"]:
                raise ProblemError(
                    422,
                    "device-retired",
                    "A device was already retired",
                    f"Device {device['serial_no']} was retired on {device['retired_on']}; the session is on {day}.",
                )

        clash = db.execute(
            """SELECT visit_no, starts_at FROM lab.session
               WHERE study_id = %(study_id)s AND participant_id = %(participant_id)s
                 AND status IN ('scheduled', 'completed')
                 AND ((visit_no < %(visit)s AND starts_at >= %(starts)s)
                   OR (visit_no > %(visit)s AND starts_at <= %(starts)s))
               ORDER BY visit_no LIMIT 1""",
            {
                "study_id": ref["study_id"],
                "participant_id": ref["participant_id"],
                "visit": body.visit_no,
                "starts": body.starts_at,
            },
        ).fetchone()
        if clash is not None:
            order = "after" if clash["visit_no"] < body.visit_no else "before"
            raise ProblemError(
                422,
                "visit-out-of-order",
                "Visits must follow each other in time",
                f"Visit {body.visit_no} must start {order} visit {clash['visit_no']}, "
                f"which starts at {clash['starts_at'].isoformat()}.",
            )

        created = db.execute(
            """INSERT INTO lab.session (study_id, participant_id, researcher_id, visit_no, room, starts_at, ends_at,
                                        protocol_version, notes)
               VALUES (%(study_id)s, %(participant_id)s, %(researcher_id)s, %(visit_no)s, %(room)s, %(starts_at)s,
                       %(ends_at)s, %(protocol_version)s, %(notes)s)
               RETURNING session_id""",
            {
                "study_id": ref["study_id"],
                "participant_id": ref["participant_id"],
                "researcher_id": body.researcher_id,
                "visit_no": body.visit_no,
                "room": body.room,
                "starts_at": body.starts_at,
                "ends_at": body.ends_at,
                "protocol_version": body.protocol_version,
                "notes": Jsonb(body.notes),
            },
        ).fetchone()
        assert created is not None
        session_id = created["session_id"]
        # unnest turns the list of device ids into rows: one INSERT, however many devices.
        db.execute(
            "INSERT INTO lab.session_device (session_id, device_id) SELECT %s, unnest(%s::int[])",
            (session_id, body.device_ids),
        )
    response.headers["Location"] = f"/sessions/{session_id}"
    session = fetch_session(db, session_id)
    assert session is not None
    return session


def _locked(db: Conn, session_id: int) -> dict[str, Any]:
    """The session row, locked until the end of the transaction; 404 if there is none."""
    row = db.execute(
        "SELECT session_id, status, starts_at, ends_at FROM lab.session WHERE session_id = %s FOR UPDATE", (session_id,)
    ).fetchone()
    if row is None:
        raise not_found("session", session_id)
    return row


def _must_be_scheduled(session: dict[str, Any]) -> None:
    if session["status"] != "scheduled":
        raise ProblemError(
            409,
            "invalid-transition",
            "Only a scheduled session can change status",
            f"Session {session['session_id']} is {session['status']}.",
        )


@router.patch(
    "/{session_id}",
    response_model=SessionDetail,
    dependencies=[Depends(require_write)],
    responses={**NOT_FOUND, **REFUSED},
    summary="Cancel a session, or mark that the participant did not come",
)
def update_session(session_id: SessionId, body: SessionPatch, db: WriteDb) -> dict[str, Any]:
    with db.transaction():
        _must_be_scheduled(_locked(db, session_id))
        db.execute("UPDATE lab.session SET status = %s WHERE session_id = %s", (body.status, session_id))
    session = fetch_session(db, session_id)
    assert session is not None
    return session


@router.post(
    "/{session_id}/complete",
    response_model=SessionDetail,
    dependencies=[Depends(require_write)],
    responses={**NOT_FOUND, **REFUSED},
    summary="Complete a session by delivering its recordings",
    description=(
        "A completed session has at least one recording, and a recording only exists for a completed session, so "
        "both happen in one transaction: the recordings are stored and the status changes together, or nothing does."
    ),
)
def complete_session(session_id: SessionId, body: CompleteIn, db: WriteDb) -> dict[str, Any]:
    with db.transaction():
        session = _locked(db, session_id)
        _must_be_scheduled(session)
        for recording in body.recordings:
            insert_recording(db, session, recording)
        db.execute("UPDATE lab.session SET status = 'completed' WHERE session_id = %s", (session_id,))
    done = fetch_session(db, session_id)
    assert done is not None
    return done
