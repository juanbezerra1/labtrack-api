"""Recordings: added to a completed session, judged for quality, and the rules they have to keep."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .helpers import Lab, at, refused


def eeg_body(lab: Lab, **over: Any) -> dict[str, Any]:
    """An EEG recording for the second device of a session that booked both amplifiers."""
    return lab.recording_body(
        device_id=lab.eeg, modality="eeg", sampling_rate_hz=500, recorded_at=at("2026-12-01", "09:20"),
        channels=[{"label": "Cz", "unit": "uV"}, {"label": "Fz", "unit": "uV"}, {"label": "Pz", "unit": "uV"}],
    ) | over  # fmt: skip


def add(lab: Lab, session_id: int, body: dict[str, Any]) -> Any:
    return lab.client.post(f"/sessions/{session_id}/recordings", json=body)


# ---------------------------------------------------------------- adding


def test_a_recording_is_added_to_a_completed_session(lab: Lab) -> None:
    session_id, _ = lab.completed("P9001", device_ids=[lab.emg, lab.eeg])
    response = add(lab, session_id, eeg_body(lab))
    assert response.status_code == 201, response.text
    created = response.json()
    assert response.headers["location"] == f"/recordings/{created['recording_id']}"
    assert (created["session_id"], created["modality"], created["block_no"], created["qc"]) == (
        session_id,
        "eeg",
        1,
        "pending",
    )
    assert (created["n_channels"], created["sampling_rate_hz"], created["device_serial"]) == (3, 500, "SN-T-EEG")
    assert created["recorded_at"] == "2026-12-01T12:20:00Z"
    assert [(c["channel_no"], c["label"], c["unit"]) for c in created["channels"]] == [
        (1, "Cz", "uV"), (2, "Fz", "uV"), (3, "Pz", "uV"),
    ]  # fmt: skip
    assert (created["n_trials"], created["n_valid_trials"], created["valid_pct"]) == (0, 0, None)
    assert lab.client.get(f"/recordings/{created['recording_id']}").json() == created
    assert [r["recording_id"] for r in lab.client.get(f"/sessions/{session_id}").json()["recordings"]][-1] == created[
        "recording_id"
    ]
    assert lab.mine("recording") == 2
    assert not any(lab.checks().values())


def test_only_a_completed_session_takes_recordings_one_by_one(lab: Lab) -> None:
    scheduled = lab.booked("P9001", device_ids=[lab.emg, lab.eeg])
    body = refused(add(lab, scheduled, eeg_body(lab)), 409, "session-not-completed")
    assert body["detail"] == f"Session {scheduled} is scheduled."
    other = lab.booked("P9002", starts_at=at("2026-12-02"), ends_at=at("2026-12-02", "10:30"), device_ids=[lab.eeg])
    lab.client.patch(f"/sessions/{other}", json={"status": "cancelled"})
    refused(add(lab, other, eeg_body(lab, recorded_at=at("2026-12-02", "09:10"))), 409, "session-not-completed")
    assert add(lab, 999999, eeg_body(lab)).status_code == 404
    assert lab.mine("recording") == 0
    assert lab.checks()["recording_of_uncompleted_session"] == 0


@pytest.mark.parametrize(
    ("when", "accepted"), [("09:00:00", True), ("10:29:59", True), ("10:30:00", False), ("08:59:59", False)]
)
def test_a_recording_starts_while_the_session_runs_and_not_after_it_ended(lab: Lab, when: str, accepted: bool) -> None:
    # A session is the half-open range [starts_at, ends_at): the first instant counts, the last does not.
    session_id, _ = lab.completed()
    response = add(lab, session_id, lab.recording_body(block_no=2, recorded_at=f"2026-12-01T{when}-03:00"))
    if accepted:
        assert response.status_code == 201, response.text
    else:
        refused(response, 422, "recording-outside-session")
    assert lab.mine("recording") == (2 if accepted else 1)
    assert lab.checks()["recording_outside_session"] == 0


def test_only_a_device_that_the_session_booked_can_record(lab: Lab) -> None:
    session_id, _ = lab.completed()  # books the EMG amplifier only
    body = refused(add(lab, session_id, eeg_body(lab)), 422, "device-not-booked")
    assert body["constraint"] == "recording_session_device_fk"
    assert "is not present in table" in body["detail"]
    refused(add(lab, session_id, eeg_body(lab, device_id=999999)), 422, "device-not-booked")
    assert lab.mine("recording") == 1


def test_a_file_is_registered_once_and_a_block_once(lab: Lab) -> None:
    session_id, first = lab.completed("P9001", device_ids=[lab.emg, lab.eeg])
    stored_sha = lab.one("SELECT sha256 FROM lab.recording WHERE recording_id = %s", (first,))["sha256"]
    # The same file under another block, and the same file in another session: one file is one recording.
    same = refused(add(lab, session_id, lab.recording_body(block_no=2, sha256=stored_sha)), 409, "duplicate-file")
    assert same["constraint"] == "recording_sha256_key"
    other = lab.booked("P9002", starts_at=at("2026-12-02"), ends_at=at("2026-12-02", "10:30"))
    refused(
        lab.complete(other, lab.recording_body(sha256=stored_sha, recorded_at=at("2026-12-02", "09:05"))),
        409,
        "duplicate-file",
    )
    # The same block of the same modality twice; another block, or another modality, is fine.
    again = refused(add(lab, session_id, lab.recording_body()), 409, "block-already-recorded")
    assert again["constraint"] == "recording_block_unique"
    assert add(lab, session_id, lab.recording_body(block_no=2)).status_code == 201
    assert add(lab, session_id, eeg_body(lab)).status_code == 201
    assert lab.mine("recording") == 3  # the failed attempts left nothing behind, not even channels
    assert lab.mine("channel") == 4 + 4 + 3


BAD_RECORDINGS = [
    ({"sha256": "A" * 64}, "body.sha256"),
    ({"sha256": "a" * 63}, "body.sha256"),
    ({"storage_uri": "http://example.org/x.edf"}, "body.storage_uri"),
    ({"storage_uri": "s3://has a space"}, "body.storage_uri"),
    ({"duration_s": 0}, "body.duration_s"),
    ({"duration_s": 1_000_000}, "body.duration_s"),
    ({"size_bytes": -1}, "body.size_bytes"),
    ({"sampling_rate_hz": 0}, "body.sampling_rate_hz"),
    ({"sampling_rate_hz": 100001}, "body.sampling_rate_hz"),
    ({"block_no": 0}, "body.block_no"),
    ({"modality": "mri"}, "body.modality"),
    ({"device_id": 0}, "body.device_id"),
    ({"recorded_at": "2026-12-01T09:05:00"}, "body.recorded_at"),
    ({"channels": []}, "body.channels"),
    ({"channels": [{"label": f"c{i}", "unit": "uV"} for i in range(257)]}, "body.channels"),
    ({"channels": [{"label": "x", "unit": "kg"}]}, "body.channels.0.unit"),
    ({"channels": [{"label": "", "unit": "uV"}]}, "body.channels.0.label"),
    ({"channels": [{"label": "x" * 41, "unit": "uV"}]}, "body.channels.0.label"),
    ({"channels": [{"label": "a\x00b", "unit": "uV"}]}, "body.channels.0.label"),
    ({"n_channels": 4}, "body.n_channels"),  # the number of channels is the length of the list, never a second opinion
]


@pytest.mark.parametrize(("changes", "where"), BAD_RECORDINGS)
def test_a_badly_formed_recording_is_refused_and_nothing_is_stored(
    lab: Lab, changes: dict[str, Any], where: str
) -> None:
    session_id, _ = lab.completed()
    response = add(lab, session_id, lab.recording_body(block_no=2) | changes)
    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("validation-error")
    assert response.json()["errors"][0]["where"] == where
    assert lab.mine("recording") == 1


def test_the_place_of_a_mistake_is_the_same_inside_a_completion(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    response = lab.complete(session_id, lab.recording_body(), lab.recording_body(block_no=2, sha256="A" * 64))
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "body.recordings.1.sha256"
    assert lab.mine("recording") == 0


def test_a_duration_that_is_not_a_number_is_refused(lab: Lab) -> None:
    session_id, _ = lab.completed()
    # JSON has no NaN, but Python writes one and some clients send it: it must not reach the database.
    text = json.dumps(lab.recording_body(block_no=2, duration_s=float("nan")))
    response = lab.client.post(
        f"/sessions/{session_id}/recordings", content=text, headers={"content-type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "body.duration_s"
    assert lab.mine("recording") == 1


def test_the_duration_is_kept_to_the_centisecond_the_database_has(lab: Lab) -> None:
    session_id, _ = lab.completed()
    created = add(lab, session_id, lab.recording_body(block_no=2, duration_s=60.004)).json()
    assert created["duration_s"] == 60.0  # lab.recording.duration_s is numeric(8,2)


# ---------------------------------------------------------------- quality control


@pytest.mark.parametrize("qc", ["passed", "flagged", "rejected"])
def test_the_quality_control_result_is_set_and_can_be_changed(lab: Lab, qc: str) -> None:
    _, recording = lab.completed()
    response = lab.client.patch(f"/recordings/{recording}", json={"qc": qc})
    assert response.status_code == 200
    assert response.json()["qc"] == qc
    assert lab.client.get(f"/recordings/{recording}").json()["qc"] == qc
    assert (
        lab.client.patch(f"/recordings/{recording}", json={"qc": "passed" if qc != "passed" else "flagged"}).status_code
        == 200
    )


def test_the_quality_control_request_is_checked(lab: Lab) -> None:
    _, recording = lab.completed()
    for body in ({"qc": "pending"}, {"qc": "good"}, {}, {"qc": "passed", "note": "x"}):
        response = lab.client.patch(f"/recordings/{recording}", json=body)
        assert response.status_code == 422, body
    assert lab.client.get(f"/recordings/{recording}").json()["qc"] == "pending"
    assert lab.client.patch("/recordings/999999", json={"qc": "passed"}).status_code == 404
    huge = lab.client.patch(f"/recordings/{2**63}", json={"qc": "passed"})
    assert huge.status_code == 422
    assert huge.json()["errors"][0]["where"] == "path.recording_id"
