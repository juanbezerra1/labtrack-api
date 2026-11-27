"""Keyset ("seek") pagination: the cursor says where the last row was, so the next page starts right after it.

OFFSET pagination makes the database walk and throw away every row before the page, and shows a row twice
(or skips one) when data is inserted between two requests. A keyset cursor does neither: the next page is
`WHERE (sort columns) > (cursor values)`, which an index answers directly. The price: pages are reached in
order only, never "page 7".

The cursor is the sort key of the last row, as JSON, in URL-safe base64. It is opaque to clients (they must not
build one) but it is not a secret: it holds nothing the previous page did not show.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Any, Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel, Field

from .errors import ProblemError

T = TypeVar("T")

MAX_LIMIT = 200
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Most items in the page.")]
CursorParam = Annotated[
    str | None, Query(description="The next_cursor of the previous page. Leave it out for the first page.")
]


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = Field(
        default=None, description="Pass it as `cursor` to get the next page; null on the last page."
    )


def encode_cursor(values: Sequence[Any]) -> str:
    text = json.dumps([v.isoformat() if isinstance(v, datetime) else v for v in values], separators=(",", ":"))
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def decode_cursor(token: str, parsers: Sequence[Callable[[Any], Any]]) -> tuple[Any, ...]:
    """The values of a cursor, each passed through its parser (int, datetime.fromisoformat...)."""
    bad = ProblemError(422, "invalid-cursor", "The cursor is not valid", "Use the next_cursor of a previous response.")
    try:
        raw = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    except (binascii.Error, ValueError):
        raise bad from None
    if not isinstance(raw, list) or len(raw) != len(parsers):
        raise bad
    try:
        return tuple(parse(value) for parse, value in zip(parsers, raw, strict=True))
    except (TypeError, ValueError):
        raise bad from None


def page_of(rows: list[dict[str, Any]], limit: int, key: Callable[[dict[str, Any]], Sequence[Any]]) -> dict[str, Any]:
    """`rows` was fetched with LIMIT limit + 1: an extra row means there is a next page.

    Returns a plain dict; FastAPI checks it against the route's response_model (Page[Something]).
    """
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": rows, "next_cursor": encode_cursor(key(rows[-1])) if more and rows else None}
