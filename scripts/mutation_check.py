"""Break the project in one small way at a time and check that the tests notice.

    py scripts/mutation_check.py                list of what it will do, then do it (about 3 minutes)
    py scripts/mutation_check.py lock cursor    only the mutations whose name contains one of these words
    py scripts/mutation_check.py --list         the names, and nothing else

It needs what the tests need: LABTRACK_TEST_DSN, and labtrack-db installed. The project is copied to a temporary
folder and the copy is the one that gets broken, so your files are never touched, even if you press Ctrl+C.

A test-suite that passes proves little until you have seen it fail. Each mutation below is a plausible mistake (the
row lock forgotten, an off-by-one at the end of a session, a role that is not switched, a key that is always accepted).
The tests named next to it must fail. If one does not, the script says SURVIVED and exits with 1: either the tests
miss something, or the mutation is harmless and should go.

tests/test_docs.py fails when the line a mutation targets is no longer in the code exactly once, so a refactor cannot
quietly turn this check into a no-op.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path("src") / "labtrack_api"


@dataclass(frozen=True)
class Mutation:
    name: str
    file: str  # inside src/labtrack_api
    old: str  # must appear exactly once in the file
    new: str
    tests: tuple[str, ...]  # arguments for pytest: the files, and perhaps -k "..."


MUTATIONS: tuple[Mutation, ...] = (
    Mutation(
        "no row lock on the participant",
        "routes/sessions.py",
        'FOR UPDATE", (ref["participant_id"],))',
        '", (ref["participant_id"],))',
        ("tests/test_writes_sessions.py", "-k", "visit_order"),
    ),
    Mutation(
        "sessions list in the wrong order",
        "routes/sessions.py",
        "ORDER BY starts_at DESC, session_id DESC",
        "ORDER BY starts_at ASC, session_id ASC",
        ("tests/test_reads.py",),
    ),
    Mutation(
        "cursor repeats the last row",
        "routes/sessions.py",
        '"(starts_at, session_id) < (%(after_starts)s, %(after_id)s)"',
        '"(starts_at, session_id) <= (%(after_starts)s, %(after_id)s)"',
        ("tests/test_reads.py",),
    ),
    Mutation(
        "recording may start when the session ends",
        "routes/recordings.py",
        'recording.recorded_at < session["ends_at"]',
        'recording.recorded_at <= session["ends_at"]',
        ("tests/test_writes_recordings.py",),
    ),
    Mutation(
        "n_channels is one too many",
        "routes/recordings.py",
        '"n_channels": len(recording.channels),',
        '"n_channels": len(recording.channels) + 1,',
        ("tests/test_writes_recordings.py",),
    ),
    Mutation(
        "a trial may end after its recording",
        "routes/recordings.py",
        "        if late:\n",
        "        if False:\n",
        ("tests/test_writes_trials.py",),
    ),
    Mutation(
        "the last channel is refused",
        "routes/recordings.py",
        'value.channel_no > recording["n_channels"]',
        'value.channel_no >= recording["n_channels"]',
        ("tests/test_writes_trials.py",),
    ),
    Mutation(
        "completion without a transaction",
        "routes/sessions.py",
        "def complete_session(session_id: SessionId, body: CompleteIn, db: WriteDb) -> dict[str, Any]:\n"
        "    with db.transaction():",
        "def complete_session(session_id: SessionId, body: CompleteIn, db: WriteDb) -> dict[str, Any]:\n    if True:",
        ("tests/test_writes_sessions.py",),
    ),
    Mutation(
        "the room constraint is not translated",
        "errors.py",
        '"session_room_no_overlap": Rule(',
        '"x_session_room_no_overlap": Rule(',
        ("tests/test_writes_sessions.py",),
    ),
    Mutation(
        "the pools do not switch role",
        "db.py",
        "        if role is not None:\n            conn.execute(sql.SQL(",
        "        if False:\n            conn.execute(sql.SQL(",
        ("tests/test_roles.py",),
    ),
    Mutation(
        "the day of a session is taken in UTC",
        "routes/sessions.py",
        'LAB_TIME_ZONE = "America/Sao_Paulo"',
        'LAB_TIME_ZONE = "UTC"',
        ("tests/test_writes_sessions.py",),
    ),
    Mutation(
        "any API key is accepted",
        "auth.py",
        "if hmac.compare_digest(candidate.digest, digest):",
        "if True:",
        ("tests/test_auth.py",),
    ),
    Mutation(
        "a CHECK violation shows the row",
        "errors.py",
        '"23514": Rule(422, "rule-violated", "The data breaks a rule of the database")',
        '"23514": Rule(422, "rule-violated", "The data breaks a rule of the database", "database")',
        ("tests/test_writes_people.py",),
    ),
    Mutation(
        "cancelled visits count for the order",
        "routes/sessions.py",
        "AND status IN ('scheduled', 'completed')\n                 AND ((visit_no",
        "AND status IN ('scheduled', 'completed', 'cancelled')\n                 AND ((visit_no",
        ("tests/test_writes_sessions.py",),
    ),
    Mutation(
        "a device retired that day can be used",
        "routes/sessions.py",
        'day >= device["retired_on"]',
        'day > device["retired_on"]',
        ("tests/test_writes_sessions.py",),
    ),
    Mutation(
        "a validation error repeats the input",
        "errors.py",
        '"message": str(e["msg"]), "type": str(e["type"])}',
        '"message": str(e["msg"]) + " " + str(e.get("input")), "type": str(e["type"])}',
        ("tests/test_errors.py",),
    ),
    Mutation(
        "an unexpected error shows its message",
        "errors.py",
        '        log.exception("unhandled error on %s %s", request.method, request.url.path)\n'
        '        return _respond(request, ProblemError(500, "internal-error", "Something went wrong on the server"))',
        '        log.exception("unhandled error on %s %s", request.method, request.url.path)\n'
        "        return _respond(\n"
        '            request, ProblemError(500, "internal-error", "Something went wrong on the server", str(exc))\n'
        "        )",
        ("tests/test_errors.py",),
    ),
)


def problems_with_the_list(root: Path = ROOT) -> list[str]:
    """What is wrong with the list itself: a target that is missing or ambiguous (no database needed)."""
    found: list[str] = []
    names = [m.name for m in MUTATIONS]
    found.extend(f"the name {n!r} is used twice" for n in sorted(set(names)) if names.count(n) > 1)
    for m in MUTATIONS:
        path = root / PACKAGE / m.file
        count = path.read_text(encoding="utf-8").count(m.old) if path.exists() else 0
        if count != 1:
            found.append(f"{m.name}: the text to break appears {count} times in {m.file} (it must be exactly once)")
        if m.old == m.new:
            found.append(f"{m.name}: the mutation changes nothing")
        for argument in m.tests:
            if argument.startswith("tests/") and not (root / argument).exists():
                found.append(f"{m.name}: {argument} does not exist")
    return found


def run(copy: Path, mutation: Mutation, env: dict[str, str]) -> tuple[str, str]:
    """Break one thing in the copy, run its tests, put it back. Returns (verdict, what failed first)."""
    target = copy / PACKAGE / mutation.file
    original = target.read_text(encoding="utf-8")
    target.write_text(original.replace(mutation.old, mutation.new, 1), encoding="utf-8")
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-x", "-q", "-rf", "-p", "no:cacheprovider", *mutation.tests],
            cwd=copy,
            env=env,
            capture_output=True,
            text=True,
        )
    finally:
        target.write_text(original, encoding="utf-8")
    first = re.search(r"^FAILED (\S+)", done.stdout, re.MULTILINE)
    if done.returncode == 1:
        return "caught", first.group(1).split("::", 1)[-1] if first else "?"
    if done.returncode == 0:
        return "SURVIVED", "every test passed"
    return "ERROR", f"pytest exited with {done.returncode}: {(done.stdout + done.stderr).strip()[-300:]}"


def main(argv: list[str] | None = None) -> int:
    words = [a for a in (sys.argv[1:] if argv is None else argv) if not a.startswith("--")]
    flags = [a for a in (sys.argv[1:] if argv is None else argv) if a.startswith("--")]
    chosen = [m for m in MUTATIONS if not words or any(w.lower() in m.name.lower() for w in words)]
    if "--list" in flags:
        print("\n".join(m.name for m in chosen))
        return 0
    if not chosen:
        print("no mutation has that word in its name; try --list", file=sys.stderr)
        return 2
    if not os.environ.get("LABTRACK_TEST_DSN"):
        print("set LABTRACK_TEST_DSN as for the tests (see the README, section Tests and CI)", file=sys.stderr)
        return 2
    broken = problems_with_the_list()
    if broken:
        print("the list of mutations no longer fits the code:\n  " + "\n  ".join(broken), file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="labtrack-api-mutation-") as tmp:
        copy = Path(tmp) / "project"
        shutil.copytree(
            ROOT,
            copy,
            ignore=shutil.ignore_patterns(
                ".git", "__pycache__", ".*_cache", "*.egg-info", "build", "dist", ".venv", "venv"
            ),
        )
        # The copy's own source comes first on the path, whatever way the package was installed.
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(copy / "src"), os.environ.get("PYTHONPATH", "")])}
        seen = subprocess.run(
            [sys.executable, "-c", "import labtrack_api; print(labtrack_api.__file__)"],
            cwd=copy,
            env=env,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if not seen.startswith(str(copy)):
            print(f"the tests would not run on the copy ({seen}); is labtrack_api importable?", file=sys.stderr)
            return 2

        survivors = 0
        started = time.monotonic()
        for number, mutation in enumerate(chosen, start=1):
            verdict, detail = run(copy, mutation, env)
            survivors += verdict != "caught"
            print(f"{number:2}/{len(chosen)}  {verdict:<8} {mutation.name}  ->  {detail}", flush=True)
    seconds = time.monotonic() - started
    print(f"\n{len(chosen) - survivors} of {len(chosen)} mutations were caught in {seconds:.0f} s.")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
