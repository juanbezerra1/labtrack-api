"""Helpers for the tests that change data: a little world of our own in a private copy of the seeded database."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

READ_KEY = "read-key-for-the-tests-0000"
WRITE_KEY = "write-key-for-the-tests-000"

ROOT = Path(__file__).resolve().parents[1]
_scripts: dict[str, ModuleType] = {}


def load_script(name: str) -> ModuleType:
    """Import scripts/<name>.py, which is not a package (the tests of the docs and of the scripts use it)."""
    if name not in _scripts:
        spec = importlib.util.spec_from_file_location(f"scripts_{name}", ROOT / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # dataclasses look their module up here
        spec.loader.exec_module(module)
        _scripts[name] = module
    return _scripts[name]


Resp = Any  # the response class belongs to whichever HTTP client Starlette's TestClient uses


def at(day: str, hm: str = "09:00") -> str:
    """A moment in the lab's time zone (UTC-3, no daylight saving time since 2019), as the API wants it."""
    return f"{day}T{hm}:00-03:00"


def refused(response: Resp, status: int, slug: str) -> dict[str, Any]:
    """Check that the API said no in the standard way (a problem document of this type) and return the document."""
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:labtrack-api:problem:{slug}", body
    return body


class Lab:
    """A study, a researcher and devices of our own (named TST-01, R90 and so on, which the seed never uses).

    Building them with SQL, as the database owner, keeps the tests independent of what the seed happens to contain:
    the seed is a place to copy from, not a thing the tests assert on.
    """

    study = "TST-01"
    room = "R90"

    def __init__(self, dsn: str, client: TestClient) -> None:
        self.dsn, self.client = dsn, client
        self._n = 0
        self.study_id = self.one(
            """INSERT INTO lab.study (code, title, started_on, planned_visits, target_n)
               VALUES ('TST-01', 'A test study', '2026-01-01', 3, 10) RETURNING study_id"""
        )["study_id"]
        self.researcher = self.researcher_named("Test Researcher", "tr@lab.example")
        self.researcher_gone = self.researcher_named("Gone Researcher", "gone@lab.example", "2026-06-30")
        self.emg = self.device("emg_amplifier", "SN-T-EMG", None)
        self.eeg = self.device("eeg_amplifier", "SN-T-EEG", None)
        self.retired = self.device("dynamometer", "SN-T-OLD", "2026-11-01")

    # ---- the database, directly -------------------------------------------------------------
    def connect(self) -> psycopg.Connection[Any]:
        conn = psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row)
        conn.execute("SET TIME ZONE 'UTC'")
        return conn

    def rows(self, query: str, params: Any = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return list(conn.execute(query, params).fetchall())

    def one(self, query: str, params: Any = None) -> dict[str, Any]:
        found = self.rows(query, params)
        assert len(found) == 1, f"expected one row, got {len(found)}"
        return found[0]

    def count(self, table: str, where: str = "true", params: Any = None) -> int:
        return int(self.one(f"SELECT count(*) AS n FROM lab.{table} WHERE {where}", params)["n"])

    def researcher_named(self, name: str, email: str, left_on: str | None = None, hired_on: str = "2025-01-01") -> int:
        return int(
            self.one(
                """INSERT INTO lab.researcher (full_name, role, email, hired_on, left_on)
                   VALUES (%s, 'msc', %s, %s, %s) RETURNING researcher_id""",
                (name, email, hired_on, left_on),
            )["researcher_id"]
        )

    def device(self, kind: str, serial: str, retired_on: str | None = None) -> int:
        return int(
            self.one(
                """INSERT INTO lab.device (kind, model, serial_no, home_room, acquired_on, retired_on)
                   VALUES (%s, 'Test device', %s, 'R90', '2025-01-01', %s) RETURNING device_id""",
                (kind, serial, retired_on),
            )["device_id"]
        )

    # The seeded database already holds sessions, recordings and so on, so "how many are there" must be asked
    # about our own study only; a refused request has to leave exactly this number unchanged.
    _OWN = {
        "session": "lab.session x WHERE x.study_id = %s",
        "session_device": "lab.session_device x JOIN lab.session s USING (session_id) WHERE s.study_id = %s",
        "recording": "lab.recording x JOIN lab.session s USING (session_id) WHERE s.study_id = %s",
        "channel": (
            "lab.channel x JOIN lab.recording r USING (recording_id) JOIN lab.session s USING (session_id)"
            " WHERE s.study_id = %s"
        ),
        "trial": (
            "lab.trial x JOIN lab.recording r USING (recording_id) JOIN lab.session s USING (session_id)"
            " WHERE s.study_id = %s"
        ),
        "trial_feature": (
            "lab.trial_feature x JOIN lab.trial t USING (trial_id) JOIN lab.recording r USING (recording_id)"
            " JOIN lab.session s USING (session_id) WHERE s.study_id = %s"
        ),
    }

    def mine(self, table: str) -> int:
        """How many rows of `table` belong to this lab's own study (TST-01)."""
        return int(self.one(f"SELECT count(*) AS n FROM {self._OWN[table]}", (self.study_id,))["n"])

    def checks(self) -> dict[str, int]:
        """labtrack-db's data-quality checks: how many rows break each rule (all zero in a healthy lab)."""
        from labtrack.checks import run_checks
        from labtrack.db import connect

        with connect(self.dsn) as conn:
            return {check.name: n for check, n in run_checks(conn)}

    # ---- people ------------------------------------------------------------------------------
    @staticmethod
    def participant_body(code: str = "P9001", **over: Any) -> dict[str, Any]:
        return {
            "code": code,
            "birth_year": 1990,
            "sex": "F",
            "dominant_hand": "right",
            "consent_signed_on": "2026-10-01",
        } | over

    def create_participant(self, code: str = "P9001", **over: Any) -> Resp:
        return self.client.post("/participants", json=self.participant_body(code, **over))

    def enroll(self, code: str = "P9001", study: str | None = None, **over: Any) -> Resp:
        body = {"participant_code": code, "group_label": "control", "enrolled_on": "2026-10-05"} | over
        return self.client.post(f"/studies/{study or self.study}/enrollments", json=body)

    def enrolled(self, code: str = "P9001") -> str:
        """A participant who consented on 2026-10-01 and joined TST-01 on 2026-10-05."""
        assert self.create_participant(code).status_code == 201
        assert self.enroll(code).status_code == 201
        return code

    # ---- sessions ----------------------------------------------------------------------------
    def session_body(self, participant: str = "P9001", **over: Any) -> dict[str, Any]:
        return {
            "study_code": self.study,
            "participant_code": participant,
            "researcher_id": self.researcher,
            "visit_no": 1,
            "room": self.room,
            "starts_at": at("2026-12-01"),
            "ends_at": at("2026-12-01", "10:30"),
            "protocol_version": "v2",
            "device_ids": [self.emg],
            "notes": {},
        } | over

    def create_session(self, participant: str = "P9001", **over: Any) -> Resp:
        return self.client.post("/sessions", json=self.session_body(participant, **over))

    def booked(self, participant: str = "P9001", **over: Any) -> int:
        """Enroll the participant if needed and schedule a session; returns its id."""
        if self.count("participant", "code = %s", (participant,)) == 0:
            self.enrolled(participant)
        response = self.create_session(participant, **over)
        assert response.status_code == 201, response.text
        return int(response.json()["session_id"])

    # ---- recordings --------------------------------------------------------------------------
    def recording_body(self, **over: Any) -> dict[str, Any]:
        self._n += 1
        return {
            "device_id": self.emg,
            "modality": "emg",
            "block_no": 1,
            "sampling_rate_hz": 2000,
            "recorded_at": at("2026-12-01", "09:05"),
            "duration_s": 60.0,
            "size_bytes": 1_000_000,
            "sha256": f"{self._n:064x}",
            "storage_uri": f"s3://lab-data/test/{self._n}.edf",
            "channels": [{"label": f"ch{i}", "unit": "uV"} for i in range(1, 5)],
        } | over

    def complete(self, session_id: int, *recordings: dict[str, Any]) -> Resp:
        return self.client.post(
            f"/sessions/{session_id}/complete", json={"recordings": list(recordings) or [self.recording_body()]}
        )

    def completed(self, participant: str = "P9001", **over: Any) -> tuple[int, int]:
        """A completed session with one 4-channel EMG recording: (session id, recording id)."""
        session_id = self.booked(participant, **over)
        response = self.complete(session_id)
        assert response.status_code == 200, response.text
        return session_id, int(response.json()["recordings"][0]["recording_id"])

    def trial(self, no: int = 1, **over: Any) -> dict[str, Any]:
        return {
            "trial_no": no,
            "condition": "hold_20_fb",
            "onset_s": 2.0,
            "duration_s": 6.0,
            "valid": True,
            "features": [{"channel_no": 1, "feature": "rms", "value": 12.5}],
        } | over
