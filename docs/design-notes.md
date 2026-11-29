# Design notes

Why labtrack-api looks the way it does, the traps I fell into while building it, and what I would change for a bigger
lab. The traps name the test that would fail if the mistake came back; [`tests/test_docs.py`](../tests/test_docs.py)
checks that those tests exist.

## The decisions

**Raw SQL, no ORM.** What is interesting here is the schema: constraints, an exclusion constraint, triggers, views, a
materialized view. An ORM would hide that work or repeat it in Python. The routes use psycopg 3 with plain SQL, and a
value never becomes part of the SQL text: `Where` joins conditions that are fixed strings written in the route, and
every value travels as a parameter. The price is more typing and no generated migrations. The schema belongs to
labtrack-db, so the API only checks, when it starts, that every column it uses exists (`verify_database`), and refuses
to start with a message that lists what is missing.

**The database is the authority and the API translates.** PostgreSQL already refuses a room used twice, a visit number
used twice, a session before the consent, a trial with a reason that does not match its validity. The API does not
repeat those rules in `if` statements: it lets the row be refused, reads the *name of the constraint* that said no
(`diag.constraint_name`), and turns it into a status and a sentence. The table is `BY_CONSTRAINT` in
[`errors.py`](../src/labtrack_api/errors.py), and
`test_every_constraint_the_api_translates_still_exists_in_the_database` fails when labtrack-db renames one. A constraint
that is not in the table is still answered by the class of its error (`BY_SQLSTATE`), and anything else is a 500 that
tells the client nothing.

Some rules cannot be constraints, because they compare a row with other rows or with a calendar: the researcher was
employed that day, no device was retired, visit 2 comes after visit 1. Those are the rules labtrack-db's `labtrack
check` looks for afterwards, so the routes keep them *before* the insert. The proof that the two halves fit is
`test_hundreds_of_random_requests_never_break_a_rule`: it sends a seeded random mix of good and bad requests, then asks
the database to run its twelve checks, which must all count zero.

**Two pools, two roles.** Reading and writing are different jobs. The read pool runs as `labtrack_reader` with
`default_transaction_read_only = on`, so a mistake in a `GET` cannot change data. The write pool runs as
`labtrack_writer`: INSERT, UPDATE and DELETE on the data tables, no DDL, no ownership. See
`test_the_reader_cannot_write_even_after_asking_for_a_read_write_transaction` and
`test_the_writer_cannot_change_the_schema_or_the_rules`. Be clear about what this is: the pools log in as one user and
`SET ROLE`, so the protection is against bugs in the routes, not against someone who can run arbitrary SQL on the
connection (they could `RESET ROLE`). A real boundary would be one login per role; that needs two connection strings
instead of one, and it is the first thing I would add.

**Autocommit, with the transactions in plain sight.** A pooled connection that goes back to the pool in the middle of a
transaction is a classic bug. The connections are in autocommit mode, so a statement that stands alone is its own
transaction, and a unit of work says `with db.transaction():` at the place it happens. Reading a route shows where each
atomic step begins and ends. Routes that read more than once (a session with its devices and recordings) read inside one
`snapshot`, so the three parts agree with each other.

**Keyset pagination.** `OFFSET 5000` makes the database walk and throw away 5000 rows, and shows a row twice (or skips
one) when something is inserted between two requests. The cursor holds the sort key of the last row, so the next page is
`WHERE (starts_at, session_id) < (a, b)`, which an index can answer. The price: pages are reached in order, never "page
7". The cursor is opaque, and not a secret: it holds nothing the previous page did not show.

**Errors are data.** Every error is an RFC 9457 problem document, whatever raised it: a missing key, a malformed body, a
constraint, a timeout, a bug. A client switches on `type`; a person reads `detail`. Two choices that look small: a
validation error lists *where* the mistake is (`body.trials.3.onset_s`) and never repeats the value that was sent, and
for a `CHECK` constraint the API shows only the title, because PostgreSQL's sentence for it contains the whole failing
row (`test_a_rule_the_models_do_not_know_is_still_enforced_and_never_shows_the_row`). An unexpected error is a 500 with
no detail at all (`test_an_unexpected_error_tells_the_client_nothing`); the cause goes to the log.

**API keys, not users.** Each key has a name and a scope (read, or write which includes read). The server keeps the
SHA-256 of each key and compares digests with `hmac.compare_digest`, comparing every key so that the time does not say
which one was close. There is no expiry, no per-person audit trail and no rate limit: that is the least a shared lab
tool needs, not a user system, and the keys must travel over HTTPS.

## The traps

**1. A check that two requests can pass at the same time.** "Visit n+1 starts after visit n" is a read followed by an
insert. Two requests for the same participant can both read, both pass, and both insert, and the participant ends with
visits out of order. The fix is to lock the participant's row (`SELECT ... FOR UPDATE`) inside the transaction before
looking. My first race test used threads and did not fail when I removed the lock: the window is a few microseconds. The
test that does is `test_two_requests_at_once_cannot_both_get_past_the_visit_order_check`: it installs a trigger that
sleeps for a moment on every session insert, and a barrier lets both requests in before either one writes. And
`test_requests_for_different_participants_do_not_wait_for_each_other` shows the lock is per participant, so it costs
nothing for unrelated requests.

**2. The room is a job for the database.** "Is the room free?" followed by "book it" has the same race, and no amount of
Python closes it. The `EXCLUDE USING gist` constraint `session_room_no_overlap` is the only correct place; the API just
lets the insert fail (`test_two_requests_at_once_for_one_room_one_wins`). Two details that the tests pin down: a
session's time range is half-open, so one that ends at 10:30 and another that starts at 10:30 do not overlap
(`test_the_boundaries_of_a_session_do_not_overlap`), and a cancelled session gives the room back
(`test_a_cancelled_session_gives_the_room_back`), because the constraint only watches scheduled and completed ones.

**3. Two rules that need each other.** A completed session must have a recording, and a recording must belong to a
completed session. Each rule alone is easy; together, neither row can be written first. The way out is one request that
stores the recordings *and* sets the status, in one transaction (`POST /sessions/{id}/complete`), and a `PATCH` that can
only cancel or mark a no-show. If anything in the batch is refused, nothing is kept:
`test_a_failed_completion_stores_nothing_at_all` and `test_a_completion_that_the_database_refuses_is_rolled_back_too`.

**4. "The day" is a day somewhere.** The consent date, a researcher's contract and a device's retirement are dates; a
session is an instant. Whether a session is before the consent depends on which time zone turns the instant into a date.
The lab's calendar is `America/Sao_Paulo`: a session at 22:00 there on 31 October is on 31 October, though it is already
1 November in UTC. The trigger in labtrack-db judges in São Paulo, so the routes do too
(`test_the_day_of_the_session_is_the_day_in_the_lab_not_in_utc`), and so does "today" for the calibration state of a
device, which is not the server's today for three hours every night.

**5. Counting what is not yours.** My first write tests counted whole tables ("there is one more participant than
before"). Twenty-two of them failed the moment they met the seed. The tests now build a world of their own in a private
copy of the seeded database (a study `TST-01`, a room `R90`, participants `P9xxx`), compare the API with plain SQL
instead of hard-coded numbers, and count only their own rows (`Lab.mine`). The seed is something to copy from, not
something to assert on.

**6. A report the API cannot refresh.** `/reports/monthly-throughput` reads a materialized view, which stores its
result. Refreshing it needs the owner of the view, and the API's write role is deliberately not the owner. So the report
can be older than the data, and the route says so in its description; `labtrack seed` refreshes it, and a nightly job
would, in a real lab.

**7. A test that disturbed other tests.** `test_the_api_recovers_when_the_server_closes_its_connections` kills the API's
connections to prove that the pool replaces them. The first version killed every `labtrack-api-*` connection on the
server, including those of another suite I was running at the same time on another Python, which then saw a 503. It now
filters on `datname = current_database()`.

**8. A character PostgreSQL cannot store.** `text` cannot hold a NUL (0x00), and psycopg refuses it before anything is
sent: that was a 500. It is the client's mistake, so it is a `422 invalid-value`
(`test_a_nul_character_in_a_path_is_a_client_error_not_a_server_error`).

**9. A plus sign is a space.** In a query string `+` means a space, so `starts_from=2026-12-04T09:00:00+03:00` arrives
as `... 03:00` and is refused with a 422 that names the parameter. Write `%2B`
(`test_a_plus_sign_in_a_query_is_a_space_and_says_so`).

**10. Numbers have a precision.** A recording's duration is `numeric(8,2)` and a trial's onset is `numeric(8,3)`, but a
JSON number can carry any number of digits. PostgreSQL rounds on the way in, and the answer shows what was stored, not
what was sent (`test_the_duration_is_kept_to_the_centisecond_the_database_has`,
`test_times_are_kept_to_the_millisecond_the_database_has`). That is also why "does the trial end before its recording
does?" is asked *after* the insert, of the stored values: it judges what the database now has, which is what
`trial_beyond_recording` will count. And a `NaN`, which JSON does not have but Python writes, is refused before it gets
there (`test_a_duration_that_is_not_a_number_is_refused`).

**11. Claiming a version I never ran.** `pyproject.toml` said `fastapi>=0.115` for a while, and I had only run the new
ones. Running the whole suite at the lowest versions the file allows (FastAPI 0.115, psycopg 3.2.1, pytest 7.4, on
Python 3.10) found one test that assumed the name FastAPI gives a `null` body. It is a different label in the old
version, with the same 422. The test accepts both. The same exercise found that Python 3.10 cannot install the newest
FastAPI at all (it needs 3.11), which is why the continuous integration tests the oldest and the newest Python.

**12. `docker compose up --wait` and a service that is meant to stop.** The `setup` service of
[`docker-compose.yml`](../docker-compose.yml) loads the schema and the seed and then exits, with success. `--wait` can
report that exit as a failure, so the stack starts with `up -d` and the CI polls `/health`. I could not run Docker where
I wrote this: the file passes `docker compose config`, and the steps of the setup script were run by hand against a
PostgreSQL, so the job `docker` in the CI was the first real run. It ran on 27 November 2026 and passed.

## A check on the tests themselves

A test-suite that passes proves little until you have seen it fail.
[`scripts/mutation_check.py`](../scripts/mutation_check.py) copies the project to a temporary folder, breaks it in one
small way at a time (no row lock, a cursor that repeats the last row, a recording allowed at the very end of the
session, a role that is not switched, an API key that is always accepted, an error that shows its cause...) and runs the
tests that should notice. Every one of the 17 must fail. The list is part of the repository, and
`test_every_mutation_still_applies_to_the_code` fails when a refactor moves the line a mutation targets, so the check
cannot silently stop checking. The first run caught 16 of 17: the survivor was the row lock of trap 1, which is why that
test is built as it is.

## What I would change for a bigger lab

* **A login per role** (see above), and real users: OpenID Connect instead of keys, an audit table of who changed what,
  rate limits.
* **Idempotency keys** on the `POST`s. A client that times out and tries again gets a 409 for a session that did get
  created; with a key it would get the same answer twice.
* **`ETag` and `If-Match`** on the `PATCH`es, so that two people editing the same quality-control result do not
  overwrite each other.
* **Async or not?** The routes are synchronous functions and FastAPI runs them in a thread pool, each holding one
  connection while it works. For a lab that is the simpler thing to read and plenty fast; the async driver is the move
  if the API becomes the bottleneck, and it would not change what the routes say.
* **A read replica** for the reports and a job that refreshes the materialized view.
* **Request ids in the logs and metrics**, so that a 500 seen by a user can be found in a log.
