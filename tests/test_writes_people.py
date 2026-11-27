"""Creating participants and enrolling them."""

from __future__ import annotations

import pytest

from .helpers import Lab


def test_a_participant_is_created_and_can_be_read_back(lab: Lab) -> None:
    before = lab.count("participant")
    response = lab.create_participant("P9001", birth_year=1985, sex="M", dominant_hand="left")
    assert response.status_code == 201
    assert response.headers["location"] == "/participants/P9001"
    assert response.json() == {
        "code": "P9001", "birth_year": 1985, "sex": "M", "dominant_hand": "left",
        "consent_signed_on": "2026-10-01", "withdrawn_on": None,
    }  # fmt: skip
    assert lab.count("participant") == before + 1
    assert lab.client.get("/participants/P9001").json()["birth_year"] == 1985


def test_the_same_code_twice_is_a_409_that_names_the_constraint(lab: Lab) -> None:
    assert lab.create_participant("P9001").status_code == 201
    response = lab.create_participant("P9001")
    assert response.status_code == 409
    body = response.json()
    assert body["type"] == "urn:labtrack-api:problem:participant-code-taken"
    assert body["constraint"] == "participant_code_key"
    assert "P9001" in body["detail"]  # PostgreSQL's own sentence: Key (code)=(P9001) already exists.


@pytest.mark.parametrize(
    ("field", "value", "where"),
    [
        ("code", "P12", "body.code"),
        ("code", "p0001", "body.code"),
        ("birth_year", 1929, "body.birth_year"),
        ("birth_year", 2011, "body.birth_year"),
        ("sex", "X", "body.sex"),
        ("dominant_hand", "both", "body.dominant_hand"),
        ("consent_signed_on", "yesterday", "body.consent_signed_on"),
        ("nickname", "Bob", "body.nickname"),  # a field the API does not know is an error, not ignored
    ],
)
def test_a_bad_participant_is_refused_with_its_place_in_the_request(
    lab: Lab, field: str, value: object, where: str
) -> None:
    before = lab.count("participant")
    response = lab.client.post("/participants", json=lab.participant_body("P9002") | {field: value})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["where"] == where
    assert lab.count("participant") == before


def test_a_missing_field_is_named(lab: Lab) -> None:
    response = lab.client.post("/participants", json={"code": "P9003"})
    assert response.status_code == 422
    assert {e["where"] for e in response.json()["errors"]} == {
        "body.birth_year", "body.sex", "body.dominant_hand", "body.consent_signed_on",
    }  # fmt: skip
    assert "4 problems" in response.json()["detail"]


def test_a_rule_the_models_do_not_know_is_still_enforced_and_never_shows_the_row(lab: Lab) -> None:
    # The models copy the CHECK constraints, but the database is the authority: add one the API has never heard of.
    with lab.connect() as conn:
        conn.execute("ALTER TABLE lab.participant ADD CONSTRAINT participant_no_p9999 CHECK (code <> 'P9999')")
    response = lab.create_participant("P9999", birth_year=1971)
    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("rule-violated")
    assert body["constraint"] == "participant_no_p9999"
    assert "1971" not in response.text  # PostgreSQL's detail would be "Failing row contains (...)": not passed on


# ---------------------------------------------------------------- enrollments


def test_an_enrollment_starts_at_not_started(lab: Lab) -> None:
    lab.create_participant("P9001")
    response = lab.enroll("P9001", group_label="intervention")
    assert response.status_code == 201
    assert response.headers["location"] == f"/studies/{lab.study}/participants"
    assert response.json() | {"last_completed_at": None} == {
        "study_code": lab.study, "participant_code": "P9001", "group_label": "intervention", "enrolled_on": "2026-10-05",
        "planned_visits": 3, "completed_visits": 0, "scheduled_visits": 0, "missed_visits": 0,
        "last_completed_at": None, "progress": "not_started",
    }  # fmt: skip
    study = lab.client.get(f"/studies/{lab.study}").json()
    assert (study["enrolled"], study["not_started"]) == (1, 1)
    assert lab.client.get("/participants/P9001").json()["enrollments"][0]["study_code"] == lab.study


def test_enrolling_twice_is_a_409(lab: Lab) -> None:
    lab.enrolled("P9001")
    response = lab.enroll("P9001")
    assert response.status_code == 409
    assert response.json()["type"].endswith("already-enrolled")
    assert response.json()["constraint"] == "enrollment_pkey"


def test_an_unknown_study_is_a_404_and_an_unknown_participant_a_422(lab: Lab) -> None:
    lab.create_participant("P9001")
    assert lab.enroll("P9001", study="NOPE-99").status_code == 404
    missing = lab.enroll("P4242")
    assert missing.status_code == 422
    assert missing.json()["type"].endswith("unknown-participant")
    assert "P4242" in missing.json()["detail"]


def test_the_group_must_be_one_the_study_knows(lab: Lab) -> None:
    lab.create_participant("P9001")
    response = lab.enroll("P9001", group_label="placebo")
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "body.group_label"
