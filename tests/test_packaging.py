"""What is shipped: the wheel, the version, the image and the compose file.

Docker and GitHub Actions are not available everywhere this is written or tested, so these tests check, without
them, the mistakes that would only show on the first real build: a file the image needs that is not there or is
ignored, a demo key the API would refuse, a Python version the CI forgot. None of them needs a database.
"""

from __future__ import annotations

import fnmatch
import importlib
import re
import zipfile
from pathlib import Path

import pytest

from labtrack_api import __version__
from labtrack_api.__main__ import main
from labtrack_api.app import create_app
from labtrack_api.settings import Settings, parse_keys

from .helpers import ROOT

pytestmark = pytest.mark.no_database


def pyproject() -> str:
    return (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_the_version_is_the_same_in_the_package_the_project_file_and_the_command(
    capsys: pytest.CaptureFixture[str],
) -> None:
    declared = re.search(r'^version = "([^"]+)"', pyproject(), re.MULTILINE)
    assert declared is not None and declared.group(1) == __version__
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f"labtrack-api {__version__}"


def test_the_wheel_holds_the_package_and_nothing_else(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build = pytest.importorskip("hatchling.build")
    monkeypatch.chdir(ROOT)
    wheel_name = build.build_wheel(str(tmp_path))
    dist_info = f"labtrack_api-{__version__}.dist-info"
    with zipfile.ZipFile(tmp_path / wheel_name) as wheel:
        names = wheel.namelist()
        metadata = wheel.read(f"{dist_info}/METADATA").decode("utf-8")
        entry_points = wheel.read(f"{dist_info}/entry_points.txt").decode("utf-8")

    outside = [n for n in names if not n.startswith(("labtrack_api/", f"{dist_info}/"))]
    assert not outside, f"files in the wheel that are not the package: {outside}"
    sources = {p.relative_to(ROOT / "src").as_posix() for p in (ROOT / "src" / "labtrack_api").rglob("*.py")}
    assert sources and sources <= set(names), f"missing from the wheel: {sorted(sources - set(names))}"
    assert "Name: labtrack-api" in metadata
    assert f"Version: {__version__}" in metadata
    assert "Requires-Python: >=3.10" in metadata
    assert "Requires-Dist: fastapi>=0.115" in metadata
    assert "Requires-Dist: psycopg[binary,pool]>=3.2" in metadata
    assert "# labtrack-api" in metadata, "the README is the long description"
    assert "labtrack-api = labtrack_api.__main__:main" in entry_points


def test_the_command_the_wheel_installs_exists() -> None:
    target = re.search(r'^labtrack-api = "([\w.]+):(\w+)"', pyproject(), re.MULTILINE)
    assert target is not None
    assert callable(getattr(importlib.import_module(target.group(1)), target.group(2)))


def is_ignored(relative: str, patterns: list[str]) -> bool:
    """Whether a .dockerignore line keeps this path out of the build (the patterns this repository uses)."""
    parts = relative.split("/")
    return any(fnmatch.fnmatch(relative, p) or any(fnmatch.fnmatch(part, p) for part in parts) for p in patterns)


def test_the_dockerfile_copies_only_what_exists_and_is_not_ignored() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    patterns = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    copies = re.findall(r"^COPY (.+)$", dockerfile, re.MULTILINE)
    assert copies
    for line in copies:
        *sources, _destination = line.split()
        for source in sources:
            assert (ROOT / source).exists(), f"COPY {source}: there is no such file"
            assert not is_ignored(source, patterns), f"COPY {source}: .dockerignore keeps it out of the build"
    # pyproject.toml names README.md as the long description, so the build fails without it
    copied = {s for line in copies for s in line.split()[:-1]}
    assert {"pyproject.toml", "README.md", "src"} <= copied
    # nothing that the package imports at run time may be ignored
    for path in (ROOT / "src" / "labtrack_api").rglob("*.py"):
        assert not is_ignored(path.relative_to(ROOT).as_posix(), patterns), f"{path.name} would not reach the image"


def test_the_image_the_health_check_and_the_compose_file_agree_on_the_port_and_the_path() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    paths = create_app(Settings(dsn="postgresql://unused", keys=(), auth=False)).openapi()["paths"]
    assert "EXPOSE 8000" in dockerfile and '"--port", "8000"' in dockerfile
    assert re.search(r'- "\$\{LABTRACK_API_PORT:-8000\}:8000"', compose)
    health = re.search(r"http://127\.0\.0\.1:8000(/\w+)", dockerfile)
    assert health is not None and health.group(1) in paths
    assert '"labtrack_api"' in dockerfile


def test_the_demo_key_of_the_compose_file_is_a_key_the_api_accepts_and_the_docs_use() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    found = re.search(r"LABTRACK_API_KEYS: \$\{LABTRACK_API_KEYS:-([^}]+)\}", compose)
    assert found is not None
    keys = parse_keys(found.group(1))  # raises when the demo key is too short, badly named or has no scope
    assert [key.scope for key in keys] == ["write"]
    secret = found.group(1).split(":", 2)[2]
    for path in ("README.md", "README.pt-BR.md", ".github/workflows/ci.yml"):
        assert secret in (ROOT / path).read_text(encoding="utf-8"), (
            f"{path} does not use the demo key of the compose file"
        )


def test_the_ci_tests_the_oldest_and_the_newest_python_the_project_claims() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    matrix = re.search(r"python-version: \[(.*?)\]", ci)
    assert matrix is not None
    versions = [v.strip().strip('"') for v in matrix.group(1).split(",")]
    minimum = re.search(r'^requires-python = ">=(\d+\.\d+)"', pyproject(), re.MULTILINE)
    assert minimum is not None
    claimed = re.findall(r'"Programming Language :: Python :: (3\.\d+)"', pyproject())
    assert versions[0] == minimum.group(1)
    assert versions[-1] == max(claimed, key=lambda v: int(v.split(".")[1]))
    # the tools are told the same minimum
    tag = "py" + minimum.group(1).replace(".", "")
    assert f'target-version = "{tag}"' in pyproject()
    assert f'python_version = "{minimum.group(1)}"' in pyproject()
