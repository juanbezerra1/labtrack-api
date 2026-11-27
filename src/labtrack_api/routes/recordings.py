"""Recordings (one file from one device in one session), their channels, trials and feature values.

The rules in this module are the ones `labtrack check` finds broken when they are not kept: a recording starts
while its session runs (recording_outside_session), a trial ends before its recording does
(trial_beyond_recording), a feature belongs to the recording's modality (feature_of_wrong_modality) and to a
channel the recording has (feature_for_missing_channel). A recording has exactly as many channel rows as
n_channels because n_channels is not sent: it is the length of the `channels` list.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response

from ..auth import require_read, require_write
from ..db import Conn, ReadDb, WriteDb, snapshot
from ..errors import Problem, ProblemError, not_found
from ..models import QcPatch, RecordingDetail, RecordingIn, TrialOut, TrialsCreated, TrialsIn
from ..pagination import CursorParam, Limit, Page, decode_cursor, page_of

router = APIRouter(tags=["recordings"], dependencies=[Depends(require_read)])

BIGINT_MAX = 9_223_372_036_854_775_807
RecordingId = Annotated[int, Path(ge=1, le=BIGINT_MAX, description="The recording number.")]
SessionId = Annotated[int, Path(ge=1, le=BIGINT_MAX, description="The session number.")]
MAX_TRIALS_WITH_FEATURES = 50

NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": Problem, "description": "There is no such recording."}}
REFUSED: dict[int | str, dict[str, Any]] = {
    409: {
        "model": Problem,
        "description": "The data conflicts with what is stored: a block, a file or a trial number.",
    },
    422: {"model": Problem, "description": "The request is not valid, or the data breaks a rule of the lab."},
}

RECORDING_SQL = """
SELECT rec.recording_id, rec.session_id, rec.device_id, d.serial_no AS device_serial, rec.modality, rec.block_no,
       rec.sampling_rate_hz, rec.n_channels, rec.recorded_at, rec.duration_s, rec.size_bytes, rec.sha256,
       rec.storage_uri, rec.qc, v.n_trials, v.n_valid_trials, v.valid_pct, f.device_calibrated
FROM lab.recording AS rec
JOIN lab.device AS d USING (device_id)
JOIN lab.v_recording_summary AS v USING (recording_id)
JOIN bi.fact_recording AS f ON f.recording_key = rec.recording_id
WHERE rec.recording_id = %s
"""

INSERT_RECORDING = """
INSERT INTO lab.recording (session_id, device_id, modality, block_no, sampling_rate_hz, n_channels, recorded_at,
                           duration_s, size_bytes, sha256, storage_uri)
VALUES (%(session_id)s, %(device_id)s, %(modality)s, %(block_no)s, %(rate)s, %(n_channels)s, %(recorded_at)s,
        %(duration_s)s, %(size_bytes)s, %(sha256)s, %(storage_uri)s)
RETURNING recording_id
"""


def fetch_recording(db: Conn, recording_id: int) -> dict[str, Any] | None:
    with snapshot(db):
        recording = db.execute(RECORDING_SQL, (recording_id,)).fetchone()
        if recording is None:
            return None
        channels = db.execute(
            "SELECT channel_no, label, unit FROM lab.channel WHERE recording_id = %s ORDER BY channel_no",
            (recording_id,),
        ).fetchall()
    return {**recording, "channels": channels}


def _utc(moment: datetime) -> str:
    """A moment the way the API shows every time: UTC, with a Z."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def insert_recording(db: Conn, session: dict[str, Any], recording: RecordingIn) -> int:
    """Store a recording and its channels for a session row that is already locked. Returns the new id."""
    if not session["starts_at"] <= recording.recorded_at < session["ends_at"]:
        raise ProblemError(
            422,
            "recording-outside-session",
            "The recording did not start during the session",
            f"recorded_at is {_utc(recording.recorded_at)}; session {session['session_id']} runs from "
            f"{_utc(session['starts_at'])} (included) to {_utc(session['ends_at'])} (not included).",
        )
    created = db.execute(
        INSERT_RECORDING,
        {
            "session_id": session["session_id"],
            "device_id": recording.device_id,
            "modality": recording.modality,
            "block_no": recording.block_no,
            "rate": recording.sampling_rate_hz,
            "n_channels": len(recording.channels),
            "recorded_at": recording.recorded_at,
            "duration_s": recording.duration_s,
            "size_bytes": recording.size_bytes,
            "sha256": recording.sha256,
            "storage_uri": recording.storage_uri,
        },
    ).fetchone()
    assert created is not None
    recording_id = int(created["recording_id"])
    db.execute(
        """INSERT INTO lab.channel (recording_id, channel_no, label, unit)
           SELECT %s, c.channel_no, c.label, c.unit
           FROM unnest(%s::int[], %s::text[], %s::text[]) AS c(channel_no, label, unit)""",
        (
            recording_id,
            list(range(1, len(recording.channels) + 1)),
            [c.label for c in recording.channels],
            [c.unit for c in recording.channels],
        ),
    )
    return recording_id


@router.get("/recordings/{recording_id}", response_model=RecordingDetail, responses=NOT_FOUND, summary="One recording")
def get_recording(recording_id: RecordingId, db: ReadDb) -> dict[str, Any]:
    recording = fetch_recording(db, recording_id)
    if recording is None:
        raise not_found("recording", recording_id)
    return recording


@router.post(
    "/sessions/{session_id}/recordings",
    status_code=201,
    response_model=RecordingDetail,
    dependencies=[Depends(require_write)],
    responses={**REFUSED, 404: {"model": Problem, "description": "There is no such session."}},
    summary="Add a recording to a completed session",
    description="To deliver the first recordings of a scheduled session, use POST /sessions/{id}/complete instead.",
)
def add_recording(session_id: SessionId, body: RecordingIn, response: Response, db: WriteDb) -> dict[str, Any]:
    with db.transaction():
        session = db.execute(
            "SELECT session_id, status, starts_at, ends_at FROM lab.session WHERE session_id = %s FOR SHARE",
            (session_id,),
        ).fetchone()
        if session is None:
            raise not_found("session", session_id)
        if session["status"] != "completed":
            raise ProblemError(
                409,
                "session-not-completed",
                "Recordings belong to completed sessions",
                f"Session {session_id} is {session['status']}.",
            )
        recording_id = insert_recording(db, session, body)
    response.headers["Location"] = f"/recordings/{recording_id}"
    recording = fetch_recording(db, recording_id)
    assert recording is not None
    return recording


@router.patch(
    "/recordings/{recording_id}",
    response_model=RecordingDetail,
    dependencies=[Depends(require_write)],
    responses=NOT_FOUND,
    summary="Set the quality-control result of a recording",
)
def set_qc(recording_id: RecordingId, body: QcPatch, db: WriteDb) -> dict[str, Any]:
    changed = db.execute("UPDATE lab.recording SET qc = %s WHERE recording_id = %s", (body.qc, recording_id))
    if changed.rowcount == 0:
        raise not_found("recording", recording_id)
    recording = fetch_recording(db, recording_id)
    assert recording is not None
    return recording


@router.get(
    "/recordings/{recording_id}/trials",
    response_model=Page[TrialOut],
    responses={**NOT_FOUND, 422: {"model": Problem, "description": "The query is not valid."}},
    summary="The trials of a recording, in order, optionally with their feature values",
)
def list_trials(
    recording_id: RecordingId,
    db: ReadDb,
    limit: Limit = 50,
    cursor: CursorParam = None,
    valid: Annotated[bool | None, Query(description="Only valid trials (true) or only rejected ones (false).")] = None,
    condition: Annotated[str | None, Query(max_length=60, description="Only this experimental condition.")] = None,
    include_features: Annotated[
        bool,
        Query(description=f"Add the feature values of each trial. Then limit is at most {MAX_TRIALS_WITH_FEATURES}."),
    ] = False,
) -> dict[str, Any]:
    if include_features and limit > MAX_TRIALS_WITH_FEATURES:
        raise ProblemError(
            422,
            "limit-too-large",
            "Too many trials for one page with features",
            f"With include_features=true, limit is at most {MAX_TRIALS_WITH_FEATURES}; use next_cursor to go on.",
        )
    conditions = ["t.recording_id = %(recording)s"]
    params: dict[str, Any] = {"recording": recording_id, "limit": limit + 1}
    if valid is not None:
        conditions.append("t.valid = %(valid)s")
        params["valid"] = valid
    if condition is not None:
        conditions.append("t.condition = %(condition)s")
        params["condition"] = condition
    if cursor is not None:
        (after,) = decode_cursor(cursor, [int])
        conditions.append("t.trial_no > %(after)s")
        params["after"] = after
    with snapshot(db):
        if db.execute("SELECT 1 FROM lab.recording WHERE recording_id = %s", (recording_id,)).fetchone() is None:
            raise not_found("recording", recording_id)
        rows = db.execute(
            f"""SELECT t.trial_id, t.trial_no, t.condition, t.onset_s, t.duration_s, t.valid, t.reject_reason
                FROM lab.trial AS t
                WHERE {" AND ".join(conditions)}
                ORDER BY t.trial_no
                LIMIT %(limit)s""",
            params,
        ).fetchall()
        if include_features:
            ids = [r["trial_id"] for r in rows[:limit]]
            values = db.execute(
                """SELECT tf.trial_id, tf.channel_no, fd.name AS feature, fd.unit, tf.value
                   FROM lab.trial_feature AS tf JOIN lab.feature_def AS fd USING (feature_id)
                   WHERE tf.trial_id = ANY(%s)
                   ORDER BY tf.trial_id, tf.channel_no, tf.feature_id""",
                (ids,),
            ).fetchall()
            by_trial: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
            for v in values:
                by_trial[v["trial_id"]].append({k: v[k] for k in ("channel_no", "feature", "unit", "value")})
            for r in rows[:limit]:
                r["features"] = by_trial[r["trial_id"]]
    return page_of(rows, limit, lambda r: [r["trial_no"]])


@router.post(
    "/recordings/{recording_id}/trials",
    status_code=201,
    response_model=TrialsCreated,
    dependencies=[Depends(require_write)],
    responses={**REFUSED, **NOT_FOUND},
    summary="Add trials, with their feature values, to a recording",
    description=(
        "All or nothing: one bad trial and none is stored. A feature is named as in lab.feature_def and must belong "
        "to the recording's modality; its channel_no must be one of the recording's channels; a trial must end before "
        "the recording does."
    ),
)
def add_trials(recording_id: RecordingId, body: TrialsIn, response: Response, db: WriteDb) -> dict[str, Any]:
    with db.transaction():
        recording = db.execute(
            """SELECT recording_id, modality, n_channels, duration_s
               FROM lab.recording WHERE recording_id = %s FOR SHARE""",
            (recording_id,),
        ).fetchone()
        if recording is None:
            raise not_found("recording", recording_id)
        names = {
            r["name"]: r["feature_id"]
            for r in db.execute(
                "SELECT name, feature_id FROM lab.feature_def WHERE modality = %s", (recording["modality"],)
            ).fetchall()
        }
        for trial in body.trials:
            for value in trial.features:
                if value.feature not in names:
                    raise ProblemError(
                        422,
                        "unknown-feature",
                        "A feature does not exist for this modality",
                        f"{value.feature!r} is not a feature of {recording['modality']} recordings; "
                        f"the names are: {', '.join(sorted(names))}.",
                    )
                if value.channel_no > recording["n_channels"]:
                    raise ProblemError(
                        422,
                        "unknown-channel",
                        "A feature refers to a channel the recording does not have",
                        f"Trial {trial.trial_no} has a value for channel {value.channel_no}; the recording has "
                        f"{recording['n_channels']} channels.",
                    )
        trials = body.trials
        stored = db.execute(
            """INSERT INTO lab.trial (recording_id, trial_no, condition, onset_s, duration_s, valid, reject_reason)
               SELECT %(recording)s, t.trial_no, t.condition, t.onset_s, t.duration_s, t.valid, t.reject_reason
               FROM unnest(%(no)s::int[], %(condition)s::text[], %(onset)s::numeric[], %(duration)s::numeric[],
                           %(valid)s::bool[], %(reason)s::text[])
                    AS t(trial_no, condition, onset_s, duration_s, valid, reject_reason)
               RETURNING trial_id, trial_no""",
            {
                "recording": recording_id,
                "no": [t.trial_no for t in trials],
                "condition": [t.condition for t in trials],
                "onset": [t.onset_s for t in trials],
                "duration": [t.duration_s for t in trials],
                "valid": [t.valid for t in trials],
                "reason": [t.reject_reason for t in trials],
            },
        ).fetchall()
        late = db.execute(
            """SELECT trial_no FROM lab.trial
               WHERE trial_id = ANY(%s) AND onset_s + duration_s > %s
               ORDER BY trial_no LIMIT 3""",
            ([r["trial_id"] for r in stored], recording["duration_s"]),
        ).fetchall()
        if late:
            raise ProblemError(
                422,
                "trial-beyond-recording",
                "A trial ends after its recording does",
                f"Trial {', '.join(str(r['trial_no']) for r in late)} ends after {recording['duration_s']} s, "
                "the duration of the recording.",
            )
        id_of = {r["trial_no"]: r["trial_id"] for r in stored}
        flat = [(id_of[t.trial_no], v.channel_no, names[v.feature], v.value) for t in trials for v in t.features]
        if flat:
            db.execute(
                """INSERT INTO lab.trial_feature (trial_id, channel_no, feature_id, value)
                   SELECT * FROM unnest(%s::bigint[], %s::int[], %s::int[], %s::float8[])""",
                ([f[0] for f in flat], [f[1] for f in flat], [f[2] for f in flat], [f[3] for f in flat]),
            )
    response.headers["Location"] = f"/recordings/{recording_id}/trials"
    return {"recording_id": recording_id, "trials_created": len(stored), "features_created": len(flat)}
