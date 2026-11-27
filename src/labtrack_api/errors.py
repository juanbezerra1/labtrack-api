"""Errors as RFC 9457 problem documents (Content-Type: application/problem+json).

The database already knows most of the rules, and it names every constraint. So the API does not repeat
those rules in `if` statements: it lets PostgreSQL refuse the row, reads which constraint said no, and
turns that into the right HTTP status and a message a person can act on. The table BY_CONSTRAINT below
is that translation. A constraint that is not in the table still gets a sensible answer from its
SQLSTATE class (BY_SQLSTATE), and anything else is a 500 that tells the client nothing about the server.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolClosed, PoolTimeout
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("labtrack_api")

PROBLEM_JSON = "application/problem+json"
TYPE_PREFIX = "urn:labtrack-api:problem:"


class Problem(BaseModel):
    """The body of every error response."""

    type: str = Field(examples=["urn:labtrack-api:problem:room-already-booked"])
    title: str = Field(examples=["The room is already booked at that time"])
    status: int = Field(examples=[409])
    detail: str | None = Field(default=None, description="What happened, for a person.")
    instance: str | None = Field(default=None, description="The path of the request.")
    constraint: str | None = Field(
        default=None, description="The database constraint that refused the data, if one did."
    )
    errors: list[dict[str, str]] | None = Field(
        default=None, description="For a 422 about the request: one entry per field."
    )


class ProblemError(Exception):
    """Raise this anywhere in a route to answer with a problem document."""

    def __init__(
        self,
        status: int,
        slug: str,
        title: str,
        detail: str | None = None,
        *,
        constraint: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(f"{status} {slug}: {title}")
        self.status, self.slug, self.title, self.detail = status, slug, title, detail
        self.constraint, self.headers = constraint, headers or {}


def not_found(what: str, key: object) -> ProblemError:
    """404 for a thing named in the path. The title is the same every time (RFC 9457); the key is in the detail."""
    name = what.replace("-", " ")
    return ProblemError(404, f"{what}-not-found", f"There is no such {name}", f"There is no {name} {key}.")


@dataclass(frozen=True)
class Rule:
    status: int
    slug: str
    title: str
    # Where the sentence under "detail" comes from. Only keys and our own messages are safe to show:
    # for a CHECK constraint PostgreSQL's detail is "Failing row contains (...)", the whole row.
    detail: Literal["database", "message", "none"] = "none"


# One entry per constraint worth a good answer. The names come from labtrack-db's migrations; a test
# checks that each one still exists there. "message" means the constraint is raised by a trigger, which
# writes its own sentence ("session on ... is before the participant signed consent (...)").
BY_CONSTRAINT: dict[str, Rule] = {
    # people
    "participant_code_key": Rule(409, "participant-code-taken", "That participant code is already in use", "database"),
    "enrollment_pkey": Rule(409, "already-enrolled", "The participant is already enrolled in this study", "database"),
    # sessions
    "session_enrollment_fk": Rule(422, "not-enrolled", "The participant is not enrolled in this study", "database"),
    "session_visit_unique": Rule(
        409, "visit-already-exists", "This participant already has that visit number in this study", "database"
    ),
    "session_room_no_overlap": Rule(409, "room-already-booked", "The room is already booked at that time", "database"),
    "session_before_consent": Rule(422, "session-before-consent", "The session is before the consent date", "message"),
    "session_after_withdrawal": Rule(
        422, "session-after-withdrawal", "The session is after the participant withdrew", "message"
    ),
    "session_before_enrollment": Rule(
        422, "session-before-enrollment", "The session is before the participant was enrolled", "message"
    ),
    "session_outside_study": Rule(422, "session-outside-study", "The session is outside the study period", "message"),
    "session_researcher_id_fkey": Rule(422, "unknown-researcher", "That researcher does not exist", "database"),
    "session_device_device_id_fkey": Rule(422, "unknown-device", "A device of the list does not exist", "database"),
    "session_device_pkey": Rule(422, "duplicate-device", "A device appears twice in the list", "database"),
    # recordings
    "recording_session_device_fk": Rule(
        422, "device-not-booked", "That device is not booked for this session", "database"
    ),
    "recording_block_unique": Rule(
        409, "block-already-recorded", "The session already has that block of that modality", "database"
    ),
    "recording_sha256_key": Rule(
        409, "duplicate-file", "A recording with this SHA-256 is already registered", "database"
    ),
    # trials
    "trial_number_unique": Rule(
        409, "trial-number-taken", "The recording already has a trial with that number", "database"
    ),
    "trial_reason_iff_rejected": Rule(
        422, "reject-reason-mismatch", "A rejected trial needs a reason, and a valid trial must not have one"
    ),
    "trial_feature_pkey": Rule(
        422, "duplicate-feature", "A feature appears twice for the same trial and channel", "database"
    ),
}

# What is left falls back to the class of the error: the first two characters of the SQLSTATE say what
# kind of mistake it was, whatever the constraint is called.
BY_SQLSTATE: dict[str, Rule] = {
    "23505": Rule(409, "conflict", "The data conflicts with a row that already exists", "database"),
    "23P01": Rule(409, "conflict", "The data conflicts with a row that already exists", "database"),
    "23503": Rule(422, "invalid-reference", "The data refers to a row that does not exist", "database"),
    "23514": Rule(422, "rule-violated", "The data breaks a rule of the database"),
    "23502": Rule(422, "missing-value", "A required value is missing"),
    "22003": Rule(422, "number-out-of-range", "A number is too large or too small"),
    "22001": Rule(422, "text-too-long", "A text is too long"),
    "57014": Rule(503, "query-timeout", "The query took too long and was cancelled"),
    "40001": Rule(503, "try-again", "The database could not finish the change; try again"),
    "40P01": Rule(503, "try-again", "The database could not finish the change; try again"),
}

INVALID_VALUE = Rule(422, "invalid-value", "A value in the request cannot be used")
DATABASE_DOWN = Rule(503, "database-unavailable", "The database is not available right now")

# What the framework itself refuses (an address that does not exist, a method the address does not take).
HTTP_TITLES = {404: "There is no such address", 405: "That method is not allowed here"}
HTTP_TITLE_OTHER = "The request could not be served"


def problem_for_db_error(exc: psycopg.Error) -> ProblemError | None:
    """Translate a database error, or None when it is not the client's doing (the caller makes it a 500)."""
    diag = exc.diag
    constraint = diag.constraint_name
    state = diag.sqlstate
    rule = BY_CONSTRAINT.get(constraint or "") or BY_SQLSTATE.get(state or "")
    if rule is None and isinstance(exc, psycopg.DataError):
        rule = INVALID_VALUE  # includes the "text cannot contain NUL" error psycopg raises before sending anything
    if rule is None and isinstance(exc, psycopg.OperationalError):
        rule = DATABASE_DOWN
    if rule is None:
        return None
    detail: str | None = None
    if rule.detail == "database":
        detail = diag.message_detail or diag.message_primary
    elif rule.detail == "message":
        detail = diag.message_primary
    headers = {"Retry-After": "1"} if rule.status == 503 else {}
    return ProblemError(rule.status, rule.slug, rule.title, detail, constraint=constraint, headers=headers)


def _body(request: Request, problem: ProblemError, errors: list[dict[str, str]] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"type": TYPE_PREFIX + problem.slug, "title": problem.title, "status": problem.status}
    if problem.detail:
        body["detail"] = problem.detail
    body["instance"] = request.url.path
    if problem.constraint:
        body["constraint"] = problem.constraint
    if errors:
        body["errors"] = errors
    return body


def _respond(request: Request, problem: ProblemError, errors: list[dict[str, str]] | None = None) -> JSONResponse:
    return JSONResponse(
        _body(request, problem, errors), status_code=problem.status, media_type=PROBLEM_JSON, headers=problem.headers
    )


def install_handlers(app: FastAPI) -> None:
    """Make every error the API can produce a problem document."""

    @app.exception_handler(ProblemError)
    async def _problem(request: Request, exc: ProblemError) -> JSONResponse:
        return _respond(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        # The input of each error is left out on purpose: it may be a whole file's worth of numbers.
        errors = [
            {"where": ".".join(str(part) for part in e["loc"]), "message": str(e["msg"]), "type": str(e["type"])}
            for e in exc.errors()
        ]
        count = len(errors)
        shown = "; ".join(f"{e['where']}: {e['message']}" for e in errors[:3])
        detail = f"{count} problem{'s' if count != 1 else ''} in the request: {shown}" + ("; ..." if count > 3 else "")
        return _respond(request, ProblemError(422, "validation-error", "The request is not valid", detail), errors)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        title = HTTP_TITLES.get(exc.status_code, HTTP_TITLE_OTHER)
        detail = (
            exc.detail
            if isinstance(exc.detail, str) and exc.detail not in ("Not Found", "Method Not Allowed")
            else None
        )
        headers = dict(exc.headers) if exc.headers else {}
        return _respond(
            request, ProblemError(exc.status_code, f"http-{exc.status_code}", title, detail, headers=headers)
        )

    @app.exception_handler(psycopg.Error)
    async def _database(request: Request, exc: psycopg.Error) -> JSONResponse:
        problem = problem_for_db_error(exc)
        if problem is None:
            log.exception("unexpected database error on %s %s", request.method, request.url.path)
            return _respond(request, ProblemError(500, "internal-error", "Something went wrong on the server"))
        if problem.status >= 500:
            log.warning("database problem on %s %s: %s", request.method, request.url.path, exc)
        return _respond(request, problem)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(PoolClosed)
    async def _pool(request: Request, exc: Exception) -> JSONResponse:
        log.warning("no database connection for %s %s: %s", request.method, request.url.path, exc)
        rule = DATABASE_DOWN
        return _respond(request, ProblemError(rule.status, rule.slug, rule.title, headers={"Retry-After": "5"}))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return _respond(request, ProblemError(500, "internal-error", "Something went wrong on the server"))
