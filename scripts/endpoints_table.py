"""Print the table of endpoints for docs/endpoints.md, from the routes the app really has.

    py scripts/endpoints_table.py

tests/test_docs.py fails when docs/endpoints.md lists a route that does not exist or leaves one out, and tells
you to run this. No database is needed: the OpenAPI document is built from the code.
"""

from __future__ import annotations

import sys
from typing import Any

from labtrack_api.app import create_app
from labtrack_api.settings import Settings

ORDER = ["health", "studies", "participants", "researchers", "sessions", "recordings", "devices", "reports"]


def operations() -> list[tuple[str, str, str, str, str]]:
    """(tag, method, path, key needed, summary) for every operation, in the order of the docs."""
    app = create_app(Settings(dsn="postgresql://unused", keys=(), auth=False))
    found: list[tuple[str, str, str, str, str]] = []
    paths: dict[str, Any] = app.openapi()["paths"]
    for path, methods in paths.items():
        for method, operation in methods.items():
            key = "none" if path == "/health" else ("read" if method == "get" else "write")
            found.append((operation["tags"][0], method.upper(), path, key, operation["summary"]))
    found.sort(key=lambda row: (ORDER.index(row[0]), row[2], ["GET", "POST", "PATCH"].index(row[1])))
    return found


def table() -> list[str]:
    """The Markdown table, one string per line."""
    lines = ["| Method | Path | Key | What it does |", "|---|---|---|---|"]
    for _tag, method, path, key, summary in operations():
        lines.append(f"| {method} | `{path}` | {key} | {summary} |")
    return lines


def main() -> int:
    print("\n".join(table()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
