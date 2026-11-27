"""Two reports the lab asks for, read straight from what labtrack-db already computes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from ..auth import require_read
from ..db import ReadDb
from ..models import ThroughputRow, UncalibratedRow

router = APIRouter(prefix="/reports", tags=["reports"], dependencies=[Depends(require_read)])


@router.get(
    "/monthly-throughput",
    response_model=list[ThroughputRow],
    summary="Sessions, recordings and hours recorded per month and study",
    description=(
        "Read from the materialized view lab.mv_monthly_throughput. A materialized view stores its result: it is as "
        "fresh as the last REFRESH MATERIALIZED VIEW, which the API does not run (its database role is not the "
        "view's owner). `labtrack seed` refreshes it; a nightly job would, in a real lab."
    ),
)
def monthly_throughput(
    db: ReadDb, study: Annotated[str | None, Query(max_length=20, description="Only this study code.")] = None
) -> list[dict[str, Any]]:
    where = "WHERE study_code = %(study)s" if study is not None else ""
    return db.execute(
        f"""SELECT month, study_code, sessions_completed, sessions_missed, recordings, hours_recorded
            FROM lab.mv_monthly_throughput {where}
            ORDER BY month, study_code""",
        {"study": study},
    ).fetchall()


@router.get(
    "/uncalibrated-recordings",
    response_model=list[UncalibratedRow],
    summary="Devices that made recordings on days no passed calibration covered",
    description=(
        "A data-quality finding, not an error: no constraint can know a device's calibration state at the time of "
        "a recording. Uses the flag device_calibrated of the star-schema view bi.fact_recording."
    ),
)
def uncalibrated_recordings(db: ReadDb) -> list[dict[str, Any]]:
    return db.execute(
        """SELECT d.device_id, d.serial_no, d.kind, count(*) AS recordings,
                  min(f.date_key) AS first_day, max(f.date_key) AS last_day
           FROM bi.fact_recording AS f JOIN lab.device AS d ON d.device_id = f.device_key
           WHERE NOT f.device_calibrated
           GROUP BY d.device_id
           ORDER BY recordings DESC, d.serial_no"""
    ).fetchall()
