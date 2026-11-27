"""The guided tour is part of the documentation, so it runs against a real server on every test run.

A server is started in its own process, the way a person starts it (`python -m labtrack_api`), on a private copy of
the seeded database, and the tour is run against it exactly as the README says. What it prints is compared with what
the README says it prints.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from .helpers import READ_KEY, ROOT, WRITE_KEY
from .test_docs import README, README_PT, blocks, read

if TYPE_CHECKING:
    from .conftest import Server

TOUR = ROOT / "scripts" / "tour.py"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=2):
            return True
    except (urllib.error.URLError, OSError):
        return False


@pytest.fixture
def api(server: Server, template_name: str, tmp_path: Path) -> Iterator[str]:
    """A server as a person starts it, on a private copy of the seeded database. Yields its address."""
    dsn = server.create(template=template_name)
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("LABTRACK_API_")}
    env.update(LABTRACK_DSN=dsn, LABTRACK_API_KEYS=f"reader:read:{READ_KEY},writer:write:{WRITE_KEY}")
    log = tmp_path / "server.log"
    with log.open("w") as sink:
        process = subprocess.Popen(
            [sys.executable, "-m", "labtrack_api", "--port", str(port)], env=env, stdout=sink, stderr=subprocess.STDOUT
        )
        url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 30
            while not answers(url):
                assert process.poll() is None, f"the server stopped:\n{log.read_text()}"
                assert time.monotonic() < deadline, f"the server did not answer in 30 s:\n{log.read_text()}"
                time.sleep(0.2)
            yield url
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            server.drop(dsn)


def run_tour(url: str, key: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOUR), "--url", url, "--key", key], capture_output=True, text=True, timeout=120
    )


def normalized(text: str) -> list[str]:
    """What the tour printed without what depends on the day, the database and the rows already there."""
    lines = []
    for line in text.strip().splitlines():
        line = re.sub(r"\d{4}-\d{2}-\d{2}", "DATE", line)
        line = re.sub(r"database \S+", "database NAME", line)
        line = re.sub(r"\b(session|recording) \d+", r"\1 N", line)
        line = re.sub(r"/(sessions|recordings)/\d+", r"/\1/N", line)
        line = re.sub(r"\bP9\d{3}\b", "P9xxx", line)
        lines.append(re.sub(r" +", " ", line))
    return lines


def shown_in(readme: Path) -> str:
    (body,) = [body for info, body in blocks(read(readme)) if info == "console" and "scripts/tour.py" in body]
    return body.split("\n", 1)[1]  # without the line that has the command


@pytest.mark.parametrize("readme", [README, README_PT], ids=lambda p: p.name)
def test_the_tour_prints_what_the_readme_says_it_prints(api: str, readme: Path) -> None:
    done = run_tour(api, WRITE_KEY)
    assert done.returncode == 0, done.stdout + done.stderr
    assert normalized(done.stdout) == normalized(shown_in(readme))


def test_the_tour_can_be_run_again(api: str) -> None:
    first, second = run_tour(api, WRITE_KEY), run_tour(api, WRITE_KEY)
    assert first.returncode == second.returncode == 0, first.stdout + second.stdout + second.stderr
    assert "registered P9001" in first.stdout and "registered P9002" in first.stdout
    assert "registered P9003" in second.stdout and "registered P9004" in second.stdout


def test_the_tour_stops_and_says_why_when_the_key_cannot_write(api: str) -> None:
    done = run_tour(api, READ_KEY)
    assert done.returncode == 1
    assert "The tour stopped" in done.stderr and "403" in done.stderr
    assert "Traceback" not in done.stderr


@pytest.mark.no_database
def test_the_tour_says_so_when_there_is_no_server() -> None:
    done = run_tour(f"http://127.0.0.1:{free_port()}", WRITE_KEY)
    assert done.returncode == 1
    assert "Could not reach" in done.stderr and "Traceback" not in done.stderr
