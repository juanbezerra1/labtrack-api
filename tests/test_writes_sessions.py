"""Scheduling, cancelling and completing sessions, and the rules that refuse them.

Each refusal below is either PostgreSQL saying no (a constraint or a trigger, shown by the `constraint` field of the
problem) or a rule the database cannot express and the API checks before the insert. Either way nothing is stored.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from .helpers import Lab, at, refused

# ---------------------------------------------------------------- scheduling


def test_a_session_is_scheduled(lab: Lab) -> None:
    lab.enrolled("P9001")
    response = lab.create_session(notes={"room_temp_c": 22.5, "setup": {"electrodes": [1, 2]}})
    assert response.status_code == 201
    body = response.json()
    assert response.headers["location"] == f"/sessions/{body['session_id']}"
    assert body["status"] == "scheduled"
    assert (body["study_code"], body["participant_code"], body["group_label"]) == (lab.study, "P9001", "control")
    assert (body["visit_no"], body["room"], body["protocol_version"]) == (1, "R90", "v2")
    assert body["researcher"] == "Test Researcher"
    assert body["starts_at"] == "2026-12-01T12:00:00Z"  # 09:00 in Sao Paulo, said in UTC
    assert body["duration_min"] == 90
    assert body["notes"] == {"room_temp_c": 22.5, "setup": {"electrodes": [1, 2]}}
    assert [d["device_id"] for d in body["devices"]] == [lab.emg]
    assert body["recordings"] == []
    assert lab.client.get(f"/sessions/{body['session_id']}").json() == body
    assert lab.count("session_device", "session_id = %s", (body["session_id"],)) == 1


def test_several_devices_are_booked_with_one_statement(lab: Lab) -> None:
    lab.enrolled("P9001")
    body = lab.create_session(device_ids=[lab.eeg, lab.emg]).json()
    assert [d["device_id"] for d in body["devices"]] == sorted([lab.eeg, lab.emg])
    assert lab.client.get("/studies/TST-01").json()["enrolled"] == 1


def test_a_new_session_shows_up_in_the_list_and_its_filters(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    found = lab.client.get(
        "/sessions", params={"study": lab.study, "participant": "P9001", "status": "scheduled"}
    ).json()
    assert [s["session_id"] for s in found["items"]] == [session_id]
    progress = lab.client.get(f"/studies/{lab.study}/participants").json()["items"][0]
    assert (progress["scheduled_visits"], progress["progress"]) == (1, "not_started")


# ---------------------------------------------------------------- the room


def test_one_room_cannot_hold_two_sessions_at_once(lab: Lab) -> None:
    lab.booked("P9001")
    lab.enrolled("P9002")
    body = refused(
        lab.create_session("P9002", starts_at=at("2026-12-01", "10:00"), ends_at=at("2026-12-01", "11:30")),
        409,
        "room-already-booked",
    )
    assert body["constraint"] == "session_room_no_overlap"
    assert "conflicts with existing key" in body["detail"]
    assert (
        lab.count("session", "participant_id = (SELECT participant_id FROM lab.participant WHERE code = 'P9002')") == 0
    )


def test_the_boundaries_of_a_session_do_not_overlap(lab: Lab) -> None:
    lab.booked("P9001")
    lab.enrolled("P9002")
    # Ranges are half-open: a session that ends at 10:30 leaves the room free for one that starts at 10:30.
    assert (
        lab.create_session("P9002", starts_at=at("2026-12-01", "10:30"), ends_at=at("2026-12-01", "12:00")).status_code
        == 201
    )
    # Another room at the same time, and the same room another day, are fine.
    lab.enrolled("P9003")
    assert lab.create_session("P9003", room="R91").status_code == 201
    assert (
        lab.create_session(
            "P9003", visit_no=2, starts_at=at("2026-12-02"), ends_at=at("2026-12-02", "10:30")
        ).status_code
        == 201
    )


def test_a_cancelled_session_gives_the_room_back(lab: Lab) -> None:
    first = lab.booked("P9001")
    lab.enrolled("P9002")
    assert lab.client.patch(f"/sessions/{first}", json={"status": "cancelled"}).status_code == 200
    assert (
        lab.create_session("P9002").status_code == 201
    )  # the exclusion constraint only covers scheduled and completed


# ---------------------------------------------------------------- visits


def test_a_visit_number_is_used_once_even_after_the_visit_was_cancelled(lab: Lab) -> None:
    first = lab.booked("P9001")
    later = {"starts_at": at("2026-12-08"), "ends_at": at("2026-12-08", "10:30")}
    assert refused(lab.create_session(**later), 409, "visit-already-exists")["constraint"] == "session_visit_unique"
    lab.client.patch(f"/sessions/{first}", json={"status": "cancelled"})
    refused(lab.create_session(**later), 409, "visit-already-exists")  # the database keeps the number: use the next one


def test_visits_must_follow_each_other_in_time(lab: Lab) -> None:
    lab.enrolled("P9001")
    assert (
        lab.create_session(visit_no=2, starts_at=at("2026-12-08"), ends_at=at("2026-12-08", "10:30")).status_code == 201
    )
    early = refused(
        lab.create_session(visit_no=1, starts_at=at("2026-12-15"), ends_at=at("2026-12-15", "10:30")),
        422,
        "visit-out-of-order",
    )
    assert "Visit 1 must start before visit 2" in early["detail"]
    assert lab.create_session(visit_no=1).status_code == 201  # 2026-12-01, before visit 2
    late = refused(
        lab.create_session(visit_no=3, starts_at=at("2026-12-05"), ends_at=at("2026-12-05", "10:30")),
        422,
        "visit-out-of-order",
    )
    assert "Visit 3 must start after visit 2" in late["detail"]


def test_skipped_and_cancelled_visits_do_not_count_for_the_order(lab: Lab) -> None:
    lab.enrolled("P9001")
    assert lab.create_session(visit_no=1).status_code == 201  # 2026-12-01
    second = lab.create_session(visit_no=2, starts_at=at("2026-12-22"), ends_at=at("2026-12-22", "10:30")).json()[
        "session_id"
    ]
    lab.client.patch(f"/sessions/{second}", json={"status": "cancelled"})
    # Visit 3 on the 8th would come before the 22nd, but visit 2 is cancelled, so it is not in the way any more.
    assert (
        lab.create_session(visit_no=3, starts_at=at("2026-12-08"), ends_at=at("2026-12-08", "10:30")).status_code == 201
    )
    # A gap in the numbers (no visit 4) is fine too.
    assert (
        lab.create_session(visit_no=5, starts_at=at("2026-12-15"), ends_at=at("2026-12-15", "10:30")).status_code == 201
    )
    assert lab.checks()["visits_out_of_order"] == 0


def slow_down_session_inserts(lab: Lab, seconds: float = 0.4) -> None:
    """Make every insert into lab.session take a while, so that two requests started together really overlap.

    Without this the window between "check the visit order" and "commit" is a few milliseconds, and a missing lock
    would only show up now and then. With it, the second request gets past its own check before the first commits
    unless something makes it wait.
    """
    with lab.connect() as conn:
        conn.execute(
            f"""CREATE FUNCTION lab.zz_slow_down() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN PERFORM pg_sleep({seconds}); RETURN NEW; END $$"""
        )
        conn.execute(
            "CREATE TRIGGER zz_slow BEFORE INSERT ON lab.session FOR EACH ROW EXECUTE FUNCTION lab.zz_slow_down()"
        )


def at_the_same_moment(lab: Lab, bodies: list[dict[str, Any]]) -> list[Any]:
    barrier = threading.Barrier(len(bodies))

    def send(body: dict[str, Any]) -> Any:
        barrier.wait()
        return lab.client.post("/sessions", json=body)

    with ThreadPoolExecutor(max_workers=len(bodies)) as pool:
        return list(pool.map(send, bodies))


@pytest.mark.parametrize("round_", range(3))
def test_two_requests_at_once_cannot_both_get_past_the_visit_order_check(lab: Lab, round_: int) -> None:
    # Visit 1 on the 8th and visit 2 on the 1st contradict each other, so exactly one may be stored. Without the row
    # lock on the participant, both requests read "no other visit yet", and both insert.
    slow_down_session_inserts(lab)
    code = f"P95{round_:02d}"
    lab.enrolled(code)
    bodies = [
        lab.session_body(code, visit_no=1, room="R91", starts_at=at("2026-12-08"), ends_at=at("2026-12-08", "10:30")),
        lab.session_body(code, visit_no=2, room="R92", starts_at=at("2026-12-01"), ends_at=at("2026-12-01", "10:30")),
    ]
    results = at_the_same_moment(lab, bodies)
    assert sorted(r.status_code for r in results) == [201, 422], [r.text for r in results]
    assert lab.checks()["visits_out_of_order"] == 0


def test_two_requests_at_once_for_one_room_one_wins(lab: Lab) -> None:
    slow_down_session_inserts(lab)
    for code in ("P9501", "P9502"):
        lab.enrolled(code)
    results = at_the_same_moment(lab, [lab.session_body("P9501"), lab.session_body("P9502")])
    assert sorted(r.status_code for r in results) == [201, 409], [r.text for r in results]
    assert lab.checks()["room_double_booked"] == 0


def test_requests_for_different_participants_do_not_wait_for_each_other(lab: Lab) -> None:
    # The lock is on one participant, not on all of them: two people booked together take as long as one.
    slow_down_session_inserts(lab, 0.8)
    for code in ("P9501", "P9502"):
        lab.enrolled(code)
    bodies = [lab.session_body("P9501", room="R91"), lab.session_body("P9502", room="R92")]
    started = time.monotonic()
    results = at_the_same_moment(lab, bodies)
    assert [r.status_code for r in results] == [201, 201]
    assert time.monotonic() - started < 1.5  # two inserts of 0.8 s one after the other would take 1.6 s or more


# ---------------------------------------------------------------- who and what must exist


def test_unknown_study_participant_or_enrollment(lab: Lab) -> None:
    lab.create_participant("P9001")  # exists, but is not enrolled
    refused(lab.create_session("P9001"), 422, "not-enrolled")
    assert "POST /studies/TST-01/enrollments" in lab.create_session("P9001").json()["detail"]
    refused(lab.create_session("P4242"), 422, "unknown-participant")
    refused(lab.create_session("P9001", study_code="NOPE-99"), 422, "unknown-study")
    assert lab.mine("session") == 0


def test_the_session_dates_are_judged_against_consent_enrollment_study_and_withdrawal(lab: Lab) -> None:
    lab.create_participant("P9001", consent_signed_on="2026-12-05")
    lab.enroll("P9001", enrolled_on="2026-12-05")
    body = refused(lab.create_session("P9001"), 422, "session-before-consent")
    assert body["constraint"] == "session_before_consent"
    assert "before the participant signed consent" in body["detail"]  # the trigger's own sentence

    lab.create_participant("P9002")
    lab.enroll("P9002", enrolled_on="2026-12-10")
    assert (
        refused(lab.create_session("P9002"), 422, "session-before-enrollment")["constraint"]
        == "session_before_enrollment"
    )

    lab.create_participant("P9003", consent_signed_on="2025-01-01")
    lab.enroll("P9003", enrolled_on="2025-02-01")
    assert refused(
        lab.create_session("P9003", starts_at=at("2025-12-01"), ends_at=at("2025-12-01", "10:30")),
        422,
        "session-outside-study",
    )

    lab.enrolled("P9004")
    with lab.connect() as conn:
        conn.execute("UPDATE lab.participant SET withdrawn_on = '2026-11-15' WHERE code = 'P9004'")
        conn.execute("UPDATE lab.study SET ended_on = '2027-03-31' WHERE code = 'TST-01'")
    assert (
        refused(lab.create_session("P9004"), 422, "session-after-withdrawal")["constraint"]
        == "session_after_withdrawal"
    )
    lab.enrolled("P9005")
    assert refused(
        lab.create_session("P9005", starts_at=at("2027-04-01"), ends_at=at("2027-04-01", "10:30")),
        422,
        "session-outside-study",
    )
    assert lab.mine("session") == 0


def test_the_researcher_must_exist_and_have_been_employed_that_day(lab: Lab) -> None:
    lab.enrolled("P9001")
    refused(lab.create_session(researcher_id=999999), 422, "unknown-researcher")
    gone = refused(lab.create_session(researcher_id=lab.researcher_gone), 422, "researcher-not-employed")
    assert "Gone Researcher" in gone["detail"]
    assert "2026-06-30" in gone["detail"]
    future = lab.researcher_named("Future Researcher", "future@lab.example", hired_on="2027-01-01")
    refused(lab.create_session(researcher_id=future), 422, "researcher-not-employed")


def test_the_day_of_the_session_is_the_day_in_the_lab_not_in_utc(lab: Lab) -> None:
    lab.enrolled("P9001")
    leaves = lab.researcher_named("Leaving Researcher", "leaving@lab.example", left_on="2026-12-01")
    # 22:30 on the 30th in Sao Paulo is already 01:30 on the 1st in UTC: the researcher is still employed.
    ok = lab.create_session(
        researcher_id=leaves, starts_at=at("2026-11-30", "22:30"), ends_at=at("2026-11-30", "23:30")
    )
    assert ok.status_code == 201
    # 00:30 on the 1st in Sao Paulo is the day the researcher left (left_on is the first day they are not employed).
    refused(
        lab.create_session(researcher_id=leaves, visit_no=2, starts_at=at("2026-12-01", "00:30"), ends_at=at("2026-12-01", "01:30")),
        422, "researcher-not-employed",
    )  # fmt: skip


def test_devices_must_exist_and_not_be_retired_on_the_day(lab: Lab) -> None:
    lab.enrolled("P9001")
    missing = refused(lab.create_session(device_ids=[lab.emg, 999999]), 422, "unknown-device")
    assert "999999" in missing["detail"]
    old = refused(lab.create_session(device_ids=[lab.retired]), 422, "device-retired")
    assert "SN-T-OLD" in old["detail"]
    edge = lab.device("emg_amplifier", "SN-T-EDGE", retired_on="2026-12-01")  # retired on the day: not usable that day
    refused(lab.create_session(device_ids=[edge]), 422, "device-retired")
    assert (
        lab.create_session(device_ids=[edge], starts_at=at("2026-11-30"), ends_at=at("2026-11-30", "10:30")).status_code
        == 201
    )


@pytest.mark.parametrize(
    ("changes", "where"),
    [
        ({"room": "R1"}, "body.room"),
        ({"visit_no": 0}, "body.visit_no"),
        ({"visit_no": 21}, "body.visit_no"),
        ({"researcher_id": 0}, "body.researcher_id"),
        ({"protocol_version": "2"}, "body.protocol_version"),
        ({"starts_at": "2026-12-01T09:00:00"}, "body.starts_at"),
        ({"study_code": "ffb-01"}, "body.study_code"),
        ({"participant_code": "P1"}, "body.participant_code"),
        ({"device_ids": []}, "body.device_ids"),
        ({"device_ids": [1] * 11}, "body.device_ids"),
        ({"colour": "red"}, "body.colour"),
        ({"ends_at": at("2026-12-01", "08:00")}, "body"),
        ({"ends_at": at("2026-12-01", "15:30")}, "body"),
        ({"device_ids": [1, 1]}, "body"),
        ({"device_ids": [0]}, "body"),
        ({"notes": {"x": "y" * 5000}}, "body"),
    ],
)
def test_a_badly_formed_session_is_refused_before_the_database_is_asked(
    lab: Lab, changes: dict[str, Any], where: str
) -> None:
    lab.enrolled("P9001")
    response = lab.create_session(**changes)
    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("validation-error")
    assert response.json()["errors"][0]["where"] == where
    assert lab.mine("session") == 0


def test_a_session_may_last_exactly_six_hours(lab: Lab) -> None:
    lab.enrolled("P9001")
    assert lab.create_session(ends_at=at("2026-12-01", "15:00")).status_code == 201


# ---------------------------------------------------------------- cancelling


@pytest.mark.parametrize("status", ["cancelled", "no_show"])
def test_a_scheduled_session_can_be_cancelled_or_marked_no_show(lab: Lab, status: str) -> None:
    session_id = lab.booked("P9001")
    response = lab.client.patch(f"/sessions/{session_id}", json={"status": status})
    assert response.status_code == 200
    assert response.json()["status"] == status
    progress = lab.client.get(f"/studies/{lab.study}/participants").json()["items"][0]
    assert (progress["scheduled_visits"], progress["missed_visits"]) == (0, 1)


def test_a_session_changes_status_once(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    lab.client.patch(f"/sessions/{session_id}", json={"status": "cancelled"})
    again = refused(lab.client.patch(f"/sessions/{session_id}", json={"status": "no_show"}), 409, "invalid-transition")
    assert "is cancelled" in again["detail"]
    done, _ = lab.completed("P9002")
    refused(lab.client.patch(f"/sessions/{done}", json={"status": "cancelled"}), 409, "invalid-transition")


def test_only_cancelled_and_no_show_can_be_asked_for_and_the_session_must_exist(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    for bad in ("completed", "scheduled", "lost"):
        response = lab.client.patch(f"/sessions/{session_id}", json={"status": bad})
        assert response.status_code == 422
        assert response.json()["errors"][0]["where"] == "body.status"
    assert lab.client.patch("/sessions/999999", json={"status": "cancelled"}).status_code == 404


# ---------------------------------------------------------------- completing


def test_a_session_is_completed_by_delivering_its_recordings(lab: Lab) -> None:
    session_id = lab.booked("P9001", device_ids=[lab.emg, lab.eeg])
    emg = lab.recording_body()
    eeg = lab.recording_body(
        device_id=lab.eeg, modality="eeg", channels=[{"label": "Cz", "unit": "uV"}, {"label": "Fz", "unit": "uV"}]
    )
    response = lab.complete(session_id, emg, eeg)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert sorted(r["modality"] for r in body["recordings"]) == ["eeg", "emg"]
    progress = lab.client.get(f"/studies/{lab.study}/participants").json()["items"][0]
    assert (progress["completed_visits"], progress["progress"]) == (1, "in_progress")
    recording = lab.client.get(f"/recordings/{body['recordings'][0]['recording_id']}").json()
    assert recording["n_channels"] == len(recording["channels"])
    assert recording["qc"] == "pending"
    assert lab.checks()["channel_count_mismatch"] == 0


def test_a_failed_completion_stores_nothing_at_all(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    good = lab.recording_body()
    outside = lab.recording_body(modality="eeg", recorded_at=at("2026-12-01", "11:00"))  # the session ends at 10:30
    body = refused(lab.complete(session_id, good, outside), 422, "recording-outside-session")
    # The session runs 09:00-10:30 in Sao Paulo; the message says it the way the API says every time: in UTC.
    assert body["detail"].startswith("recorded_at is 2026-12-01T14:00:00Z;")
    assert "from 2026-12-01T12:00:00Z (included) to 2026-12-01T13:30:00Z (not included)" in body["detail"]
    assert lab.mine("recording") == 0  # the first recording was rolled back with the second
    assert lab.client.get(f"/sessions/{session_id}").json()["status"] == "scheduled"
    assert lab.mine("channel") == 0


def test_a_completion_that_the_database_refuses_is_rolled_back_too(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    other = lab.device("emg_amplifier", "SN-T-NOT-BOOKED")
    refused(
        lab.complete(session_id, lab.recording_body(), lab.recording_body(device_id=other, modality="eeg")),
        422,
        "device-not-booked",
    )
    assert lab.mine("recording") == 0
    assert lab.client.get(f"/sessions/{session_id}").json()["status"] == "scheduled"


def test_a_completed_session_cannot_be_completed_again_and_a_cancelled_one_cannot_at_all(lab: Lab) -> None:
    session_id, _ = lab.completed("P9001")
    refused(lab.complete(session_id), 409, "invalid-transition")
    cancelled = lab.booked("P9002", starts_at=at("2026-12-02"), ends_at=at("2026-12-02", "10:30"))
    lab.client.patch(f"/sessions/{cancelled}", json={"status": "cancelled"})
    refused(lab.complete(cancelled), 409, "invalid-transition")
    assert lab.complete(999999).status_code == 404


def test_a_completion_needs_at_least_one_recording(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    response = lab.client.post(f"/sessions/{session_id}/complete", json={"recordings": []})
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "body.recordings"
    assert lab.client.get(f"/sessions/{session_id}").json()["status"] == "scheduled"


def test_a_session_does_not_have_the_same_file_or_block_twice(lab: Lab) -> None:
    session_id = lab.booked("P9001")
    same_file = lab.recording_body()
    block = refused(
        lab.complete(session_id, same_file, lab.recording_body(sha256=same_file["sha256"])), 409, "duplicate-file"
    )
    assert block["constraint"] == "recording_sha256_key"
    twice = refused(lab.complete(session_id, lab.recording_body(), lab.recording_body()), 409, "block-already-recorded")
    assert twice["constraint"] == "recording_block_unique"
    assert lab.mine("recording") == 0
