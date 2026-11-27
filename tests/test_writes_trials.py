"""Trials and their feature values: stored whole or not at all."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from .helpers import Lab, refused


def post(lab: Lab, recording_id: int, *trials: dict[str, Any]) -> Any:
    return lab.client.post(f"/recordings/{recording_id}/trials", json={"trials": list(trials)})


def feature(channel_no: int, name: str, value: Any) -> dict[str, Any]:
    return {"channel_no": channel_no, "feature": name, "value": value}


def nothing_stored(lab: Lab) -> None:
    assert lab.mine("trial") == 0
    assert lab.mine("trial_feature") == 0


# ---------------------------------------------------------------- storing


def test_trials_are_stored_with_their_values(lab: Lab) -> None:
    _, recording = lab.completed()
    ok = lab.trial(1, features=[feature(1, "rms", 12.5), feature(2, "rms", 11.0), feature(1, "mnf", 85.25)])
    rejected = lab.trial(2, onset_s=10.0, valid=False, reject_reason="movement artefact", features=[])
    response = post(lab, recording, ok, rejected)
    assert response.status_code == 201, response.text
    assert response.json() == {"recording_id": recording, "trials_created": 2, "features_created": 3}
    assert response.headers["location"] == f"/recordings/{recording}/trials"

    listed = lab.client.get(f"/recordings/{recording}/trials", params={"include_features": "true"}).json()["items"]
    assert [(t["trial_no"], t["valid"], t["reject_reason"]) for t in listed] == [
        (1, True, None),
        (2, False, "movement artefact"),
    ]
    assert [(f["channel_no"], f["feature"], f["unit"], f["value"]) for f in listed[0]["features"]] == [
        (1, "rms", "uV", 12.5), (1, "mnf", "Hz", 85.25), (2, "rms", "uV", 11.0),
    ]  # fmt: skip
    assert listed[1]["features"] == []
    summary = lab.client.get(f"/recordings/{recording}").json()
    assert (summary["n_trials"], summary["n_valid_trials"], summary["valid_pct"]) == (2, 1, 50.0)
    assert not any(lab.checks().values())


def test_values_come_back_as_they_went_in(lab: Lab) -> None:
    _, recording = lab.completed()
    values = [0.1, -3.5e-9, 1e300, 0.0, 123456.789]
    assert post(lab, recording, lab.trial(1, features=[feature(1, "rms", v) for v in values[:1]] + [
        feature(1, "mav", values[1]), feature(1, "wl", values[2]), feature(1, "zc", values[3]), feature(1, "ssc", values[4]),
    ])).status_code == 201  # fmt: skip
    stored = lab.client.get(f"/recordings/{recording}/trials", params={"include_features": "true"}).json()["items"][0]
    assert sorted(f["value"] for f in stored["features"]) == sorted(values)


def test_times_are_kept_to_the_millisecond_the_database_has(lab: Lab) -> None:
    _, recording = lab.completed()
    assert post(lab, recording, lab.trial(1, onset_s=2.0004, duration_s=5.0006, features=[])).status_code == 201
    stored = lab.client.get(f"/recordings/{recording}/trials").json()["items"][0]
    assert (stored["onset_s"], stored["duration_s"]) == (2.0, 5.001)


def test_a_large_batch_is_stored_in_one_go(lab: Lab) -> None:
    _, recording = lab.completed()
    names = ["rms", "mav", "wl", "zc", "ssc", "mnf", "mdf", "iemg"]
    trials = [
        lab.trial(
            n, onset_s=0.1 * n, duration_s=0.05, features=[feature(1 + i % 4, names[i], n + i / 10) for i in range(8)]
        )
        for n in range(1, 501)
    ]
    response = post(lab, recording, *trials)
    assert response.status_code == 201, response.text
    assert response.json()["trials_created"] == 500
    assert response.json()["features_created"] == 4000
    assert (lab.mine("trial"), lab.mine("trial_feature")) == (500, 4000)
    assert lab.checks()["trial_beyond_recording"] == 0


# ---------------------------------------------------------------- what a feature may be


def test_a_feature_must_exist_for_the_modality_of_the_recording(lab: Lab) -> None:
    _, recording = lab.completed()  # an EMG recording
    for name in ("power_alpha", "peak_force", "nonsense"):
        body = refused(post(lab, recording, lab.trial(1, features=[feature(1, name, 1.0)])), 422, "unknown-feature")
        assert f"{name!r} is not a feature of emg recordings" in body["detail"]
        assert "rms" in body["detail"]
    nothing_stored(lab)
    assert lab.checks()["feature_of_wrong_modality"] == 0


def test_a_feature_must_belong_to_a_channel_the_recording_has(lab: Lab) -> None:
    _, recording = lab.completed()  # 4 channels
    assert post(lab, recording, lab.trial(1, features=[feature(4, "rms", 1.0)])).status_code == 201
    body = refused(post(lab, recording, lab.trial(2, features=[feature(5, "rms", 1.0)])), 422, "unknown-channel")
    assert "channel 5; the recording has 4 channels" in body["detail"]
    assert (lab.mine("trial"), lab.mine("trial_feature")) == (1, 1)
    assert lab.checks()["feature_for_missing_channel"] == 0


# ---------------------------------------------------------------- when a trial happens


def test_a_trial_may_end_with_the_recording_but_not_after_it(lab: Lab) -> None:
    _, recording = lab.completed()  # 60.00 s long
    assert post(lab, recording, lab.trial(1, onset_s=55.0, duration_s=5.0, features=[])).status_code == 201
    body = refused(
        post(lab, recording, lab.trial(2, onset_s=55.0, duration_s=5.001, features=[])), 422, "trial-beyond-recording"
    )
    assert body["detail"] == "Trial 2 ends after 60.00 s, the duration of the recording."
    assert lab.mine("trial") == 1
    assert lab.checks()["trial_beyond_recording"] == 0


def test_one_bad_trial_stops_the_whole_batch(lab: Lab) -> None:
    _, recording = lab.completed()
    batch = [
        lab.trial(1, features=[feature(1, "rms", 1.0)]),
        lab.trial(2, onset_s=59.0, duration_s=5.0, features=[feature(1, "rms", 2.0)]),  # ends after the recording
        lab.trial(3, features=[feature(1, "rms", 3.0)]),
    ]
    body = refused(post(lab, recording, *batch), 422, "trial-beyond-recording")
    assert body["detail"].startswith("Trial 2 ")
    nothing_stored(lab)
    # The same in the other places a batch can go wrong.
    refused(post(lab, recording, batch[0], batch[2] | {"features": [feature(1, "nope", 1.0)]}), 422, "unknown-feature")
    refused(post(lab, recording, batch[0], batch[2] | {"features": [feature(9, "rms", 1.0)]}), 422, "unknown-channel")
    nothing_stored(lab)


def test_a_trial_number_is_used_once_per_recording(lab: Lab) -> None:
    _, recording = lab.completed()
    assert post(lab, recording, lab.trial(1), lab.trial(2)).status_code == 201
    body = refused(post(lab, recording, lab.trial(3), lab.trial(2)), 409, "trial-number-taken")
    assert body["constraint"] == "trial_number_unique"
    assert lab.mine("trial") == 2  # trial 3 was not kept: all or nothing
    assert post(lab, recording, lab.trial(3)).status_code == 201  # and it can be sent again once the clash is gone


def test_the_same_trial_number_in_two_recordings_is_fine(lab: Lab) -> None:
    session_id, first = lab.completed()
    second = lab.client.post(f"/sessions/{session_id}/recordings", json=lab.recording_body(block_no=2)).json()[
        "recording_id"
    ]
    assert post(lab, first, lab.trial(1)).status_code == 201
    assert post(lab, second, lab.trial(1)).status_code == 201


def test_two_batches_with_the_same_trial_at_once_one_wins(lab: Lab) -> None:
    _, recording = lab.completed()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda n: post(lab, recording, lab.trial(1), lab.trial(10 + n)), (1, 2)))
    assert sorted(r.status_code for r in results) == [201, 409]
    assert lab.mine("trial") == 2


def test_a_recording_that_does_not_exist_takes_no_trials(lab: Lab) -> None:
    assert post(lab, 999999, lab.trial(1)).status_code == 404
    nothing_stored(lab)


# ---------------------------------------------------------------- the form of the request


BAD_TRIALS = [
    ({"valid": False}, "body.trials.0"),  # rejected without a reason
    ({"reject_reason": "why"}, "body.trials.0"),  # valid, yet with a reason
    ({"trial_no": 0}, "body.trials.0.trial_no"),
    ({"condition": ""}, "body.trials.0.condition"),
    ({"condition": "a\x00b"}, "body.trials.0.condition"),
    ({"condition": "x" * 61}, "body.trials.0.condition"),
    ({"onset_s": -0.5}, "body.trials.0.onset_s"),
    ({"duration_s": 0}, "body.trials.0.duration_s"),
    ({"duration_s": 1000}, "body.trials.0.duration_s"),
    ({"features": [feature(0, "rms", 1.0)]}, "body.trials.0.features.0.channel_no"),
    ({"features": [feature(1, "rms", "x")]}, "body.trials.0.features.0.value"),
    ({"features": [feature(1, "rms", 1.0), feature(1, "rms", 2.0)]}, "body.trials.0"),  # the same value twice
    ({"colour": "red"}, "body.trials.0.colour"),
]


@pytest.mark.parametrize(("changes", "where"), BAD_TRIALS)
def test_a_badly_formed_trial_is_refused_and_nothing_is_stored(lab: Lab, changes: dict[str, Any], where: str) -> None:
    _, recording = lab.completed()
    response = post(lab, recording, lab.trial(1) | changes)
    assert response.status_code == 422, response.text
    assert response.json()["errors"][0]["where"] == where
    nothing_stored(lab)


def test_a_rejected_trial_with_its_reason_and_a_valid_one_without_are_fine(lab: Lab) -> None:
    _, recording = lab.completed()
    assert (
        post(lab, recording, lab.trial(1, valid=False, reject_reason="x", features=[]), lab.trial(2)).status_code == 201
    )


def test_the_size_of_a_request_is_limited(lab: Lab) -> None:
    _, recording = lab.completed()
    assert post(lab, recording).status_code == 422  # no trials at all
    assert post(lab, recording, *[lab.trial(n, features=[]) for n in range(1, 502)]).status_code == 422
    assert (
        post(lab, recording, lab.trial(1), lab.trial(1)).json()["errors"][0]["where"] == "body"
    )  # the same number twice
    heavy = [
        lab.trial(n, features=[feature(1, f"f{i}", 1.0) for i in range(4001)]) for n in range(1, 6)
    ]  # 20005 values
    response = post(lab, recording, *heavy)
    assert response.status_code == 422
    assert response.json()["errors"][0]["where"] == "body"
    nothing_stored(lab)
