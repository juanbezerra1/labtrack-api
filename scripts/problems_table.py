"""Print the table of problem types for docs/endpoints.md, from the code that raises them.

    py scripts/problems_table.py

Every error response of the API is a problem document whose `type` ends in a short name (the "slug"). The names
come from three places, and this script reads all of them so that the documentation cannot drift:

  * the rules in src/labtrack_api/errors.py (the table of database constraints, the SQLSTATE fallbacks, and the
    errors of the framework), which it imports;
  * every `ProblemError(status, "slug", "title", ...)` written in the other modules, which it finds by parsing
    them (no import, no database);
  * every `not_found("thing", key)`, which is the 404 "there is no thing <key>".

tests/test_docs.py fails when docs/endpoints.md lists a type that no code raises or leaves one out, and tells you
to run this script.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from labtrack_api import errors

SOURCE = Path(__file__).resolve().parent.parent / "src" / "labtrack_api"

# (status, slug, title, constraint or "")
Row = tuple[int, str, str, str]


def _constant(node: ast.expr) -> object:
    return node.value if isinstance(node, ast.Constant) else None


def written_in_the_code() -> list[Row]:
    """The problems raised with ProblemError(...) and not_found(...) in the modules of the package."""
    found: list[Row] = []
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id == "ProblemError" and len(node.args) >= 3:
                status, slug, title = (_constant(a) for a in node.args[:3])
                if isinstance(status, int) and isinstance(slug, str) and isinstance(title, str):
                    found.append((status, slug, title, ""))
            elif node.func.id == "not_found" and node.args and isinstance(_constant(node.args[0]), str):
                thing = str(_constant(node.args[0]))
                found.append((404, f"{thing}-not-found", f"There is no such {thing.replace('-', ' ')}", ""))
    return found


def from_the_rules() -> list[Row]:
    """The rules of errors.py: the constraints by name, the SQLSTATE classes, and the errors of the framework."""
    found: list[Row] = []
    for constraint, rule in errors.BY_CONSTRAINT.items():
        found.append((rule.status, rule.slug, rule.title, constraint))
    for rule in (*errors.BY_SQLSTATE.values(), errors.INVALID_VALUE, errors.DATABASE_DOWN):
        found.append((rule.status, rule.slug, rule.title, ""))
    for status, title in errors.HTTP_TITLES.items():
        found.append((status, f"http-{status}", title, ""))
    return found


def rows() -> list[Row]:
    """One row per problem type, ordered by status and name. A type that is both a constraint and a fallback
    keeps the constraint."""
    unique: dict[tuple[int, str], Row] = {}
    for row in [*written_in_the_code(), *from_the_rules()]:
        key = (row[0], row[1])
        if key not in unique or (row[3] and not unique[key][3]):
            unique[key] = row
    return [unique[key] for key in sorted(unique)]


def table() -> list[str]:
    """The Markdown table, one string per line."""
    lines = ["| Type | Status | Title | Constraint |", "|---|---:|---|---|"]
    for status, slug, title, constraint in rows():
        lines.append(f"| `{slug}` | {status} | {title} | {f'`{constraint}`' if constraint else ''} |")
    return lines


def main() -> int:
    print("\n".join(table()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
