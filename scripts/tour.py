"""A guided tour of the API: register a participant, book a session, complete it, and store trials.

    py scripts/tour.py                                        (Windows)
    python3 scripts/tour.py --url http://localhost:8000 --key YOUR-KEY

It needs only the standard library, so it runs before you install anything, and it uses the same requests
you would send by hand. It WRITES to the database: run it against a copy (the one that docker-compose.yml starts
is fine). Each run registers two new participants, P9001 and P9002 or the next free codes.

The key comes from --key, or from the environment variable LABTRACK_API_KEY, and must be a write key.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta
from typing import Any

Json = Any


class Surprise(Exception):
    """The API answered something the tour did not expect."""


class Api:
    def __init__(self, base_url: str, key: str | None) -> None:
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.requests = 0

    def call(self, method: str, path: str, body: Json = None) -> tuple[int, Json]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if self.key:
            request.add_header("X-API-Key", self.key)
        self.requests += 1
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")

    def expect(self, status: int, method: str, path: str, body: Json = None) -> Json:
        got, answer = self.call(method, path, body)
        if got != status:
            raise Surprise(
                f"{method} {path} answered {got}, the tour expected {status}:\n{json.dumps(answer, indent=2)}"
            )
        return answer


COUNTER = 0
LABELS = ("biceps_L", "triceps_L", "biceps_R", "triceps_R")


def feature(channel_no: int, name: str, value: float) -> dict[str, Any]:
    return {"channel_no": channel_no, "feature": name, "value": value}


def step(method: str, path: str, status: int, note: str) -> None:
    global COUNTER
    COUNTER += 1
    print(f"{COUNTER:2}. {method:<5} {path:<38} {status}  {note}")


def register(api: Api, study: str, today: date) -> str:
    """Register a participant under the first free code P9001, P9002... and enroll them in the study."""
    for number in range(9001, 9100):
        code = f"P{number}"
        body = {
            "code": code, "birth_year": 1990, "sex": "F", "dominant_hand": "right",
            "consent_signed_on": (today - timedelta(days=30)).isoformat(),
        }  # fmt: skip
        status, answer = api.call("POST", "/participants", body)
        if status == 201:
            step("POST", "/participants", 201, f"registered {code}")
            enrollment = {
                "participant_code": code,
                "group_label": "control",
                "enrolled_on": (today - timedelta(days=25)).isoformat(),
            }
            api.expect(201, "POST", f"/studies/{study}/enrollments", enrollment)
            step("POST", f"/studies/{study}/enrollments", 201, f"{code} joined {study}")
            return code
        if status != 409:
            raise Surprise(f"POST /participants answered {status}:\n{json.dumps(answer, indent=2)}")
    raise Surprise("the codes P9001 to P9099 are all taken")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A guided tour of the labtrack API (writes to the database).")
    ap.add_argument("--url", default="http://127.0.0.1:8000", help="where the API listens (default %(default)s)")
    ap.add_argument("--key", default=os.environ.get("LABTRACK_API_KEY"), help="a write key (or set LABTRACK_API_KEY)")
    args = ap.parse_args(argv)
    api = Api(args.url, args.key)
    today = date.today()

    try:
        health = api.expect(200, "GET", "/health")
        step("GET", "/health", 200, f"{health['status']}, database {health['database']}")

        studies = api.expect(200, "GET", "/studies")
        open_studies = [s for s in studies if s["ended_on"] is None]
        if not open_studies:
            raise Surprise("every study has ended; the tour needs one that is still open to enroll someone")
        study = open_studies[0]["code"]
        step("GET", "/studies", 200, f"{len(studies)} studies; the tour uses {study}")

        first = register(api, study, today)
        second = register(api, study, today)

        first_day = today + timedelta(days=7)
        researchers = api.expect(200, "GET", f"/researchers?employed_on={first_day}&limit=1")["items"]
        devices = [
            d
            for d in api.expect(200, "GET", "/devices?kind=emg_amplifier")["items"]
            if d["calibration_status"] != "retired"
        ]
        known = api.expect(200, "GET", "/sessions?limit=1")["items"]
        if not (researchers and devices and known):
            raise Surprise("the database has no researcher, EMG amplifier or session to copy from: is it seeded?")
        researcher, device, room = researchers[0], devices[0], known[0]["room"]
        step(
            "GET",
            "/researchers /devices /sessions",
            200,
            f"{researcher['full_name']}, {device['serial_no']}, room {room}",
        )

        booked: dict[str, Any] = {}
        for offset in range(10):  # a room that is taken that day is not a failure of the tour: try the next day
            day = first_day + timedelta(days=offset)
            body = {
                "study_code": study, "participant_code": first, "researcher_id": researcher["researcher_id"],
                "visit_no": 1, "room": room, "starts_at": f"{day}T09:00:00-03:00", "ends_at": f"{day}T10:30:00-03:00",
                "protocol_version": "v2", "device_ids": [device["device_id"]], "notes": {"booked_by": "tour.py"},
            }  # fmt: skip
            status, answer = api.call("POST", "/sessions", body)
            if status == 201:
                booked, the_body = answer, body
                step("POST", "/sessions", 201, f"session {answer['session_id']}: {first}, {room}, {day} 09:00-10:30")
                break
            if answer.get("type") != "urn:labtrack-api:problem:room-already-booked":
                raise Surprise(f"POST /sessions answered {status}:\n{json.dumps(answer, indent=2)}")
        if not booked:
            raise Surprise(f"room {room} is booked on ten days in a row; pick another database")
        session_id = booked["session_id"]

        # The same room at the same moment for someone else: the database refuses, the API explains.
        status, refusal = api.call("POST", "/sessions", the_body | {"participant_code": second})
        if status != 409:
            raise Surprise(f"the second booking should have been refused with 409, not {status}")
        step("POST", "/sessions", 409, refusal["type"].rsplit(":", 1)[1] + " (on purpose)")
        print(f"      {refusal['title']}; constraint {refusal['constraint']}")

        recording = {
            "device_id": device["device_id"],
            "modality": "emg",
            "block_no": 1,
            "sampling_rate_hz": 2000,
            "recorded_at": f"{day}T09:05:00-03:00",
            "duration_s": 60.0,
            "size_bytes": 1_000_000,
            "sha256": hashlib.sha256(os.urandom(16)).hexdigest(),
            "storage_uri": f"s3://lab-data/tour/{first}_v1_emg.edf",
            "channels": [{"label": label, "unit": "uV"} for label in LABELS],
        }
        done = api.expect(200, "POST", f"/sessions/{session_id}/complete", {"recordings": [recording]})
        recording_id = done["recordings"][0]["recording_id"]
        step("POST", f"/sessions/{session_id}/complete", 200, f"status {done['status']}, recording {recording_id}")

        trials = [
            {
                "trial_no": 1, "condition": "hold_20_fb", "onset_s": 2.0, "duration_s": 6.0,
                "features": [feature(1, "rms", 12.5), feature(2, "rms", 11.0)],
            },
            {
                "trial_no": 2, "condition": "hold_20_fb", "onset_s": 12.0, "duration_s": 6.0,
                "valid": False, "reject_reason": "movement artefact", "features": [],
            },
            {
                "trial_no": 3, "condition": "hold_20_nofb", "onset_s": 22.0, "duration_s": 6.0,
                "features": [feature(1, "rms", 14.25), feature(1, "mnf", 85.5)],
            },
        ]  # fmt: skip
        created = api.expect(201, "POST", f"/recordings/{recording_id}/trials", {"trials": trials})
        step(
            "POST",
            f"/recordings/{recording_id}/trials",
            201,
            f"{created['trials_created']} trials, {created['features_created']} values",
        )

        # Trial 3 ends at 28 s; a trial that ends after the 60 s recording is refused, and nothing of the batch is kept.
        late = {"trial_no": 4, "condition": "hold_20_fb", "onset_s": 58.0, "duration_s": 6.0, "features": []}
        status, refusal = api.call("POST", f"/recordings/{recording_id}/trials", {"trials": [late]})
        if status != 422:
            raise Surprise(f"a trial beyond the recording should be a 422, not {status}")
        step("POST", f"/recordings/{recording_id}/trials", 422, refusal["type"].rsplit(":", 1)[1] + " (on purpose)")
        print(f"      {refusal['detail']}")

        listed = api.expect(200, "GET", f"/recordings/{recording_id}/trials?include_features=true")["items"]
        step(
            "GET",
            f"/recordings/{recording_id}/trials",
            200,
            f"{len(listed)} trials, {sum(len(t['features']) for t in listed)} values",
        )

        api.expect(200, "PATCH", f"/recordings/{recording_id}", {"qc": "passed"})
        summary = api.expect(200, "GET", f"/recordings/{recording_id}")
        valid = f"{summary['n_valid_trials']} of {summary['n_trials']} trials valid ({summary['valid_pct']} %)"
        step("PATCH", f"/recordings/{recording_id}", 200, f"qc {summary['qc']}; {valid}")
    except Surprise as surprise:
        print(f"\nThe tour stopped:\n{surprise}", file=sys.stderr)
        return 1
    except urllib.error.URLError as error:
        print(
            f"\nCould not reach {args.url}: {error.reason}\nIs the server running? (py -m labtrack_api)",
            file=sys.stderr,
        )
        return 1
    print(f"\nThe tour is over: {api.requests} requests, nothing unexpected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
