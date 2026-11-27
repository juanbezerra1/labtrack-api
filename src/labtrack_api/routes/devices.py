"""Devices and where their calibration stands."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query

from ..auth import require_read
from ..db import Conn, ReadDb, snapshot
from ..errors import Problem, not_found
from ..models import CalibrationStatus, DeviceDetail, DeviceKind, DeviceList
from .sessions import LAB_TIME_ZONE

router = APIRouter(prefix="/devices", tags=["devices"], dependencies=[Depends(require_read)])

DeviceId = Annotated[int, Path(ge=1, le=2_147_483_647, description="The device number.")]
AsOf = Annotated[
    date | None,
    Query(description="Judge 'overdue' and 'due soon' as of this day. Default: today in the lab's time zone."),
]

STATUS_SQL = """
SELECT device_id, kind, model, serial_no, home_room, last_passed_on, valid_until, calibration_status, days_overdue
FROM lab.v_device_status
{where}
ORDER BY device_id
"""


def lab_today(db: Conn) -> date:
    """Today's date in the lab (not the server's: between 21:00 and midnight in Sao Paulo, UTC is already tomorrow)."""
    row = db.execute("SELECT (now() AT TIME ZONE %s)::date AS today", (LAB_TIME_ZONE,)).fetchone()
    assert row is not None
    today: date = row["today"]
    return today


@router.get("", response_model=DeviceList, summary="The devices, with the state of their calibration")
def list_devices(
    db: ReadDb,
    kind: Annotated[DeviceKind | None, Query(description="Only this kind of device.")] = None,
    calibration_status: Annotated[CalibrationStatus | None, Query(description="Only devices in this state.")] = None,
    as_of: AsOf = None,
) -> dict[str, Any]:
    conditions: list[str] = []
    params: dict[str, Any] = {}
    if kind is not None:
        conditions.append("kind = %(kind)s")
        params["kind"] = kind
    if calibration_status is not None:
        conditions.append("calibration_status = %(status)s")
        params["status"] = calibration_status
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    day = as_of or lab_today(db)
    with snapshot(db, day):  # the view reads "today" from this setting: see lab.reference_date()
        rows = db.execute(STATUS_SQL.format(where=where), params).fetchall()
    return {"as_of": day, "items": rows}


@router.get(
    "/{device_id}",
    response_model=DeviceDetail,
    responses={404: {"model": Problem, "description": "There is no such device."}},
    summary="One device and its calibration history",
)
def get_device(device_id: DeviceId, db: ReadDb, as_of: AsOf = None) -> dict[str, Any]:
    day = as_of or lab_today(db)
    with snapshot(db, day):
        device = db.execute(STATUS_SQL.format(where="WHERE device_id = %(id)s"), {"id": device_id}).fetchone()
        if device is None:
            raise not_found("device", device_id)
        calibrations = db.execute(
            """SELECT c.calibration_id, c.performed_on, c.valid_until, c.passed, r.full_name AS performed_by, c.notes
               FROM lab.calibration AS c JOIN lab.researcher AS r ON r.researcher_id = c.performed_by
               WHERE c.device_id = %s
               ORDER BY c.performed_on DESC""",
            (device_id,),
        ).fetchall()
    return {**device, "as_of": day, "calibrations": calibrations}
