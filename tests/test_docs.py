"""The documentation says what the code does.

A README that has drifted from the code is worse than none, so these tests read the documents the way a stranger
would: they follow every link, count what the README counts, run the examples through the models and compare the
tables with the ones the scripts print. None of them needs a database.

When one fails because a table is out of date, the message says which script to run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote

import pytest

from labtrack_api import errors, models, settings
from labtrack_api.app import create_app

from .helpers import ROOT, load_script
from .test_invariants import EXPECTED_CHECKS

pytestmark = pytest.mark.no_database

README = ROOT / "README.md"
README_PT = ROOT / "README.pt-BR.md"
ENDPOINTS = ROOT / "docs" / "endpoints.md"
MARKDOWN = [README, README_PT, *sorted((ROOT / "docs").glob("*.md"))]

FENCE = re.compile(r"^```([^\n]*)\n(.*?)^```[ \t]*$", re.S | re.M)
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
CODE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")

# Things that live in the repository, as they are written in the docs. A code span that starts with one of these
# directories (or is one of these files) has to exist.
DIRECTORIES = {"src", "tests", "docs", "scripts", ".github"}
FILES = {
    "README.md",
    "README.pt-BR.md",
    "Dockerfile",
    "docker-compose.yml",
    "LICENSE",
    "pyproject.toml",
    ".dockerignore",
}

# Variables that the docs may name without the API reading them: the tests, the compose file, the tour, labtrack-db.
OTHER_VARIABLES = {"LABTRACK_TEST_DSN", "LABTRACK_API_PORT", "LABTRACK_API_KEY", "LABTRACK_ROOT"}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def blocks(markdown: str) -> list[tuple[str, str]]:
    """(the text after the opening fence, the body) of every fenced block."""
    return [(m.group(1).strip(), m.group(2)) for m in FENCE.finditer(markdown)]


def prose(markdown: str) -> str:
    return FENCE.sub("", markdown)


def headings(markdown: str) -> list[tuple[int, str]]:
    return [(len(m.group(1)), m.group(2)) for m in re.finditer(r"^(#{1,6}) +(.+?) *$", prose(markdown), re.M)]


def slug(heading: str) -> str:
    """The anchor GitHub makes from a heading: lower case, punctuation gone, spaces become hyphens."""
    text = heading.replace("`", "").strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def tables(markdown: str) -> list[list[list[str]]]:
    """Every table of the prose as a list of rows of cells (the separator row left out)."""
    found: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in [*prose(markdown).splitlines(), ""]:
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                current.append(cells)
        elif current:
            found.append(current)
            current = []
    return found


def table_with(markdown: str, first_cell: str) -> list[list[str]]:
    for table in tables(markdown):
        if len(table) > 1 and table[1][0] == first_cell:
            return table[1:]  # without the header
    raise AssertionError(f"no table whose first row starts with {first_cell}")


# ---------------------------------------------------------------------------------------------------------------
# the two READMEs


def test_the_two_readmes_are_twins() -> None:
    english, portuguese = read(README), read(README_PT)
    # What a reader types or reads as output is the same in both languages; only the prose is translated.
    assert blocks(english) == blocks(portuguese)
    assert len(blocks(english)) >= 8
    assert [level for level, _ in headings(english)] == [level for level, _ in headings(portuguese)]

    def local(markdown: str) -> list[str]:  # each one links to the other, so those two are left out
        links = LINK.findall(prose(markdown))
        return [
            t for t in links if not t.startswith(("http", "#", "mailto")) and t not in (README.name, README_PT.name)
        ]

    assert local(english) == local(portuguese)
    english_tables, portuguese_tables = tables(english), tables(portuguese)
    assert [len(t) for t in english_tables] == [len(t) for t in portuguese_tables]
    # the first column of a table that names things (checks, variables, paths) names the same things
    for a, b in zip(english_tables, portuguese_tables, strict=True):
        assert [CODE.findall(row[0]) for row in a[1:]] == [CODE.findall(row[0]) for row in b[1:]]


@pytest.mark.parametrize("path", MARKDOWN, ids=lambda p: p.name)
def test_every_link_and_every_path_in_the_docs_exists(path: Path) -> None:
    text = read(path)
    problems: list[str] = []
    anchors = {slug(h) for _, h in headings(text)}
    for target in LINK.findall(prose(text)):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target):  # https:, mailto:
            continue
        where, _, anchor = target.partition("#")
        destination = (path.parent / where).resolve() if where else path
        if not destination.exists():
            problems.append(f"the link {target} points to nothing")
        elif anchor and destination.suffix == ".md":
            wanted = {slug(h) for _, h in headings(read(destination))} if where else anchors
            if unquote(anchor) not in wanted:
                problems.append(f"the link {target} points to a heading that does not exist")
    for span in CODE.findall(prose(text)):
        if re.search(r"[\s<>{}*|$=:]|\.\.\.", span) or span.startswith(("/", "-", "http")):
            continue
        if (span.split("/")[0] in DIRECTORIES or span in FILES) and not (ROOT / span).exists():
            problems.append(f"`{span}` is named but is not in the repository")
    assert not problems, f"{path.name}:\n  " + "\n  ".join(problems)


def defined_tests() -> set[str]:
    return {name for p in (ROOT / "tests").glob("test_*.py") for name in re.findall(r"^def (test_\w+)", read(p), re.M)}


@pytest.mark.parametrize("path", MARKDOWN, ids=lambda p: p.name)
def test_the_tests_named_in_the_docs_exist(path: Path) -> None:
    named = {re.sub(r"\[.*\]$", "", span) for span in CODE.findall(prose(read(path))) if span.startswith("test_")}
    missing = sorted(name for name in named if name not in defined_tests() and not name.endswith(".py"))
    assert not missing, f"{path.name} names tests that do not exist: {missing}"


# ---------------------------------------------------------------------------------------------------------------
# the numbers


def counted() -> dict[str, int]:
    operations = load_script("endpoints_table").operations()
    return {
        "routes": len(operations),
        "writes": sum(1 for _, method, *_ in operations if method in ("POST", "PATCH", "PUT", "DELETE")),
        "constraints": len(errors.BY_CONSTRAINT),
        "types": len(load_script("problems_table").rows()),
        "checks": len(EXPECTED_CHECKS),
        "mutations": len(load_script("mutation_check").MUTATIONS),
    }


@pytest.mark.parametrize("path", [README, README_PT], ids=lambda p: p.name)
def test_the_numbers_in_the_readmes_are_the_numbers_of_the_code(path: Path) -> None:
    n = counted()
    text = read(path)
    # the first table, "at a glance", in the order of the rows
    glance = [int(row[1]) for row in tables(text)[0][1:]]
    assert glance == [n["routes"], n["writes"], n["constraints"], n["types"], n["checks"], n["mutations"]]
    # and the numbers that the prose says
    said = [
        (r"\b(\d+) (?:types|tipos)\b", n["types"]),
        (r"\b(\d+) (?:routes|rotas)\b", n["routes"]),
        (r"\b(\d+) (?:plausible ways|ways|jeitos)\b", n["mutations"]),
        (r"\b(?:caught|pegou) (\d+) (?:of|de) (\d+)\b", n["mutations"]),
    ]
    for pattern, expected in said:
        numbers = [
            int(x) for match in re.findall(pattern, text) for x in ([match] if isinstance(match, str) else match)
        ]
        assert numbers, f"{path.name}: nothing matches {pattern}"
        assert set(numbers) == {expected}, f"{path.name}: {pattern} says {numbers}, the code has {expected}"
    assert len(table_with(text, "`room_double_booked`")) == n["checks"]


def test_the_checks_table_names_the_twelve_checks_and_real_answers() -> None:
    types = {slug_: status for status, slug_, _, _ in load_script("problems_table").rows()}
    for path in (README, README_PT):
        rows = table_with(read(path), "`room_double_booked`")
        assert {row[0].strip("`") for row in rows} == EXPECTED_CHECKS
        for row in rows:
            answer = re.fullmatch(r"`(\d{3}) ([a-z-]+)`", row[2])
            if answer:
                assert types.get(answer.group(2)) == int(answer.group(1)), f"{row[0]} promises {row[2]}"
            else:
                assert row[0] == "`channel_count_mismatch`", f"{row[0]} has no answer in the table"


def test_the_problem_documents_in_the_readmes_are_what_the_api_gives() -> None:
    known = {
        slug_: (status, title, constraint) for status, slug_, title, constraint in load_script("problems_table").rows()
    }
    shown = 0
    for path in (README, README_PT):
        for info, body in blocks(read(path)):
            if info != "json":
                continue
            problem = json.loads(body)
            assert set(problem) <= {"type", "title", "status", "detail", "instance", "constraint", "errors"}
            assert problem["type"].startswith("urn:labtrack-api:problem:")
            status, title, constraint = known[problem["type"].rsplit(":", 1)[1]]
            assert (problem["status"], problem["title"]) == (status, title)
            assert problem.get("constraint", "") == constraint
            assert problem["instance"].startswith("/")
            shown += 1
    assert shown == 8  # four in each language: the one at the top of the page and the three of the section


# ---------------------------------------------------------------------------------------------------------------
# the settings


def settings_documented_in_the_code() -> set[str]:
    return set(re.findall(r"^(LABTRACK_[A-Z_]+)\s", settings.__doc__ or "", re.M))


@pytest.mark.parametrize("path", [README, README_PT], ids=lambda p: p.name)
def test_every_setting_is_in_the_readme_and_every_variable_named_exists(path: Path) -> None:
    rows = table_with(read(path), "`LABTRACK_DSN`")
    assert {row[0].strip("`") for row in rows} == settings_documented_in_the_code()
    defaults = {row[0].strip("`"): row[2].strip("`") for row in rows}
    assert defaults["LABTRACK_DSN"] == settings.DEFAULT_DSN
    assert defaults["LABTRACK_API_READ_ROLE"] == settings.DEFAULT_READ_ROLE
    assert defaults["LABTRACK_API_WRITE_ROLE"] == settings.DEFAULT_WRITE_ROLE
    assert defaults["LABTRACK_API_POOL_MAX"] == str(settings.Settings(auth=False).pool_max)
    assert defaults["LABTRACK_API_AUTH"] == "on"
    assert str(settings.MIN_KEY_LENGTH) in next(r[1] for r in rows if r[0] == "`LABTRACK_API_KEYS`")


def test_the_variables_named_anywhere_are_variables_something_reads() -> None:
    real = settings_documented_in_the_code() | OTHER_VARIABLES
    files = [*MARKDOWN, ROOT / "docker-compose.yml", ROOT / "Dockerfile", *(ROOT / "scripts").glob("*")]
    files += [*(ROOT / "src").rglob("*.py"), *(ROOT / ".github" / "workflows").glob("*.yml")]
    for path in files:
        if path.is_file() and path.suffix != ".pyc":
            unknown = set(re.findall(r"\bLABTRACK_[A-Z_]+\b", read(path))) - real
            assert not unknown, f"{path.relative_to(ROOT)} names {sorted(unknown)}, which nothing reads"


# ---------------------------------------------------------------------------------------------------------------
# docs/endpoints.md


def first_table_after(heading: str) -> list[str]:
    section = read(ENDPOINTS).split(f"\n## {heading}\n", 1)[1]
    lines: list[str] = []
    for line in section.splitlines():
        if line.startswith("|"):
            lines.append(line)
        elif lines:
            break
    return lines


def test_the_table_of_routes_is_the_one_the_code_prints() -> None:
    assert first_table_after("Routes") == load_script("endpoints_table").table(), (
        "docs/endpoints.md is out of date: run `py scripts/endpoints_table.py` and paste the table"
    )


def test_the_table_of_problem_types_is_the_one_the_code_prints() -> None:
    assert first_table_after("Problem types") == load_script("problems_table").table(), (
        "docs/endpoints.md is out of date: run `py scripts/problems_table.py` and paste the table"
    )


def test_the_json_examples_are_accepted_by_the_models_they_name() -> None:
    examples = {info.split()[1]: body for info, body in blocks(read(ENDPOINTS)) if info.startswith("json ")}
    for name, body in examples.items():
        getattr(models, name).model_validate_json(body)
    # every body a route takes has an example, except the one that the docs explain as a part of another
    document = create_app(settings.Settings(dsn="postgresql://unused", keys=(), auth=False)).openapi()
    bodies = {
        operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[1]
        for methods in document["paths"].values()
        for operation in methods.values()
        if "requestBody" in operation
    }
    assert set(examples) == bodies - {"RecordingIn"}
    models.RecordingIn.model_validate(json.loads(examples["CompleteIn"])["recordings"][0])


# ---------------------------------------------------------------------------------------------------------------
# hygiene


def test_no_file_of_the_repository_carries_an_email_address() -> None:
    skip = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build"}
    pattern = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
    allowed = {"users.noreply.github.com", "github.com"}  # GitHub's address for people who do not show theirs, and git@
    found: list[str] = []

    def invented(domain: str) -> bool:
        # *.example is reserved for examples (RFC 2606); user:password@127.0.0.1 in a connection string is no email
        return domain.endswith(".example") or re.fullmatch(r"\d+(?:\.\d+){3}", domain) is not None

    for path in ROOT.rglob("*"):
        if not path.is_file() or skip & set(path.relative_to(ROOT).parts) or path.suffix in {".pyc", ".whl", ".zip"}:
            continue
        for address in pattern.findall(path.read_text(encoding="utf-8", errors="ignore")):
            domain = address.split("@", 1)[1]
            if domain not in allowed and not invented(domain):
                found.append(f"{path.relative_to(ROOT)}: {address}")
    assert not found, "an email address must not be published:\n  " + "\n  ".join(found)
