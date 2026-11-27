"""API keys, with two scopes: read (GET) and write (everything, including GET).

A key travels in the header `X-API-Key`. The server keeps only the SHA-256 of each key and compares digests
with hmac.compare_digest, which takes the same time whichever byte differs. This is the least a shared lab
tool needs; it is not a user system (no expiry, no per-person audit). Put the API behind HTTPS before any
key crosses a network.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyHeader

from .errors import ProblemError

_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="A read key can call every GET; a write key can also create and change data.",
)


@dataclass(frozen=True)
class Client:
    name: str
    scope: str


def authenticate(request: Request, key: Annotated[str | None, Security(_header)]) -> Client:
    settings = request.app.state.settings
    if not settings.auth:
        return Client("anonymous", "write")
    if not key:
        raise ProblemError(
            401,
            "missing-api-key",
            "An API key is required",
            "Send it in the X-API-Key header.",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    digest = hashlib.sha256(key.encode()).digest()
    found = None
    for candidate in settings.keys:  # no early exit: every key is compared
        if hmac.compare_digest(candidate.digest, digest):
            found = candidate
    if found is None:
        raise ProblemError(401, "invalid-api-key", "The API key is not valid", headers={"WWW-Authenticate": "ApiKey"})
    return Client(found.name, found.scope)


def require_read(client: Annotated[Client, Depends(authenticate)]) -> Client:
    return client


def require_write(client: Annotated[Client, Depends(authenticate)]) -> Client:
    if client.scope != "write":
        raise ProblemError(
            403,
            "read-only-key",
            "This key may only read",
            f"The key {client.name!r} has the read scope; this needs write.",
        )
    return client
