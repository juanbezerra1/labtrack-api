"""The GET routes, each checked against the answer plain SQL gives on the same database.

The tests do not assert numbers copied from the seed (a change in labtrack-db's generator would break them for no
reason). They ask the database the same question in another way and compare.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

Conn = psycopg.Connection[dict[str, Any]]


def walk(client: TestClient, path: str, **params: Any) -> list[dict[str, Any]]:
    """Every item of a paged list, following next_cursor until it is null."""
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(500):
        response = client.get(path, params={**params, **({"cursor": cursor} if cursor else {})})
        assert response.status_code == 200, response.text
        page = response.json()
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("the cursor never ended")


def sql(conn: Conn, query: str, params: Any = None) -> list[dict[str, Any]]:
    return list(conn.execute(query, params).fetchall())


# ---------------------------------------------------------------- researchers


def test_researchers_agree_with_sql_and_have_no_email(client: TestClient, shared_conn: Conn) -> None:
    listed = walk(client, "/researchers", limit=5)
    expected = sql(
        shared_conn,
        "SELECT researcher_id, full_name, role::text AS role, hired_on, left_on FROM lab.researcher ORDER BY 1",
    )
    assert [(r["researcher_id"], r["full_name"], r["role"]) for r in listed] == [
        (e["researcher_id"], e["full_name"], e["role"]) for e in expected
    ]
    assert listed[0]["hired_on"] == expected[0]["hired_on"].isoformat()
    assert all(set(r) == {"researcher_id", "full_name", "role", "hired_on", "left_on"} for r in listed)  # no e-mail
    assert "@" not in client.get("/researchers", params={"limit": 200}).text


def test_researchers_employed_on_a_day(client: TestClient, shared_conn: Conn) -> None:
    for day in ("2020-01-01", "2025-06-15", "2026-10-31", "2030-01-01"):
        expected = sql(
            shared_conn,
            "SELECT researcher_id FROM lab.researcher WHERE hired_on <= %s AND (left_on IS NULL OR left_on > %s) ORDER BY 1",
            (day, day),
        )
        found = walk(client, "/researchers", employed_on=day)
        assert [r["researcher_id"] for r in found] == [e["researcher_id"] for e in expected], day


def test_the_day_a_researcher_leaves_they_are_no_longer_employed(lab: Any) -> None:
    gone = lab.researcher_named(
        "Leaving Researcher", "leaving@lab.example", left_on="2026-12-01", hired_on="2026-03-01"
    )

    def on(day: str) -> list[int]:
        found = lab.client.get("/researchers", params={"employed_on": day}).json()["items"]
        return [int(r["researcher_id"]) for r in found]

    assert gone not in on("2026-02-28")  # not hired yet
    assert gone in on("2026-03-01")  # the day they start
    assert gone in on("2026-11-30")
    assert gone not in on("2026-12-01")  # the day they leave: the same rule the session booking applies


def test_a_bad_day_for_researchers_is_named(client: TestClient) -> None:
    response = client.get("/researchers", params={"employed_on": "tomorrow"})
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "query.employed_on"


# ---------------------------------------------------------------- studies


def test_studies_count_their_enrollments(client: TestClient, shared_conn: Conn) -> None:
    studies = client.get("/studies").json()
    expected = sql(shared_conn, "SELECT code, target_n FROM lab.study ORDER BY code")
    assert [s["code"] for s in studies] == [e["code"] for e in expected]
    for study in studies:
        (row,) = sql(
            shared_conn,
            "SELECT count(*) AS n FROM lab.enrollment e JOIN lab.study s USING (study_id) WHERE s.code = %s",
            (study["code"],),
        )
        assert study["enrolled"] == row["n"]
        assert study["enrolled"] == study["finished"] + study["in_progress"] + study["not_started"] + study["withdrawn"]


def test_a_study_by_code_and_a_missing_one(client: TestClient) -> None:
    first = client.get("/studies").json()[0]
    assert client.get(f"/studies/{first['code']}").json() == first
    missing = client.get("/studies/NOPE-99")
    assert missing.status_code == 404
    assert missing.headers["content-type"] == "application/problem+json"
    assert missing.json()["type"] == "urn:labtrack-api:problem:study-not-found"


def test_a_study_nobody_joined_shows_zeros(lab: Any) -> None:
    study = lab.client.get(f"/studies/{lab.study}").json()
    assert (study["enrolled"], study["finished"], study["withdrawn"]) == (0, 0, 0)


def test_the_participants_of_a_study_come_in_pages_that_add_up(client: TestClient, shared_conn: Conn) -> None:
    code = client.get("/studies").json()[0]["code"]
    paged = walk(client, f"/studies/{code}/participants", limit=2)
    expected = sql(
        shared_conn,
        """SELECT p.code FROM lab.enrollment e JOIN lab.study s USING (study_id) JOIN lab.participant p USING (participant_id)
           WHERE s.code = %s ORDER BY p.participant_id""",
        (code,),
    )
    assert [p["participant_code"] for p in paged] == [e["code"] for e in expected]
    assert len({p["participant_code"] for p in paged}) == len(paged)  # no participant twice


def test_the_participants_of_a_study_can_be_filtered(client: TestClient) -> None:
    code = client.get("/studies").json()[0]["code"]
    everyone = walk(client, f"/studies/{code}/participants")
    for progress in ("finished", "in_progress", "withdrawn"):
        some = walk(client, f"/studies/{code}/participants", progress=progress)
        assert [p["participant_code"] for p in some] == [
            p["participant_code"] for p in everyone if p["progress"] == progress
        ]
    control = walk(client, f"/studies/{code}/participants", group="control")
    assert control
    assert {p["group_label"] for p in control} == {"control"}


def test_participants_of_a_missing_study_are_a_404_not_an_empty_list(client: TestClient) -> None:
    assert client.get("/studies/NOPE-99/participants").status_code == 404


# ---------------------------------------------------------------- participants


def test_participants_in_pages(client: TestClient, shared_conn: Conn) -> None:
    paged = walk(client, "/participants", limit=3)
    expected = sql(shared_conn, "SELECT code FROM lab.participant ORDER BY participant_id")
    assert [p["code"] for p in paged] == [e["code"] for e in expected]


def test_the_withdrawn_filter(client: TestClient, shared_conn: Conn) -> None:
    for flag, condition in ((True, "withdrawn_on IS NOT NULL"), (False, "withdrawn_on IS NULL")):
        got = walk(client, "/participants", withdrawn=str(flag).lower(), limit=7)
        (row,) = sql(shared_conn, f"SELECT count(*) AS n FROM lab.participant WHERE {condition}")
        assert len(got) == row["n"]
        assert all((p["withdrawn_on"] is not None) is flag for p in got)


def test_a_participant_and_the_studies_they_are_in(client: TestClient, shared_conn: Conn) -> None:
    code = walk(client, "/participants")[0]["code"]
    detail = client.get(f"/participants/{code}").json()
    (row,) = sql(
        shared_conn,
        "SELECT count(*) AS n FROM lab.enrollment e JOIN lab.participant p USING (participant_id) WHERE p.code = %s",
        (code,),
    )
    assert len(detail["enrollments"]) == row["n"]
    assert {e["participant_code"] for e in detail["enrollments"]} == {code}


def test_a_missing_participant_is_a_404(client: TestClient) -> None:
    assert client.get("/participants/P000000").status_code == 404


# ---------------------------------------------------------------- sessions


def test_sessions_come_newest_first_and_every_one_exactly_once(client: TestClient, shared_conn: Conn) -> None:
    paged = walk(client, "/sessions", limit=7)
    (row,) = sql(shared_conn, "SELECT count(*) AS n FROM lab.session")
    assert len(paged) == row["n"]
    ids = [s["session_id"] for s in paged]
    assert len(set(ids)) == len(ids)
    keys = [(s["starts_at"], s["session_id"]) for s in paged]
    assert keys == sorted(keys, reverse=True)


def test_the_cursor_survives_sessions_that_start_at_the_same_moment(lab: Any) -> None:
    # Two sessions at the same instant (two rooms): the order is (starts_at, id), so neither is skipped or repeated.
    for i, room in enumerate(("R91", "R92", "R93")):
        code = f"P91{i:02d}"
        lab.enrolled(code)
        assert lab.create_session(code, room=room).status_code == 201
    got = walk(lab.client, "/sessions", study=lab.study, limit=1)
    assert len(got) == 3
    assert len({s["session_id"] for s in got}) == 3
    assert {s["starts_at"] for s in got} == {got[0]["starts_at"]}


def test_session_filters_agree_with_sql(client: TestClient, shared_conn: Conn) -> None:
    for status in ("completed", "scheduled", "cancelled", "no_show"):
        got = walk(client, "/sessions", status=status, limit=50)
        (row,) = sql(shared_conn, "SELECT count(*) AS n FROM lab.session WHERE status = %s", (status,))
        assert len(got) == row["n"], status
        assert {s["status"] for s in got} <= {status}

    study = client.get("/studies").json()[0]["code"]
    got = walk(client, "/sessions", study=study, limit=50)
    (row,) = sql(
        shared_conn,
        "SELECT count(*) AS n FROM lab.session s JOIN lab.study st USING (study_id) WHERE st.code = %s",
        (study,),
    )
    assert len(got) == row["n"]

    participant = got[0]["participant_code"]
    mine = walk(client, "/sessions", participant=participant)
    assert mine
    assert {s["participant_code"] for s in mine} == {participant}

    room = got[0]["room"]
    in_room = walk(client, "/sessions", room=room, limit=50)
    (row,) = sql(shared_conn, "SELECT count(*) AS n FROM lab.session WHERE room = %s", (room,))
    assert len(in_room) == row["n"]


def test_session_time_window(client: TestClient, shared_conn: Conn) -> None:
    (row,) = sql(shared_conn, "SELECT min(starts_at) AS lo, max(starts_at) AS hi FROM lab.session")
    middle = row["lo"] + (row["hi"] - row["lo"]) / 2
    before = walk(client, "/sessions", starts_to=middle.isoformat(), limit=50)
    after = walk(client, "/sessions", starts_from=middle.isoformat(), limit=50)
    (total,) = sql(shared_conn, "SELECT count(*) AS n FROM lab.session")
    assert before and after
    assert len(before) + len(after) == total["n"]  # from is inclusive, to is exclusive: nothing counted twice
    assert all(s["starts_at"] < middle.isoformat().replace("+00:00", "Z") for s in before)


def test_a_time_without_a_utc_offset_is_refused(client: TestClient) -> None:
    response = client.get("/sessions", params={"starts_from": "2026-01-01T00:00:00"})
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "query.starts_from"


@pytest.mark.parametrize(
    ("params", "where"),
    [
        ({"limit": 0}, "query.limit"),
        ({"limit": 201}, "query.limit"),
        ({"status": "lost"}, "query.status"),
        ({"room": "R1"}, "query.room"),
    ],
)
def test_bad_query_parameters_name_the_parameter(client: TestClient, params: dict[str, Any], where: str) -> None:
    response = client.get("/sessions", params=params)
    assert response.status_code == 422
    assert response.json()["type"].endswith("validation-error")
    assert response.json()["errors"][0]["where"] == where


@pytest.mark.parametrize("cursor", ["!!!", "e30", "W10", "WyJ4Il0", "bm90IGpzb24"])
def test_a_cursor_that_is_not_ours_is_refused(client: TestClient, cursor: str) -> None:
    for path in ("/sessions", "/participants"):
        response = client.get(path, params={"cursor": cursor})
        assert response.status_code == 422, (path, cursor)
        assert response.json()["type"].endswith("invalid-cursor")


def test_a_session_has_its_devices_and_recordings(client: TestClient, shared_conn: Conn) -> None:
    (row,) = sql(
        shared_conn,
        """SELECT s.session_id, count(r.recording_id) AS n FROM lab.session s
           JOIN lab.recording r USING (session_id) GROUP BY s.session_id ORDER BY n DESC, s.session_id LIMIT 1""",
    )
    detail = client.get(f"/sessions/{row['session_id']}").json()
    assert len(detail["recordings"]) == row["n"]
    devices = sql(
        shared_conn, "SELECT device_id FROM lab.session_device WHERE session_id = %s ORDER BY 1", (row["session_id"],)
    )
    assert [d["device_id"] for d in detail["devices"]] == [d["device_id"] for d in devices]
    assert detail["protocol_version"].startswith("v")
    assert isinstance(detail["notes"], dict)
    assert detail["status"] == "completed"


def test_a_missing_session_and_ids_that_cannot_exist(client: TestClient) -> None:
    assert client.get("/sessions/999999999").status_code == 404
    for bad in ("0", "-1", "abc", str(2**63)):
        assert client.get(f"/sessions/{bad}").status_code == 422, bad


# ---------------------------------------------------------------- recordings


@pytest.fixture(scope="module")
def a_recording(client: TestClient) -> dict[str, Any]:
    """The first recording of the first completed session that has trials."""
    for session in walk(client, "/sessions", status="completed", limit=50):
        detail = client.get(f"/sessions/{session['session_id']}").json()
        for recording in detail["recordings"]:
            if recording["n_trials"] > 2:
                return dict(client.get(f"/recordings/{recording['recording_id']}").json())
    raise AssertionError("the seed has no recording with trials")


def test_a_recording_agrees_with_the_table(client: TestClient, shared_conn: Conn, a_recording: dict[str, Any]) -> None:
    (row,) = sql(shared_conn, "SELECT * FROM lab.recording WHERE recording_id = %s", (a_recording["recording_id"],))
    for field in (
        "session_id",
        "device_id",
        "modality",
        "block_no",
        "sampling_rate_hz",
        "n_channels",
        "size_bytes",
        "qc",
    ):
        assert a_recording[field] == row[field], field
    assert a_recording["sha256"] == row["sha256"]
    assert float(a_recording["duration_s"]) == float(row["duration_s"])
    assert len(a_recording["channels"]) == row["n_channels"]
    assert [c["channel_no"] for c in a_recording["channels"]] == list(range(1, row["n_channels"] + 1))


def test_device_calibrated_is_the_calibration_that_covered_the_day(
    client: TestClient, shared_conn: Conn, a_recording: dict[str, Any]
) -> None:
    (row,) = sql(
        shared_conn,
        """SELECT EXISTS (
               SELECT 1 FROM lab.recording r JOIN lab.calibration c ON c.device_id = r.device_id
               WHERE r.recording_id = %s AND c.passed
                 AND c.performed_on <= (r.recorded_at AT TIME ZONE 'America/Sao_Paulo')::date
                 AND (r.recorded_at AT TIME ZONE 'America/Sao_Paulo')::date < c.valid_until) AS covered""",
        (a_recording["recording_id"],),
    )
    assert a_recording["device_calibrated"] is row["covered"]


def test_a_missing_recording_is_a_404(client: TestClient) -> None:
    assert client.get("/recordings/999999999").status_code == 404
    assert client.get("/recordings/999999999/trials").status_code == 404


def test_trials_in_pages_and_their_filters(client: TestClient, shared_conn: Conn, a_recording: dict[str, Any]) -> None:
    rid = a_recording["recording_id"]
    paged = walk(client, f"/recordings/{rid}/trials", limit=2)
    expected = sql(
        shared_conn, "SELECT trial_no, valid FROM lab.trial WHERE recording_id = %s ORDER BY trial_no", (rid,)
    )
    assert [t["trial_no"] for t in paged] == [e["trial_no"] for e in expected]
    assert all(t["features"] is None for t in paged)  # not asked for

    valid = walk(client, f"/recordings/{rid}/trials", valid="true")
    assert [t["trial_no"] for t in valid] == [e["trial_no"] for e in expected if e["valid"]]
    condition = paged[0]["condition"]
    same = walk(client, f"/recordings/{rid}/trials", condition=condition)
    assert same
    assert {t["condition"] for t in same} == {condition}


def test_trials_with_their_feature_values(client: TestClient, shared_conn: Conn, a_recording: dict[str, Any]) -> None:
    rid = a_recording["recording_id"]
    trials = walk(client, f"/recordings/{rid}/trials", include_features="true", limit=50)
    stored = sql(
        shared_conn,
        """SELECT t.trial_no, tf.channel_no, fd.name, tf.value
           FROM lab.trial_feature tf JOIN lab.trial t USING (trial_id) JOIN lab.feature_def fd USING (feature_id)
           WHERE t.recording_id = %s ORDER BY t.trial_no, tf.channel_no, tf.feature_id""",
        (rid,),
    )
    flat = [(t["trial_no"], f["channel_no"], f["feature"], f["value"]) for t in trials for f in t["features"]]
    assert flat == [(s["trial_no"], s["channel_no"], s["name"], s["value"]) for s in stored]
    assert flat  # the test would prove nothing on a recording without features


def test_features_cap_the_page_size(client: TestClient, a_recording: dict[str, Any]) -> None:
    response = client.get(
        f"/recordings/{a_recording['recording_id']}/trials", params={"include_features": "true", "limit": 51}
    )
    assert response.status_code == 422
    assert response.json()["type"].endswith("limit-too-large")


# ---------------------------------------------------------------- devices


def test_devices_and_their_calibration_state(client: TestClient, shared_conn: Conn) -> None:
    body = client.get("/devices").json()
    (row,) = sql(shared_conn, "SELECT (now() AT TIME ZONE 'America/Sao_Paulo')::date AS today")
    assert body["as_of"] == row["today"].isoformat()  # the lab's day, not the server's
    (count,) = sql(shared_conn, "SELECT count(*) AS n FROM lab.device")
    assert len(body["items"]) == count["n"]
    states = {d["calibration_status"] for d in body["items"]}
    assert states <= {"retired", "never_calibrated", "overdue", "due_soon", "ok"}


def test_the_filters_of_the_device_list(client: TestClient) -> None:
    everything = client.get("/devices").json()["items"]
    some_kind = everything[0]["kind"]
    only = client.get("/devices", params={"kind": some_kind}).json()["items"]
    assert [d["device_id"] for d in only] == [d["device_id"] for d in everything if d["kind"] == some_kind]
    some_status = everything[0]["calibration_status"]
    only = client.get("/devices", params={"calibration_status": some_status}).json()["items"]
    assert {d["calibration_status"] for d in only} == {some_status}


def test_as_of_moves_the_deadline(client: TestClient) -> None:
    device = next(
        d for d in client.get("/devices").json()["items"] if d["valid_until"] and d["calibration_status"] != "retired"
    )
    deadline = date.fromisoformat(device["valid_until"])
    on_time = client.get(
        f"/devices/{device['device_id']}", params={"as_of": (deadline - timedelta(days=20)).isoformat()}
    ).json()
    soon = client.get(
        f"/devices/{device['device_id']}", params={"as_of": (deadline - timedelta(days=1)).isoformat()}
    ).json()
    late = client.get(f"/devices/{device['device_id']}", params={"as_of": deadline.isoformat()}).json()
    assert (on_time["calibration_status"], soon["calibration_status"], late["calibration_status"]) == (
        "ok",
        "due_soon",
        "overdue",
    )
    assert late["as_of"] == deadline.isoformat()
    assert late["days_overdue"] == 0
    assert (
        client.get(
            f"/devices/{device['device_id']}", params={"as_of": (deadline + timedelta(days=5)).isoformat()}
        ).json()["days_overdue"]
        == 5
    )


def test_as_of_is_forgotten_after_the_request(client: TestClient) -> None:
    # as_of is set with is_local: the next request on the same pooled connection must not inherit it.
    client.get("/devices", params={"as_of": "2000-01-01"})
    assert client.get("/devices").json()["as_of"] != "2000-01-01"
    today = datetime.now(timezone.utc).date()
    assert abs((date.fromisoformat(client.get("/devices").json()["as_of"]) - today).days) <= 1


def test_a_device_with_its_calibrations_newest_first(client: TestClient, shared_conn: Conn) -> None:
    device_id = client.get("/devices").json()["items"][0]["device_id"]
    detail = client.get(f"/devices/{device_id}").json()
    (row,) = sql(shared_conn, "SELECT count(*) AS n FROM lab.calibration WHERE device_id = %s", (device_id,))
    assert len(detail["calibrations"]) == row["n"]
    days = [c["performed_on"] for c in detail["calibrations"]]
    assert days == sorted(days, reverse=True)
    assert client.get("/devices/999999").status_code == 404


# ---------------------------------------------------------------- reports


def test_monthly_throughput_is_the_materialized_view(client: TestClient, shared_conn: Conn) -> None:
    got = client.get("/reports/monthly-throughput").json()
    expected = sql(shared_conn, "SELECT * FROM lab.mv_monthly_throughput ORDER BY month, study_code")
    assert [(g["month"], g["study_code"], g["recordings"]) for g in got] == [
        (e["month"].isoformat(), e["study_code"], e["recordings"]) for e in expected
    ]
    study = got[0]["study_code"]
    only = client.get("/reports/monthly-throughput", params={"study": study}).json()
    assert only
    assert {r["study_code"] for r in only} == {study}


def test_uncalibrated_recordings_add_up(client: TestClient, shared_conn: Conn) -> None:
    got = client.get("/reports/uncalibrated-recordings").json()
    (row,) = sql(shared_conn, "SELECT count(*) AS n FROM bi.fact_recording WHERE NOT device_calibrated")
    assert sum(g["recordings"] for g in got) == row["n"]
    counts = [g["recordings"] for g in got]
    assert counts == sorted(counts, reverse=True)
