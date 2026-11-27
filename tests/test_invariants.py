"""The API keeps the data healthy.

labtrack-db has twelve data-quality checks, each counting the rows that break one rule of the lab. They must all be
zero. These tests let the API do real work and refuse bad requests, and then ask the database itself whether anything
is wrong: the answer does not depend on how the API thinks about the rules.
"""

from __future__ import annotations

import random
from collections import Counter
from typing import Any

from .helpers import Lab, at

EXPECTED_CHECKS = {
    "room_double_booked",
    "visits_out_of_order",
    "completed_without_recording",
    "recording_outside_session",
    "recording_of_uncompleted_session",
    "trial_beyond_recording",
    "feature_for_missing_channel",
    "feature_of_wrong_modality",
    "channel_count_mismatch",
    "session_after_withdrawal",
    "device_used_after_retirement",
    "researcher_not_employed",
}


def broken(lab: Lab) -> dict[str, int]:
    return {name: n for name, n in lab.checks().items() if n}


def test_the_checks_are_the_twelve_that_the_api_was_written_against(lab: Lab) -> None:
    # If labtrack-db adds a thirteenth, this fails on purpose: decide whether the API must keep that rule too.
    assert set(lab.checks()) == EXPECTED_CHECKS


def test_the_seeded_database_starts_healthy(lab: Lab) -> None:
    assert broken(lab) == {}


def fingerprint(lab: Lab) -> dict[str, tuple[int, str]]:
    """The number of rows and a hash of the content of every table of the lab schema."""
    result: dict[str, tuple[int, str]] = {}
    for table in lab.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'lab' ORDER BY 1"):
        name = table["tablename"]
        row = lab.one(
            f"SELECT count(*) AS n, md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) AS h FROM lab.{name} x"
        )
        result[name] = (int(row["n"]), str(row["h"]))
    return result


def test_a_refused_request_leaves_no_trace_in_any_table(lab: Lab) -> None:
    done, recording = lab.completed("P9001", device_ids=[lab.emg, lab.eeg])
    waiting = lab.booked("P9002", starts_at=at("2026-12-02"), ends_at=at("2026-12-02", "10:30"))
    lab.enrolled("P9003")
    assert lab.client.post(f"/recordings/{recording}/trials", json={"trials": [lab.trial(1)]}).status_code == 201
    before = fingerprint(lab)

    c = lab.client
    attempts = [
        (c.post("/participants", json=lab.participant_body("P9001")), 409),
        (c.post("/participants", json=lab.participant_body("P9004", birth_year=1500)), 422),
        (c.post(f"/studies/{lab.study}/enrollments", json={"participant_code": "P9001", "group_label": "control", "enrolled_on": "2026-10-05"}), 409),
        (c.post("/studies/NOPE-99/enrollments", json={"participant_code": "P9001", "group_label": "control", "enrolled_on": "2026-10-05"}), 404),
        (lab.create_session("P9003"), 409),  # the room is taken by P9001's session
        (lab.create_session("P9003", room="R91", researcher_id=lab.researcher_gone), 422),
        (lab.create_session("P9003", room="R91", device_ids=[lab.retired]), 422),
        (lab.create_session("P9003", room="R91", visit_no=1, starts_at=at("2026-10-01"), ends_at=at("2026-10-01", "10:30")), 422),
        (lab.create_session("P9002", room="R91", visit_no=1, starts_at=at("2026-12-09"), ends_at=at("2026-12-09", "10:30")), 409),
        (c.patch(f"/sessions/{done}", json={"status": "cancelled"}), 409),
        (c.patch(f"/sessions/{waiting}", json={"status": "completed"}), 422),
        (lab.complete(done), 409),
        (lab.complete(waiting, lab.recording_body(recorded_at=at("2026-12-02", "12:00"))), 422),
        (c.post(f"/sessions/{waiting}/recordings", json=lab.recording_body()), 409),
        (c.post(f"/sessions/{done}/recordings", json=lab.recording_body()), 409),
        (c.post(f"/sessions/{done}/recordings", json=lab.recording_body(block_no=2, recorded_at=at("2026-12-01", "12:00"))), 422),
        (c.post(f"/recordings/{recording}/trials", json={"trials": [lab.trial(2), lab.trial(1)]}), 409),
        (c.post(f"/recordings/{recording}/trials", json={"trials": [lab.trial(3), lab.trial(4, onset_s=59.0, duration_s=5.0)]}), 422),
        (c.post(f"/recordings/{recording}/trials", json={"trials": [lab.trial(5, features=[{"channel_no": 9, "feature": "rms", "value": 1}])]}), 422),
        (c.patch(f"/recordings/{recording}", json={"qc": "pending"}), 422),
    ]  # fmt: skip
    wrong = [(i, r.status_code, expected) for i, (r, expected) in enumerate(attempts) if r.status_code != expected]
    assert not wrong, wrong
    assert fingerprint(lab) == before
    assert broken(lab) == {}


def test_hundreds_of_random_requests_never_break_a_rule(lab: Lab) -> None:
    """Throw valid and invalid requests at every write route, in an order nobody planned, with a fixed random seed."""
    rng = random.Random(20261127)
    codes = [lab.enrolled(f"P9{i:03d}") for i in range(1, 9)]
    force = lab.device("dynamometer", "SN-T-FORCE")
    devices = [lab.emg, lab.eeg, force, lab.retired, 999999]
    sessions: dict[int, dict[str, Any]] = {}
    recordings: set[int] = set()
    statuses: Counter[int] = Counter()
    kinds: Counter[str] = Counter()

    def send(method: str, url: str, **kw: Any) -> Any:
        response = lab.client.request(method, url, **kw)
        statuses[response.status_code] += 1
        assert response.status_code < 500, (method, url, kw, response.text)
        if response.status_code >= 400:
            kinds[response.json()["type"].rsplit(":", 1)[1]] += 1
        return response

    def a_recording(info: dict[str, Any]) -> dict[str, Any]:
        modality = rng.choice(["emg", "eeg", "force"])
        hour = info["hour"] + rng.randint(0, info["length"])
        return lab.recording_body(
            device_id=rng.choice([*info["devices"], lab.emg]),
            modality=modality,
            block_no=rng.randint(1, 3),
            recorded_at=at(f"2026-12-{info['day']:02d}", f"{hour:02d}:{rng.randint(0, 59):02d}"),
            duration_s=rng.choice([30.0, 60.0, 120.0]),
            channels=[{"label": f"c{i}", "unit": "uV"} for i in range(rng.randint(1, 6))],
        )

    names = {"emg": ["rms", "mav", "mnf"], "eeg": ["power_alpha", "power_beta"], "force": ["peak_force", "mean_force"]}
    for _ in range(500):
        action = rng.choice(
            ["book"] * 6 + ["complete"] * 4 + ["add"] * 2 + ["cancel", "trials", "trials", "trials", "qc"]
        )
        if action == "book":
            day, hour, length = rng.randint(1, 10), rng.randint(7, 16), rng.choice([1, 2, 3])
            info = {"day": day, "hour": hour, "length": length, "devices": rng.sample(devices, rng.randint(1, 2))}
            response = send(
                "POST",
                "/sessions",
                json=lab.session_body(
                    rng.choice(codes),
                    visit_no=rng.randint(1, 4),
                    room=rng.choice(["R90", "R91"]),
                    starts_at=at(f"2026-12-{day:02d}", f"{hour:02d}:00"),
                    ends_at=at(f"2026-12-{day:02d}", f"{hour + length:02d}:00"),
                    researcher_id=rng.choice([lab.researcher] * 4 + [lab.researcher_gone]),
                    device_ids=info["devices"],
                ),
            )
            if response.status_code == 201:
                sessions[response.json()["session_id"]] = info
        elif action in ("complete", "add") and sessions:
            session_id = rng.choice(sorted(sessions))
            info = sessions[session_id]
            if action == "complete":
                body = {"recordings": [a_recording(info) for _ in range(rng.randint(1, 2))]}
                response = send("POST", f"/sessions/{session_id}/complete", json=body)
            else:
                response = send("POST", f"/sessions/{session_id}/recordings", json=a_recording(info))
            if response.status_code in (200, 201):
                recordings.update(
                    r["recording_id"] for r in send("GET", f"/sessions/{session_id}").json()["recordings"]
                )
        elif action == "cancel" and sessions:
            status = rng.choice(["cancelled", "no_show", "completed"])
            send("PATCH", f"/sessions/{rng.choice(sorted(sessions))}", json={"status": status})
        elif action == "trials" and recordings:
            recording_id = rng.choice(sorted(recordings))
            detail = send("GET", f"/recordings/{recording_id}").json()
            trials = []
            for number in rng.sample(range(1, 9), rng.randint(1, 4)):
                valid = rng.random() < 0.8
                features = [
                    {
                        "channel_no": rng.randint(1, detail["n_channels"] + 1),
                        "feature": rng.choice(
                            names[rng.choice(sorted(names)) if rng.random() < 0.15 else detail["modality"]]
                        ),
                        "value": rng.uniform(-5, 5),
                    }
                    for _ in range(rng.randint(0, 3))
                ]
                trials.append(
                    lab.trial(
                        number,
                        onset_s=round(rng.uniform(0, detail["duration_s"]), 3),
                        duration_s=round(rng.uniform(0.5, 10), 3),
                        valid=valid,
                        reject_reason=None if valid else "artefact",
                        features=features,
                    )
                )
            send("POST", f"/recordings/{recording_id}/trials", json={"trials": trials})
        elif action == "qc" and recordings:
            send(
                "PATCH",
                f"/recordings/{rng.choice(sorted(recordings))}",
                json={"qc": rng.choice(["passed", "flagged", "rejected", "pending"])},
            )

    print("statuses", dict(sorted(statuses.items())), "\nrefused for", dict(kinds.most_common()))
    print("stored", {t: lab.mine(t) for t in ("session", "recording", "channel", "trial", "trial_feature")})
    assert broken(lab) == {}
    worked = sum(n for status, n in statuses.items() if status < 300)
    said_no = sum(n for status, n in statuses.items() if 400 <= status < 500)
    assert worked > 150 and said_no > 100, statuses
    # The scenario really reached the deep states, and met the main reasons to refuse.
    assert lab.mine("session") >= 15 and lab.mine("recording") >= 8 and lab.mine("trial") >= 15, (statuses, kinds)
    for reason in (
        "room-already-booked",
        "researcher-not-employed",
        "device-retired",
        "recording-outside-session",
        "invalid-transition",
    ):
        assert kinds[reason] > 0, (reason, kinds)
