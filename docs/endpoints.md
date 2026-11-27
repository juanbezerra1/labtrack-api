# Endpoints

Every route of the API, the key each one needs, the shape of what you send, and what comes back when something goes
wrong. With the server running, the same information is interactive at `/docs` (Swagger UI; its **Authorize** button
takes your key) and machine-readable at `/openapi.json`.

The two big tables below are not typed by hand: `py scripts/endpoints_table.py` and `py scripts/problems_table.py` print
them from the code, and [`tests/test_docs.py`](../tests/test_docs.py) fails when this file differs from what they print.
The request examples are checked too: each one has to be accepted by the model it is named after.

## Routes

| Method | Path | Key | What it does |
|---|---|---|---|
| GET | `/health` | none | Is the API up, and does the database answer? |
| GET | `/studies` | read | List the studies, with how many participants are where |
| GET | `/studies/{code}` | read | One study |
| POST | `/studies/{code}/enrollments` | write | Enroll a participant in a study |
| GET | `/studies/{code}/participants` | read | The participants of a study and how far each one is |
| GET | `/participants` | read | List the participants, in the order they were registered |
| POST | `/participants` | write | Register a participant |
| GET | `/participants/{code}` | read | One participant and their studies |
| GET | `/researchers` | read | The researchers, optionally only those employed on a day |
| GET | `/sessions` | read | List sessions, newest first, with filters |
| POST | `/sessions` | write | Schedule a session |
| GET | `/sessions/{session_id}` | read | One session, with devices and recordings |
| PATCH | `/sessions/{session_id}` | write | Cancel a session, or mark that the participant did not come |
| POST | `/sessions/{session_id}/complete` | write | Complete a session by delivering its recordings |
| GET | `/recordings/{recording_id}` | read | One recording |
| PATCH | `/recordings/{recording_id}` | write | Set the quality-control result of a recording |
| GET | `/recordings/{recording_id}/trials` | read | The trials of a recording, in order, optionally with their feature values |
| POST | `/recordings/{recording_id}/trials` | write | Add trials, with their feature values, to a recording |
| POST | `/sessions/{session_id}/recordings` | write | Add a recording to a completed session |
| GET | `/devices` | read | The devices, with the state of their calibration |
| GET | `/devices/{device_id}` | read | One device and its calibration history |
| GET | `/reports/monthly-throughput` | read | Sessions, recordings and hours recorded per month and study |
| GET | `/reports/uncalibrated-recordings` | read | Devices that made recordings on days no passed calibration covered |

**Key** is the scope the API key needs. `none`: no key. `read`: a read key or a write key. `write`: a write key. The API
has no DELETE route: a session is *cancelled*, not removed, so the history stays.

## How it behaves

**Authentication.** Send the key in the header `X-API-Key`. Without one the answer is `401 missing-api-key` (with
`WWW-Authenticate: ApiKey`); with a key the server does not know, `401 invalid-api-key`; with a read key on a route that
changes data, `403 read-only-key`. The check happens before the body is read. Only the SHA-256 of each key is kept in
memory, and no message ever repeats a key. `/health`, `/docs` and `/openapi.json` need none.

**Lists.** Most lists answer `{"items": [...], "next_cursor": "..."}` and take `limit` (1 to 200, default 50) and
`cursor`. Pass the `next_cursor` of one page as the `cursor` of the next; it is `null` on the last page.

```console
$ curl -H "X-API-Key: demo-key-change-me-0000" "http://localhost:8000/participants?limit=2"
{"items":[{"code":"P0001","birth_year":1984,"sex":"F","dominant_hand":"right","consent_signed_on":"2024-04-09","withdrawn_on":null},{"code":"P0002","birth_year":1963,"sex":"M","dominant_hand":"right","consent_signed_on":"2025-11-09","withdrawn_on":null}],"next_cursor":"WzJd"}
```

The cursor is the sort key of the last row, as JSON in URL-safe base64: `WzJd` is `[2]`, "after participant 2". It is
opaque on purpose (do not build one), and it is not a secret: it holds nothing the previous page did not show. The
sessions' cursor is `(starts_at, session_id)`, so a session added while you read never makes you see a row twice or skip
one. Pages go forward only; there is no "page 7". A cursor that is not one of ours is `422 invalid-cursor`. Three routes
answer a plain array, without pages: `/studies` and the two reports. `/devices` answers `{"as_of": "2026-11-27",
"items": [...]}` because "overdue" depends on a day; ask for another day with `as_of=2026-12-31`.

**Times.** Every moment is written with a UTC offset: `2026-12-04T09:00:00-03:00` or `...Z`. A moment without an offset
is refused, because the lab's calendar is `America/Sao_Paulo` and a server cannot guess which day you meant. Answers
show UTC (`2026-12-04T12:00:00Z`). "The day of a session", for the consent date, the researcher's contract or a device's
retirement, is the day in São Paulo, not in UTC: a session at 22:00 on 31 October there is on 31 October, even though it
is already 1 November in UTC. In a query string write the plus sign as `%2B`
(`starts_from=2026-12-04T09:00:00%2B03:00`); a bare `+` arrives as a space and the answer is a `422 validation-error`
that says where.

**What is refused where.** A request is checked three times, from cheap to authoritative. The request models refuse what
is malformed (a code that is not `P` and digits, a session longer than six hours) and say where, as in
`body.trials.3.onset_s`. The code of a route refuses what needs several rows or a calendar (the researcher was employed
that day, no device was retired, visit 2 comes after visit 1). PostgreSQL refuses the rest, and the answer is built from
the constraint that said no: that is the **Constraint** column of the table at the end of this page.

## Request examples

Each block is accepted by the model whose name follows `json`.

`POST /participants`

```json ParticipantIn
{
  "code": "P0101",
  "birth_year": 1990,
  "sex": "F",
  "dominant_hand": "right",
  "consent_signed_on": "2026-10-15"
}
```

`POST /studies/EMG-03/enrollments`

```json EnrollmentIn
{
  "participant_code": "P0101",
  "group_label": "control",
  "enrolled_on": "2026-10-20"
}
```

`POST /sessions`: books a room and devices for one visit. Every id comes from a `GET` (`/researchers`, `/devices`).

```json SessionIn
{
  "study_code": "EMG-03",
  "participant_code": "P0101",
  "researcher_id": 1,
  "visit_no": 1,
  "room": "R05",
  "starts_at": "2026-12-04T09:00:00-03:00",
  "ends_at": "2026-12-04T10:30:00-03:00",
  "protocol_version": "v2",
  "device_ids": [1],
  "notes": {"booked_by": "front desk"}
}
```

`PATCH /sessions/{session_id}`: only a scheduled session changes, and only to one of these two.

```json SessionPatch
{"status": "cancelled"}
```

`POST /sessions/{session_id}/complete`: a session is completed by delivering what was recorded, in one request. The
recordings are stored and the status changes together, or nothing does. `n_channels` is not sent: it is the length of
`channels`.

```json CompleteIn
{
  "recordings": [
    {
      "device_id": 1,
      "modality": "emg",
      "block_no": 1,
      "sampling_rate_hz": 2000,
      "recorded_at": "2026-12-04T09:05:00-03:00",
      "duration_s": 60.0,
      "size_bytes": 1000000,
      "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "storage_uri": "s3://lab-data/P0101_v1_emg.edf",
      "channels": [
        {"label": "biceps_L", "unit": "uV"},
        {"label": "triceps_L", "unit": "uV"}
      ]
    }
  ]
}
```

`POST /sessions/{session_id}/recordings` takes one of those recordings, without the wrapper, for a session that is
already completed (a second block, a file that arrived later).

`POST /recordings/{recording_id}/trials`: all or nothing. A feature is named as in `lab.feature_def`, belongs to the
recording's modality (`rms`, `mav`, `wl`, `zc`, `ssc`, `mnf`, `mdf`, `iemg` for EMG; `power_delta`, `power_theta`,
`power_alpha`, `power_beta`, `power_gamma` for EEG; `peak_force`, `mean_force`, `rise_time`, `force_cv` for force) and
names a channel the recording has. A rejected trial says why.

```json TrialsIn
{
  "trials": [
    {
      "trial_no": 1,
      "condition": "hold_20_fb",
      "onset_s": 2.0,
      "duration_s": 6.0,
      "features": [
        {"channel_no": 1, "feature": "rms", "value": 12.5},
        {"channel_no": 2, "feature": "rms", "value": 11.0}
      ]
    },
    {
      "trial_no": 2,
      "condition": "hold_20_fb",
      "onset_s": 12.0,
      "duration_s": 6.0,
      "valid": false,
      "reject_reason": "movement artefact",
      "features": []
    }
  ]
}
```

`PATCH /recordings/{recording_id}`: the quality-control result, which can be changed again.

```json QcPatch
{"qc": "passed"}
```

## Problem types

Every error answer is a problem document ([RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html), media type
`application/problem+json`). `type` is `urn:labtrack-api:problem:` followed by the name in the first column, so a client
can `switch` on the end of it; `title` is the same for every occurrence of a type; `detail` says what happened this
time; `instance` is the path of the request; `constraint` names the database constraint that refused the data, when one
did; and a `422 validation-error` lists each field in `errors`, with where it is, what is wrong and a machine name for
it. A validation error never repeats the value that was sent (it could be a whole file's worth of numbers).
`Retry-After` comes with every 503.

| Type | Status | Title | Constraint |
|---|---:|---|---|
| `invalid-api-key` | 401 | The API key is not valid |  |
| `missing-api-key` | 401 | An API key is required |  |
| `read-only-key` | 403 | This key may only read |  |
| `device-not-found` | 404 | There is no such device |  |
| `http-404` | 404 | There is no such address |  |
| `participant-not-found` | 404 | There is no such participant |  |
| `recording-not-found` | 404 | There is no such recording |  |
| `session-not-found` | 404 | There is no such session |  |
| `study-not-found` | 404 | There is no such study |  |
| `http-405` | 405 | That method is not allowed here |  |
| `already-enrolled` | 409 | The participant is already enrolled in this study | `enrollment_pkey` |
| `block-already-recorded` | 409 | The session already has that block of that modality | `recording_block_unique` |
| `conflict` | 409 | The data conflicts with a row that already exists |  |
| `duplicate-file` | 409 | A recording with this SHA-256 is already registered | `recording_sha256_key` |
| `invalid-transition` | 409 | Only a scheduled session can change status |  |
| `participant-code-taken` | 409 | That participant code is already in use | `participant_code_key` |
| `room-already-booked` | 409 | The room is already booked at that time | `session_room_no_overlap` |
| `session-not-completed` | 409 | Recordings belong to completed sessions |  |
| `trial-number-taken` | 409 | The recording already has a trial with that number | `trial_number_unique` |
| `visit-already-exists` | 409 | This participant already has that visit number in this study | `session_visit_unique` |
| `device-not-booked` | 422 | That device is not booked for this session | `recording_session_device_fk` |
| `device-retired` | 422 | A device was already retired |  |
| `duplicate-device` | 422 | A device appears twice in the list | `session_device_pkey` |
| `duplicate-feature` | 422 | A feature appears twice for the same trial and channel | `trial_feature_pkey` |
| `invalid-cursor` | 422 | The cursor is not valid |  |
| `invalid-reference` | 422 | The data refers to a row that does not exist |  |
| `invalid-value` | 422 | A value in the request cannot be used |  |
| `limit-too-large` | 422 | Too many trials for one page with features |  |
| `missing-value` | 422 | A required value is missing |  |
| `not-enrolled` | 422 | The participant is not enrolled in this study | `session_enrollment_fk` |
| `number-out-of-range` | 422 | A number is too large or too small |  |
| `recording-outside-session` | 422 | The recording did not start during the session |  |
| `reject-reason-mismatch` | 422 | A rejected trial needs a reason, and a valid trial must not have one | `trial_reason_iff_rejected` |
| `researcher-not-employed` | 422 | The researcher was not employed on the day of the session |  |
| `rule-violated` | 422 | The data breaks a rule of the database |  |
| `session-after-withdrawal` | 422 | The session is after the participant withdrew | `session_after_withdrawal` |
| `session-before-consent` | 422 | The session is before the consent date | `session_before_consent` |
| `session-before-enrollment` | 422 | The session is before the participant was enrolled | `session_before_enrollment` |
| `session-outside-study` | 422 | The session is outside the study period | `session_outside_study` |
| `text-too-long` | 422 | A text is too long |  |
| `trial-beyond-recording` | 422 | A trial ends after its recording does |  |
| `unknown-channel` | 422 | A feature refers to a channel the recording does not have |  |
| `unknown-device` | 422 | A device of the list does not exist | `session_device_device_id_fkey` |
| `unknown-feature` | 422 | A feature does not exist for this modality |  |
| `unknown-participant` | 422 | That participant does not exist |  |
| `unknown-researcher` | 422 | That researcher does not exist | `session_researcher_id_fkey` |
| `unknown-study` | 422 | That study does not exist |  |
| `validation-error` | 422 | The request is not valid |  |
| `visit-out-of-order` | 422 | Visits must follow each other in time |  |
| `internal-error` | 500 | Something went wrong on the server |  |
| `database-unavailable` | 503 | The database is not available right now |  |
| `query-timeout` | 503 | The query took too long and was cancelled |  |
| `try-again` | 503 | The database could not finish the change; try again |  |

How to read the table:

* **409** means the data is fine but the world is not: the room, the visit number, the file or the trial number is
  already taken, or the session is not in the state the request needs. **422** means the request cannot be right as it
  stands: it is malformed, it refers to something that does not exist, or it breaks a rule of the lab. **404** is
  reserved for a thing named in the *path*; a thing named in the *body* that does not exist is a 422.
* Rows with a constraint can be answers the database gave. Their `detail` is PostgreSQL's own sentence for keys (`Key
  (code)=(P0001) already exists.`) and ours for the trigger rules (`session on ... is before the participant signed
  consent (...)`). For a rule written as a `CHECK`, PostgreSQL's sentence contains the whole row, so the API never shows
  it: the title is all you get.
* `conflict`, `invalid-reference`, `rule-violated`, `missing-value`, `number-out-of-range` and `text-too-long` are the
  fallbacks: a constraint the API has no sentence for is still answered by the class of its error (the first two
  characters of the SQLSTATE), with the constraint named in `constraint`.
* `internal-error` is the only answer that says nothing: the cause goes to the log of the server, with the route and the
  method, and never to the client.
