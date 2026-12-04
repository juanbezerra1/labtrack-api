# labtrack-api

[![CI](https://github.com/juanbezerra1/labtrack-api/actions/workflows/ci.yml/badge.svg)](https://github.com/juanbezerra1/labtrack-api/actions/workflows/ci.yml)

**A REST API over a PostgreSQL schema: the database refuses bad data, and the API explains why.**

It is built on [labtrack-db](https://github.com/juanbezerra1/labtrack-db), the schema of an invented biosignal lab
(studies, participants, sessions, recordings, trials and the devices that made them) that I wrote before; every row it
serves is synthetic. FastAPI and psycopg 3, raw SQL, no ORM. What it is for is not the CRUD but the edges: a constraint of
PostgreSQL turned into `409 room-already-booked`, two database roles, transactions that are visible in the code, a race
between two requests that is tested without luck, and a test-suite that runs against a real PostgreSQL and that I have
seen fail on purpose.

Português: [README.pt-BR.md](README.pt-BR.md)

What the API answers when a booking overlaps another one in the same room: PostgreSQL refuses the row, and
the API turns the name of the constraint into this document (more answers
[further down](#when-the-database-says-no)):

```json
{
  "type": "urn:labtrack-api:problem:room-already-booked",
  "title": "The room is already booked at that time",
  "status": 409,
  "detail": "Key (room, during)=(R05, [\"2026-12-04 12:30:00+00\",\"2026-12-04 14:00:00+00\")) conflicts with existing key (room, during)=(R05, [\"2026-12-04 12:00:00+00\",\"2026-12-04 13:30:00+00\")).",
  "instance": "/sessions",
  "constraint": "session_room_no_overlap"
}
```

## At a glance

| | |
|---|---:|
| Endpoints | 23 |
| Of them, endpoints that change data | 8 |
| Database constraints with an answer of their own | 18 |
| Problem types, each with a status and a title | 53 |
| Data-quality checks of labtrack-db that stay at zero | 12 |
| Ways the tests are broken on purpose, all noticed | 17 |

If you only have five minutes, read in this order: the [guided tour](#the-guided-tour), the three answers in
[when the database says no](#when-the-database-says-no),
[`docs/design-notes.md`](docs/design-notes.md) (why it looks like this, and twelve traps I fell into), and
[`tests/test_writes_sessions.py`](tests/test_writes_sessions.py), where the race between two requests is tested.

```mermaid
flowchart LR
    C["client"] --> K["API key"]
    K --> M["request models"]
    M --> R["route rules"]
    R --> P[("PostgreSQL: constraints and triggers")]
    P --> T["constraint name to problem type"]
    K -.-> E["application/problem+json"]
    M -.-> E
    R -.-> E
    T --> E
```

## Quick start

You need Docker, and the repository [labtrack-db](https://github.com/juanbezerra1/labtrack-db) next to this one: the schema
and the data come from there.

```bash
git clone https://github.com/juanbezerra1/labtrack-db.git
git clone https://github.com/juanbezerra1/labtrack-api.git
cd labtrack-api
docker compose up --build -d
docker compose ps
```

Wait until `api` shows `healthy` (`docker compose logs setup` says what the schema and seed step did). Then ask it
something with the demo key (it is public, it is in [`docker-compose.yml`](docker-compose.yml): do not publish the port
of a computer that matters):

```bash
curl -H "X-API-Key: demo-key-change-me-0000" http://localhost:8000/studies
```

Then open <http://localhost:8000/docs>, press **Authorize** and paste the key: every route can be tried from there.
`docker compose down -v` stops everything and deletes the database.

Things that go differently on your machine:

* **Windows PowerShell:** `curl` is an alias of another command there. Write `curl.exe -H "X-API-Key:
  demo-key-change-me-0000" http://localhost:8000/studies`, or use the page `/docs`.
* **Port 8000 is taken.** Start with `LABTRACK_API_PORT=8001 docker compose up --build -d` (PowerShell:
  `$env:LABTRACK_API_PORT = "8001"; docker compose up --build -d`).
* **No Docker.** You need a PostgreSQL 16 where you may create a database, Python 3.10 or newer, and labtrack-db cloned
  next to this repository:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ../labtrack-db -e .
export LABTRACK_DSN=postgresql://USER:PASSWORD@localhost:5432/labtrack
labtrack createdb && labtrack migrate && labtrack seed --scale small
python -c "import secrets; print(secrets.token_urlsafe(24))"
export LABTRACK_API_KEYS=me:write:PASTE-THE-KEY-IT-PRINTED
labtrack-api
```

On Windows write `py -m venv .venv`, activate with `.venv\Scripts\Activate.ps1`, install with `py -m pip install -e
../labtrack-db -e .`, set variables as `$env:LABTRACK_DSN = "..."` and start the server with `py -m labtrack_api`.
If PowerShell will not activate the environment ("running scripts is disabled on this system"), run
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once and open a new window.

## The guided tour

[`scripts/tour.py`](scripts/tour.py) uses nothing but the standard library, so it runs before you install anything.
It registers two participants, books a session, is refused on purpose (the room is taken), completes the session by
delivering a recording, stores trials, is refused again on purpose (a trial that ends after the recording), and reads
everything back. It **writes** to the database, so run it against the one the quick start created. The key comes from
`--key` or from the variable `LABTRACK_API_KEY`, and must be a write key.

```bash
python3 scripts/tour.py --url http://localhost:8000 --key demo-key-change-me-0000
```

On Windows: `py scripts/tour.py --url http://localhost:8000 --key demo-key-change-me-0000`. This is what it printed on a
fresh database (`labtrack_demo` is the name of the database where I ran it, the dates are those of the day, since the tour
books a week ahead, and the numbers of the session and the recording depend on what the database already holds):

```console
$ python3 scripts/tour.py --url http://localhost:8000 --key demo-key-change-me-0000
 1. GET   /health                                200  ok, database labtrack_demo
 2. GET   /studies                               200  3 studies; the tour uses EMG-03
 3. POST  /participants                          201  registered P9001
 4. POST  /studies/EMG-03/enrollments            201  P9001 joined EMG-03
 5. POST  /participants                          201  registered P9002
 6. POST  /studies/EMG-03/enrollments            201  P9002 joined EMG-03
 7. GET   /researchers /devices /sessions        200  Hugo Ferraz, SN-EMG-01, room R05
 8. POST  /sessions                              201  session 262: P9001, R05, 2026-12-04 09:00-10:30
 9. POST  /sessions                              409  room-already-booked (on purpose)
      The room is already booked at that time; constraint session_room_no_overlap
10. POST  /sessions/262/complete                 200  status completed, recording 461
11. POST  /recordings/461/trials                 201  3 trials, 4 values
12. POST  /recordings/461/trials                 422  trial-beyond-recording (on purpose)
      Trial 4 ends after 60.00 s, the duration of the recording.
13. GET   /recordings/461/trials                 200  3 trials, 4 values
14. PATCH /recordings/461                        200  qc passed; 2 of 3 trials valid (66.7 %)

The tour is over: 18 requests, nothing unexpected.
```

Every run registers two new participants (`P9001` and `P9002`, or the next free codes), so you can run it again. The
tour exits with 1 if the API answers something it did not expect.

## When the database says no

The rules of the lab live in the database, so the API does not copy them: it lets PostgreSQL refuse the row, reads the
*name of the constraint* that said no, and turns it into a status and a sentence. Three answers, from three different
places. Booking room R05 from 09:30 to 11:00 when another session holds it from 09:00 to 10:30 is refused by an
**exclusion constraint** (the times in the sentence are UTC; the lab is in UTC-3):

```json
{
  "type": "urn:labtrack-api:problem:room-already-booked",
  "title": "The room is already booked at that time",
  "status": 409,
  "detail": "Key (room, during)=(R05, [\"2026-12-04 12:30:00+00\",\"2026-12-04 14:00:00+00\")) conflicts with existing key (room, during)=(R05, [\"2026-12-04 12:00:00+00\",\"2026-12-04 13:30:00+00\")).",
  "instance": "/sessions",
  "constraint": "session_room_no_overlap"
}
```

A session before the participant signed the consent is refused by a **trigger** of labtrack-db, which writes its own
sentence:

```json
{
  "type": "urn:labtrack-api:problem:session-before-consent",
  "title": "The session is before the consent date",
  "status": 422,
  "detail": "session on 2026-10-20 is before the participant signed consent (2026-10-28)",
  "instance": "/sessions",
  "constraint": "session_before_consent"
}
```

A trial that ends after its recording does is refused by **the route**: a `CHECK` cannot look at another table, and
labtrack-db has no trigger for this one (its check `trial_beyond_recording` finds such rows afterwards), so the route
keeps the rule before the data is stored, and nothing of the batch is stored:

```json
{
  "type": "urn:labtrack-api:problem:trial-beyond-recording",
  "title": "A trial ends after its recording does",
  "status": 422,
  "detail": "Trial 4 ends after 60.00 s, the duration of the recording.",
  "instance": "/recordings/461/trials"
}
```

All errors have this shape ([RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html)): a missing key, a malformed body, a
query that takes too long, and a bug too (that one says nothing about the server). The 53 types are in
[`docs/endpoints.md`](docs/endpoints.md), next to the 23 routes and examples of what to send.

## The twelve checks stay at zero

labtrack-db has twelve data-quality checks, each counting the rows that break one rule of the lab: `labtrack check`
must say zero for all of them. The API is what writes to this database, so it has to keep that promise, and each rule
has an owner:

| labtrack-db check | Who keeps it at zero | The answer to a request that would break it |
|---|---|---|
| `room_double_booked` | the exclusion constraint `session_room_no_overlap` | `409 room-already-booked` |
| `visits_out_of_order` | the route, under a lock on the participant's row | `422 visit-out-of-order` |
| `completed_without_recording` | one request stores the recordings and sets the status | `422 validation-error` |
| `recording_outside_session` | the route, on the half-open window of the session | `422 recording-outside-session` |
| `recording_of_uncompleted_session` | the route | `409 session-not-completed` |
| `trial_beyond_recording` | the route, on the values as stored | `422 trial-beyond-recording` |
| `feature_for_missing_channel` | the route | `422 unknown-channel` |
| `feature_of_wrong_modality` | the route | `422 unknown-feature` |
| `channel_count_mismatch` | nobody has to: `n_channels` is the length of `channels` | (it cannot be sent wrong) |
| `session_after_withdrawal` | a trigger of labtrack-db | `422 session-after-withdrawal` |
| `device_used_after_retirement` | the route | `422 device-retired` |
| `researcher_not_employed` | the route | `422 researcher-not-employed` |

[`tests/test_invariants.py`](tests/test_invariants.py) proves it the other way round: it sends hundreds of random,
seeded requests, good and bad, and then asks the database to run the twelve checks.

## How it is built

* **FastAPI and psycopg 3, raw SQL.** A value never becomes part of the SQL text. The schema belongs to labtrack-db, and
  the API checks, when it starts, that every column it uses exists, and says what is missing if not.
* **Two connection pools, two roles.** Reads run as `labtrack_reader` in read-only transactions; writes run as
  `labtrack_writer`, which cannot change the schema. The roles come from labtrack-db's migration 0007.
* **Transactions in plain sight.** Connections are in autocommit mode; a unit of work says `with db.transaction():`
  where it happens.
* **Keyset pagination**, not `OFFSET`: `next_cursor` in, next page out, no row twice and none skipped.
* **API keys** with two scopes (read, write), compared as SHA-256 digests in constant time.
* **Problem documents** for every error, built from the constraint that refused the data.

The reasons, and what went wrong on the way, are in [`docs/design-notes.md`](docs/design-notes.md).

## Configuration

Read once, when the server starts. A wrong value stops it with a message that says which variable and what to do.

| Variable | What it does | Default |
|---|---|---|
| `LABTRACK_DSN` | PostgreSQL connection string (the same variable the `labtrack` command uses) | `postgresql://labtrack:labtrack@localhost:5432/labtrack` |
| `LABTRACK_API_KEYS` | The keys, as `name:scope:key` separated by commas. The scope is `read` or `write`; a key has at least 16 characters | none: the server will not start |
| `LABTRACK_API_AUTH` | `on`, or `off` to let everyone do everything (for your own computer only) | `on` |
| `LABTRACK_API_READ_ROLE` | Database role the read pool switches to; set it empty to run as the login user | `labtrack_reader` |
| `LABTRACK_API_WRITE_ROLE` | Database role the write pool switches to; set it empty to run as the login user | `labtrack_writer` |
| `LABTRACK_API_POOL_MAX` | Most connections each of the two pools opens | `8` |

`labtrack-api --host 0.0.0.0 --port 8000` chooses the address (the default is `127.0.0.1:8000`). The server speaks HTTP
only: put it behind HTTPS before a key crosses a network.

## Tests and CI

```bash
python -m pip install -e ../labtrack-db -e ".[dev]"
export LABTRACK_TEST_DSN=postgresql://postgres:postgres@localhost:5432/postgres
pytest
```

On Windows: `py -m pip install -e ../labtrack-db -e ".[dev]"` and `$env:LABTRACK_TEST_DSN = "..."`. The user in the
connection string must be able to create databases. The tests create their own, with random names, from a template
that holds labtrack-db's seed, and drop them at the end; nothing you have is touched. Without `LABTRACK_TEST_DSN` the
tests that need a server are skipped, and the ones that do not still run.

They cover every route against what plain SQL says; the writes and what the database refuses; two requests at the same
moment (made deterministic with a trigger that sleeps, not with luck); the twelve checks after random traffic; the two
roles and what each cannot do; every error answer; a server that closes its connections; the keys and the settings; and
this documentation: the numbers above, the table of routes, the table of problem types, the environment variables, the
three answers shown here, every link and every path, and that the two READMEs have the same commands and the same
outputs. The guided tour is run against a real server and its output is compared with the one printed above; the wheel
is built and opened.

`python scripts/mutation_check.py` goes one step further: it copies the project, breaks it in 17 plausible ways (the row
lock forgotten, a role not switched, a key that is always accepted...), and checks that the tests notice each one. The
last run caught 17 of 17 in about two and a half minutes.

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs `ruff`, `mypy` (strict) and `pytest` against a `postgres:16`
service on Python 3.10, 3.13 and 3.14, and a second job builds the images with `docker compose`, waits for `/health` and
asks for `/studies` with and without a key.

## Repository layout

| Path | What is in it |
|---|---|
| `src/labtrack_api/` | The package: `app.py`, `auth.py`, `db.py`, `errors.py`, `models.py`, `pagination.py`, `settings.py` and one module per resource in `routes/` |
| `tests/` | The test-suite; `helpers.py` builds a small world of its own in a private copy of the database |
| `docs/endpoints.md` | The routes, how a request is judged, what to send, every problem type |
| `docs/design-notes.md` | The decisions, twelve traps, and what would change for a bigger lab |
| `scripts/tour.py` | The guided tour (standard library only) |
| `scripts/mutation_check.py` | Breaks the code in 17 ways and checks that the tests notice |
| `scripts/endpoints_table.py` | Prints the table of routes for the docs, from the code |
| `scripts/problems_table.py` | Prints the table of problem types for the docs, from the code |
| `scripts/compose-setup.sh` | What the `setup` service of the compose file runs: schema and seed |
| `docker-compose.yml` | PostgreSQL 16, the schema and the seed, and this API |
| `Dockerfile` | The API alone, as a non-root user, with a health check |

## Limits

* The data is synthetic and so are the numbers. Nothing here is a result.
* **What ran where.** I wrote this where there is no Docker daemon. The compose file passed `docker compose config` and
  the steps of its setup script were run by hand against a PostgreSQL, but I never built the images myself. The workflow
  `ci.yml` ran on GitHub for the first time on 27 November 2026, on the first commit, and the run is green, the job `docker`
  (the image builds and the stack answers) included. I have run the tests only on Linux, never on Windows.
* The CI tests the API against the `main` branch of labtrack-db, not against a pinned version: a change there can turn
  this repository red.
* Not every table has write routes. Participants, enrollments, sessions, recordings and trials do; researchers, devices
  and calibrations are read-only, and a participant cannot withdraw through the API.
* The keys are not a user system: no expiry, no record of who did what, no rate limit. The two roles are one login that
  switches with `SET ROLE`, which protects against a bug in a route and not against someone who can run their own SQL.
* The report `/reports/monthly-throughput` reads a materialized view that the API cannot refresh, so it can be older than
  the data.
* The `POST` routes have no idempotency key: a client that times out and sends the same request again may get a 409 for
  what the first one created.
* [`docs/design-notes.md`](docs/design-notes.md) ends with what would change at a larger scale. None of it is done.

## License

MIT, see [`LICENSE`](LICENSE).
