"""The scripts of scripts/ that are not the guided tour (that one has tests/test_tour.py).

None of these needs a database.
"""

from __future__ import annotations

import pytest

from .helpers import load_script

pytestmark = pytest.mark.no_database


def test_every_mutation_still_applies_to_the_code() -> None:
    # A refactor that moves or renames the line a mutation breaks would turn the mutation check into a check of
    # nothing. This fails first, and says which mutation lost its target.
    assert load_script("mutation_check").problems_with_the_list() == []


def test_the_mutation_list_names_tests_that_exist_and_each_mutation_once(capsys: pytest.CaptureFixture[str]) -> None:
    check = load_script("mutation_check")
    assert check.main(["--list"]) == 0
    names = capsys.readouterr().out.splitlines()
    assert len(names) == len(set(names)) == len(check.MUTATIONS)
    assert all(m.tests for m in check.MUTATIONS), "a mutation without a test that should fail is a mutation of nothing"


def test_the_mutation_check_refuses_to_start_without_a_database(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LABTRACK_TEST_DSN", raising=False)
    assert load_script("mutation_check").main([]) == 2
    assert "LABTRACK_TEST_DSN" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["endpoints_table", "problems_table"])
def test_the_table_scripts_print_the_table_they_return(name: str, capsys: pytest.CaptureFixture[str]) -> None:
    module = load_script(name)
    assert module.main() == 0
    printed = capsys.readouterr().out
    assert printed == "\n".join(module.table()) + "\n"
    assert printed.count("\n") > 20
