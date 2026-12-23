"""Loader module isolation: private module names and cleanup on failed load."""

import json as real_json
import sys
from pathlib import Path

import pytest

from beanie.exceptions import MigrationError
from beanie.migrations._runner import _classes_of

pytestmark = pytest.mark.feature

BOTH = "class Forward:\n    pass\n\n\nclass Backward:\n    pass\n"


def test_a_file_named_like_a_real_module_does_not_replace_it(
    tmp_path: Path,
) -> None:
    file = tmp_path / "json.py"
    file.write_text(BOTH, encoding="utf-8")

    forward, backward = _classes_of(file)

    assert sys.modules["json"] is real_json
    assert forward is not None
    assert backward is not None
    assert forward.__module__.startswith("_beanie_migration_")
    assert forward.__module__.endswith("_json")


def test_a_failed_load_of_such_a_file_keeps_the_real_module(
    tmp_path: Path,
) -> None:
    file = tmp_path / "json.py"
    file.write_text("raise ImportError('broken')\n", encoding="utf-8")

    with pytest.raises(MigrationError) as caught:
        _classes_of(file)

    assert "json.py" in str(caught.value)
    assert "broken" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Fix the error that the text names in the migration file."
    )
    assert sys.modules["json"] is real_json


def test_no_entry_under_the_bare_file_name_is_left(tmp_path: Path) -> None:
    file = tmp_path / "bare_name_probe.py"
    file.write_text(BOTH, encoding="utf-8")

    forward, _ = _classes_of(file)

    assert "bare_name_probe" not in sys.modules
    assert forward is not None
    assert forward.__module__ in sys.modules
    assert forward.__module__.startswith("_beanie_migration_")
    assert forward.__module__.endswith("_bare_name_probe")


def test_a_failed_load_leaves_no_entry(tmp_path: Path) -> None:
    file = tmp_path / "failing_probe.py"
    file.write_text("raise ImportError('broken')\n", encoding="utf-8")
    before = set(sys.modules)

    with pytest.raises(MigrationError) as caught:
        _classes_of(file)

    assert "failing_probe.py" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Fix the error that the text names in the migration file."
    )
    assert set(sys.modules) == before


def test_the_same_file_name_in_two_folders_gives_two_modules(
    tmp_path: Path,
) -> None:
    names: list[str] = []
    for folder in ("one", "two"):
        (tmp_path / folder).mkdir()
        file = tmp_path / folder / "same_name.py"
        file.write_text(BOTH, encoding="utf-8")
        forward, _ = _classes_of(file)
        assert forward is not None
        names.append(forward.__module__)

    assert names[0] != names[1]
    assert all(name in sys.modules for name in names)


def test_a_misspelled_side_leaves_no_module_entry(tmp_path: Path) -> None:
    file = tmp_path / "misspelled_side_probe.py"
    file.write_text("class Foward:\n    pass\n", encoding="utf-8")
    before = set(sys.modules)

    with pytest.raises(MigrationError) as caught:
        _classes_of(file)

    assert "Foward" in str(caught.value)
    assert "Forward" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Rename the class to Forward or Backward."
    )
    assert set(sys.modules) == before


def test_an_undecorated_method_leaves_no_module_entry(tmp_path: Path) -> None:
    file = tmp_path / "undecorated_method_probe.py"
    file.write_text(
        "class Forward:\n    async def step(self):\n        pass\n",
        encoding="utf-8",
    )
    before = set(sys.modules)

    with pytest.raises(MigrationError) as caught:
        _classes_of(file)

    assert "step" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Add @iterative_migration() or @free_fall_migration() above the function."
    )
    assert set(sys.modules) == before
